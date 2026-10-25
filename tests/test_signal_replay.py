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


# ── robustness verdict ──────────────────────────────────────────────────────
from backtesting.signal_replay import robustness  # noqa: E402


def _trades(per_day, days, start=dt.date(2026, 8, 3)):
    out, d = [], start
    for i in range(days):
        for v in per_day(i):
            out.append({"date": (d + dt.timedelta(days=i)).isoformat(), "net_rs": v, "pnl_pct": v / 100,
                        "charges_rs": 50})
    return out


def test_one_good_week_is_not_proven():
    # 84 trades, positive overall, but the whole first half loses (the 15 Oct case)
    tr = _trades(lambda i: [-300, -200] if i < 21 else [900, 700], 42)
    assert sum(t["net_rs"] for t in tr) > 0
    rb = robustness(tr)
    assert rb["verdict"] == "NOT PROVEN"
    assert any(r.startswith("first half") for r in rb["reasons"])


def test_consistent_edge_with_enough_data_is_proven():
    tr = _trades(lambda i: [400, -100], 45)
    rb = robustness(tr)
    assert rb["verdict"] == "PROVEN" and rb["reasons"] == [] and rb["sessions"] == 45
    assert rb["first_half"]["net_rs"] > 0 and rb["second_half"]["net_rs"] > 0


def test_too_few_sessions_and_trades_are_named():
    rb = robustness(_trades(lambda i: [500, 300], 10))
    assert rb["verdict"] == "NOT PROVEN"
    assert "20 trades (need 60)" in rb["reasons"] and "10 sessions (need 40)" in rb["reasons"]


def test_no_trades():
    assert robustness([])["verdict"] == "NO DATA"
