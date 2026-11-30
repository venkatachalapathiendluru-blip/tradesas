"""
P1 Regression Tests — position-reconciler instrument_id normalization.

Validates position matching on EXCHANGE|TOKEN identifiers: the exchange is
kept (NSE_FO|46341 ≠ BSE_FO|46341) and a bare numeric token never matches.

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


# ── CASE 1: MATCH — identifiers keep the exchange (audit B6, 22 Oct 2026) ───
# Upstox documents positions' instrument_token as "EXCHANGE|TOKEN". The bare
# numeric token is not unique across exchanges (NSE_FO|46341 vs BSE_FO|46341),
# so a bare token can't be attributed and never matches — the trade is then
# "not listed" (Case 2/3: blocked, never read as flat).

class TestMatch:
    def test_pipe_broker_matches_pipe_db_token(self):
        broker_rows = [
            {
                "instrument_token": "NSE_FO|46341",
                "quantity": 65,
                "product": "I",
                "average_price": 105.0,
                "last_price": 115.0,
                "pnl": 650.0,
            }
        ]
        parsed = _parse_broker_positions(broker_rows)
        assert "NSE_FO|46341" in parsed

        trade = _FakeTrade("nse_fo|46341", qty=65)   # case-insensitive
        result = ReconcileResult(user_id=1)
        _reconcile_trade(None, trade, parsed, result)

        # Case 4 (all good): last_reconciled_at set, no alerts
        assert result.corrected == 0
        assert result.alerts == []
        assert trade.last_reconciled_at is not None
        assert ["last_reconciled_at"] in trade.saved_fields

    def test_same_token_on_another_exchange_does_not_match(self):
        """BSE_FO|46341 (a SENSEX contract) is not NSE_FO|46341."""
        parsed = _parse_broker_positions([
            {"instrument_token": "BSE_FO|46341", "quantity": 0, "product": "I",
             "average_price": 0, "last_price": 0, "pnl": 0},
        ])
        assert "NSE_FO|46341" not in parsed
        assert "BSE_FO|46341" in parsed

        svc = _FakeSvc(order_status="complete")
        trade = _FakeTrade("NSE_FO|46341", buy_order_id="BUY1")
        result = ReconcileResult(user_id=1)
        _reconcile_trade(svc, trade, parsed, result)
        # The BSE row's quantity 0 must not close the NSE trade.
        assert trade.status == "OPEN"
        assert result.corrected == 0

    def test_bare_numeric_broker_token_never_matches(self):
        parsed = _parse_broker_positions([
            {"instrument_token": "46341", "quantity": 0, "product": "I",
             "average_price": 0, "last_price": 0, "pnl": 0},
        ])
        assert parsed == {}     # unattributable row dropped, not guessed

        svc = _FakeSvc(order_status="complete")
        trade = _FakeTrade("NSE_FO|46341", buy_order_id="BUY1")
        result = ReconcileResult(user_id=1)
        _reconcile_trade(svc, trade, parsed, result)
        assert trade.status == "OPEN"
        assert result.corrected == 0


# ── CASE 2: QTY_MISMATCH — same contract, different quantities ──────────────

class TestQtyMismatch:
    def test_qty_mismatch_flags_partial_fill(self):
        broker_rows = [
            {
                "instrument_token": "NSE_FO|46341",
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
