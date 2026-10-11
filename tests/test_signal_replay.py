"""Replay backtester (backtesting/signal_replay.py)."""
import datetime as dt

import pytz

from backtesting.signal_replay import ExitRules, round_trip_charges, simulate

IST = pytz.timezone("Asia/Kolkata")


def _p(*prices):
    t0 = IST.localize(dt.datetime(2026, 10, 6, 10, 0))
    return [(t0 + dt.timedelta(minutes=5 * i), p, None, None) for i, p in enumerate(prices)]


R = ExitRules(spread_pct=0.0, stop_slip_pct=0.0)


def test_stop_hit():
    r = simulate(_p(100, 95, 87, 120), {"sl": 88, "t1": 130, "t2": 160}, R)
    assert r["exit_reason"] == "SL" and r["exit_avg"] == 88      # sold at the stop (1-s checks)


def test_stop_capped_at_12pct():
    r = simulate(_p(100, 89, 70), {"sl": 70, "t1": 130, "t2": 160}, R)
    assert r["exit_reason"] == "SL" and r["exit_avg"] == 88      # cap lifts the stop to 88


def test_half_at_t1_then_trail():
    r = simulate(_p(100, 131, 150, 125), {"sl": 88, "t1": 130, "t2": 170}, R)
    # half booked at 131; trail 12% below 150 = 132 → second half out at the 132 stop
    assert r["exit_reason"] == "TRAIL_SL" and r["exit_avg"] == round(131 * 0.5 + 132 * 0.5, 2)


def test_protect_winner_before_t1():
    r = simulate(_p(100, 116, 104), {"sl": 88, "t1": 130, "t2": 170}, R)
    assert r["exit_reason"] == "TRAIL_SL" and r["exit_avg"] == 105      # cost + 5% lock


def test_time_exit_and_fills():
    real = ExitRules()
    r = simulate([(IST.localize(dt.datetime(2026, 10, 6, 10)), 100, 99.5, 100.6),
                  (IST.localize(dt.datetime(2026, 10, 6, 14, 30)), 110, 109.4, 110.5)], {"sl": 88, "t1": 130, "t2": 170}, real)
    assert r["entry"] == 100.6 and r["exit_avg"] == 109.4 and r["exit_reason"] == "TIME"


def test_charges_are_plausible():
    c = round_trip_charges(100 * 65, 110 * 65)
    assert 50 < c < 80
