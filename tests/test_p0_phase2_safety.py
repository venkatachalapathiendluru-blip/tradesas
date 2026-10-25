"""
P0 Phase-2 acceptance: real-money execution is PROVABLY fail-closed.

Every safety property is proven with a mock broker that counts how many
times the submission boundary is actually reached. The rule asserted
everywhere: blocked scenarios reach the broker 0 times, a genuine quote
reaches it exactly once, and a duplicate idempotent request adds 0 calls.

Also covers:
  - broker order-event authority (portfolio_feed boundary + normalizer)
  - submission-uncertainty reconciliation (timeout → no blind retry)
  - position quote provenance (never LIVE when synthetic/missing; never 0)
  - tick diagnostics counters (genuine/stale/out-of-order/redis failures)
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from autotrade.services import quote_gate as qg
from autotrade.services.fast_orders import (
    AsyncUpstoxClient,
    FastExecEngine,
    OrderResult,
)
from autotrade.services import portfolio_feed as pf
from autotrade.services import order_reconciliation as rec
from autotrade.services import execution_guard as eg
from autotrade.services import live_readiness as lr


@pytest.fixture(autouse=True)
def _fast_live_bracket_enabled(settings, monkeypatch):
    """These tests pin the fast bracket's mechanics; it is off by default and
    blocked in code (live_policy) — both are lifted here only."""
    settings.AUTOTRADE_FAST_LIVE_BRACKET = True
    from autotrade.services import live_policy

    monkeypatch.delitem(live_policy.BLOCKED_LIVE_PATHS, "fast_engine")

_UTC = _dt.timezone.utc
_FIXED_NOW = _dt.datetime(2026, 9, 8, 5, 30, 0, tzinfo=_UTC)  # 11:00 IST Tue


class FakeProfile:
    paper_mode = False
    broker = "upstox"
    upstox_access_token = "tok"
    lots_per_trade = 1
    min_confidence = "LOW"
    max_open_trades = 5
    virtual_balance = 500000.0
    # Real Django users expose BOTH id and pk (pk is the primary-key accessor,
    # id its value). fast_orders uses user.pk for the daily-contract claim and
    # user.id for idempotency-key scoping — the double must expose both.
    user = SimpleNamespace(username="u1", id=1, pk=1)
    username = "u1"

    def __init__(self, **kw):
        self.__dict__.update(kw)

    def can_trade(self):
        return True, ""

    def within_loss_limit(self):
        return True

    def index_list(self):
        return ["NIFTY", "SENSEX", "BANKNIFTY"]

    def save(self, *a, **k):
        pass


class _CapturedTrade:
    """Save-capable stand-in so the durable-intent flow (create→save updates)
    runs like a real AutoTrade row."""

    def __init__(self, db, **kw):
        self._db = db
        for k, v in kw.items():
            setattr(self, k, v)
        self.notes = getattr(self, "notes", "")
        # Defaults the engine reads on existing-intent / accept paths.
        self.buy_order_id = getattr(self, "buy_order_id", "")
        self.sl_order_id = getattr(self, "sl_order_id", "")
        self.execution_state = getattr(self, "execution_state", "SUBMITTING")
        self.status = getattr(self, "status", "PENDING")

    def save(self, update_fields=None):
        if getattr(self._db, "fail_accept_save", False):
            # Simulate the DB failing AFTER the broker accepted the BUY — the
            # orphan scenario P0-2 exists to make reconcileable.
            raise RuntimeError("simulated DB write failure after broker ACK")
        self.saved_fields = list(update_fields or [])


class CapturedDB:
    """Stand-in for AutoTrade: counts open/exists as safe, captures creates.

    P0-2 fault-injection knobs (off by default — existing tests unaffected):
      - ``fail_create``       → create() raises (intent row must exist before
                                the broker is ever called; failure ⇒ broker 0)
      - ``fail_accept_save``  → save() raises after broker ACK (broker holds
                                the BUY, DB write failed ⇒ must mark UNKNOWN)
      - ``first_obj``         → filter().first() returns this row (durable DB
                                dedup when the Redis claim TTL has expired)
    """

    def __init__(self):
        self.created = []
        self.trades = []
        self.objects = self
        self.fail_create = False
        self.fail_accept_save = False
        self.first_obj = None

    def filter(self, *_a, **_k):
        return self

    def count(self):
        return 0

    def exists(self):
        return False

    def first(self):
        return self.first_obj

    def create(self, **kw):
        if self.fail_create:
            raise RuntimeError("simulated durable intent create failure")
        self.created.append(kw)
        t = _CapturedTrade(self, id=len(self.trades) + 1, **kw)
        self.trades.append(t)
        return t


class FakeTrade:
    def __init__(self, **kw):
        self.id = kw.pop("id", 1)
        self.user = SimpleNamespace(autotrade_profile=SimpleNamespace())
        self.quantity = kw.pop("quantity", 65)
        for k, v in kw.items():
            setattr(self, k, v)
        defaults = {
            "buy_order_id": "OB1", "index": "NIFTY", "strike": 23650,
            "option_type": "CE", "instrument_token": "NSE_FO|1",
            "execution_state": "ACCEPTED", "status": "OPEN",
            "fill_verified": False, "fill_qty_actual": None,
            "fill_price_actual": None, "is_partial_fill": False,
            "notes": "", "paper_trade": False,
        }
        for k, v in defaults.items():
            if not hasattr(self, k):
                setattr(self, k, v)
        self.saved_fields = []

    def save(self, update_fields=None):
        self.saved_fields = list(update_fields or [])


@pytest.fixture
def env(monkeypatch):
    """Deterministic 11:00 IST window + no VIX/GEX/max-pain interference."""
    monkeypatch.setattr("django.utils.timezone.now", lambda: _FIXED_NOW)
    monkeypatch.setattr(
        "optionchain.data_cache.get", lambda _i, **k: {"vix": 13.0, "spot": 0, "max_pain": 0}
    )
    monkeypatch.setattr("traps.cvd_engine.get_gex", lambda _i: {})
    # These broker-counting tests focus on the QUOTE GATE, not the execution
    # guard / live readiness (those are proven separately in
    # test_execution_guard.py and test_p0_guard_and_latency.py). Stand the
    # guard and readiness aside so a genuine quote demonstrably reaches the
    # broker exactly once — mirroring the futures_gate fixture.
    monkeypatch.setattr(eg, "pre_trade_gate", lambda _i, paper_trade=False: (True, ""))
    monkeypatch.setattr(lr, "live_readiness", lambda _u, _p: (True, []))
    # Isolate the REAL Redis-backed daily-contract claim so these broker-
    # counting tests decide reachability via the quote gate + idempotency
    # claim alone. Same in-memory pattern as test_forensic_collection_fixes
    # (and test_day1_fixes): first claim per user/contract wins, later ones
    # are refused — hermetic, no cross-run Redis state.
    daily_claims = set()

    def _claim_daily_contract(user_id, index, strike, option_type):
        claim = (user_id, index, strike, option_type)
        if claim in daily_claims:
            return False
        daily_claims.add(claim)
        return True

    monkeypatch.setattr(
        "autotrade.services.quote_gate.claim_daily_contract", _claim_daily_contract
    )
    db = CapturedDB()
    monkeypatch.setattr("autotrade.models.AutoTrade", db)
    broker = {"buy": 0, "sl": 0, "target": 0}

    async def _mrgn(_s, _sess):
        return 1e9

    async def _buy(_s, _sess, ik, qty, price):
        broker["buy"] += 1
        return broker.get("_buy_result", OrderResult(True, "B1"))

    async def _sl(_s, _sess, ik, qty, trig, lim):
        broker["sl"] += 1
        return OrderResult(True, "S1")

    async def _tgt(_s, _sess, ik, qty, price):
        broker["target"] += 1
        return OrderResult(True, "T1")

    monkeypatch.setattr(AsyncUpstoxClient, "get_margin", _mrgn)
    monkeypatch.setattr(AsyncUpstoxClient, "place_limit_buy", _buy)
    monkeypatch.setattr(AsyncUpstoxClient, "place_sl_sell", _sl)
    monkeypatch.setattr(AsyncUpstoxClient, "place_target_sell", _tgt)

    def set_buy_result(r):
        broker["_buy_result"] = r

    def run_engine(**over):
        kwargs = dict(
            profile=FakeProfile(),
            instrument_key="NSE_FO|1",
            lot_size=65,
            index="NIFTY",
            strike=23650,
            option_type="CE",
            entry_lo=100.0,
            sl_price=75.0,
            target_price=135.0,
            confidence="HIGH",
            signal_ref="T1",
            idempotency_key="k1",
        )
        kwargs.update(over)
        return asyncio.run(FastExecEngine().execute_for_user(**kwargs))

    return SimpleNamespace(
        db=db, broker=broker, set_buy_result=set_buy_result, run_engine=run_engine
    )


def _quote(**over):
    q = qg.QuoteDecision(True, ltp=102.0, source="upstox",
                         broker_timestamp=None, received_at="", age_s=0.1)
    return q.__class__(**{**q.__dict__, **over})


# ── STEP 17/18: blocked scenarios reach broker 0 times ───────────────────────


def test_synthetic_quote_blocked_before_broker(monkeypatch, env):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(allowed=False, reason="quote provenance unavailable"))
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)
    r = env.run_engine()
    assert r.success is False and r.paper is False
    assert env.broker["buy"] == 0 and env.broker["sl"] == 0 and env.broker["target"] == 0


@pytest.mark.parametrize("provenance", ["", "unknown", "synthetic"])
def test_missing_unknown_synthetic_provenance_blocked(monkeypatch, env, provenance):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(allowed=False, reason=f"{provenance or 'missing'} provenance unavailable"))
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)
    r = env.run_engine()
    assert r.success is False
    assert env.broker["buy"] == 0


def test_redis_failure_blocks_before_broker(monkeypatch, env):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(allowed=False, reason="live quote unavailable"))
    r = env.run_engine()
    assert r.success is False and env.broker["buy"] == 0


def test_quote_gate_exception_blocks_before_broker(monkeypatch, env):
    def boom(*a, **k):
        raise RuntimeError("redis down")

    monkeypatch.setattr(qg, "get_live_quote", boom)
    r = env.run_engine()
    assert r.success is False and env.broker["buy"] == 0


def test_client_price_cannot_bypass_missing_quote(monkeypatch, env):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(allowed=False, reason="live quote unavailable"))
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)
    r = env.run_engine(entry_lo=999.0)  # caller price present, still blocked
    assert r.success is False and env.broker["buy"] == 0


def test_direct_engine_call_cannot_bypass_gate(monkeypatch, env):
    # No profile.enabled gate is consulted; quote_gate alone decides.
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(allowed=False, reason="synthetic"))
    env.run_engine(profile=FakeProfile(enabled=True, paper_mode=False))
    assert env.broker["buy"] == 0


def test_claim_failure_blocks_even_with_genuine_quote(monkeypatch, env):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: False)
    r = env.run_engine()
    assert r.success is False and env.broker["buy"] == 0


def test_genuine_quote_passes_gate_exactly_once(monkeypatch, env):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)
    r = env.run_engine()
    assert r.success is True
    assert env.broker["buy"] == 1 and env.broker["sl"] == 1 and env.broker["target"] == 1


def test_duplicate_idempotent_request_adds_zero_calls(monkeypatch, env):
    calls = {"n": 0}
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: (calls.__setitem__("n", calls["n"] + 1), calls["n"] == 1)[1])
    r1 = env.run_engine()
    assert r1.success is True and env.broker["buy"] == 1
    r2 = env.run_engine()
    assert r2.success is False and env.broker["buy"] == 1  # no second order


def test_timeout_has_no_blind_retry_and_records_unknown(monkeypatch, env):
    # Idempotency claim mirrors Redis SET NX on the SAME request key: the
    # claim survives a timeout, so a retry with the same key is blocked —
    # this is the "no blind re-submit" guarantee, not the DB.
    claims = {"n": 0}
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(
        qg, "claim_idempotency",
        lambda *a, **k: (claims.__setitem__("n", claims["n"] + 1), claims["n"] == 1)[1],
    )
    env.set_buy_result(OrderResult(False, error="timeout"))
    r1 = env.run_engine()
    assert r1.success is False and env.broker["buy"] == 1
    # Durable intent is created (SUBMITTING) then escalated to UNKNOWN on the
    # uncertain broker outcome. The key is user-scoped ("{user.id}:{key}").
    trades = [t for t in env.db.trades if (getattr(t, "idempotency_key", "") or "").endswith(":k1")]
    assert trades and trades[-1].execution_state == "UNKNOWN"
    assert trades[-1].status == "BROKER_FAILED"
    assert "uncertain_submission" in trades[-1].notes
    r2 = env.run_engine()  # same request key retry
    assert r2.success is False and env.broker["buy"] == 1  # no blind re-submit


def test_definite_rejection_records_rejected(monkeypatch, env):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)
    env.set_buy_result(OrderResult(False, error="rejected: insufficient margin"))
    r = env.run_engine()
    assert r.success is False and env.broker["buy"] == 1
    trades = [t for t in env.db.trades if (getattr(t, "idempotency_key", "") or "").endswith(":k1")]
    assert trades and trades[-1].execution_state == "REJECTED"
    assert trades[-1].status == "FAILED"


# ── P0-2: BUY ↔ DB atomicity / idempotency (never a broker order w/o a row) ──


def test_intent_create_db_failure_blocks_broker_fully(monkeypatch, env):
    # The durable intent row is the gate between this process and the broker.
    # If creating it fails, the broker must NEVER be reached — no blind BUY.
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)
    env.db.fail_create = True
    r = env.run_engine()
    assert r.success is False
    assert env.broker["buy"] == 0 and env.broker["sl"] == 0 and env.broker["target"] == 0
    assert "durable intent create failed" in (r.skip_reason or "")


def test_post_accept_db_write_failure_marks_unknown_no_resubmit(monkeypatch, env):
    # Broker accepted the BUY (order B1 exists on the broker), then the DB
    # write of buy_order_id failed. The broker order must NOT be orphaned:
    # the row is escalated to UNKNOWN (reconciliation searches broker history)
    # and the BUY is NEVER re-submitted on retry with the same request key.
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    claims = {"n": 0}
    monkeypatch.setattr(
        qg, "claim_idempotency",
        lambda *a, **k: (claims.__setitem__("n", claims["n"] + 1), claims["n"] == 1)[1],
    )
    env.db.fail_accept_save = True
    r1 = env.run_engine()
    assert r1.success is False and env.broker["buy"] == 1
    trades = [t for t in env.db.trades if (getattr(t, "idempotency_key", "") or "").endswith(":k1")]
    assert trades and trades[-1].execution_state == "UNKNOWN"
    assert trades[-1].status == "BROKER_FAILED"
    assert "reconciliation required" in (trades[-1].notes or "")
    r2 = env.run_engine()  # same request key retry → no blind re-submit
    assert r2.success is False and env.broker["buy"] == 1


def test_redis_claim_expired_existing_intent_blocks_resubmit(monkeypatch, env):
    # Redis idempotency claim TTL has expired and a fresh claim WOULD pass.
    # Only the DURABLE DB row (unique idempotency_key) can still stop the
    # re-submit. A stale PENDING intent is promoted to UNKNOWN, never resent.
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)
    stale = env.db.create(
        user=SimpleNamespace(id=1), index="NIFTY", strike=23650, option_type="CE",
        instrument_token="NSE_FO|1", quantity=65, status="PENDING",
        execution_state="SUBMITTING", idempotency_key="1:k1", paper_trade=False,
    )
    env.db.first_obj = stale
    r = env.run_engine()
    assert r.success is False and env.broker["buy"] == 0
    assert stale.execution_state == "UNKNOWN" and stale.status == "BROKER_FAILED"
    assert "no re-submit" in (stale.notes or "")


def test_sync_branch_intent_exists_before_broker_and_rejects_empty_buy(monkeypatch, env):
    # Non-Upstox brokers route through the sync adapter; the durable intent
    # must already exist before place_market_buy runs, and an empty order id
    # (definite rejection) is recorded on that SAME row — never a new trade.
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)

    class _Adapter:
        def __init__(self):
            self.buy_calls = 0

        def place_market_buy(self, ik, qty):
            self.buy_calls += 1
            return ""

        def place_sl_sell(self, ik, qty, trig, lim):
            return "S1"

    adapter = _Adapter()
    monkeypatch.setattr(
        "autotrade.services.broker_adapter.get_broker_adapter",
        lambda profile: adapter,
    )
    r = env.run_engine(profile=FakeProfile(broker="zerodha", upstox_access_token=""))
    assert r.success is False and adapter.buy_calls == 1
    trades = [t for t in env.db.trades if (getattr(t, "idempotency_key", "") or "").endswith(":k1")]
    assert len(trades) == 1 and trades[-1].execution_state == "REJECTED"
    assert trades[-1].status == "FAILED"
    assert "rejected" in (trades[-1].notes or "")


def test_sync_branch_accept_persists_buy_ids_on_same_intent(monkeypatch, env):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)

    class _Adapter:
        def place_market_buy(self, ik, qty):
            return "B1"

        def place_sl_sell(self, ik, qty, trig, lim):
            return "S1"

    monkeypatch.setattr(
        "autotrade.services.broker_adapter.get_broker_adapter",
        lambda profile: _Adapter(),
    )
    r = env.run_engine(profile=FakeProfile(broker="zerodha", upstox_access_token=""))
    assert r.success is True
    trades = [t for t in env.db.trades if (getattr(t, "idempotency_key", "") or "").endswith(":k1")]
    assert len(trades) == 1 and trades[-1].execution_state == "ACCEPTED"
    assert trades[-1].status == "OPEN"
    assert trades[-1].buy_order_id == "B1" and trades[-1].sl_order_id == "S1"
    assert (trades[-1].notes or "").startswith("sync_zerodha")


# ── STEP 11/12: broker order-event authority ─────────────────────────────────


def test_normalize_order_event_fill():
    ev = pf.normalize_order_event(
        {"order_id": "OB1", "type": "TRADE", "filled_qty": 65, "avg_price": 101.2}
    )
    assert ev is not None and ev.status == "FILLED"
    assert ev.filled_qty == 65 and ev.avg_price == 101.2


def test_normalize_order_event_rejects_malformed():
    assert pf.normalize_order_event(None) is None
    assert pf.normalize_order_event({}) is None
    assert pf.normalize_order_event({"type": "TRADE"}) is None  # no order_id


def test_order_ack_is_accepted_not_filled():
    ev = pf.normalize_order_event({"order_id": "OB1", "type": "ORDER_ACK"})
    trade = FakeTrade(quantity=65, execution_state="SUBMITTING")
    assert pf.apply_order_event(trade, ev, persist=False) is True
    assert trade.execution_state == "ACCEPTED"
    assert trade.fill_verified is False  # ACK ≠ FILLED
    assert trade.fill_qty_actual is None and trade.fill_price_actual is None


def test_fill_event_sets_broker_fill_facts():
    ev = pf.normalize_order_event(
        {"order_id": "OB1", "type": "TRADE", "filled_qty": 30, "avg_price": 99.5}
    )
    trade = FakeTrade(quantity=65, execution_state="ACCEPTED")
    pf.apply_order_event(trade, ev, persist=False)
    assert trade.execution_state == "PARTIALLY_FILLED"  # 30/65 is partial, never FILLED
    assert trade.fill_qty_actual == 30 and trade.fill_price_actual == 99.5
    assert trade.is_partial_fill is True


def test_foreign_order_event_is_ignored():
    ev = pf.normalize_order_event({"order_id": "OTHER", "type": "ORDER_ACK"})
    trade = FakeTrade(buy_order_id="OB1", execution_state="SUBMITTING")
    assert pf.apply_order_event(trade, ev, persist=False) is False
    assert trade.execution_state == "SUBMITTING"


def test_process_order_event_persists_transition():
    ev = pf.normalize_order_event({"order_id": "OB1", "type": "TRADE", "filled_qty": 65, "avg_price": 100.2})
    trade = FakeTrade(buy_order_id="OB1", execution_state="ACCEPTED", quantity=65)
    assert pf.process_order_event(trade, ev) is True
    assert "execution_state" in trade.saved_fields
    assert trade.status == "OPEN"


def test_portfolio_feed_connect_is_inert_boundary():
    feed = pf.UpstoxPortfolioFeed("tok")
    assert feed.connected is False
    with pytest.raises(NotImplementedError):
        asyncio.run(feed.connect(lambda _e: None))  # never live without creds


# ── STEP 7: submission-uncertainty reconciliation ────────────────────────────


def test_reconcile_recovers_broker_found_order(monkeypatch):
    trade = FakeTrade(
        execution_state="UNKNOWN", status="BROKER_FAILED", buy_order_id="",
        quantity=65, instrument_token="NSE_FO|1", paper_trade=False,
    )
    user = SimpleNamespace(autotrade_profile=SimpleNamespace(upstox_access_token="tok"))
    trade.user = user

    class _Q:
        def select_related(self, *_a, **_k):
            return self

        def __iter__(self):
            return iter([trade])

    class _Objects:
        def __init__(self):
            self.objects = self
        def filter(self, *_a, **_k):
            return _Q()

    monkeypatch.setattr("autotrade.models.AutoTrade", _Objects())
    trade.created_at = _FIXED_NOW
    trade.user_id = 1
    monkeypatch.setattr("django.utils.timezone.now", lambda: _FIXED_NOW)
    # This trade's tagged BUY in today's documented order book, still
    # working, nothing filled. (A quantity-only match is never adopted.)
    from autotrade.services.order_outcome import order_tag

    monkeypatch.setattr(rec, "_broker_books", lambda profile: (True, [{
        "order_id": "REC1", "tag": order_tag("B", trade.id), "instrument_token": "NSE_FO|1",
        "transaction_type": "BUY", "status": "open", "filled_quantity": 0, "quantity": 65,
    }], True, []))
    assert rec.reconcile_unknown_submissions() == 1
    assert trade.buy_order_id == "REC1"
    assert trade.execution_state == "ACCEPTED"
    assert trade.status == "OPEN"
    assert "ROC1" in trade.notes or "REC1" in trade.notes


def test_reconcile_leaves_unknown_when_broker_empty(monkeypatch):
    trade = FakeTrade(execution_state="UNKNOWN", status="BROKER_FAILED",
                      quantity=65, instrument_token="NSE_FO|1", paper_trade=False)
    trade.user = SimpleNamespace(autotrade_profile=SimpleNamespace(upstox_access_token="tok"))

    class _Q:
        def select_related(self, *_a, **_k):
            return self

        def __iter__(self):
            return iter([trade])

    class _Objects:
        def __init__(self):
            self.objects = self
        def filter(self, *_a, **_k):
            return _Q()

    monkeypatch.setattr("autotrade.models.AutoTrade", _Objects())
    trade.created_at = _FIXED_NOW
    trade.user_id = 1
    monkeypatch.setattr("django.utils.timezone.now", lambda: _FIXED_NOW)
    monkeypatch.setattr(rec, "_broker_books", lambda profile: (True, [], True, []))
    assert rec.reconcile_unknown_submissions() == 0
    assert trade.execution_state == "UNKNOWN"


# ── STEP 10: position quote provenance (never LIVE if not genuine, never 0) ──


def _prov_trade(**kw):
    kw.setdefault("index", "NIFTY")
    kw.setdefault("strike", 23650)
    kw.setdefault("option_type", "CE")
    kw.setdefault("instrument_token", "NSE_FO|1")
    return FakeTrade(**kw)


def _unwrap_provenance():
    from autotrade import views
    fn = getattr(views._position_provenance, "__wrapped__", None)
    if fn is not None:
        return fn
    return views._position_provenance


def test_position_provenance_live_when_genuine_quote(monkeypatch):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(ltp=104.0))
    fn = _unwrap_provenance()
    ltp, status, source, age = fn(_prov_trade())
    assert ltp == 104.0 and status == "LIVE" and source == "upstox"


def test_position_provenance_unavailable_when_quote_down(monkeypatch):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(allowed=False, reason="live quote unavailable"))
    # Explicitly empty cache — makes the test order-independent: earlier tests
    # may populate the shared Redis optchain key in a full-suite run.
    monkeypatch.setattr("optionchain.data_cache.get", lambda _i, **k: None)
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda _i: None)
    fn = _unwrap_provenance()
    ltp, status, source, _age = fn(_prov_trade())
    assert ltp is None and status == "UNAVAILABLE"  # never 0.0


def test_position_provenance_synthetic_never_live(monkeypatch):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(allowed=False, reason="quote provenance unavailable"))
    monkeypatch.setattr(
        "optionchain.data_cache.get",
        lambda _i, **k: {"source": "synthetic", "chain": {23650: {"ce": 50.0}}},
    )
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda _i: 5)
    fn = _unwrap_provenance()
    ltp, status, source, _age = fn(_prov_trade())
    assert ltp is None and status == "SYNTHETIC"


def test_position_provenance_stale_when_old_chain(monkeypatch):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote(allowed=False, reason="live quote is stale"))
    monkeypatch.setattr(
        "optionchain.data_cache.get",
        lambda _i, **k: {"source": "upstox", "chain": {23650: {"ce": 50.0}}},
    )
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda _i: 300)
    fn = _unwrap_provenance()
    ltp, status, source, _age = fn(_prov_trade())
    assert ltp is None and status == "STALE"


# ── STEP 15: tick diagnostics counters ───────────────────────────────────────


def test_diagnostics_counts_genuine_and_out_of_order(monkeypatch):
    from optionchain import live_ticks

    class FakeRedis:
        def __init__(self):
            self.values = {}

        def get(self, key):
            return self.values.get(key)

        def set(self, key, value, ex=None):
            self.values[key] = value

        def publish(self, *_a):
            pass

    fake = FakeRedis()
    monkeypatch.setattr("django_redis.get_redis_connection", lambda _: fake)
    live_ticks._diag_counters.clear()
    live_ticks._last_genuine.clear()
    t1 = live_ticks.normalize_tick(instrument="NSE_FO|1", index="NIFTY", ltp=100.0, source="upstox", broker_timestamp=100.0)
    t2 = live_ticks.normalize_tick(instrument="NSE_FO|1", index="NIFTY", ltp=101.0, source="upstox", broker_timestamp=200.0)
    assert live_ticks.publish_tick(t1) is True
    assert live_ticks.publish_tick(t2) is True
    dup = live_ticks.normalize_tick(instrument="NSE_FO|1", index="NIFTY", ltp=99.0, source="upstox", broker_timestamp=50.0)
    assert live_ticks.publish_tick(dup) is False
    diag = live_ticks.diagnostics()
    assert diag["counters"].get("genuine_ticks", 0) >= 2
    assert diag["counters"].get("stale_rejected", 0) >= 1
    assert "NIFTY" in diag["last_genuine_index"]


def test_diagnostics_counts_redis_failure(monkeypatch):
    from optionchain import live_ticks

    def boom(_):
        raise RuntimeError("redis down")

    monkeypatch.setattr("django_redis.get_redis_connection", boom)
    live_ticks._diag_counters.clear()
    t = live_ticks.normalize_tick(instrument="NSE_FO|2", index="SENSEX", ltp=200.0, source="upstox")
    assert live_ticks.publish_tick(t) is False  # fail-safe, not a crash
    assert live_ticks.diagnostics()["counters"].get("redis_failures", 0) == 1


def test_ws_diagnostics_defaults():
    from optionchain import upstox_ws

    d = upstox_ws.ws_diagnostics()
    assert "reconnects" in d and "success_resets" in d


# ── daily-contract claim semantics (real function, isolated cache) ──────────


class _FakeCache:
    """Mirrors django.core.cache.cache for ``add`` semantics only."""

    def __init__(self, fail_add=False):
        self.values = {}
        self.timeouts = {}
        self.fail_add = fail_add

    def add(self, key, value, timeout=None):
        if self.fail_add:
            raise RuntimeError("redis down")
        if key in self.values:
            return False
        self.values[key] = value
        self.timeouts[key] = timeout
        return True


def _daily_contract_key(user_id, index, strike, option_type):
    """Re-derive the exact Redis key claim_daily_contract builds (proves the
    user/index/strike/option-type components actually participate)."""
    import hashlib

    from django.utils import timezone

    identity = "|".join((
        str(user_id),
        timezone.localdate().isoformat(),
        str(index or "").upper(),
        str(strike),
        str(option_type or "").upper(),
    ))
    return "execution:daily-contract:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _install_fake_cache(monkeypatch, **kw):
    fake = _FakeCache(**kw)
    monkeypatch.setattr("django.core.cache.cache", fake)
    return fake


def test_claim_first_call_same_day_succeeds(monkeypatch):
    fake = _install_fake_cache(monkeypatch)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is True
    assert _daily_contract_key(1, "NIFTY", 23650, "CE") in fake.values


def test_claim_identical_same_day_duplicate_rejected(monkeypatch):
    fake = _install_fake_cache(monkeypatch)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is True
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is False


def test_claim_different_contract_no_collision(monkeypatch):
    fake = _install_fake_cache(monkeypatch)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is True
    assert qg.claim_daily_contract(1, "NIFTY", 23800, "CE") is True
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "PE") is True
    assert len(fake.values) == 3


def test_claim_key_scopes_user(monkeypatch):
    fake = _install_fake_cache(monkeypatch)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is True
    assert qg.claim_daily_contract(2, "NIFTY", 23650, "CE") is True
    assert _daily_contract_key(1, "NIFTY", 23650, "CE") in fake.values
    assert _daily_contract_key(2, "NIFTY", 23650, "CE") in fake.values


def test_claim_key_scopes_index(monkeypatch):
    fake = _install_fake_cache(monkeypatch)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is True
    assert qg.claim_daily_contract(1, "SENSEX", 23650, "CE") is True
    assert _daily_contract_key(1, "SENSEX", 23650, "CE") in fake.values


def test_claim_key_scopes_strike(monkeypatch):
    fake = _install_fake_cache(monkeypatch)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is True
    assert qg.claim_daily_contract(1, "NIFTY", 23800, "CE") is True
    assert _daily_contract_key(1, "NIFTY", 23800, "CE") in fake.values


def test_claim_key_scopes_option_type(monkeypatch):
    fake = _install_fake_cache(monkeypatch)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is True
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "PE") is True
    assert _daily_contract_key(1, "NIFTY", 23650, "PE") in fake.values


def test_claim_cache_failure_fail_closed_and_explicit_ttl(monkeypatch):
    fake = _install_fake_cache(monkeypatch, fail_add=True)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is False  # never crash → reserve
    assert _daily_contract_key(1, "NIFTY", 23650, "CE") not in fake.values
    # The TTL policy is explicit on the add call (no default-timeout reliance).
    good = _FakeCache()
    monkeypatch.setattr("django.core.cache.cache", good)
    assert qg.claim_daily_contract(1, "NIFTY", 23650, "CE") is True
    assert good.timeouts[_daily_contract_key(1, "NIFTY", 23650, "CE")] == 172800


def test_live_bracket_blocked_in_code_even_with_setting_on(monkeypatch, env):
    """rev3: AUTOTRADE_FAST_LIVE_BRACKET=True alone no longer re-enables the
    live bracket (full-qty SL + target SELLs before the BUY fills)."""
    from autotrade.services import live_policy

    monkeypatch.setitem(live_policy.BLOCKED_LIVE_PATHS, "fast_engine",
                        "fast-engine live bracket is blocked (test)")
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, idx: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)
    r = env.run_engine()
    assert r.success is False and "blocked" in r.skip_reason
    assert env.broker["buy"] == env.broker["sl"] == env.broker["target"] == 0
