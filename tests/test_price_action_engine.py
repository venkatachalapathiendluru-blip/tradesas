"""
Price-action engine + backtest harness: the pure building blocks.

The engine is a research tool (it failed hold-out validation — see the module
docstring), so these tests protect the properties that make a backtest
trustworthy: no look-ahead, correct stop/target resolution, correct costs and
reporting.
"""
import datetime as dt

import pytest

from marketdata import price_action_backtest as pab
from marketdata.price_action_engine import (
    Bar, DayContext, PAConfig, aggregate_bars, atr, daily_trend, engulfing, ema,
    find_setups, htf_bias, pin_bar, structure,
)

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
CFG = PAConfig()


def _t(day, hh, mm):
    return dt.datetime(2026, 9, day, hh, mm, tzinfo=IST)


def _bar(o, h, l, c, t=None):
    return Bar(t or _t(1, 10, 0), o, h, l, c)


# ── bars / aggregation ───────────────────────────────────────────────────────

def test_aggregate_only_returns_complete_buckets_aligned_to_915():
    bars = [_bar(1, 2, 0.5, 1.5, _t(1, 9, 15 + 5 * k)) for k in range(5)]   # 9:15 … 9:35
    out = aggregate_bars(bars, 15)
    assert len(out) == 1                                  # 9:30 bucket has only one 5m bar → dropped
    assert out[0].t == _t(1, 9, 15)
    assert (out[0].o, out[0].h, out[0].l, out[0].c) == (1, 2, 0.5, 1.5)


def test_aggregate_never_mixes_sessions():
    day1 = [_bar(1, 2, 0, 1, _t(1, 15, 25))]
    day2 = [_bar(5, 6, 4, 5, _t(2, 9, 15 + 5 * k)) for k in range(3)]
    out = aggregate_bars(day1 + day2, 15)
    assert [b.t for b in out] == [_t(2, 9, 15)]


def test_ema_and_atr():
    assert ema([10, 10, 10], 5) == [10, 10, 10]
    bars = [_bar(10, 12, 9, 11), _bar(11, 13, 10, 12)]
    assert atr(bars, 14) == 3.0                            # high-low = 3 on the second bar


# ── trend context ────────────────────────────────────────────────────────────

def test_daily_trend_dead_band():
    assert daily_trend(100.3, 100, 0.002) == "UP"
    assert daily_trend(99.7, 100, 0.002) == "DOWN"
    assert daily_trend(100.1, 100, 0.002) == "FLAT"
    assert daily_trend(None, 100) == "FLAT"


def test_htf_bias_default_and_strict():
    assert htf_bias("UP", "MIXED") == "UP"                 # lenient: mixed structure allowed
    assert htf_bias("UP", "DOWN") is None                  # structure fights the trend
    assert htf_bias("FLAT", "MIXED") is None
    assert htf_bias("UP", "MIXED", strict=True) is None    # strict: structure must agree
    assert htf_bias("FLAT", "UP", strict=True) is None     # strict: daily trend must be decisive
    assert htf_bias("DOWN", "DOWN", strict=True) == "DOWN"


def _zigzag(n, start=22000.0, down=4.0, up=2.0, leg_down=9, leg_up=6, day=1, t0=(9, 15)):
    """Down-trending 5m bars: ``leg_down`` falling bars then ``leg_up`` rising."""
    out, px, k = [], start, 0
    minute = t0[0] * 60 + t0[1]
    for i in range(n):
        step = -down if (i % (leg_down + leg_up)) < leg_down else up
        o, c = px, px + step
        t = _t(day if minute < 15 * 60 + 30 else day + 1, 0, 0).replace(
            hour=(minute % (24 * 60)) // 60, minute=minute % 60)
        out.append(Bar(t, o, max(o, c) + 2.0, min(o, c) - 2.0, c))
        px, minute = c, minute + 5
        if minute >= 15 * 60 + 30:
            minute = 9 * 60 + 15
            day += 1
    return out


def test_structure_down_and_up():
    down = _zigzag(120)
    assert structure(aggregate_bars(down, 15), 2) == "DOWN"
    up = [Bar(b.t, 2 * 22000 - b.o, 2 * 22000 - b.l, 2 * 22000 - b.h, 2 * 22000 - b.c) for b in down]
    assert structure(aggregate_bars(up, 15), 2) == "UP"


# ── candles ──────────────────────────────────────────────────────────────────

def test_pin_bar_bullish_and_bearish():
    bull = _bar(100, 101, 90, 100.5)                       # long lower wick, close near the top
    bear = _bar(100, 110, 99, 99.5)                        # long upper wick, close near the bottom
    assert pin_bar(bull, True, CFG) and not pin_bar(bull, False, CFG)
    assert pin_bar(bear, False, CFG) and not pin_bar(bear, True, CFG)
    assert not pin_bar(_bar(100, 100, 100, 100), True, CFG)  # zero range


def test_engulfing_needs_real_body():
    prev = _bar(105, 106, 99, 100)                         # bearish
    big = _bar(99, 108, 98, 107)
    tiny = _bar(99.9, 100.2, 99.8, 100.1)
    assert engulfing(prev, big, True, 10, CFG)
    assert not engulfing(prev, tiny, True, 10, CFG)        # body below 0.4 ATR


# ── the setup finder ─────────────────────────────────────────────────────────

def _pullback_scenario():
    """Down-trending series whose last bar is a bearish pin bar at the EMA20."""
    bars = _zigzag(96)                                     # runs to day 2, 11:00-ish
    ctx = DayContext(daily_trend="DOWN", pdh=bars[0].h + 500, pdl=bars[-1].l - 2000,
                     pdc=bars[0].c + 400)
    a = atr(bars, 14)
    last = bars[-1]
    e = ema([b.c for b in bars], 20)[-1]
    hi = e + 0.2 * a
    pin = Bar(last.t + dt.timedelta(minutes=5), last.c, hi, last.c - 1.0, last.c - 0.5)
    return bars + [pin], ctx


def test_find_setups_pullback_short_geometry():
    bars, ctx = _pullback_scenario()
    assert structure(aggregate_bars(bars, 15), 2) == "DOWN"          # precondition
    cfg = PAConfig(first_entry=dt.time(0, 0), last_entry=dt.time(23, 59), enabled=("PULLBACK",))
    found = find_setups(bars, ctx, cfg)
    assert found, "a bearish pin bar at the EMA20 in a confirmed downtrend should qualify"
    s = found[0]
    assert (s.setup, s.direction) == ("PULLBACK", "PE")
    assert s.stop > s.entry > s.t1 > s.t2                            # short: stop above, targets below
    assert s.t1 == pytest.approx(s.entry - s.risk) and s.t2 == pytest.approx(s.entry - 2 * s.risk)
    assert 0.8 * s.atr <= s.risk <= 3.0 * s.atr


def test_find_setups_respects_trend_session_and_direction_filters():
    bars, ctx = _pullback_scenario()
    wide = dict(first_entry=dt.time(0, 0), last_entry=dt.time(23, 59), enabled=("PULLBACK",))
    assert find_setups(bars, DayContext(daily_trend="UP"), PAConfig(**wide)) == []    # shorts need a down trend
    assert find_setups(bars, ctx, PAConfig(**wide, strict_alignment=True))             # strict still fine here
    assert find_setups(bars, ctx, PAConfig(**wide, directions=("CE",))) == []          # direction filter
    late = PAConfig(first_entry=dt.time(0, 0), last_entry=dt.time(9, 0), enabled=("PULLBACK",))
    assert find_setups(bars, ctx, late) == []                                          # outside the entry window
    assert find_setups(bars[:30], ctx, PAConfig(**wide)) == []                         # not enough history


def test_flat_top_counts_as_one_swing_not_two():
    from marketdata.price_action_engine import _collapse_plateaus

    # two adjacent pivots at the SAME price are one flat top …
    assert _collapse_plateaus([(10, 100.0), (11, 100.0), (20, 95.0)], 2) == [(10, 100.0), (20, 95.0)]
    # … but a double top with bars between is two real swings
    assert _collapse_plateaus([(10, 100.0), (18, 100.0)], 2) == [(10, 100.0), (18, 100.0)]


# ── trade simulation (backtest harness) ──────────────────────────────────────

def _m1(path):
    """1-minute bars from (o, h, l, c) tuples starting 10:00."""
    return [Bar(_t(1, 10, k), *p) for k, p in enumerate(path)]


def test_simulate_stop_wins_when_stop_and_target_share_a_minute():
    m1 = _m1([(100, 100, 100, 100), (100, 112, 89, 100)])            # long, risk 10: T1 110 and stop 90 both touched
    r = pab.simulate(m1, 0, True, 100.0, 90.0, 10.0)
    assert (r["out"], r["R1"], r["Rs"]) == ("STOP", -1.0, -1.0)


def test_simulate_t1_then_breakeven_and_t2():
    be = pab.simulate(_m1([(100, 100, 100, 100), (100, 111, 99.5, 108), (108, 108, 99, 99)]),
                      0, True, 100.0, 90.0, 10.0)
    assert (be["out"], be["R1"], be["Rs"]) == ("T1>BE", 1.0, 0.5)    # half at +1R, rest stopped at entry
    t2 = pab.simulate(_m1([(100, 100, 100, 100), (100, 111, 99.5, 108), (108, 121, 108, 120)]),
                      0, True, 100.0, 90.0, 10.0)
    assert (t2["out"], t2["Rs"]) == ("T2", 1.5)                      # 0.5×1R + 0.5×2R


def test_simulate_short_and_end_of_day():
    r = pab.simulate(_m1([(100, 100, 100, 100), (100, 100.5, 88, 89)]), 0, False, 100.0, 110.0, 10.0)
    assert r["out"] == "T1>BE" or r["R1"] == 1.0                       # short reached 90 (T1) on the way down
    eod_m1 = [Bar(_t(1, 15, 14), 100, 101, 99, 100), Bar(_t(1, 15, 16), 100, 130, 100, 130)]
    e = pab.simulate(eod_m1, 0, True, 100.0, 90.0, 10.0)
    assert e["out"] == "EOD"                                           # 15:16 bar is after the 15:15 flat time


def test_stats_and_thirds_report_costs_and_consistency():
    rows = [{"date": dt.date(2026, 9, d), "R1": 1.0, "Rs": 0.5, "out": "T1>BE"} for d in (1, 2, 3, 4, 5, 8)]
    ctl = [{"date": dt.date(2026, 9, d), "R1": -1.0, "Rs": -0.1, "out": "STOP"} for d in (1, 2, 3, 4, 5, 8)]
    s = pab.stats(rows, 0.13)
    assert (s["n"], s["gross_r"], s["net_r"]) == (6, 0.5, 0.37)
    assert pab.stats([], 0.13) == {"n": 0}
    thirds = pab.by_thirds(rows, ctl, 0.13)
    assert len(thirds) == 3 and all(t["excess_r"] == pytest.approx(0.6) for t in thirds)
