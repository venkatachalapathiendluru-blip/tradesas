"""Option-buyer insights v2 for the Session History page (2026-10-14).

Pure unit tests (no DB): implied-move beat rates, VIX regimes, gap
follow-through, next day after a big move, "days like today", era-aware
expiry from the record, and the best/worst weekday significance rule.
"""

import math
from datetime import date, timedelta
from types import SimpleNamespace

from marketdata.history_insights import compute_buyer_insights

MON = date(2026, 9, 28)  # a Monday


def _rec(d, prev=24000.0, open_=None, high=None, low=None, close=None, vix=15.0,
         is_expiry=False):
    close = prev if close is None else close
    open_ = prev if open_ is None else open_
    high = max(open_, close) + 50 if high is None else high
    low = min(open_, close) - 50 if low is None else low
    pts = round(close - prev, 2) if prev is not None else None
    pct = round(pts / prev * 100, 2) if prev else None
    p = pct or 0
    return SimpleNamespace(
        date=d, open=open_, high=high, low=low, close=close, prev_close=prev,
        vix=vix, is_expiry=is_expiry, points=pts, pct_change=pct,
        session_type="CE" if p > 0.3 else ("PE" if p < -0.3 else "SIDEWAYS"),
        range_pts=round(high - low), day_range_pct=round((high - low) / close * 100, 2),
        gap_pts=round(open_ - prev, 2) if prev is not None else None,
        trend_quality="MOD",
    )


def _weekdays(n, start=MON):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _implied(prev, vix):
    return prev * vix / 100 / math.sqrt(252)


# ── shape / edge cases ──────────────────────────────────────────────────

def test_empty_returns_none():
    assert compute_buyer_insights([]) is None
    assert compute_buyer_insights([], "NIFTY", today_ctx={"vix": 14}) is None


def test_existing_keys_still_present():
    b = compute_buyer_insights([_rec(d, close=24100) for d in _weekdays(5)])
    for k in ("sessions", "tradable_pct", "flat_pct", "avg_range", "median_range",
              "avg_move", "big_range_pct", "trend_pct", "gap_up_pct", "gap_dn_pct",
              "gap_pct", "by_weekday", "best_day", "worst_day", "expiry_label",
              "expiry", "non_expiry", "distribution"):
        assert k in b, k
    for k in ("implied", "vix_regimes", "gap_follow", "after_big_move",
              "today_context", "min_sessions_note", "tradable_note"):
        assert k in b, k
    for w in b["by_weekday"]:
        for k in ("name", "slug", "sessions", "ce_pct", "pe_pct", "flat_pct",
                  "tradable_pct", "avg_range", "avg_move", "is_expiry_day",
                  "range_bar", "is_best", "is_worst"):
            assert k in w
    assert b["today_context"] is None  # no today_ctx given


def test_single_row():
    b = compute_buyer_insights([_rec(MON, close=24300)], "NIFTY",
                               today_ctx={"vix": 15, "is_expiry": False})
    assert b["sessions"] == 1
    assert b["implied"]["n"] == 1
    assert b["after_big_move"]["up"]["n"] == 0  # no next day in the set
    assert b["today_context"]["n"] == 1 and b["today_context"]["enough"] is False
    assert "too few" in b["today_context"]["note"]


def test_rows_without_prev_close_are_skipped():
    b = compute_buyer_insights([_rec(MON, prev=None, close=24000.0, open_=24000.0)])
    assert b is None


def test_no_vix_excluded_from_implied_and_regimes():
    recs = [_rec(d, close=24200, vix=None) for d in _weekdays(5)]
    b = compute_buyer_insights(recs, today_ctx={"vix": None, "is_expiry": False})
    assert b["sessions"] == 5
    assert b["implied"]["n"] == 0
    assert "too few" in b["implied"]["verdict"].lower()
    assert all(g["n"] == 0 for g in b["vix_regimes"])
    assert not any(g["is_current"] for g in b["vix_regimes"])
    tc = b["today_context"]
    assert tc["regime"] is None and tc["n"] == 5 and "VIX unknown" in tc["label"]


def test_copy_never_says_pays_for_premium():
    b = compute_buyer_insights([_rec(d, close=24200) for d in _weekdays(25)])
    assert "pays for premium" not in b["tradable_note"]
    assert "moved enough to matter" in b["tradable_note"]


# ── implied move ────────────────────────────────────────────────────────

def test_implied_range_and_close_beat():
    prev, vix = 24000.0, 16.0
    imp = _implied(prev, vix)  # ~242 pts
    days = _weekdays(4)
    recs = [
        # range beats, close beats
        _rec(days[0], prev, open_=prev, close=prev + imp + 5, high=prev + imp + 10, low=prev - 5, vix=vix),
        # range beats, close does not
        _rec(days[1], prev, open_=prev, close=prev + 10, high=prev + imp, low=prev - 50, vix=vix),
        # neither
        _rec(days[2], prev, open_=prev, close=prev - 10, high=prev + 20, low=prev - 30, vix=vix),
        # no vix: excluded
        _rec(days[3], prev, close=prev + 500, high=prev + 600, low=prev - 10, vix=None),
    ]
    imp_ = compute_buyer_insights(recs)["implied"]
    assert imp_["n"] == 3
    assert imp_["range_beat_pct"] == round(2 / 3 * 100, 1)
    assert imp_["close_beat_pct"] == round(1 / 3 * 100, 1)
    assert imp_["avg_implied_pts"] == round(imp)
    assert isinstance(imp_["verdict"], str) and imp_["verdict"]


def test_implied_verdict_mentions_sample_when_enough():
    recs = [_rec(d, close=24050, high=24400, low=23900, vix=15) for d in _weekdays(25)]
    v = compute_buyer_insights(recs)["implied"]
    assert v["n"] == 25 and v["range_beat_pct"] == 100.0
    assert "25 sessions" in v["verdict"]


# ── VIX regimes ─────────────────────────────────────────────────────────

def test_vix_regime_boundaries():
    vixes = [11.99, 12.0, 14.99, 15.0, 19.99, 20.0, 35.0]
    recs = [_rec(d, close=24200, vix=v) for d, v in zip(_weekdays(len(vixes)), vixes)]
    regs = compute_buyer_insights(recs, today_ctx={"vix": 15.0})["vix_regimes"]
    assert [g["label"] for g in regs] == ["VIX < 12", "VIX 12–15", "VIX 15–20", "VIX ≥ 20"]
    assert [g["n"] for g in regs] == [1, 2, 2, 2]
    assert [g["is_current"] for g in regs] == [False, False, True, False]
    assert regs[0]["lo"] is None and regs[-1]["hi"] is None
    for g in regs:
        for k in ("tradable_pct", "avg_range", "range_beat_pct", "close_beat_pct"):
            assert k in g


def test_current_regime_at_exact_boundaries():
    recs = [_rec(d) for d in _weekdays(3)]
    for vix, label in ((12, "VIX 12–15"), (20, "VIX ≥ 20"), (11.9, "VIX < 12")):
        regs = compute_buyer_insights(recs, today_ctx={"vix": vix})["vix_regimes"]
        assert [g["label"] for g in regs if g["is_current"]] == [label]


# ── gap follow-through ──────────────────────────────────────────────────

def test_gap_up_continue_and_fill():
    p = 24000.0
    d = _weekdays(4)
    recs = [
        # gap up +0.5%, closes above open, never back to prev close → continued
        _rec(d[0], p, open_=p * 1.005, close=p * 1.01, high=p * 1.012, low=p * 1.003),
        # gap up, trades down through prev close → filled, closes below open
        _rec(d[1], p, open_=p * 1.005, close=p * 0.999, high=p * 1.006, low=p * 0.998),
        # gap up exactly at threshold (+0.3%) counts
        _rec(d[2], p, open_=p + 72, close=p + 96, high=p + 120, low=p + 24),
        # small gap (+0.1%) ignored
        _rec(d[3], p, open_=p * 1.001, close=p * 1.004, high=p * 1.005, low=p * 0.999),
    ]
    gf = compute_buyer_insights(recs)["gap_follow"]
    up = gf["up"]
    assert up["n"] == 3
    assert up["continued_pct"] == round(2 / 3 * 100, 1)
    assert up["filled_pct"] == round(1 / 3 * 100, 1)
    assert up["avg_gap_pts"] == round((120 + 120 + 72) / 3)
    assert gf["down"]["n"] == 0


def test_gap_down_continue_and_fill():
    p = 24000.0
    d = _weekdays(2)
    recs = [
        _rec(d[0], p, open_=p * 0.995, close=p * 0.99, high=p * 0.997, low=p * 0.989),   # continued
        _rec(d[1], p, open_=p * 0.995, close=p * 1.001, high=p * 1.002, low=p * 0.994),  # filled
    ]
    dn = compute_buyer_insights(recs)["gap_follow"]["down"]
    assert dn["n"] == 2
    assert dn["continued_pct"] == 50.0
    assert dn["filled_pct"] == 50.0
    assert dn["avg_gap_pts"] == 120  # absolute size


def test_gap_uses_record_prev_close_not_points():
    p = 24000.0
    r = _rec(MON, p, open_=p * 1.005, close=p * 1.006)
    r.points = 0  # stale/zero points must not change the gap
    b = compute_buyer_insights([r])
    assert b["gap_up_pct"] == 100.0 and b["gap_follow"]["up"]["n"] == 1


# ── after a big move ────────────────────────────────────────────────────

def test_next_day_after_big_move():
    d = _weekdays(6)
    p = 24000.0
    recs = [
        _rec(d[0], p, close=p * 1.012),                    # big up
        _rec(d[1], p * 1.012, close=p * 1.012 * 1.005),    # next: continues up
        _rec(d[2], p, close=p * 0.985),                    # big down
        _rec(d[3], p * 0.985, close=p * 0.985 * 1.006),    # next: reverses up
        _rec(d[4], p, close=p * 1.01),                     # big up (exactly 1%)
        _rec(d[5], p * 1.01, close=p * 1.01),              # next: flat
    ]
    abm = compute_buyer_insights(list(reversed(recs)))["after_big_move"]  # any order
    assert abm["up"]["n"] == 2
    assert abm["up"]["next_same_pct"] == 50.0
    assert abm["up"]["next_reverse_pct"] == 0.0
    assert abm["down"]["n"] == 1
    assert abm["down"]["next_reverse_pct"] == 100.0
    assert abm["down"]["next_same_pct"] == 0.0
    assert abm["up"]["next_range_ratio"] is not None


def test_big_move_on_last_day_has_no_next():
    d = _weekdays(2)
    recs = [_rec(d[0], close=24010), _rec(d[1], close=24000 * 1.02)]
    abm = compute_buyer_insights(recs)["after_big_move"]
    assert abm["up"]["n"] == 0 and abm["up"]["next_range_ratio"] is None


def test_next_range_ratio_vs_period_average():
    d = _weekdays(3)
    p = 24000.0
    recs = [
        _rec(d[0], p, close=p, high=p + 100, low=p - 100),            # range 200
        _rec(d[1], p, close=p * 1.02, high=p * 1.02 + 100, low=p - 100),  # big up
        _rec(d[2], p * 1.02, close=p * 1.02, high=p * 1.02 + 200, low=p * 1.02 - 200),  # range 400
    ]
    b = compute_buyer_insights(recs)
    ratio = b["after_big_move"]["up"]["next_range_ratio"]
    assert ratio == round(400 / b["avg_range"], 2)


# ── expiry from the record ──────────────────────────────────────────────

def test_expiry_comes_from_record_not_weekday():
    d = _weekdays(10)
    # Thursday flagged (old NIFTY era), Tuesday not — must be honoured as given
    recs = [_rec(x, close=24200, is_expiry=(x.weekday() == 3)) for x in d]
    b = compute_buyer_insights(recs, "NIFTY")
    assert b["expiry"]["sessions"] == 2 and b["non_expiry"]["sessions"] == 8
    flags = {w["name"]: w["is_expiry_day"] for w in b["by_weekday"]}
    assert flags["Thu"] and not flags["Tue"]
    assert b["expiry_label"] == "Expiry days (Thu)"


def test_no_expiry_rows_generic_label():
    b = compute_buyer_insights([_rec(d) for d in _weekdays(5)], "BANKNIFTY")
    assert b["expiry"]["sessions"] == 0
    assert b["expiry_label"] == "Expiry days"
    assert not any(w["is_expiry_day"] for w in b["by_weekday"])


# ── best / worst weekday significance ───────────────────────────────────

def _weeks(n_weeks, mon_close, thu_close, other_close=24100):
    recs = []
    for wk in range(n_weeks):
        base = MON + timedelta(days=7 * wk)
        for i in range(5):
            c = {0: mon_close, 3: thu_close}.get(i, other_close)
            recs.append(_rec(base + timedelta(days=i), close=c))
    return recs


def test_best_worst_suppressed_below_twenty_sessions():
    b = compute_buyer_insights(_weeks(19, mon_close=24300, thu_close=24000))
    assert b["best_day"] is None and b["worst_day"] is None
    assert not any(w["is_best"] or w["is_worst"] for w in b["by_weekday"])
    assert "No weekday clears that bar" in b["min_sessions_note"]


def test_best_worst_flagged_with_twenty_sessions_and_edge():
    b = compute_buyer_insights(_weeks(20, mon_close=24300, thu_close=24000))
    assert b["best_day"] == "Mon" and b["worst_day"] == "Thu"
    flags = {w["name"]: (w["is_best"], w["is_worst"]) for w in b["by_weekday"]}
    assert flags["Mon"] == (True, False) and flags["Thu"] == (False, True)
    assert "20" in b["min_sessions_note"]


def test_best_worst_need_five_point_edge():
    # Every weekday equally tradable → no edge even with plenty of sessions
    b = compute_buyer_insights(_weeks(25, mon_close=24300, thu_close=24300, other_close=24300))
    assert b["best_day"] is None and b["worst_day"] is None


# ── days like today ─────────────────────────────────────────────────────

def test_today_context_matches_regime_and_expiry():
    d = _weekdays(80)
    recs = []
    for i, x in enumerate(d):
        exp = i % 5 == 1
        vix = 13.0 if i % 2 == 0 else 17.0
        recs.append(_rec(x, close=24200, vix=vix, is_expiry=exp))
    want = [r for r in recs if 12 <= r.vix < 15 and not r.is_expiry]
    tc = compute_buyer_insights(recs, today_ctx={"vix": 14.2, "is_expiry": False,
                                                 "date": d[-1], "weekday": 2})["today_context"]
    assert tc["n"] == len(want) and tc["n"] >= 30
    assert tc["enough"] is True
    assert tc["label"] == "VIX 12–15 · non-expiry day"
    assert tc["tradable_pct"] == 100.0
    assert "not a forecast" in tc["note"]

    tc_exp = compute_buyer_insights(recs, today_ctx={"vix": 17.0, "is_expiry": True})["today_context"]
    assert tc_exp["n"] == sum(1 for r in recs if r.is_expiry and r.vix == 17.0)
    assert tc_exp["enough"] is False and "too few" in tc_exp["note"]


# ── weekday_story (history page weekday view) ──────────────────────────

def test_weekday_story_counts_and_previous_session_split():
    from marketdata.history_insights import weekday_story

    mondays = [MON + timedelta(weeks=i) for i in range(4)]
    rows = [_rec(mondays[0], close=24200),   # up
            _rec(mondays[1], close=23800),   # down
            _rec(mondays[2], close=24010),   # flat
            _rec(mondays[3], close=24300)]   # up
    prev = {mondays[0]: "PE", mondays[1]: "PE", mondays[2]: "CE", mondays[3]: "PE"}
    s = weekday_story(rows, prev, "Monday")
    assert (s["n"], s["up_n"], s["down_n"], s["flat_n"]) == (4, 2, 1, 1)
    assert s["after_down"]["n"] == 3 and s["after_down"]["up_pct"] == 66.7
    assert s["after_up"]["n"] == 1 and s["after_up"]["few"]
    assert s["biggest_down"]["date"] == mondays[1]
    assert [r["date"] for r in s["recent"]] == list(reversed(mondays))
    assert s["few"] and any("anecdotes" in l for l in s["lines"])


def test_weekday_story_empty():
    from marketdata.history_insights import weekday_story

    assert weekday_story([], {}, "Monday") is None
