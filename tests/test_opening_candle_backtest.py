"""Opening-range backtest (marketdata/opening_candle_backtest.py) — synthetic data only."""

import datetime as dt

import pytest

from marketdata import opening_candle_backtest as bt
from marketdata import opening_candles as oc

IST = oc.IST
MON = dt.date(2026, 9, 7)


def ts(day, h, m):
    return IST.localize(dt.datetime.combine(day, dt.time(h, m)))


def session(day, price=100.0, overrides=None, after=None):
    """375 flat bars; ``overrides`` {(h, m): (o, h, l, c)}; ``after`` [(h, m, price)]
    sets every bar from (h, m) on to a flat price (applied in order)."""
    rows = {}
    t = ts(day, 9, 15)
    for _ in range(oc.BARS_PER_SESSION):
        rows[t] = [t.isoformat(), price, price, price, price]
        t += dt.timedelta(minutes=1)
    for h, m, p in after or []:
        for k in rows:
            if k >= ts(day, h, m):
                rows[k] = [k.isoformat(), p, p, p, p]
    for (h, m), (o, hi, lo, c) in (overrides or {}).items():
        k = ts(day, h, m)
        rows[k] = [k.isoformat(), o, hi, lo, c]
    return oc.bars_by_session(list(rows.values()))[day]


def ctx(day, bars):
    c = bt._context(day, bars)
    c["or15_pctile"] = None
    return c


GREEN_OPEN = {(9, 15): (100, 101, 99, 100.5), (9, 29): (100.5, 101, 99.5, 100.8)}


def test_orb15_entry_is_next_open_after_first_15m_close_beyond():
    bars = session(MON, overrides=GREEN_OPEN, after=[(9, 50, 102)])
    plan = bt.RULES["ORB15"](bars, ctx(MON, bars))
    # 15-min candle 09:45–10:00 closes at 102 (> 101) → entry at the 10:00 open
    assert plan == (ts(MON, 10, 0), True, 99)


def test_orb15_mid_stop_and_aligned_filter():
    bars = session(MON, overrides=GREEN_OPEN, after=[(9, 50, 102)])
    assert bt.RULES["ORB15_MID"](bars, ctx(MON, bars))[2] == 100
    # 1M..15M all GREEN? 1M 100→100.5 GREEN, 3M/5M close 100 vs open 100 → DOJI → filtered out
    assert bt.RULES["ORB15_ALIGNED"](bars, ctx(MON, bars)) is None
    ov = {(9, 15): (100, 101, 99, 100.5), (9, 16): (100.5, 100.9, 100.4, 100.6),
          (9, 17): (100.6, 100.9, 100.5, 100.7), (9, 18): (100.7, 100.9, 100.6, 100.8),
          (9, 19): (100.8, 100.9, 100.7, 100.85)}
    bars = session(MON, after=[(9, 20, 100.9), (9, 50, 102)], overrides=ov)
    assert bt.RULES["ORB15_ALIGNED"](bars, ctx(MON, bars)) == (ts(MON, 10, 0), True, 99)


def test_rule_decision_ignores_bars_after_entry():
    a = session(MON, overrides=GREEN_OPEN, after=[(9, 50, 102)])
    b = session(MON, overrides=GREEN_OPEN, after=[(9, 50, 102), (10, 1, 90)])  # crash after entry
    assert bt.RULES["ORB15"](a, ctx(MON, a)) == bt.RULES["ORB15"](b, ctx(MON, b))


def test_no_trigger_after_last_entry_time():
    bars = session(MON, overrides=GREEN_OPEN, after=[(13, 40, 102)])
    assert bt.RULES["ORB15"](bars, ctx(MON, bars)) is None


def test_fade15_after_failed_break():
    # confirmed up-break on the 09:30–09:45 candle, back inside on 09:45–10:00
    bars = session(MON, overrides={**GREEN_OPEN, (9, 35): (100, 102.5, 100, 102)},
                   after=[(9, 36, 102), (9, 46, 100)])
    plan = bt.RULES["FADE15"](bars, ctx(MON, bars))
    assert plan == (ts(MON, 10, 0), False, 102.5)   # short, stop above the failed break


def test_drive15_direction_and_doji_skip():
    bars = session(MON, overrides=GREEN_OPEN)
    assert bt.RULES["DRIVE15"](bars, ctx(MON, bars)) == (ts(MON, 9, 30), True, 99)
    doji = session(MON, overrides={(9, 15): (100, 101, 99, 100)})
    assert bt.RULES["DRIVE15"](doji, ctx(MON, doji)) is None


def _days(n):
    d, out = MON, []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def test_run_trades_control_and_costs():
    days = _days(3)
    sessions = {d: session(d, overrides={(9, 15): (100, 101, 99, 100.5), (9, 29): (100.5, 101, 99.5, 100.8)},
                           after=[(9, 50, 103)]) for d in days}
    res = bt.run(sessions, rules={"ORB15": bt.RULES["ORB15"]}, index="NIFTY")
    tr = res["ORB15"]["trades"]
    assert len(tr) == 3 and all(t["dir"] == "CE" and t["risk_pts"] == 4 for t in tr)
    assert len(res["ORB15"]["control"]) == 3 * bt.CONTROL_SEEDS
    assert {c["risk_pts"] for c in res["ORB15"]["control"]} == {4}
    again = bt.run(sessions, rules={"ORB15": bt.RULES["ORB15"]}, index="NIFTY")
    assert [c["Rs"] for c in again["ORB15"]["control"]] == [c["Rs"] for c in res["ORB15"]["control"]]
    m = bt._metrics(tr, cost_pts=4.0)
    assert m["net_r"] == pytest.approx(m["gross_r"] - 1.0)   # 4 pts cost on 4 pts risk = 1R


def test_incomplete_sessions_are_skipped():
    full = session(MON, overrides=GREEN_OPEN, after=[(9, 50, 102)])
    gap = [b for b in full if b.t != ts(MON, 13, 0)]
    res = bt.run({MON: gap}, rules={"ORB15": bt.RULES["ORB15"]})
    assert res["ORB15"]["trades"] == []


def test_width_percentile_is_causal():
    days = _days(25)
    sessions = {d: session(d, overrides={(9, 15): (100, 100 + 1 + i * 0.1, 99, 100)}) for i, d in enumerate(days)}
    seen = {}

    def spy(bars, c):
        seen[bars[0].t.date()] = c["or15_pctile"]
        return None

    bt.run(sessions, rules={"SPY": spy})
    first = dict(seen)
    # making a FUTURE session huge must not change any earlier day's percentile
    sessions[days[-1]] = session(days[-1], overrides={(9, 15): (100, 150, 50, 100)})
    bt.run(sessions, rules={"SPY": spy})
    assert all(seen[d] == first[d] for d in days[:-1])
    assert first[days[19]] is None and first[days[20]] == 100.0   # needs 20 prior sessions


def test_verdict_rules():
    good = {"n": 200, "net_r": 0.1, "t_stat": 2.5}
    thirds = [{"excess_r": 0.1}] * 3
    split = {"in_sample": {"net_r": 0.1}, "out_of_sample": {"net_r": 0.05}}
    assert bt._verdict(good, 0, thirds, split).startswith("EDGE")
    assert bt._verdict(dict(good, t_stat=1.5), 0, thirds, split).startswith("WEAK")
    assert bt._verdict(dict(good, net_r=-0.1), 0, thirds, split).startswith("NO EDGE")
    assert bt._verdict({"n": 10}, 0, thirds, split) == "TOO FEW TRADES"
    bad_third = [{"excess_r": 0.1}, {"excess_r": -0.01}, {"excess_r": 0.1}]
    assert not bt._verdict(good, 0, bad_third, split).startswith("EDGE")


def test_expansion_table_buckets_and_split():
    days = _days(60)
    sessions = {}
    for i, d in enumerate(days):
        wide = i % 5 == 0   # 4 wide in any 20-day lookback → a wide day ranks at 80%
        ov = {(9, 15): (100, 104 if wide else 100.5, 96 if wide else 99.5, 100)}
        sessions[d] = session(d, overrides=ov, after=[(11, 0, 110 if wide else 100.6)])
    t = bt.expansion_table(sessions)
    assert set(t) == {"all", "in_sample", "out_of_sample"}
    by = {b["bucket"]: b for b in t["all"]}
    assert sum(b["n"] for b in t["all"]) == 40     # first 20 sessions only build the lookback
    assert by["wide ≥70%"]["median_ratio"] > by["narrow <30%"]["median_ratio"]


# ── page context uses the same width definition ────────────────────────────

def _rec(day, rng, o=100.0):
    return {"tf": "15M", "status": oc.VALID, "date": day, "range": rng, "o": o}


def test_width_context_narrow_and_wide_messages():
    days = _days(22)
    prev = [_rec(d, 10.0 + i) for i, d in enumerate(days[:20])]
    today = days[21]
    exp = [{"bucket": "narrow <30%", "median_ratio": 0.75, "expanded_pct": 31.2, "n": 337},
           {"bucket": "wide ≥70%", "median_ratio": 1.05, "expanded_pct": 55.0, "n": 380}]
    narrow = oc._width_context({"range": 5.0, "o": 100.0}, today, prev, exp)
    assert narrow and "QUIETER" in narrow[0]["text"] and "×0.75" in narrow[0]["text"]
    wide = oc._width_context({"range": 50.0, "o": 100.0}, today, prev, exp)
    assert wide and "wide" in wide[0]["text"] and "coin flip" in wide[0]["text"]
    assert oc._width_context({"range": 19.0, "o": 100.0}, today, prev, exp) == []
    assert oc._width_context({"range": 5.0, "o": 100.0}, today, prev[:10], exp) == []  # too little history
    # never compares a day with itself or later days
    same_day = prev + [_rec(today, 1.0)]
    assert oc._width_context({"range": 5.0, "o": 100.0}, today, same_day, exp)[0]["text"] == narrow[0]["text"]


def test_width_state_matches_context_buckets():
    days = _days(22)
    prev = [_rec(d, 10.0 + i) for i, d in enumerate(days[:20])]
    today = days[21]
    n = oc.width_state({"range": 5.0, "o": 100.0}, today, prev)
    assert n["state"] == "NARROW" and n["pct"] == 0 and n["n"] == 20 and n["median_prev"] == 20.0
    assert oc.width_state({"range": 50.0, "o": 100.0}, today, prev)["state"] == "WIDE"
    assert oc.width_state({"range": 19.0, "o": 100.0}, today, prev)["state"] == "NORMAL"
    assert oc.width_state({"range": 5.0, "o": 100.0}, today, prev[:10]) is None
    # later sessions never count
    assert oc.width_state({"range": 5.0, "o": 100.0}, today, prev + [_rec(today, 1.0)])["pct"] == 0
