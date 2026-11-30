"""Mock broker events only. These tests are not evidence of live connectivity."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from autotrade.models import AutoTrade
from autotrade.position_publisher import _build_position_data
from autotrade.services.portfolio_feed import normalize_order_event, process_order_event
from autotrade.services.quote_gate import QuoteDecision


def trade():
    t = AutoTrade(index="NIFTY", strike=23650, option_type="PE", quantity=65,
                  instrument_token="NSE_FO|fixture", buy_order_id="mock-order",
                  entry_price=100, sl_price=75, target_price=135, paper_trade=False,
                  execution_state="SUBMITTING", status="PENDING")
    t.save = Mock()
    return t


def event(qty=0, price=0, status="open", **overrides):
    payload = {"update_type": "order", "transaction_type": "BUY",
               "order_id": "mock-order", "instrument_token": "NSE_FO|fixture",
               "quantity": 65, "filled_quantity": qty, "average_price": price,
               "status": status}
    payload.update(overrides)
    return normalize_order_event(payload)


def test_ack_partial_full_position_marks_and_duplicate_safety():
    t = trade()
    with patch("autotrade.services.quote_gate.get_live_quote", return_value=QuoteDecision(
        True, ltp=110, source="upstox", age_s=0,
    )) as quote, patch("autotrade.services.instrument_lookup.get_instrument_key") as lookup:
        assert process_order_event(t, event())
        assert t.execution_state == "ACCEPTED"
        assert not t.fill_verified and t.fill_qty_actual is None
        assert _build_position_data(t)["pnl_rs"] is None
        assert process_order_event(t, event(20, 101))
        assert t.execution_state == "PARTIALLY_FILLED"
        assert t.fill_qty_actual == 20 and t.fill_price_actual == 101
        p = _build_position_data(t)
        assert (p["quantity"], p["entry_price"], p["pnl_rs"]) == (20, 101, 180)
        assert process_order_event(t, event(65, 102, "complete"))
        assert t.execution_state == "FILLED" and t.fill_verified
        p = _build_position_data(t)
        assert (p["quantity"], p["entry_price"], p["pnl_rs"]) == (65, 102, 520)
        saves = t.save.call_count
        assert not process_order_event(t, event(65, 102, "complete"))
        assert not process_order_event(t, event(20, 101))
        assert not process_order_event(t, event())
        assert t.save.call_count == saves
        quote.assert_called_with("NSE_FO|fixture", "NIFTY")
        lookup.assert_not_called()


@pytest.mark.parametrize("payload", [
    {"type": "TRADE", "order_id": "x", "quantity": 65, "average_price": 10},
    {"type": "TRADE", "order_id": "x", "filled_qty": 0, "avg_price": 10},
    {"type": "TRADE", "order_id": "x", "filled_qty": 2.5, "avg_price": 10},
    {"type": "TRADE", "order_id": "x", "filled_qty": 10, "avg_price": float("nan")},
    {"type": "TRADE", "order_id": "x", "filled_qty": 10, "avg_price": -1},
    {"update_type": "holding", "order_id": "x"},
    {"update_type": "order", "status": "unknown", "order_id": "x"},
])
def test_invalid_fill_never_creates_fill_facts(payload):
    assert normalize_order_event(payload) is None


def test_foreign_overfill_and_unbound_events_rejected():
    t = trade()
    for e in [event(66, 100), event(65, 100, order_id="foreign"),
              event(65, 100, instrument_token="NSE_FO|other")]:
        assert not process_order_event(t, e)
    t.buy_order_id = ""
    assert not process_order_event(t, event(65, 100))
    t.save.assert_not_called()


def test_missing_tick_never_marks_position_at_entry():
    t = trade()
    process_order_event(t, event(65, 102, "complete"))
    with patch("autotrade.services.quote_gate.get_live_quote", return_value=QuoteDecision(False)):
        p = _build_position_data(t)
    assert p["ltp"] is None and p["pnl_rs"] is None
    assert p["quote_status"] == "UNAVAILABLE" and p["is_stale"]


@pytest.mark.parametrize("found", [None, {"order_id": "mock-order"}])
def test_unknown_reconciliation_does_not_submit_or_assume_fill(found):
    from django.utils import timezone

    from autotrade.services.order_reconciliation import reconcile_unknown_submissions

    t = trade()
    t.execution_state = "UNKNOWN"
    t.buy_order_id = ""
    t.user = None
    # Use a plain object so this test never needs production users or accounts.
    row = SimpleNamespace(**{name: getattr(t, name) for name in (
        "execution_state", "buy_order_id", "instrument_token", "quantity", "status", "notes",
    )}, id=1, pk=1, user_id=1, created_at=timezone.now(),
        user=SimpleNamespace(autotrade_profile=object()), save=Mock())
    # Today's documented order book (/order/retrieve-all): this trade's
    # tagged BUY, still working with nothing filled.
    book = [dict(found, tag="TAB1", instrument_token="NSE_FO|fixture", transaction_type="BUY",
                 status="open", filled_quantity=0, quantity=65)] if found else []
    with patch.object(AutoTrade.objects, "filter") as query, \
         patch("autotrade.services.order_reconciliation._broker_books", return_value=(True, book, True, [])), \
         patch("autotrade.services.upstox_orders.UpstoxOrderService.place_market_buy") as submit:
        query.return_value.select_related.return_value = [row]
        assert reconcile_unknown_submissions() == int(found is not None)
    submit.assert_not_called()
    assert row.execution_state == ("ACCEPTED" if found else "UNKNOWN")

