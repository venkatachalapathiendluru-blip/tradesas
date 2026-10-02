"""Regression tests:

1. _ltp_from_cache / _ltp_for_trade must NEVER fabricate an LTP.
   Theoretical Black-Scholes values (synthetic chains) are not quotes: a
   position's P&L and the monitor's SL/T1/T2 evaluation may only run on real
   tape. When only synthetic/stale data exists the lookup returns None and
   consumers mark the position stale.
2. api_live_positions must surface "stale" explicitly instead of showing
   entry price with a zeroed P&L as if it were an accurate live quote.
"""
import asyncio
import datetime
from contextlib import ExitStack
from uuid import uuid4

import pytz
from asgiref.sync import sync_to_async
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone as dj_tz
from unittest.mock import patch

from autotrade.models import AutoTrade, AutoTradeProfile
from autotrade.tasks import (
    _check_trade,
    _handle_live_t1_exit,
    _ltp_for_trade,
    _ltp_from_cache,
    _verify_pending_t1_exits,
)
from autotrade.services.quote_gate import QuoteDecision
from autotrade.services.fast_orders import (
    AsyncUpstoxClient,
    ExecResult,
    FastExecEngine,
    OrderResult,
)
from autotrade.services.sl_protector import (
    SLStatus,
    protect_all_live_positions,
    protect_trade,
    recreate_sl_order,
)
from copytrade.models import CopiedTrade, CopySubscription, TraderProfile


def _payload(source: str = "upstox", ltp: float = 43.75):
    return {
        "source": source,
        "spot": 23672.3,
        "chain": {23700: {"ce": 37.8, "pe": ltp}},
        "status": "live",
    }


class LtpNoFabricationTests(TestCase):
    """The 2019-era BS fallback that silently returned theoretical premiums."""

    def setUp(self):
        self.user = User.objects.create_user("alice", password="x")
        cache.delete("oc:NIFTY")

    def test_synthetic_chain_never_used_as_ltp(self):
        """A cache whose provider is 'synthetic' must yield None, not a price."""
        with patch("optionchain.data_cache.get", return_value=_payload("synthetic")), \
             patch("optionchain.data_cache.get_age", return_value=5.0), \
             patch.object(cache, "get", return_value=None):
            self.assertIsNone(_ltp_from_cache("NIFTY", 23700, "PE"))

    def test_stale_genuine_chain_never_used(self):
        """Genuine source but older than the 180s freshness window → None."""
        with patch("optionchain.data_cache.get", return_value=_payload("upstox")), \
             patch("optionchain.data_cache.get_age", return_value=300.0), \
             patch.object(cache, "get", return_value=None):
            self.assertIsNone(_ltp_from_cache("NIFTY", 23700, "PE"))

    def test_fresh_genuine_chain_yields_ltp(self):
        """Fresh, genuinely-sourced cache row is the only thing that returns."""
        with patch("optionchain.data_cache.get", return_value=_payload("upstox")), \
             patch("optionchain.data_cache.get_age", return_value=5.0), \
             patch.object(cache, "get", return_value=None):
            self.assertEqual(_ltp_from_cache("NIFTY", 23700, "PE"), 43.75)

    def test_ltp_for_trade_delegates_to_none_when_synthetic(self):
        t = AutoTrade.objects.create(
            user=self.user,
            index="NIFTY",
            strike=23700,
            option_type="PE",
            quantity=130,
            lots=2,
            entry_price=43.05,
            sl_price=33.2,
            target_price=51.0,
            status="OPEN",
            paper_trade=True,
        )
        with patch("optionchain.data_cache.get", return_value=_payload("synthetic")), \
             patch("optionchain.data_cache.get_age", return_value=5.0), \
             patch.object(cache, "get", return_value=None):
            self.assertIsNone(_ltp_for_trade(t))


class LivePositionsStaleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bob", password="x")
        AutoTradeProfile.objects.get_or_create(user=self.user)
        self.client.force_login(self.user)
        self.trade = AutoTrade.objects.create(
            user=self.user,
            index="NIFTY",
            strike=23700,
            option_type="PE",
            quantity=130,
            lots=2,
            entry_price=43.05,
            sl_price=33.2,
            target_price=51.0,
            status="OPEN",
            paper_trade=True,
        )

    def test_no_quote_marks_stale_instead_of_fake_zero(self):
        with patch("autotrade.tasks._ltp_for_trade", return_value=None):
            resp = self.client.get("/autotrade/api/live-positions/")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            pos = data["positions"][0]
            self.assertIs(pos["is_stale"], True)
            self.assertIsNone(pos["ltp"])
            self.assertIsNone(pos["pnl_rs"])
            self.assertIsNone(pos["pnl_pct"])

    def test_genuine_quote_math_unaffected(self):
        with patch("autotrade.tasks._ltp_for_trade", return_value=49.95):
            resp = self.client.get("/autotrade/api/live-positions/")
            pos = resp.json()["positions"][0]
            self.assertIs(pos["is_stale"], False)
            self.assertEqual(pos["ltp"], 49.95)
            self.assertEqual(pos["pnl_rs"], round((49.95 - 43.05) * 130, 2))


class _FakeBrokerAdapter:
    """Mirrors the UpstoxAdapter surface used by the live tasks path while
    recording broker calls. `place_market_buy` asserts a durable intent row
    (execution_state=SUBMITTING) already exists — proving broker-BUY can never
    fire before the AutoTrade intent is on record."""

    def __init__(self, buy_result="ORD-1", margin=10_000_000):
        self.buy_result = buy_result
        self.margin = margin
        self.buy_calls = 0
        self.sl_calls = 0
        self.saw_intent = False

    def get_margins(self):
        return {"available": self.margin, "used": 0}

    def place_market_buy(self, instrument_key, qty, product="MIS"):
        self.buy_calls += 1
        self.saw_intent = AutoTrade.objects.filter(
            execution_state="SUBMITTING", idempotency_key__isnull=False
        ).exists()
        if isinstance(self.buy_result, Exception):
            raise self.buy_result
        return self.buy_result

    def place_sl_sell(self, instrument_key, qty, trigger, limit, product="MIS"):
        self.sl_calls += 1
        return "SL-1"

    def place_market_sell(self, instrument_key, qty, product="MIS"):
        return "S-1"

    def cancel_order(self, order_id):
        return True


@patch("autotrade.tasks._live_entry_window_open", new=lambda: True)
class LiveOrderLifecycleIdempotencyTests(TestCase):
    """P0-2: a live broker BUY is submitted only after a durable AutoTrade
    intent row exists, and a retry / duplicate request / concurrent worker of
    the same logical signal never re-submits it."""

    INDEX, STRIKE, OTYPE = "NIFTY", 23650, "CE"
    KEY = "NIFTY:23650:CE:sig-1"  # date appended at runtime

    def setUp(self):
        # Same-day contract claims persist in (isolated, see conftest) Redis
        # across runs and would skip every re-run on the same day.
        from django.core.cache import cache

        cache.clear()
        self.user = User.objects.create_user("charlie", password="x")
        self.profile = AutoTradeProfile.objects.create(
            user=self.user,
            paper_mode=False,
            enabled=True,
            indices=self.INDEX,
            upstox_access_token="test-token",
            lots_per_trade=1,
            daily_loss_limit=3000,
        )

    def _run_live(self, fake, claim_result=True, quote_ok=True, guard_ok=True):
        from autotrade.tasks import _execute_for_user
        from autotrade.services.quote_gate import QuoteDecision

        qd = (
            QuoteDecision(True, ltp=100.0, source="upstox", age_s=0)
            if quote_ok
            else QuoteDecision(False, reason="synthetic quote blocked")
        )
        with patch(
            "autotrade.services.execution_guard.pre_trade_gate",
            return_value=(guard_ok, "ok" if guard_ok else "guard blocked"),
        ), patch(
            "autotrade.services.live_readiness.live_readiness",
            return_value=(True, []),
        ), patch(
            "autotrade.services.quote_gate.get_live_quote", return_value=qd
        ), patch(
            "autotrade.services.quote_gate.claim_idempotency",
            return_value=claim_result,
        ), patch(
            "autotrade.services.broker_adapter.get_broker_adapter",
            return_value=fake,
        ):
            return _execute_for_user(
                self.profile,
                "NSE_FO|23650CE",
                65,
                self.INDEX,
                self.STRIKE,
                self.OTYPE,
                100.0,
                75.0,
                135.0,
                "HIGH",
                "sig-1",
            )

    def _request_key(self):
        from autotrade.tasks import _execution_request_key

        return _execution_request_key(
            self.user.id, self.INDEX, self.STRIKE, self.OTYPE, "sig-1"
        )

    def test_live_intent_exists_before_broker_and_persists_order_id(self):
        fake = _FakeBrokerAdapter()
        self._run_live(fake)
        self.assertEqual(fake.buy_calls, 1)
        self.assertTrue(fake.saw_intent)  # intent row existed when broker was called
        trades = AutoTrade.objects.filter(user=self.user, idempotency_key=self._request_key())
        self.assertEqual(trades.count(), 1)
        t = trades.get()
        self.assertEqual(t.buy_order_id, "ORD-1")
        self.assertEqual(t.execution_state, "ACCEPTED")  # accepted ≠ filled
        self.assertEqual(t.status, "OPEN")
        self.assertFalse(t.fill_verified)
        self.assertEqual(fake.sl_calls, 1)  # SL placed immediately after accept

    def test_quote_gate_block_never_creates_intent_or_submits(self):
        fake = _FakeBrokerAdapter()
        self._run_live(fake, quote_ok=False)
        self.assertEqual(fake.buy_calls, 0)
        self.assertEqual(
            AutoTrade.objects.filter(user=self.user, idempotency_key=self._request_key()).count(),
            0,
        )

    def test_synthetic_quote_still_blocked_live(self):
        fake = _FakeBrokerAdapter()
        self._run_live(fake, quote_ok=False)
        self.assertEqual(fake.buy_calls, 0)

    def test_execution_guard_block_never_submits(self):
        fake = _FakeBrokerAdapter()
        self._run_live(fake, guard_ok=False)
        self.assertEqual(fake.buy_calls, 0)

    def test_definite_rejection_is_recorded_not_retried(self):
        fake = _FakeBrokerAdapter(buy_result="")  # broker returned no order id
        self._run_live(fake)
        t = AutoTrade.objects.get(user=self.user, idempotency_key=self._request_key())
        self.assertEqual(t.execution_state, "REJECTED")
        self.assertEqual(t.status, "FAILED")
        self.assertEqual(fake.buy_calls, 1)
        # A retry of the same logical signal must not re-submit a rejected BUY.
        self._run_live(_FakeBrokerAdapter())
        self.assertEqual(fake.buy_calls, 1)

    def test_timeout_marks_unknown_and_never_resubmits(self):
        fake = _FakeBrokerAdapter(buy_result=ConnectionError("timeout"))
        self._run_live(fake)
        t = AutoTrade.objects.get(user=self.user, idempotency_key=self._request_key())
        self.assertEqual(t.execution_state, "UNKNOWN")  # reconciliation picks this up
        self.assertEqual(t.status, "BROKER_FAILED")
        self.assertEqual(fake.buy_calls, 1)
        # Celery autoretry re-enters with the SAME logical identity → no re-submit.
        retry = _FakeBrokerAdapter()
        self._run_live(retry)
        self.assertEqual(retry.buy_calls, 0)
        self.assertEqual(
            AutoTrade.objects.filter(user=self.user, idempotency_key=self._request_key()).count(),
            1,
        )

    def test_duplicate_request_second_call_never_resubmits(self):
        fake = _FakeBrokerAdapter()
        self._run_live(fake)
        self.assertEqual(fake.buy_calls, 1)
        second = _FakeBrokerAdapter()
        self._run_live(second)
        self.assertEqual(second.buy_calls, 0)  # existing intent → skip

    def test_concurrent_claim_loser_never_submits(self):
        fake = _FakeBrokerAdapter()
        self._run_live(fake, claim_result=False)  # Redis SET NX already held
        self.assertEqual(fake.buy_calls, 0)
        self.assertEqual(
            AutoTrade.objects.filter(user=self.user, idempotency_key=self._request_key()).count(),
            0,
        )

    def test_intent_create_failure_never_touches_broker(self):
        fake = _FakeBrokerAdapter()
        with patch.object(
            AutoTrade.objects, "create", side_effect=RuntimeError("db down")
        ):
            self._run_live(fake)
        self.assertEqual(fake.buy_calls, 0)

    def test_crashed_pending_intent_is_promoted_not_resubmitted(self):
        from autotrade.tasks import _execution_request_key

        AutoTrade.objects.create(
            user=self.user,
            index=self.INDEX,
            strike=self.STRIKE,
            option_type=self.OTYPE,
            quantity=65,
            entry_price=100,
            sl_price=75,
            target_price=135,
            status="PENDING",
            execution_state="SUBMITTING",
            idempotency_key=_execution_request_key(
                self.user.id, self.INDEX, self.STRIKE, self.OTYPE, "sig-1"
            ),
            paper_trade=False,
        )
        fake = _FakeBrokerAdapter()
        self._run_live(fake)
        self.assertEqual(fake.buy_calls, 0)  # never re-submit
        t = AutoTrade.objects.get(user=self.user, idempotency_key=self._request_key())
        self.assertEqual(t.execution_state, "UNKNOWN")  # reconciliation will search broker
        self.assertEqual(t.status, "BROKER_FAILED")

    def test_post_accept_db_failure_marks_unknown_for_reconciliation(self):
        fake = _FakeBrokerAdapter()
        real_save = AutoTrade.save

        def flaky_save(trade, *args, **kwargs):
            if trade.buy_order_id and trade.status == "OPEN":
                raise RuntimeError("db write failed after accept")
            return real_save(trade, *args, **kwargs)

        with patch.object(AutoTrade, "save", autospec=True, side_effect=flaky_save):
            self._run_live(fake)
        self.assertEqual(fake.buy_calls, 1)
        t = AutoTrade.objects.get(user=self.user, idempotency_key=self._request_key())
        self.assertEqual(t.execution_state, "UNKNOWN")
        self.assertEqual(t.status, "BROKER_FAILED")
        self.assertIn("post-accept", t.notes)

    def test_margin_failure_creates_failed_row_not_filled(self):
        """A pre-broker rejection (insufficient margin) must NEVER look like a
        filled trade — the default execution_state="FILLED" only applies to
        instant-fill paper rows; live pre-broker failures are explicit FAILED."""
        fake = _FakeBrokerAdapter(margin=0)
        self._run_live(fake)
        self.assertEqual(fake.buy_calls, 0)  # broker never reached
        t = AutoTrade.objects.get(
            user=self.user, status="FAILED", notes__contains="Insufficient margin"
        )
        self.assertEqual(t.execution_state, "FAILED")  # not the misleading FILLED


FAST_NOW = dj_tz.make_aware(
    datetime.datetime(2026, 9, 8, 11, 0), pytz.timezone("Asia/Kolkata")
)


@override_settings(AUTOTRADE_FAST_LIVE_BRACKET=True)
class FastPathIdempotencyLiveTests(TransactionTestCase):
    """Closure-mission limitation #1 (fast path): the FastExecEngine must have
    the same durable-intent + idempotency guarantees as the legacy live path —
    user-scoped identity, intent row before any broker BUY, no duplicate submit
    on retry / concurrent workers / same logical request, UNKNOWN on uncertain
    outcomes, and no blind re-submit.

    Uses TransactionTestCase (NOT TestCase): ``execute_for_user`` now runs its
    ORM on a loop-free worker thread via ``sync_to_async`` (Django forbids sync
    ORM from a running event loop), and each thread has its own DB connection.
    ``TestCase`` wraps every test in one transaction on the main-thread
    connection, which the worker thread cannot see — Django documents
    TransactionTestCase as the requirement for async DB tests.
    """

    INDEX, STRIKE, OTYPE = "NIFTY", 23650, "CE"
    LOT_SIZE = 65

    def setUp(self):
        self.user = User.objects.create_user("dave", password="x")
        self.profile = AutoTradeProfile.objects.create(
            user=self.user,
            paper_mode=False,
            enabled=True,
            indices=self.INDEX,
            upstox_access_token="test-token",
            lots_per_trade=1,
        )

    # ── helpers ────────────────────────────────────────────────────────────────

    def _args(self, idempotency_key="k1"):
        return dict(
            profile=self.profile,
            instrument_key="NSE_FO|23650CE",
            lot_size=self.LOT_SIZE,
            index=self.INDEX,
            strike=self.STRIKE,
            option_type=self.OTYPE,
            entry_lo=100.0,
            sl_price=75.0,
            target_price=135.0,
            confidence="HIGH",
            signal_ref="sig-1",
            idempotency_key=idempotency_key,
        )

    def _patchers(self, state, claim=True, token="test-token"):
        from autotrade.services.quote_gate import QuoteDecision

        self.profile.upstox_access_token = token
        # Seed the broker-call counters so tests can assert "0 calls" (the
        # mocks only touch the dict when actually invoked — a short-circuited
        # flow would otherwise KeyError instead of showing buy == 0).
        state.setdefault("buy", 0)
        state.setdefault("sl", 0)
        state.setdefault("tgt", 0)

        async def _buy(client, session, ik, qty, price):
            state["buy"] += 1
            # Runs on the private broker loop (worker-thread thread), so the
            # ORM check must be async-safe AND use thread_sensitive=False —
            # the single-thread sync_to_async executor is already busy hosting
            # this flow, dispatching back to it would deadlock.
            state["saw_intent"] = await sync_to_async(
                lambda: AutoTrade.objects.filter(
                    execution_state="SUBMITTING", idempotency_key__isnull=False
                ).exists(),
                thread_sensitive=False,
            )()
            res = state.get("buy_result")
            if res is None:
                res = OrderResult(True, order_id=f"FAST-{state['buy']}", latency_ms=1.2)
            return res

        async def _sl(client, session, ik, qty, trig, lim):
            state["sl"] += 1
            return OrderResult(True, order_id="SL-1", latency_ms=1.0)

        async def _tgt(client, session, ik, qty, price):
            state["tgt"] += 1
            return OrderResult(True, order_id="TG-1", latency_ms=1.0)

        async def _margin(client, session):
            return state.get("margin", 10_000_000.0)

        return [
            patch("django.utils.timezone.now", return_value=FAST_NOW),
            patch("optionchain.data_cache.get", return_value={"vix": 13.0, "spot": 0, "max_pain": 0}),
            patch("traps.cvd_engine.get_gex", return_value={}),
            patch(
                "autotrade.services.execution_guard.pre_trade_gate",
                return_value=(True, "ok"),
            ),
            patch(
                "autotrade.services.live_readiness.live_readiness",
                return_value=(True, []),
            ),
            patch(
                "autotrade.services.quote_gate.get_live_quote",
                return_value=QuoteDecision(True, ltp=101.0, source="upstox", age_s=0),
            ),
            patch("autotrade.services.quote_gate.claim_idempotency", return_value=claim),
            patch.object(AsyncUpstoxClient, "get_margin", new=_margin),
            patch.object(AsyncUpstoxClient, "place_limit_buy", new=_buy),
            patch.object(AsyncUpstoxClient, "place_sl_sell", new=_sl),
            patch.object(AsyncUpstoxClient, "place_target_sell", new=_tgt),
        ]

    def _run_fast(self, state, claim=True, token="test-token", concurrent=1):
        patchers = self._patchers(state, claim=claim, token=token)

        async def main():
            engine = FastExecEngine()
            if concurrent == 2:
                return await asyncio.gather(
                    engine.execute_for_user(**self._args("k1")),
                    engine.execute_for_user(**self._args("k1")),
                )
            return await engine.execute_for_user(**self._args("k1"))

        with ExitStack() as stack:
            for p in patchers:
                stack.enter_context(p)
            return asyncio.run(main())

    def _trade(self):
        return AutoTrade.objects.get(user=self.user, idempotency_key=f"{self.user.id}:k1")

    # ── tests ─────────────────────────────────────────────────────────────────

    def test_fast_intent_exists_before_broker_and_persists_accept(self):
        state = {}
        result = self._run_fast(state)
        self.assertTrue(result.success)
        self.assertEqual(state["buy"], 1)
        self.assertTrue(state["saw_intent"])  # intent row existed at broker call
        t = self._trade()
        self.assertEqual(t.buy_order_id, "FAST-1")
        self.assertEqual(t.execution_state, "ACCEPTED")
        self.assertEqual(t.status, "OPEN")
        self.assertEqual(state["sl"], 1)
        self.assertEqual(state["tgt"], 1)
        self.assertFalse(t.paper_trade)

    def test_fast_retry_never_resubmits_and_promotes_unknown(self):
        state = {"buy_result": OrderResult(False, error="timeout")}
        r1 = self._run_fast(state)
        self.assertFalse(r1.success)
        self.assertEqual(state["buy"], 1)
        t = self._trade()
        self.assertEqual(t.execution_state, "UNKNOWN")
        self.assertEqual(t.status, "BROKER_FAILED")
        self.assertIn("uncertain_submission", t.notes)

        # Same logical request retried (e.g. Celery autoretry): existing intent
        # blocks; the BUY is never re-submitted.
        retry_state = {}
        r2 = self._run_fast(retry_state)
        self.assertFalse(r2.success)
        self.assertEqual(retry_state["buy"], 0)
        self.assertEqual(
            AutoTrade.objects.filter(user=self.user, idempotency_key=f"{self.user.id}:k1").count(),
            1,
        )

    def test_fast_definite_rejection_marks_rejected_no_duplicate(self):
        state = {"buy_result": OrderResult(False, error="rejected: bad margin")}
        r = self._run_fast(state)
        self.assertFalse(r.success)
        t = self._trade()
        self.assertEqual(t.execution_state, "REJECTED")
        self.assertEqual(t.status, "FAILED")
        retry_state = {}
        self._run_fast(retry_state)
        self.assertEqual(retry_state["buy"], 0)  # rejected BUY never re-submitted

    def test_fast_margin_shortfall_marks_failed_before_broker(self):
        state = {"margin": 0.0}
        r = self._run_fast(state)
        self.assertFalse(r.success)
        self.assertEqual(state["buy"], 0)
        t = self._trade()
        self.assertEqual(t.execution_state, "FAILED")  # not the misleading FILLED
        self.assertEqual(t.status, "FAILED")
        self.assertIn("insufficient margin", t.notes)

    def test_fast_no_token_marks_failed_before_any_http(self):
        state = {}
        r = self._run_fast(state, token="")
        self.assertFalse(r.success)
        self.assertEqual(state["buy"], 0)
        t = self._trade()
        self.assertEqual(t.execution_state, "FAILED")
        self.assertEqual(t.status, "FAILED")
        self.assertIn("token", t.notes)

    def test_fast_intent_create_failure_never_touches_broker(self):
        state = {}
        patchers = self._patchers(state)
        patchers.append(
            patch.object(AutoTrade.objects, "create", side_effect=RuntimeError("db down"))
        )
        with ExitStack() as stack:
            for p in patchers:
                stack.enter_context(p)
            r = asyncio.run(FastExecEngine().execute_for_user(**self._args("k1")))
        self.assertFalse(r.success)
        self.assertEqual(state["buy"], 0)

    def test_fast_concurrent_workers_single_submit(self):
        """Even if two workers pass the (simulated degraded) claim simultaneously,
        the unique idempotency_key intent row admits exactly one submit."""
        state = {}
        results = self._run_fast(state, claim=True, concurrent=2)
        self.assertEqual(state["buy"], 1)  # not 2
        self.assertEqual(state["sl"], 1)
        self.assertEqual(
            AutoTrade.objects.filter(user=self.user, idempotency_key=f"{self.user.id}:k1").count(),
            1,
        )
        successes = [r for r in results if isinstance(r, ExecResult) and r.success]
        self.assertEqual(len(successes), 1)
        self.assertIn(self._trade().execution_state, ("ACCEPTED", "OPEN"))

    def test_fast_user_isolation_shared_idempotency_key(self):
        """One caller-provided key must never collide across users: each user
        gets a namespaced key, both buy once, both rows exist."""
        user2 = User.objects.create_user("erin", password="x")
        AutoTradeProfile.objects.create(
            user=user2,
            paper_mode=False,
            enabled=True,
            indices=self.INDEX,
            upstox_access_token="test-token-2",
            lots_per_trade=1,
        )
        state = {}
        patchers = self._patchers(state)
        with ExitStack() as stack:
            for p in patchers:
                stack.enter_context(p)

            async def main():
                return await FastExecEngine().execute_all_users(
                    instrument_key="NSE_FO|23650CE",
                    lot_size=self.LOT_SIZE,
                    index=self.INDEX,
                    strike=self.STRIKE,
                    option_type=self.OTYPE,
                    entry_lo=100.0,
                    sl_price=75.0,
                    target_price=135.0,
                    confidence="HIGH",
                    signal_ref="sig-1",
                    idempotency_key="shared",
                )

            results = asyncio.run(main())
        self.assertEqual(state["buy"], 2)  # one per user
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.success for r in results))
        keys = set(AutoTrade.objects.values_list("idempotency_key", flat=True))
        self.assertIn(f"{self.user.id}:shared", keys)
        self.assertIn(f"{user2.id}:shared", keys)
        # The dedup guard is per-user, so two rows exist rather than one.
        self.assertEqual(AutoTrade.objects.count(), 2)

    def test_fast_post_accept_db_failure_marks_unknown(self):
        state = {}
        real_save = AutoTrade.save

        def flaky_save(trade, *args, **kwargs):
            if getattr(trade, "buy_order_id", None) and getattr(trade, "status", None) == "OPEN":
                raise RuntimeError("db write failed after accept")
            return real_save(trade, *args, **kwargs)

        patchers = self._patchers(state)
        patchers.append(patch.object(AutoTrade, "save", autospec=True, side_effect=flaky_save))
        with ExitStack() as stack:
            for p in patchers:
                stack.enter_context(p)
            r = asyncio.run(FastExecEngine().execute_for_user(**self._args("k1")))
        self.assertFalse(r.success)
        self.assertEqual(state["buy"], 1)  # broker held the BUY
        t = self._trade()
        self.assertEqual(t.execution_state, "UNKNOWN")  # reconciliation will search broker
        self.assertEqual(t.status, "BROKER_FAILED")
        self.assertIn("post-accept", t.notes)


class ExecutionStateSemanticsTests(TestCase):
    """Closure-mission limitations #2 & #3: PARTIAL is a legitimate poll-verified
    execution_state (accepted + persisted), and the default execution_state of
    FILLED is intentional (instant virtual fill for paper rows) and unchanged."""

    def test_partial_state_is_accepted_and_persisted(self):
        user = User.objects.create_user("frank", password="x")
        t = AutoTrade.objects.create(
            user=user,
            index="NIFTY",
            strike=23650,
            option_type="CE",
            quantity=65,
            entry_price=100,
            sl_price=75,
            target_price=135,
            status="OPEN",
            execution_state="PARTIAL",
            paper_trade=False,
            buy_order_id="P-1",
            exit_price=0,
        )
        t.full_clean()  # must be a valid choice
        t.save()
        again = AutoTrade.objects.get(pk=t.pk)
        self.assertEqual(again.execution_state, "PARTIAL")

    def test_paper_row_keeps_documented_default_filled_state(self):
        user = User.objects.create_user("gina", password="x")
        t = AutoTrade.objects.create(
            user=user,
            index="NIFTY",
            strike=23650,
            option_type="CE",
            quantity=65,
            status="OPEN",
            paper_trade=True,
            notes="Paper — instant virtual fill",
        )
        self.assertEqual(t.execution_state, "FILLED")  # documented default, unchanged
        again = AutoTrade.objects.get(pk=t.pk)
        self.assertEqual(again.execution_state, "FILLED")


class _FakeSlService:
    """Minimal UpstoxOrderService stand-in that records SL qty submissions."""

    def __init__(self, token="tok"):
        self.token = token
        self.placed = []

    def cancel_order(self, order_id):
        return True

    def place_sl_sell(self, instrument_key, qty, trigger, limit, product="MIS"):
        self.placed.append(
            {"qty": qty, "trigger": trigger, "limit": limit, "product": product}
        )
        return {"status": "success", "data": {"order_id": f"SL-{len(self.placed)}"}}


class SlQuantityAfterT1Tests(TestCase):
    """P0-3: a passive broker SL must never protect more than the CURRENT OPEN
    quantity. After a confirmed T1 half-booking the SL recreation/trailing path
    must use the remaining quantity, never the stale original size."""

    def _trade(self, quantity=100, half_exited=False):
        user = User.objects.create_user(f"u{uuid4().hex[:6]}", password="x")
        return AutoTrade.objects.create(
            user=user,
            index="NIFTY",
            strike=23650,
            option_type="CE",
            quantity=quantity,
            entry_price=100,
            sl_price=75,
            target_price=135,
            status="OPEN",
            paper_trade=False,
            buy_order_id="B-1",
            sl_order_id="SL-OLD",
            half_exited=half_exited,
            exit_price=0,
        )

    # ── AutoTrade helper semantics (mission A/C/E) ──────────────────────────
    def test_helper_before_t1_uses_full_quantity(self):
        t = self._trade(quantity=100, half_exited=False)
        self.assertEqual(t.remaining_open_qty(), 100)  # C: T1 rejected/unknown → full

    def test_helper_after_t1_uses_remaining(self):
        t = self._trade(quantity=100, half_exited=True)
        self.assertEqual(t.remaining_open_qty(), 50)  # A: Q=100 T1=50 → 50

    def test_helper_odd_quantity_floor_half(self):
        t = self._trade(quantity=101, half_exited=True)
        self.assertEqual(t.remaining_open_qty(), 51)

    def test_helper_idempotent_no_double_count(self):
        t = self._trade(quantity=100, half_exited=True)
        self.assertEqual(t.remaining_open_qty(), 50)  # E: repeated calls never shrink further
        self.assertEqual(t.remaining_open_qty(), 50)

    # ── Recreation / trailing paths use remaining (mission F/G) ─────────────
    def test_recreate_after_t1_places_remaining_quantity(self):
        t = self._trade(quantity=100, half_exited=True)
        svc = _FakeSlService()
        ok, _detail = recreate_sl_order(svc, t, "P0-3 test")
        self.assertTrue(ok)
        self.assertEqual(svc.placed[-1]["qty"], 50)

    def test_recreate_before_t1_still_places_full_quantity(self):
        t = self._trade(quantity=100, half_exited=False)
        svc = _FakeSlService()
        ok, _detail = recreate_sl_order(svc, t, "P0-3 test")
        self.assertTrue(ok)
        self.assertEqual(svc.placed[-1]["qty"], 100)

    def test_trail_promotion_after_t1_places_remaining_quantity(self):
        t = self._trade(quantity=100, half_exited=True)
        t.trailing_sl_price = 105.0  # promoted to cost+5% — must also quarter-size
        t.save(update_fields=["trailing_sl_price"])
        svc = _FakeSlService()
        with patch(
            "autotrade.services.sl_protector.check_sl_order_status",
            return_value=SLStatus(order_id="SL-OLD", is_active=True, status="ACTIVE"),
        ):
            res = protect_trade(svc, t)
        self.assertEqual(res.action, "RECREATED")
        self.assertEqual(svc.placed[-1]["qty"], 50)

    def test_recovery_reconstructs_at_remaining(self):
        t = self._trade(quantity=100, half_exited=True)
        t.sl_order_id = ""  # restart/recovery — no live SL id in DB
        t.save(update_fields=["sl_order_id"])
        svc = _FakeSlService()
        _ok, _detail = recreate_sl_order(svc, t, "recovery")
        self.assertEqual(svc.placed[-1]["qty"], 50)

    # ── Hard invariant (mission H): SL qty never exceeds current open qty ───
    def test_sl_quantity_never_exceeds_current_open(self):
        for quantity in (65, 100, 101):
            for half in (False, True):
                t = self._trade(quantity=quantity, half_exited=half)
                open_qty = t.remaining_open_qty()
                svc = _FakeSlService()
                recreate_sl_order(svc, t, "invariant")
                self.assertLessEqual(
                    svc.placed[-1]["qty"],
                    open_qty,
                    f"qty={quantity} half={half}: SL must not exceed open quantity",
                )

    # ── CopiedTrade actual-fill semantics (mission B/D) ─────────────────────
    def _copied_trade(self, exit_fill_qty=None):
        follower = User.objects.create_user(f"f{uuid4().hex[:6]}", password="x")
        leader_user = User.objects.create_user(f"l{uuid4().hex[:6]}", password="x")
        leader = TraderProfile.objects.create(user=leader_user, display_name="L")
        AutoTradeProfile.objects.create(user=follower, upstox_access_token="tok")
        sub = CopySubscription.objects.create(follower=follower, leader=leader)
        return CopiedTrade.objects.create(
            subscription=sub,
            index="NIFTY",
            direction="CE",
            strike=23650,
            lots=1,
            entry_price=100,
            sl_price=75,
            sl_order_id="SL-C",
            paper_trade=False,
            status="open",
            exit_fill_qty_actual=exit_fill_qty,
            exit_fill_verified=bool(exit_fill_qty),
        )

    def test_copytrade_helper_unknown_fill_keeps_full(self):
        ct = self._copied_trade(exit_fill_qty=None)
        self.assertEqual(ct.remaining_open_qty(100), 100)  # unknowns never shrink

    def test_copytrade_helper_partial_fill_40(self):
        ct = self._copied_trade(exit_fill_qty=40)
        self.assertEqual(ct.remaining_open_qty(100), 60)  # B: 100−40 → 60

    def test_copytrade_helper_partial_fill_30(self):
        ct = self._copied_trade(exit_fill_qty=30)
        self.assertEqual(ct.remaining_open_qty(100), 70)  # D: 100−30 → 70

    def test_copytrade_helper_full_exit_zero(self):
        ct = self._copied_trade(exit_fill_qty=100)
        self.assertEqual(ct.remaining_open_qty(100), 0)

    def test_protect_all_recreates_copytrade_sl_at_remaining(self):
        ct = self._copied_trade(exit_fill_qty=30)
        svc = _FakeSlService()
        with ExitStack() as stack:
            stack.enter_context(
                patch(
                    "autotrade.services.upstox_orders.UpstoxOrderService",
                    return_value=svc,
                )
            )
            stack.enter_context(
                patch(
                    "autotrade.services.sl_protector.check_sl_order_status",
                    return_value=SLStatus(order_id="SL-C", is_active=False, status="CANCELLED"),
                )
            )
            stack.enter_context(
                patch(
                    "autotrade.services.instrument_lookup.get_instrument_key",
                    return_value="NSE_FO|1",
                )
            )
            counts = protect_all_live_positions()
        self.assertEqual(counts["recreated"], 1)
        self.assertEqual(svc.placed[-1]["qty"], 35)  # NIFTY lot 65 → 65−30 fill

    def test_protect_all_skips_fully_exited_copytrade(self):
        ct = self._copied_trade(exit_fill_qty=100)
        svc = _FakeSlService()
        with ExitStack() as stack:
            stack.enter_context(
                patch(
                    "autotrade.services.upstox_orders.UpstoxOrderService",
                    return_value=svc,
                )
            )
            stack.enter_context(
                patch(
                    "autotrade.services.sl_protector.check_sl_order_status",
                    return_value=SLStatus(order_id="SL-C", is_active=False, status="CANCELLED"),
                )
            )
            stack.enter_context(
                patch(
                    "autotrade.services.instrument_lookup.get_instrument_key",
                    return_value="NSE_FO|1",
                )
            )
            counts = protect_all_live_positions()
        self.assertEqual(counts["recreated"], 0)
        self.assertEqual(svc.placed, [])  # no SL placed for a fully exited trade
        self.assertEqual(ct.remaining_open_qty(100), 0)


# ── P0: LIVE T1 half-exit with REAL broker order + fill confirmation ─────────


class _FakeT1OrderService:
    """UpstoxOrderService stand-in: serves configured order-status payloads and
    records SL submissions so T1 fill/SL-sizing behaviour is fully asserted."""

    def __init__(self, statuses=None, token="test-token"):
        self.token = token
        self.statuses = list(statuses or [])
        self.get_calls = 0
        self.sl_placed = []

    def get_order_status(self, order_id):
        self.get_calls += 1
        if self.statuses:
            return self.statuses.pop(0)
        return {"status": "success", "data": {"status": "open"}}

    def cancel_order(self, order_id):
        return True

    def place_sl_sell(self, instrument_key, qty, trigger, limit, product="MIS"):
        self.sl_placed.append({"qty": qty, "trigger": trigger, "product": product})
        return {"status": "success", "data": {"order_id": f"SL-{len(self.sl_placed)}"}}

    def place_market_buy(self, *args, **kwargs):
        raise NotImplementedError


class _FakeT1BrokerAdapter:
    """BrokerAdapter stand-in that records market sells + order cancels."""

    def __init__(self):
        self.sells = []
        self.cancelled = []
        self.cancel_result = True

    def place_market_sell(self, instrument_key, qty, product="MIS"):
        self.sells.append({"key": instrument_key, "qty": qty, "product": product})
        return f"T1SELL-{len(self.sells)}"

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        return self.cancel_result

    def get_ltp(self, instrument_key):
        return 110.0


_FILLED_50 = {"status": "success", "data": {"status": "complete", "filled_quantity": 50, "average_price": 110.0}}
_PARTIAL_40 = {"status": "success", "data": {"status": "partial", "filled_quantity": 40, "average_price": 110.0}}
_REJECTED = {"status": "success", "data": {"status": "rejected", "status_message": "insufficient margin"}}
_PENDING = lambda: {"status": "success", "data": {"status": "open"}}  # noqa: E731
_PENDING_10 = [_PENDING() for _ in range(10)]


class T1LiveBrokerExitTests(TestCase):
    """P0 real-broker T1 half-exit: a gate-stacked broker SELL whose FINAL booking
    (half_exited / P&L / SL resize) is derived ONLY from broker-confirmed fill
    facts. half_exited must never flip on an assumed fill; SL must never shrink
    on unconfirmed facts; one T1 SELL per trade at most."""

    def _live_trade(self, token="test-token", quantity=100, notes=""):
        user = User.objects.create_user(f"t1{uuid4().hex[:6]}", password="x")
        self.profile = AutoTradeProfile.objects.create(
            user=user,
            paper_mode=False,
            enabled=True,
            upstox_access_token=token,
        )
        return AutoTrade.objects.create(
            user=user,
            index="NIFTY",
            strike=23650,
            option_type="CE",
            instrument_token="NSE_FO|12345",
            quantity=quantity,
            lot_size=65,
            entry_price=100,
            sl_price=75,
            target_price=135,
            t1_price=110,
            status="OPEN",
            paper_trade=False,
            buy_order_id="B-1",
            sl_order_id="SL-OLD",
            exit_price=0,
            notes=notes,
        )

    def _steppers(self, pass_gates=True, quote=True, claim=True, adapter=None):
        """Patch every gate module attribute; returns (ExitStack, adapter). The
        gates are patched at module level because tasks.py lazy-imports them
        inside the T1 flow (mirrors the existing FastExec test pattern)."""
        stack = ExitStack()
        stack.enter_context(
            patch(
                "autotrade.services.execution_guard.pre_trade_gate",
                return_value=(True, "ok") if pass_gates else (False, "guard block"),
            )
        )
        stack.enter_context(
            patch(
                "autotrade.services.live_readiness.live_readiness",
                return_value=(True, []) if pass_gates else (False, [{"code": "not_ready"}]),
            )
        )
        stack.enter_context(
            patch(
                "autotrade.services.quote_gate.validate_execution_context",
                return_value=(True, "") if pass_gates else (False, "context block"),
            )
        )
        if isinstance(quote, QuoteDecision):
            qd = quote
        else:
            qd = QuoteDecision(True, ltp=100.0)
        stack.enter_context(
            patch("autotrade.services.quote_gate.check_execution_quote", return_value=qd)
        )
        stack.enter_context(
            patch("autotrade.services.quote_gate.claim_idempotency", return_value=claim)
        )
        if adapter is None:
            adapter = _FakeT1BrokerAdapter()
        stack.enter_context(
            patch(
                "autotrade.services.broker_adapter.get_broker_adapter",
                return_value=adapter,
            )
        )
        return stack, adapter

    # 1 ── LIVE T1 fires a real broker SELL of the first half (50 of 100) ─────
    def test_t1_live_submits_broker_sell(self):
        t = self._live_trade()
        svc = _FakeT1OrderService(statuses=[_FILLED_50])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            gates, adapter = self._steppers()
            with gates:
                res = _handle_live_t1_exit("test-token", t)
        self.assertEqual(res, "FILLED")
        self.assertEqual([s["qty"] for s in adapter.sells], [50])
        self.assertEqual(t.t1_exit_order_id, "T1SELL-1")
        self.assertEqual(t.t1_exit_state, "FILLED")
        self.assertEqual(t.t1_exit_fill_qty_actual, 50)
        self.assertEqual(float(t.t1_exit_fill_price_actual), 110.0)
        self.assertIsNotNone(t.t1_exit_submitted_at)

    # 2 ── Broker REJECT → terminal, nothing booked ────────────────────────────
    def test_t1_rejection_does_not_mark_half_exited(self):
        t = self._live_trade()
        svc = _FakeT1OrderService(statuses=[_REJECTED])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            gates, _adapter = self._steppers()
            with gates:
                res = _handle_live_t1_exit("test-token", t)
        self.assertEqual(res, "REJECTED")
        self.assertEqual(t.t1_exit_state, "REJECTED")
        self.assertFalse(t.half_exited)
        self.assertEqual(float(t.pnl), 0.0)
        self.assertEqual(svc.sl_placed, [])  # no SL resize on rejection
        self.assertEqual(t.remaining_open_qty(), 100)

    # 3 ── ACCEPTED ≠ FILLED: an unconfirmed order never books ────────────────
    def test_t1_accepted_is_not_filled(self):
        t = self._live_trade()
        svc = _FakeT1OrderService(statuses=list(_PENDING_10))
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            st.enter_context(patch("time.sleep", return_value=None))
            gates, adapter = self._steppers()
            with gates:
                res = _handle_live_t1_exit("test-token", t)
        self.assertEqual(res, "UNKNOWN")
        self.assertEqual(t.t1_exit_state, "UNKNOWN")
        self.assertFalse(t.half_exited)
        self.assertEqual(float(t.pnl), 0.0)
        self.assertEqual(t.remaining_open_qty(), 100)
        self.assertEqual(len(adapter.sells), 1)  # exactly one SELL attempt

    # 4 ── PARTIAL fill books the ACTUAL quantity (40 of intended 50) ─────────
    def test_t1_partial_fill_uses_actual_quantity(self):
        t = self._live_trade()
        svc = _FakeT1OrderService(statuses=[_PARTIAL_40])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            gates, _adapter = self._steppers()
            with gates:
                res = _handle_live_t1_exit("test-token", t)
        self.assertEqual(res, "PARTIALLY_FILLED")
        self.assertEqual(t.t1_exit_fill_qty_actual, 40)
        self.assertTrue(t.t1_exit_is_partial)
        self.assertFalse(t.half_exited)  # only a FULL fill books the 2nd half
        self.assertEqual(t.remaining_open_qty(), 60)
        self.assertEqual(float(t.pnl), 400.0)  # (110 − 100) × 40 actual

    # 5 ── FULL fill (via _check_trade) → half_exited + risk-free trail ───────
    def test_t1_full_fill_marks_half_exited(self):
        t = self._live_trade()
        svc = _FakeT1OrderService(statuses=[_FILLED_50])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            st.enter_context(patch("autotrade.tasks._ltp_for_trade", return_value=110.0))
            gates, adapter = self._steppers()
            with gates:
                _check_trade(t)
        self.assertTrue(t.half_exited)
        self.assertEqual(float(t.trailing_sl_price), 105.0)  # cost + 5%
        self.assertEqual(float(t.pnl), 500.0)  # (110 − 100) × 50
        self.assertEqual(len(adapter.sells), 1)
        self.assertEqual(svc.sl_placed[-1]["qty"], 50)  # SL resized to remaining

    # 6 ── UNKNOWN never shrinks position or SL ────────────────────────────────
    def test_t1_unknown_does_not_shrink_position(self):
        t = self._live_trade()
        svc = _FakeT1OrderService(statuses=list(_PENDING_10))
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            st.enter_context(patch("time.sleep", return_value=None))
            gates, _adapter = self._steppers()
            with gates:
                _handle_live_t1_exit("test-token", t)
        self.assertEqual(t.remaining_open_qty(), 100)
        self.assertEqual(t.sl_order_id, "SL-OLD")  # SL untouched until proven fill

    # 7 ── Duplicate attempts can never submit a second T1 SELL ───────────────
    def test_t1_duplicate_is_idempotent(self):
        t = self._live_trade()
        svc = _FakeT1OrderService(statuses=[_FILLED_50])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            gates, adapter = self._steppers()
            with gates:
                self.assertEqual(_handle_live_t1_exit("test-token", t), "FILLED")
                # Re-running the handler on the same trade must NOT re-submit.
                self.assertEqual(_handle_live_t1_exit("test-token", t), "FILLED")
        self.assertEqual(len(adapter.sells), 1)

        # A conflicting idempotency claim blocks a FRESH submission too.
        t2 = self._live_trade()
        svc2 = _FakeT1OrderService(statuses=[_FILLED_50])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc2)
            )
            gates2, adapter2 = self._steppers(claim=False)
            with gates2:
                res = _handle_live_t1_exit("test-token", t2)
        self.assertEqual(res, "SKIPPED")
        self.assertEqual(adapter2.sells, [])
        self.assertEqual(t2.t1_exit_order_id, "")

    # 8 ── Worker restart: backstop reconciles an UNKNOWN order by id ─────────
    def test_t1_worker_restart_reconciles_unknown(self):
        t = self._live_trade()
        t.t1_exit_state = "UNKNOWN"
        t.t1_exit_order_id = "T1SELL-42"  # persisted before the worker died
        t.save(update_fields=["t1_exit_state", "t1_exit_order_id"])
        svc = _FakeT1OrderService(statuses=[_FILLED_50])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            gates, adapter = self._steppers()
            with gates:
                counts = _verify_pending_t1_exits()
        self.assertEqual(counts["FILLED"], 1)
        t.refresh_from_db()  # backstop books on fresh queryset rows
        self.assertTrue(t.half_exited)  # backstop books the risk-free 2nd half
        self.assertEqual(float(t.trailing_sl_price), 105.0)
        self.assertEqual(adapter.sells, [])  # no new sell — just verified by id

    # 9 ── SL always re-sized to the ACTUAL remaining quantity ────────────────
    def test_t1_sl_uses_actual_remaining_quantity(self):
        t = self._live_trade()
        svc = _FakeT1OrderService(statuses=[_PARTIAL_40])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            gates, _adapter = self._steppers()
            with gates:
                _handle_live_t1_exit("test-token", t)
        self.assertEqual(svc.sl_placed[-1]["qty"], 60)  # 100 − 40 confirmed fill

    # 10 ── FastExec FULL-Q target bracket can never cause a double-sell ───────
    def test_t1_target_bracket_cannot_double_sell(self):
        t = self._live_trade(notes="fast_exec | buy=B-1 sl=SL-1 tgt=TGT-1")
        svc = _FakeT1OrderService(statuses=[_FILLED_50])
        adapter = _FakeT1BrokerAdapter()
        adapter.cancel_result = True
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            gates, adapter = self._steppers(adapter=adapter)
            with gates:
                res = _handle_live_t1_exit("test-token", t)
        self.assertEqual(res, "FILLED")
        self.assertIn("TGT-1", adapter.cancelled)  # target cancelled first
        self.assertEqual([s["qty"] for s in adapter.sells], [50])
        # No double: exactly one software SELL after the bracket was cancelled.

        # Fail-closed: if the target cannot be provably cancelled → no SELL.
        t2 = self._live_trade(notes="fast_exec | buy=B-1 sl=SL-1 tgt=TGT-2")
        t2.notes = "fast_exec | buy=B-1 sl=SL-1 tgt=TGT-2"
        t2.save(update_fields=["notes"])
        svc2 = _FakeT1OrderService(statuses=[_FILLED_50])
        adapter2 = _FakeT1BrokerAdapter()
        adapter2.cancel_result = False
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc2)
            )
            gates2, _adapter2 = self._steppers(adapter=adapter2)
            with gates2:
                res = _handle_live_t1_exit("test-token", t2)
        self.assertEqual(res, "SKIPPED")
        self.assertEqual(adapter2.sells, [])
        self.assertEqual(t2.t1_exit_order_id, "")

    # 11 ── Synthetic quotes can never drive a T1 exit ────────────────────────
    def test_t1_synthetic_quote_blocked(self):
        t = self._live_trade()
        with ExitStack() as st:
            gates, adapter = self._steppers(quote=QuoteDecision(False, reason="synthetic quote blocked"))
            with gates:
                res = _handle_live_t1_exit("test-token", t)
        self.assertEqual(res, "SKIPPED")
        self.assertEqual(adapter.sells, [])
        self.assertEqual(adapter.cancelled, [])
        self.assertEqual(t.t1_exit_order_id, "")

    # 12 ── Stale quotes can never drive a T1 exit ────────────────────────────
    def test_t1_stale_quote_blocked(self):
        t = self._live_trade()
        with ExitStack() as st:
            gates, adapter = self._steppers(quote=QuoteDecision(False, reason="live quote is stale"))
            with gates:
                res = _handle_live_t1_exit("test-token", t)
        self.assertEqual(res, "SKIPPED")
        self.assertEqual(adapter.sells, [])
        self.assertEqual(t.t1_exit_order_id, "")

    # 13 ── Gate failure ⇒ ZERO broker calls ──────────────────────────────────
    def test_t1_gate_failure_no_broker_call(self):
        t = self._live_trade()
        with ExitStack() as st:
            gates, adapter = self._steppers(pass_gates=False)
            with gates:
                res = _handle_live_t1_exit("test-token", t)
        self.assertEqual(res, "SKIPPED")
        self.assertEqual(adapter.sells, [])
        self.assertEqual(adapter.cancelled, [])
        self.assertEqual(t.t1_exit_order_id, "")

    # 14 ── P&L is booked from the ACTUAL confirmed fill qty/price ────────────
    def test_t1_pnl_uses_actual_fill(self):
        t = self._live_trade(quantity=100)
        svc = _FakeT1OrderService(statuses=[_PARTIAL_40])
        with ExitStack() as st:
            st.enter_context(
                patch("autotrade.services.upstox_orders.UpstoxOrderService", return_value=svc)
            )
            gates, _adapter = self._steppers()
            with gates:
                _handle_live_t1_exit("test-token", t)
        self.assertEqual(float(t.pnl), 400.0)  # 40 actual — NOT the assumed 50
