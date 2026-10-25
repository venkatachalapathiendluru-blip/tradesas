"""Harmonics engine (marketdata/harmonics_engine.py) — 2026-10-19 rework.

The 5-bar daily fractal missed NIFTY's 22 Sep–8 Oct 2026 bearish Bat (swings
2–3 sessions apart) and only reported a pattern once price was inside D.
Now: lookbacks 5→3→2, BC/AB checked, and a FORMING state with the D zone.
"""
import datetime as dt

import pytest

from marketdata import harmonics_engine as h

X, A, B = 23489.0, 22217.65, 22776.1


def _candles(pivots, leg_days, end_price, lead=(22000.0, 8)):
    """Newest-first daily candles walking straight lines between pivots."""
    path = []
    start, n = lead
    pts = [start] + list(pivots) + [end_price]
    days = [n] + [leg_days] * len(pivots)
    for (p0, p1), k in zip(zip(pts, pts[1:]), days):
        for i in range(k):
            path.append(p0 + (p1 - p0) * i / k)
    path.append(end_price)
    d0 = dt.date(2026, 6, 1)
    out = [{"date": d0 + dt.timedelta(days=i), "open": p, "high": p + 3, "low": p - 3, "close": p}
           for i, p in enumerate(path)]
    return list(reversed(out))


def test_bearish_bat_forming_reports_d_zone_and_leg():
    c = _candles([X, A, B, 22300.0], 6, 23146.0)  # classic C (BC/AB 0.85)
    s = h.find_setup(c, 23146.0)
    assert s["pattern"] == "Bat" and s["bias"] == "BEARISH" and s["status"] == "FORMING"
    lo, hi = s["prz"]
    assert 23260 < lo < 23290 and 23370 < hi < 23400  # 0.83–0.92 of XA above A


def test_bat_completing_inside_the_zone():
    c = _candles([X, A, B, 22300.0], 6, 23340.0)
    s = h.find_setup(c, 23340.0)
    assert s["status"] == "COMPLETING"


def test_pattern_fails_beyond_x():
    c = _candles([X, A, B, 22300.0], 6, 23600.0)
    assert h.find_setup(c, 23600.0) is None


def test_swings_two_sessions_apart_are_found():
    """5-bar fractals cannot see legs of 3 sessions — a smaller lookback must."""
    c = _candles([X, A, B, 22300.0], 3, 23146.0)
    s = h.find_setup(c, 23146.0)
    assert s and s["lookback"] < 5 and s["pattern"] == "Bat"


def test_c_undercutting_a_is_weaker():
    classic = h.find_setup(_candles([X, A, B, 22300.0], 6, 23146.0), 23146.0)
    undercut = h.find_setup(_candles([X, A, B, 22179.9], 6, 23146.0), 23146.0)  # BC/AB 1.07
    assert undercut and undercut["bc_ab"] > 1 and undercut["fit"] < classic["fit"]


def test_c_far_beyond_a_is_rejected():
    assert h.find_setup(_candles([X, A, B, 21900.0], 6, 23146.0), 23146.0) is None  # BC/AB 1.57


@pytest.fixture
def _engine(monkeypatch):
    def run(candles):
        monkeypatch.setattr(h, "_get_daily_candles", lambda idx, n=100: candles)
        monkeypatch.setattr("optionchain.data_cache.get", lambda idx: {})
        return h.detect_harmonic_pattern("NIFTY")
    return run


def test_detect_forming_is_wait_with_explanation(_engine):
    r = _engine(_candles([X, A, B, 22300.0], 6, 23146.0))
    assert r["action"] == "WAIT" and r["status"] == "FORMING"
    assert r["leg_side"] == "CE" and r["at_d_side"] == "PE"
    assert "D zone" in r["reason"] and "invalid above X 23,492" in r["reason"]  # synthetic highs sit 3 pts above the pivot


def test_detect_completing_fires_pe(_engine):
    r = _engine(_candles([X, A, B, 22300.0], 6, 23340.0))
    assert r["action"] == "BUY_PE" and r["side"] == "PE" and r["status"] == "COMPLETING"
    assert 55 <= r["confidence"] <= 85
