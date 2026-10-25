"""Entry-time gate (21 Oct 2026): a signal can be right at 10:00 and wrong to
enter at 10:10 — the premium already ran past the zone, or spot is now under
resistance. Paper entries use the same gate as live AutoTrade and manual
entries (autotrade.services.buyer_protection.pre_trade_checks)."""
from unittest import mock

import pytest

from autotrade.services import buyer_protection as bp


def _chain(spot, ce_wall, pe_wall, age=5):
    return (mock.patch("optionchain.data_cache.get", return_value={"spot": spot, "ce_wall": ce_wall, "pe_wall": pe_wall}),
            mock.patch("optionchain.data_cache.get_age", return_value=age),
            mock.patch("marketdata.models.get_index_config", return_value={"strike_step": 50}))


def _run(fn, *patches):
    with patches[0], patches[1], patches[2]:
        return fn()


def test_ce_under_the_call_wall_is_blocked_and_with_room_passes():
    # Owner's case: 10:00 CE call; by 10:10 spot 23180 with the call wall at 23200 → stall zone
    ok, why = _run(lambda: bp.resistance_room_guard("NIFTY", "CE"), *_chain(23180, 23200, 22900))
    assert not ok and "resistance guard" in why and "23200" in why
    ok, _ = _run(lambda: bp.resistance_room_guard("NIFTY", "CE"), *_chain(23000, 23300, 22800))
    assert ok                                                   # 6 strikes of room


def test_pe_above_the_put_wall_is_blocked():
    ok, why = _run(lambda: bp.resistance_room_guard("NIFTY", "PE"), *_chain(22930, 23300, 22900))
    assert not ok and "put wall" in why


def test_stale_or_missing_chain_never_blocks():
    assert _run(lambda: bp.resistance_room_guard("NIFTY", "CE"), *_chain(23180, 23200, 22900, age=600))[0]
    with mock.patch("optionchain.data_cache.get", return_value=None):
        assert bp.resistance_room_guard("NIFTY", "CE")[0]


def test_pre_trade_checks_runs_chase_then_resistance():
    with mock.patch.object(bp, "iv_event_entry_gate", return_value=(True, "")), \
         mock.patch.object(bp, "entry_chase_guard", return_value=(True, "")), \
         mock.patch.object(bp, "resistance_room_guard", return_value=(False, "resistance guard: x")) as rg:
        assert bp.pre_trade_checks("NIFTY", 23000, "CE", 120, 125) == (False, "resistance guard: x")
    rg.assert_called_once_with("NIFTY", "CE")
    with mock.patch.object(bp, "iv_event_entry_gate", return_value=(True, "")), \
         mock.patch.object(bp, "entry_chase_guard", return_value=(False, "chase guard: ran")), \
         mock.patch.object(bp, "resistance_room_guard") as rg:
        assert bp.pre_trade_checks("NIFTY", 23000, "CE", 120, 125)[0] is False
    rg.assert_not_called()


@pytest.mark.paper_entry_gate
def test_paper_entry_is_skipped_when_the_premium_ran_away():
    from autotrade import tasks

    with mock.patch("marketdata.holidays.closed_day_reason", return_value=""), \
         mock.patch.object(tasks, "_automated_entry_block", return_value=None), \
         mock.patch("autotrade.services.buyer_protection.iv_event_entry_gate", return_value=(True, "")), \
         mock.patch("autotrade.services.buyer_protection._live_quote", return_value=(160.0, 159.0, 161.0)), \
         mock.patch("autotrade.services.buyer_protection.resistance_room_guard", return_value=(True, "")):
        out = tasks.paper_trade_signal.run(index="NIFTY", strike=23000, option_type="CE", entry_price=120.0,
                                           sl_price=100.0, target_price=150.0, signal_ref="")
    assert out.startswith("skipped: chase guard")                # 160 vs zone top 129.6 (120 + 8 %)


@pytest.mark.paper_entry_gate
def test_paper_entry_is_skipped_under_resistance():
    from autotrade import tasks

    p = _chain(23180, 23200, 22900)
    with p[0], p[1], p[2], \
         mock.patch("marketdata.holidays.closed_day_reason", return_value=""), \
         mock.patch.object(tasks, "_automated_entry_block", return_value=None), \
         mock.patch("autotrade.services.buyer_protection.iv_event_entry_gate", return_value=(True, "")), \
         mock.patch("autotrade.services.buyer_protection._live_quote", return_value=(121.0, 120.5, 121.5)):
        out = tasks.paper_trade_signal.run(index="NIFTY", strike=23000, option_type="CE", entry_price=120.0,
                                           sl_price=100.0, target_price=150.0, signal_ref="")
    assert out.startswith("skipped: resistance guard")


def test_entry_timing_view_verdicts():
    import datetime as dt

    from django.utils import timezone

    p = _chain(23180, 23200, 22900)
    future = timezone.now() + dt.timedelta(minutes=10)
    with p[0], p[1], p[2], mock.patch("marketdata.live_lock.market_live_now", return_value=True):
        wall = bp.entry_timing_view("NIFTY", "CE", premium=120, entry_max=125, valid_until=future)
        chase = bp.entry_timing_view("NIFTY", "CE", premium=140, entry_max=125, valid_until=future)
        late = bp.entry_timing_view("NIFTY", "CE", premium=120, entry_max=125,
                                    valid_until=timezone.now() - dt.timedelta(minutes=1))
    assert not wall["ok"] and wall["verdict"].startswith("Wait") and wall["wall"] == 23200 and wall["wall_pts"] == 20
    assert not chase["ok"] and chase["verdict"].startswith("Don't chase") and "₹125.0" in chase["verdict"]
    assert not late["ok"] and "window closed" in late["verdict"]
    q = _chain(23000, 23300, 22800)
    with q[0], q[1], q[2], mock.patch("marketdata.live_lock.market_live_now", return_value=True):
        assert bp.entry_timing_view("NIFTY", "CE", premium=120, entry_max=125, valid_until=future)["verdict"] == "Entry OK now"
    with q[0], q[1], q[2], mock.patch("marketdata.live_lock.market_live_now", return_value=False):
        assert "Market closed" in bp.entry_timing_view("NIFTY", "CE", premium=120, entry_max=125)["verdict"]


@pytest.mark.opening_window
def test_opening_window_blocks_automated_entries_before_0955():
    import datetime as dt

    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    at = lambda h, m: ist.localize(dt.datetime(2026, 10, 21, h, m))
    assert bp.opening_window_gate(at(9, 35))[0] is False          # 21 Oct: 09:30–09:40 calls went 1W / 5L
    assert "09:55" in bp.opening_window_gate(at(9, 54))[1]
    assert bp.opening_window_gate(at(9, 55)) == (True, "")
    assert bp.opening_window_gate(at(13, 0)) == (True, "")


@pytest.mark.opening_window
def test_opening_window_signals_are_not_official_calls():
    import datetime as dt

    import pytz

    from accounts import official_call as oc

    ist = pytz.timezone("Asia/Kolkata")
    assert oc._in_opening_window(ist.localize(dt.datetime(2026, 10, 22, 9, 30)))
    assert not oc._in_opening_window(ist.localize(dt.datetime(2026, 10, 22, 10, 0)))
    # already-announced calls are never removed from the record
    assert not oc._in_opening_window(ist.localize(dt.datetime(2026, 10, 21, 9, 30)))


@pytest.mark.opening_window
def test_automated_entry_block_refuses_opening_window():
    from autotrade import tasks

    with mock.patch.object(tasks, "_signal_entry_closed_reason", return_value=None), \
         mock.patch("autotrade.services.buyer_protection.opening_window_gate",
                    return_value=(False, "opening window: x")):
        assert tasks._automated_entry_block("") == "opening window: x"


def test_ws_trigger_rechecks_gates_at_fire_time():
    from autotrade.services import ws_trigger

    spec = mock.Mock(index="NIFTY", strike=23100, option_type="CE", signal_ref="TradeSignal:1")
    with mock.patch("autotrade.tasks._automated_entry_block", return_value="signal window closed"), \
         mock.patch("autotrade.services.fast_orders._engine") as eng:
        ws_trigger.WSTrigger._do_execute(mock.Mock(), spec, 150.0)
    eng.execute_all_users.assert_not_called()
