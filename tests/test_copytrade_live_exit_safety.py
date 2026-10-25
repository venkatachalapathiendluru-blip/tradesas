"""
Phase 4A — copytrade live-exit safety tests (closes P1-b).

These tests exercise `resolve_copied_trades` / `_submit_live_copytrade_exit` /
`_confirm_live_copytrade_exit` and prove that:

  * a LIVE copied-trade exit runs the full fail-closed execution stack
    (execution guard, live readiness, validated context, genuine fresh quote,
    idempotency) BEFORE any broker market-SELL is submitted;
  * synthetic / stale / missing quotes and guard failures BLOCK the exit;
  * idempotency prevents duplicate broker submissions across re-runs;
  * broker ACK (ACCEPTED) does NOT equal FILLED;
  * partial fills remain PARTIALLY_FILLED and never book a full close;
  * only a broker-confirmed full fill becomes FILLED, and the actual fill
    quantity + average fill price are authoritative for position/P&L;
  * signal-derived (simulated) exit price/P&L is NEVER recorded as a broker
    fill fact;
  * broker failure leaves an observable failure/unknown state and does NOT
    falsely mark the copied trade resolved;
  * paper copytrade behavior is unchanged and keeps working.

All broker/guard interactions are mocked (no real broker, no real Redis).
Uses @pytest.mark.django_db — requires DB access.
"""
import datetime

import pytest
from unittest.mock import patch

from autotrade.services.quote_gate import QuoteDecision


# ─────────────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def copied_trade_setup(db):
    """Build a live copied trade + its follower/leader/signal rows.

    Returns a dict with the follower user, profile, copy subscription and the
    CopiedTrade row (live, open).
    """
    from django.contrib.auth.models import User
    from autotrade.models import AutoTradeProfile
    from copytrade.models import TraderProfile, CopySubscription

    leader_user = User.objects.create_user("leader1", password="x")
    follower = User.objects.create_user("follower1", password="x")

    trader = TraderProfile.objects.create(user=leader_user, display_name="Leader", is_public=True)
    profile, _ = AutoTradeProfile.objects.get_or_create(user=follower)
    profile.broker = "upstox"
    profile.upstox_access_token = "tok_abc"
    profile.paper_mode = False
    profile.enabled = True
    profile.save()

    sub = CopySubscription.objects.create(
        follower=follower,
        leader=trader,
        status="active",
        risk_multiplier=1.0,
        paper_mode=False,
    )
    return {"follower": follower, "profile": profile, "sub": sub, "trader": trader}


@pytest.fixture
def resolved_signal(db):
    from accounts.models import TradeSignal

    return TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        confidence="HIGH",
        confidence_score=75,
        spot=24500,
        atm=24500,
        strike=24500,
        entry_lo=150.0,
        entry_hi=170.0,
        target1=202.5,
        target2=247.5,
        stop_loss=112.5,
        outcome="WIN_T1",
        exit_price=202.5,
        pnl_pct=35.0,
        generated_at=datetime.datetime.now(datetime.timezone.utc),
    )


def _make_live_copied_trade(ct_setup, entry_price=150.0, lots=1, status="open"):
    from copytrade.models import CopiedTrade

    return CopiedTrade.objects.create(
        subscription=ct_setup["sub"],
        index="NIFTY",
        direction="CE",
        strike=24500,
        lots=lots,
        entry_price=entry_price,
        sl_price=112.5,
        target_price=202.5,
        order_id="BUY_ENTRY_1",
        paper_trade=False,
        status=status,
    )


def _make_paper_copied_trade(ct_setup, entry_price=150.0, lots=1, status="open"):
    from copytrade.models import CopiedTrade

    return CopiedTrade.objects.create(
        subscription=ct_setup["sub"],
        index="NIFTY",
        direction="CE",
        strike=24500,
        lots=lots,
        entry_price=entry_price,
        order_id="",
        paper_trade=True,
        status=status,
    )


# ── Mock helpers ─────────────────────────────────────────────────────────────


def _mock_gate(monkeypatch, ok=True, ready=True):
    monkeypatch.setattr(
        "autotrade.services.execution_guard.pre_trade_gate",
        lambda idx, paper_trade=False: (ok, ""),
    )
    monkeypatch.setattr(
        "autotrade.services.live_readiness.live_readiness",
        lambda user, profile: (ready, []),
    )


def _mock_quote(monkeypatch, allowed=True, ltp=160.0, reason=""):
    monkeypatch.setattr(
        "autotrade.services.quote_gate.get_live_quote",
        lambda ik, idx: QuoteDecision(allowed, reason=reason, ltp=ltp, source="upstox", age_s=0.0),
    )
    monkeypatch.setattr(
        "autotrade.services.quote_gate.validate_execution_context",
        lambda ik, idx, strike, opt: (True, ""),
    )


def _mock_instrument(monkeypatch, instrument="NSE_FO|46341"):
    monkeypatch.setattr(
        "autotrade.services.instrument_lookup.get_instrument_key",
        lambda *a, **k: instrument,
    )
    from marketdata.models import get_index_config


def _mock_lot_size(monkeypatch, lot_size=65):
    monkeypatch.setattr(
        "marketdata.models.get_index_config",
        lambda index: {"lot_size": lot_size, "strike_step": 50},
    )


@pytest.mark.django_db
class TestCopyTradeLiveExitExecutionGate:
    """1. Live copytrade exit requires the execution gate."""

    def test_gate_block_prevents_broker_submission(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup)
        _mock_gate(monkeypatch, ok=False)  # pre_trade_gate blocks
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            adapter.return_value.place_market_sell.return_value = "SELL_1"
            with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                claim.return_value = True
                result = resolve_copied_trades()

        ct.refresh_from_db()
        assert result["resolved"] == 0
        assert ct.exit_execution_state == "FAILED"
        assert "execution guard" in ct.resolution_note
        assert ct.status == "open", "blocked live exit must not be marked resolved"
        assert ct.exit_order_id == ""
        adapter.return_value.place_market_sell.assert_not_called()
        # Simulated signal P&L must NOT be recorded
        assert ct.exit_price is None
        assert ct.pnl is None


@pytest.mark.django_db
class TestCopyTradeLiveExitStaleQuote:
    """2. Stale quote blocks exit; 3. synthetic quote blocks exit; 4. missing quote blocks exit."""

    @pytest.fixture
    def stale_cases(self):
        return [
            ("live quote is stale", "live quote is stale"),
            ("live quote unavailable", "live quote unavailable"),
        ]

    def test_stale_and_missing_quotes_block_exit(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        for reason in ("live quote is stale", "live quote unavailable"):
            ct = _make_live_copied_trade(copied_trade_setup, entry_price=150.0)
            _mock_gate(monkeypatch)
            _mock_quote(monkeypatch, allowed=False, reason=reason)
            _mock_instrument(monkeypatch)
            _mock_lot_size(monkeypatch, 65)

            with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
                adapter.return_value.place_market_sell.return_value = "SELL_1"
                with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                    claim.return_value = True
                    resolve_copied_trades()

            ct.refresh_from_db()
            assert ct.exit_execution_state == "FAILED"
            assert reason in ct.resolution_note
            assert ct.status == "open"
            assert ct.exit_price is None and ct.pnl is None
            adapter.return_value.place_market_sell.assert_not_called()

    def test_synthetic_quote_blocks_exit(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup)
        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch, allowed=False, reason="quote provenance unavailable")
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                claim.return_value = True
                resolve_copied_trades()

        ct.refresh_from_db()
        assert ct.exit_execution_state == "FAILED"
        assert "provenance" in ct.resolution_note
        assert ct.status == "open"
        adapter.return_value.place_market_sell.assert_not_called()


@pytest.mark.django_db
class TestCopyTradeLiveExitGuardFailure:
    """5. Execution guard failure blocks exit (fail-closed)."""

    def test_pre_trade_gate_error_fails_closed(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        def boom(*a, **k):
            raise RuntimeError("guard crashed")

        monkeypatch.setattr("autotrade.services.execution_guard.pre_trade_gate", boom)
        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                claim.return_value = True
                resolve_copied_trades()

        ct.refresh_from_db()
        assert ct.exit_execution_state == "FAILED"
        assert "fail-closed execution guard" in ct.resolution_note
        assert ct.status == "open"
        adapter.return_value.place_market_sell.assert_not_called()


@pytest.mark.django_db
class TestCopyTradeLiveExitIdempotency:
    """6. Idempotency duplicate blocks second submission."""

    def test_duplicate_claim_blocks_second_broker_order(
        self, monkeypatch, copied_trade_setup, resolved_signal
    ):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup)
        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        submitted = []

        class FakeAdapter:
            def place_market_sell(self, ik, qty):
                submitted.append(ik)
                return f"SELL_{len(submitted)}"

        monkeypatch.setattr(
            "autotrade.services.broker_adapter.get_broker_adapter",
            lambda profile: FakeAdapter(),
        )

        # First run: legitimately claims idempotency and submits.
        claimed_keys = []

        def fake_claim(scope, key):
            claimed_keys.append((scope, key))
            return True

        monkeypatch.setattr("autotrade.services.quote_gate.claim_idempotency", fake_claim)
        with patch(
            "autotrade.services.order_fill_verifier.verify_fill"
        ) as verify:
            from autotrade.services.order_fill_verifier import FillResult
            verify.return_value = FillResult(
                order_id="SELL_1", status="FILLED", filled_qty=65, fill_price=200.0
            )
            resolve_copied_trades()

        ct.refresh_from_db()
        assert len(submitted) == 1
        assert ct.exit_execution_state == "FILLED"
        assert ct.exit_fill_verified is True
        assert ct.exit_fill_qty_actual == 65
        assert ct.exit_fill_price_actual == 200.0
        # Canonical idempotency key is per-user + per-copied-trade + filled leg.
        assert claimed_keys and claimed_keys[0][0] == str(copied_trade_setup["follower"].id)
        assert f"COPYEXIT:{ct.id}:filled0" in claimed_keys[0]

        # Second run (worker restart / duplicate signal resolve): the claim for
        # the SAME leg already exists → claim_idempotency returns False and no
        # second broker order is placed.
        def fake_claim_false(scope, key):
            return False

        monkeypatch.setattr("autotrade.services.quote_gate.claim_idempotency", fake_claim_false)
        submitted_before = len(submitted)
        with patch("autotrade.services.order_fill_verifier.verify_fill") as verify:
            verify.return_value = None  # should not be reached
            resolve_copied_trades()
        assert len(submitted) == submitted_before, "duplicate run must not submit again"


@pytest.mark.django_db
class TestCopyTradeLiveExitOrderState:
    """7. Broker ACK does not mean FILLED; 9. full fill becomes FILLED."""

    def test_ack_is_not_filled(self, monkeypatch, copied_trade_setup, resolved_signal):
        """Broker accepts the SELL but fill is unconfirmed → ACCEPTED, not FILLED."""
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup)
        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            adapter.return_value.place_market_sell.return_value = "SELL_ACK_1"
            # verify_fill returns TIMEOUT (confirmation unavailable)
            from autotrade.services.order_fill_verifier import FillResult
            with patch("autotrade.services.order_fill_verifier.verify_fill") as verify:
                verify.return_value = FillResult(
                    order_id="SELL_ACK_1", status="TIMEOUT", reject_reason="not confirmed"
                )
                with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                    claim.return_value = True
                    resolve_copied_trades()

        ct.refresh_from_db()
        assert ct.exit_order_id == "SELL_ACK_1"
        assert ct.exit_execution_state == "UNKNOWN"  # not fabricated → UNKNOWN semantics
        assert ct.exit_fill_verified is False
        assert ct.closed_at is None
        assert ct.status == "open", "unconfirmed exit must not be marked resolved"
        # Simulated signal P&L must NOT be recorded as broker facts.
        assert ct.exit_price is None
        assert ct.pnl is None

    def test_full_broker_fill_becomes_filled(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup, entry_price=150.0)
        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            adapter.return_value.place_market_sell.return_value = "SELL_FULL_1"
            from autotrade.services.order_fill_verifier import FillResult
            with patch("autotrade.services.order_fill_verifier.verify_fill") as verify:
                verify.return_value = FillResult(
                    order_id="SELL_FULL_1", status="FILLED", filled_qty=65, fill_price=200.0
                )
                with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                    claim.return_value = True
                    resolve_copied_trades()

        ct.refresh_from_db()
        assert ct.exit_execution_state == "FILLED"
        assert ct.exit_fill_verified is True
        assert ct.closed_at is not None
        assert ct.status == "closed"
        # Actual broker fill price/qty are authoritative
        assert ct.exit_fill_qty_actual == 65
        assert ct.exit_fill_price_actual == 200.0
        # P&L computed from ACTUAL fill price and ACTUAL qty
        assert ct.exit_price == 200.0
        expected_pct = round((200.0 - 150.0) / 150.0 * 100, 2)  # 33.33
        assert abs((ct.pnl or 0) - expected_pct) < 0.01
        # Subscription realised P&L updated from actual pct
        ct.subscription.refresh_from_db()
        assert abs((ct.subscription.realised_pnl or 0) - expected_pct) < 0.01


@pytest.mark.django_db
class TestCopyTradeLiveExitPartialFill:
    """8. Partial fill remains PARTIALLY_FILLED (not a full close)."""

    def test_partial_fill_stays_partial(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup, entry_price=150.0, lots=2)  # qty 130
        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            adapter.return_value.place_market_sell.return_value = "SELL_PART_1"
            from autotrade.services.order_fill_verifier import FillResult
            with patch("autotrade.services.order_fill_verifier.verify_fill") as verify:
                verify.return_value = FillResult(
                    order_id="SELL_PART_1", status="PARTIAL",
                    filled_qty=65, fill_price=190.0, remaining_qty=65, is_partial=True,
                )
                with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                    claim.return_value = True
                    resolve_copied_trades()

        ct.refresh_from_db()
        assert ct.exit_execution_state == "PARTIALLY_FILLED"
        assert ct.exit_is_partial is True
        assert ct.exit_fill_qty_actual == 65
        assert ct.exit_fill_price_actual == 190.0
        assert ct.status == "open", "partial close must not resolve the trade"
        assert ct.closed_at is None
        # No (simulated) full-close P&L is booked.
        assert ct.exit_price is None
        assert ct.pnl is None


@pytest.mark.django_db
class TestCopyTradeLiveExitFillProvenance:
    """10/11/12. Broker-confirmed qty/price used; signal-derived P&L never booked."""

    def test_signal_pnl_never_recorded_as_broker_fill(self, monkeypatch, copied_trade_setup, resolved_signal):
        """
        Even when the signal outcome resolves, a LIVE exit that cannot be
        broker-confirmed must NOT write the signal's simulated exit price / P&L
        onto the copied trade.
        """
        from copytrade.tasks import resolve_copied_trades

        resolved_signal.outcome = "WIN_T2"
        resolved_signal.target2 = 247.5
        resolved_signal.exit_price = 247.5
        resolved_signal.pnl_pct = 65.0
        resolved_signal.save()

        ct = _make_live_copied_trade(copied_trade_setup, entry_price=150.0)
        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            adapter.return_value.place_market_sell.return_value = "SELL_X"
            from autotrade.services.order_fill_verifier import FillResult
            with patch("autotrade.services.order_fill_verifier.verify_fill") as verify:
                verify.return_value = FillResult(order_id="SELL_X", status="TIMEOUT")
                with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                    claim.return_value = True
                    resolve_copied_trades()

        ct.refresh_from_db()
        # The signal's simulated target2 exit (247.5) / +65% pnl must not appear.
        assert ct.exit_price is None
        assert ct.pnl is None
        assert ct.exit_execution_state == "UNKNOWN"
        assert ct.status == "open"


@pytest.mark.django_db
class TestCopyTradeLiveExitBrokerFailure:
    """13. Broker failure leaves an observable failure state, not falsely resolved."""

    def test_broker_exception_leaves_observable_failure(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup)
        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        class BoomAdapter:
            def place_market_sell(self, ik, qty):
                raise RuntimeError("broker down")

        monkeypatch.setattr(
            "autotrade.services.broker_adapter.get_broker_adapter",
            lambda profile: BoomAdapter(),
        )
        with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
            claim.return_value = True
            resolve_copied_trades()

        ct.refresh_from_db()
        assert ct.exit_execution_state == "FAILED"
        assert "submission error" in ct.resolution_note
        assert ct.status == "open"
        assert ct.exit_price is None and ct.pnl is None
        # Subscription P&L not touched
        ct.subscription.refresh_from_db()
        assert ct.subscription.realised_pnl == 0

    def test_empty_order_id_leaves_unknown(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_live_copied_trade(copied_trade_setup)
        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)

        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            adapter.return_value.place_market_sell.return_value = ""
            with patch("autotrade.services.quote_gate.claim_idempotency") as claim:
                claim.return_value = True
                resolve_copied_trades()

        ct.refresh_from_db()
        assert ct.exit_execution_state == "UNKNOWN"
        assert "no order id" in ct.resolution_note
        assert ct.status == "open"
        assert ct.exit_price is None and ct.pnl is None


@pytest.mark.django_db
class TestCopyTradePaperExit:
    """14. Paper copytrade behavior still works (unchanged simulated resolution)."""

    def test_paper_exit_resolves_with_simulated_pnl(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        ct = _make_paper_copied_trade(copied_trade_setup, entry_price=150.0)
        # Paper path must NOT invoke any broker / gate code.
        with patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
            result = resolve_copied_trades()
        adapter.return_value.place_market_sell.assert_not_called()

        ct.refresh_from_db()
        assert result["resolved"] == 1
        assert ct.status == "closed"  # WIN_T1 → closed
        assert ct.closed_at is not None
        # Paper fills at the signal's T1 = target1 = 202.5
        assert ct.exit_price == 202.5
        expected_pct = ((202.5 - 150.0) / 150.0) * 100  # 35.0
        assert abs((ct.pnl or 0) - expected_pct) < 0.01
        # Paper execution state is FILLED but NOT broker-verified.
        assert ct.exit_execution_state == "FILLED"
        assert ct.exit_fill_verified is False
        ct.subscription.refresh_from_db()
        assert abs((ct.subscription.realised_pnl or 0) - expected_pct) < 0.01

    def test_paper_loss_marks_stopped_out(self, monkeypatch, copied_trade_setup, resolved_signal):
        from copytrade.tasks import resolve_copied_trades

        resolved_signal.outcome = "LOSS"
        resolved_signal.stop_loss = 112.5
        resolved_signal.save()
        ct = _make_paper_copied_trade(copied_trade_setup, entry_price=150.0)

        result = resolve_copied_trades()
        ct.refresh_from_db()
        assert result["resolved"] == 1
        assert ct.status == "stopped_out"
        assert ct.exit_price == 112.5
        expected_pct = ((112.5 - 150.0) / 150.0) * 100  # -25.0
        assert abs((ct.pnl or 0) - expected_pct) < 0.01

@pytest.mark.django_db
class TestCopyTradeFollowerStopRetired:
    """rev3: the follower's broker stop is retired on confirmed evidence
    BEFORE the exit SELL — a stop left on a flat position sells it short."""

    def _run(self, monkeypatch, ct, adapter, fill_status="FILLED"):
        from copytrade.tasks import resolve_copied_trades
        from autotrade.services.order_fill_verifier import FillResult

        _mock_gate(monkeypatch)
        _mock_quote(monkeypatch)
        _mock_instrument(monkeypatch)
        _mock_lot_size(monkeypatch, 65)
        with patch("autotrade.services.broker_adapter.get_broker_adapter", return_value=adapter), \
             patch("autotrade.services.order_fill_verifier.verify_fill",
                   return_value=FillResult(order_id="SELL_1", status=fill_status, filled_qty=65,
                                           fill_price=200.0)), \
             patch("autotrade.services.quote_gate.claim_idempotency", return_value=True):
            resolve_copied_trades()
        ct.refresh_from_db()

    def _adapter(self, cancel_ok=True, book_status=None):
        from unittest.mock import MagicMock

        adapter = MagicMock()
        calls = []
        adapter.cancel_order.side_effect = lambda oid: calls.append(("cancel", oid)) or cancel_ok
        adapter.place_market_sell.side_effect = lambda *a, **k: calls.append(("sell", a[0])) or "SELL_1"
        rows = [{"order_id": "FSL-1", "status": book_status}] if book_status else []
        adapter.order_book.return_value = (True, rows)
        adapter.calls = calls
        return adapter

    def test_stop_cancelled_before_the_sell(self, monkeypatch, copied_trade_setup, resolved_signal):
        ct = _make_live_copied_trade(copied_trade_setup)
        ct.sl_order_id = "FSL-1"
        ct.save(update_fields=["sl_order_id"])
        adapter = self._adapter(cancel_ok=True)
        self._run(monkeypatch, ct, adapter)
        assert adapter.calls == [("cancel", "FSL-1"), ("sell", "NSE_FO|46341")]
        assert ct.sl_order_id == ""
        assert ct.status == "closed" and ct.exit_execution_state == "FILLED"

    def test_stop_cancel_unconfirmed_sends_no_sell(self, monkeypatch, copied_trade_setup, resolved_signal):
        ct = _make_live_copied_trade(copied_trade_setup)
        ct.sl_order_id = "FSL-1"
        ct.save(update_fields=["sl_order_id"])
        adapter = self._adapter(cancel_ok=False, book_status="trigger pending")
        self._run(monkeypatch, ct, adapter)
        adapter.place_market_sell.assert_not_called()
        assert ct.sl_order_id == "FSL-1" and ct.status == "open"
        assert ct.exit_execution_state == "FAILED" and "not cancelled" in ct.resolution_note

    def test_stop_already_executed_sends_no_sell(self, monkeypatch, copied_trade_setup, resolved_signal):
        ct = _make_live_copied_trade(copied_trade_setup)
        ct.sl_order_id = "FSL-1"
        ct.save(update_fields=["sl_order_id"])
        adapter = self._adapter(cancel_ok=False, book_status="complete")
        self._run(monkeypatch, ct, adapter)
        adapter.place_market_sell.assert_not_called()
        assert ct.status == "open" and ct.exit_execution_state == "UNKNOWN"
        assert "executed" in ct.resolution_note
