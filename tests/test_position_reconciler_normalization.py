"""
P1 Regression Tests — position-reconciler instrument_id normalization.

Validates that broker positions keyed by bare numeric token ("46341") match
DB trades keyed by pipe format ("NSE_FO|46341"), and vice versa.

5 cases: MATCH, QTY_MISMATCH, MISSING_BUY_ORDER, DIFFERENT_INSTRUMENT, CROSS_INDEX.
"""
import types

import pytest


# ── Lightweight trade stub (avoids ORM / DB for unit-level reconcile tests) ──

class _FakeTrade:
    """Minimal AutoTrade stand-in with the fields _reconcile_trade reads."""

    def __init__(
        self,
        instrument_token,
        qty=65,
        status="OPEN",
        buy_order_id="",
        is_partial_fill=False,
        entry_price=105.0,
        half_exited=False,
    ):
        self.id = 999
        self.index = "NIFTY"
        self.strike = 24500
        self.option_type = "PE"
        self.instrument_token = instrument_token
        self.quantity = qty
        self.status = status
        self.buy_order_id = buy_order_id
        self.is_partial_fill = is_partial_fill
        self.entry_price = entry_price
        self.half_exited = half_exited
        self.notes = ""
        self.last_reconciled_at = None
        self.saved_fields = []

    def remaining_open_qty(self):
        if self.half_exited:
            return max(self.quantity - (self.quantity // 2), 1)
        return self.quantity

    def save(self, update_fields=None):
        self.saved_fields.append(update_fields or [])


class _FakeSvc:
    """Stub for UpstoxOrderService — only get_order_status used in Case 2."""

    def __init__(self, order_status="complete", order_status_data=None):
        self._order_status = order_status
        self._order_status_data = order_status_data

    def get_order_status(self, order_id):
        data = self._order_status_data or {"status": self._order_status}
        return {"data": data}


# ── Imports ──────────────────────────────────────────────────────────────────

from autotrade.services.position_reconciler import (
    ReconcileResult,
    _close_trade_from_reconciler,
    _parse_broker_positions,
    _reconcile_trade,
)


# ── CASE 1: MATCH — broker numeric key matches DB pipe-format key ────────────

class TestMatch:
    def test_numeric_broker_matches_pipe_db_token(self):
        """Broker row with bare numeric instrument_token="46341" matches a DB
        trade whose instrument_token is pipe-format "NSE_FO|46341"."""
        broker_rows = [
            {
                "instrument_token": "46341",
                "quantity": 65,
                "product": "I",
                "average_price": 105.0,
                "last_price": 115.0,
                "pnl": 650.0,
            }
        ]
        parsed = _parse_broker_positions(broker_rows)
        assert "46341" in parsed

        trade = _FakeTrade("NSE_FO|46341", qty=65)
        result = ReconcileResult(user_id=1)
        _reconcile_trade(None, trade, parsed, result)

        # Case 4 (all good): last_reconciled_at set, no alerts
        assert result.corrected == 0
        assert result.alerts == []
        assert trade.last_reconciled_at is not None
        assert ["last_reconciled_at"] in trade.saved_fields

    def test_pipe_broker_matches_numeric_db_token(self):
        """Reverse: broker has pipe, DB has numeric — also matches."""
        broker_rows = [
            {
                "instrument_token": "NSE_FO|46341",
                "quantity": 65,
                "product": "I",
                "average_price": 105.0,
                "last_price": 115.0,
                "pnl": 0,
            }
        ]
        parsed = _parse_broker_positions(broker_rows)
        # Normalized: key is "46341" either way
        assert "46341" in parsed

        trade = _FakeTrade("46341", qty=65)
        result = ReconcileResult(user_id=1)
        _reconcile_trade(None, trade, parsed, result)

        assert result.corrected == 0
        assert result.alerts == []
        assert trade.last_reconciled_at is not None


# ── CASE 2: QTY_MISMATCH — broker numeric, DB pipe, different quantities ─────

class TestQtyMismatch:
    def test_qty_mismatch_flags_partial_fill(self):
        broker_rows = [
            {
                "instrument_token": "46341",
                "quantity": 30,
                "product": "I",
                "average_price": 105.0,
                "last_price": 115.0,
                "pnl": 0,
            }
        ]
        parsed = _parse_broker_positions(broker_rows)
        trade = _FakeTrade("NSE_FO|46341", qty=65, is_partial_fill=False)
        result = ReconcileResult(user_id=1)
        _reconcile_trade(None, trade, parsed, result)

        assert result.corrected == 0
        assert len(result.alerts) == 1
        assert "possible partial fill" in result.alerts[0]
        assert trade.is_partial_fill is True


# ── CASE 3: MISSING_BUY_ORDER — no broker record, buy order rejected ────────

class TestMissingBuyOrder:
    def test_missing_broker_record_marks_failed(self, monkeypatch):
        """Broker row for a DIFFERENT instrument → trade has no broker match.
        With a buy_order_id that returns 'rejected', trade is marked FAILED."""
        # Monkeypatch _close_trade_from_reconciler to avoid importing tasks
        close_calls = []
        monkeypatch.setattr(
            "autotrade.services.position_reconciler._close_trade_from_reconciler",
            lambda t, ep, r: close_calls.append((t.id, ep, r)),
        )

        svc = _FakeSvc(order_status="rejected")
        trade = _FakeTrade("NSE_FO|46341", buy_order_id="BUY999")
        # Broker only has a different instrument
        parsed = {"46342": types.SimpleNamespace(
            instrument_key="46342", quantity=65, avg_price=100, ltp=110, pnl=0
        )}
        result = ReconcileResult(user_id=1)
        _reconcile_trade(svc, trade, parsed, result)

        assert result.corrected == 1
        assert any("rejected" in a for a in result.alerts)
        assert trade.status == "FAILED"


# ── CASE 4: DIFFERENT_INSTRUMENT — broker has a completely different strike ───

class TestDifferentInstrument:
    def test_different_instrument_no_false_match(self, monkeypatch):
        """Broker has instrument 46342 (SENSEX) — trade is 46341 (NIFTY).
        With buy order 'complete', trade stays OPEN, no correction."""
        monkeypatch.setattr(
            "autotrade.services.position_reconciler._close_trade_from_reconciler",
            lambda t, ep, r: None,
        )
        svc = _FakeSvc(order_status="complete")
        trade = _FakeTrade("NSE_FO|46341", buy_order_id="BUY100")
        parsed = {"46342": types.SimpleNamespace(
            instrument_key="46342", quantity=10, avg_price=750, ltp=760, pnl=0
        )}
        result = ReconcileResult(user_id=1)
        _reconcile_trade(svc, trade, parsed, result)

        # Order is "complete" → not rejected → Case 4 (all good)
        assert result.corrected == 0
        assert trade.last_reconciled_at is not None


# ── CASE 5: CROSS_INDEX — only SENSEX instruments in broker, NIFTY trade ─────

class TestCrossIndex:
    def test_sensex_broker_rows_do_not_match_nifty_trade(self, monkeypatch):
        """Broker rows are SENSEX instruments (different numeric tokens).
        A NIFTY trade should not pick up any of those as a match."""
        monkeypatch.setattr(
            "autotrade.services.position_reconciler._close_trade_from_reconciler",
            lambda t, ep, r: None,
        )
        svc = _FakeSvc(order_status="complete")
        trade = _FakeTrade("NSE_FO|46341", buy_order_id="BUY200")
        broker_rows = [
            {
                "instrument_token": "12345",
                "quantity": 10,
                "product": "I",
                "average_price": 750,
                "last_price": 760,
                "pnl": 100,
            },
            {
                "instrument_token": "12346",
                "quantity": 10,
                "product": "I",
                "average_price": 750,
                "last_price": 760,
                "pnl": 50,
            },
        ]
        parsed = _parse_broker_positions(broker_rows)
        assert "46341" not in parsed  # NIFTY token not among SENSEX rows

        result = ReconcileResult(user_id=1)
        _reconcile_trade(svc, trade, parsed, result)

        # Order "complete" → Case 4, no correction
        assert result.corrected == 0
        assert trade.last_reconciled_at is not None
