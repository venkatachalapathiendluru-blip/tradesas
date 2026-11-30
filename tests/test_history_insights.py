"""Option-buyer playbook statistics for the Session History page."""

from datetime import date, timedelta
from types import SimpleNamespace

from marketdata.history_insights import compute_buyer_insights


def _rec(d, pct, rng=200, gap=0, stype=None, trend="MOD", close=24000.0, is_expiry=False):
    pts = close * pct / 100
    prev_close = close - pts
    if stype is None:
        stype = "CE" if pct > 0.3 else ("PE" if pct < -0.3 else "SIDEWAYS")
    return SimpleNamespace(
        date=d, close=close, points=pts, pct_change=pct, range_pts=rng,
        day_range_pct=rng / close * 100, gap_pts=gap, trend_quality=trend,
        session_type=stype, prev_close=prev_close, open=prev_close + gap,
        high=close + rng / 2, low=close - rng / 2, vix=None, is_expiry=is_expiry,
    )


# 2026-09-28 is a Monday
MON = date(2026, 9, 28)


def test_empty_returns_none():
    assert compute_buyer_insights([]) is None


def test_tradable_rate_and_distribution_totals():
    recs = [_rec(MON + timedelta(days=i), p) for i, p in enumerate([1.2, -0.8, 0.1, -2.0, 0.2])]
    b = compute_buyer_insights(recs, "NIFTY")
    assert b["sessions"] == 5
    assert b["tradable_pct"] == 60.0          # 3 of 5 beyond ±0.3%
    assert sum(d["count"] for d in b["distribution"]) == 5
    flat = next(d for d in b["distribution"] if d["label"].startswith("Flat"))
    assert flat["count"] == 2


def test_weekends_are_ignored():
    sat = MON + timedelta(days=5)
    b = compute_buyer_insights([_rec(MON, 1.0), _rec(sat, 1.0)], "NIFTY")
    assert b["sessions"] == 1


def test_expiry_comes_from_record_not_weekday():
    # Expiry weekdays changed over the years (NIFTY Thu → Tue in Sep 2025), so
    # the caller tags each record from the era-aware calendar.
    week = [_rec(MON + timedelta(days=i), 0.5, is_expiry=(i == 3)) for i in range(5)]
    b = compute_buyer_insights(week, "NIFTY")
    flags = {w["name"]: w["is_expiry_day"] for w in b["by_weekday"]}
    assert flags["Thu"] and not flags["Tue"]
    assert b["expiry"]["sessions"] == 1 and b["non_expiry"]["sessions"] == 4


def test_gap_detection_uses_previous_close():
    close = 24000.0
    up = _rec(MON, 0.5, gap=close * 0.004, close=close)       # ~+0.4% gap
    none = _rec(MON + timedelta(days=1), 0.5, gap=10, close=close)
    b = compute_buyer_insights([up, none], "NIFTY")
    assert b["gap_up_pct"] == 50.0 and b["gap_dn_pct"] == 0.0


def test_best_and_worst_day_need_twenty_sessions():
    recs = []
    for wk in range(20):
        base = MON + timedelta(days=7 * wk)
        recs.append(_rec(base, 1.0))                        # Mon always tradable
        recs.append(_rec(base + timedelta(days=3), 0.1))    # Thu always flat
    b = compute_buyer_insights(recs, "NIFTY")
    assert b["best_day"] == "Mon"
    assert b["worst_day"] == "Thu"


def test_best_and_worst_day_suppressed_below_twenty_sessions():
    recs = []
    for wk in range(5):
        base = MON + timedelta(days=7 * wk)
        recs.append(_rec(base, 1.0))
        recs.append(_rec(base + timedelta(days=3), 0.1))
    b = compute_buyer_insights(recs, "NIFTY")
    assert b["best_day"] is None and b["worst_day"] is None
