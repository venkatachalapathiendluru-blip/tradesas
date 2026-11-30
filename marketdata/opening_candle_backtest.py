"""Backtest of opening-candle (opening-range) rules on index 1-minute bars.

Research only — nothing here feeds signals, AutoTrade or risk controls.

Reuses the causal harness in ``price_action_backtest``: ``simulate`` walks
1-minute bars (stop wins a same-minute tie, half off at T1 = 1R with the stop
moved to entry, rest at T2 = 2R or breakeven, flat by 15:15) and ``by_thirds``
/ ``stats`` report per calendar third.

The rules below were fixed BEFORE the first run and are not tuned on the
results. Each is judged against:
  * a CONTROL — same day, same entry minute, same stop distance, random
    direction (averaged over CONTROL_SEEDS seeds). A rule only shows skill if
    choosing the direction beats a coin flip with identical geometry;
  * calendar thirds and a chronological 60/40 in-sample / out-of-sample split;
  * costs in index points per trade (COST_PTS), converted to R per trade.

Results are in index points / R of the UNDERLYING. An option buyer also pays
theta and IV changes, which this does not model.
"""

from __future__ import annotations

import datetime as dt
import math
import random
import statistics as st
from typing import Callable, Dict, List, Optional, Sequence

from marketdata import opening_candles as oc
from marketdata.price_action_backtest import simulate

LAST_TRIGGER = dt.time(13, 30)
FADE_WINDOW_MIN = 30
CONTROL_SEEDS = 20
IS_FRACTION = 0.6
# Round-trip cost per trade in INDEX points: ~2 premium points (spread +
# slippage + charges) on an ATM option at delta ~0.5, scaled by index level.
COST_PTS = {"NIFTY": 4.0, "BANKNIFTY": 10.0, "SENSEX": 13.0}


def _entry_index(day_bars: Sequence[oc.Bar], t: dt.datetime) -> Optional[int]:
    """Position of the 1-minute bar starting at ``t`` (the entry bar)."""
    for k, b in enumerate(day_bars):
        if b.t == t:
            return k
    return None


def _first_close_break(day_bars, rec, minutes):
    """First same-timeframe candle after the opening candle that closes beyond
    its range → (candle, "UP"/"DOWN", index in tf list, tf list) or None."""
    after = [b for b in day_bars if b.t >= rec["end"]]
    tfc = oc._tf_candles(after, minutes)
    for i, b in enumerate(tfc):
        if b.c > rec["h"]:
            return b, "UP", i, tfc
        if b.c < rec["l"]:
            return b, "DOWN", i, tfc
    return None


# ── rules: each returns None or (entry_time, long, stop) ───────────────────

def _orb(minutes: int, stop_mode: str = "opposite", aligned: bool = False) -> Callable:
    def rule(day_bars, ctx):
        rec = ctx[minutes]
        if rec["status"] != oc.VALID or rec["range"] <= 0:
            return None
        hit = _first_close_break(day_bars, rec, minutes)
        if not hit:
            return None
        cndl, side, _i, _tfc = hit
        entry_t = cndl.t + dt.timedelta(minutes=minutes)
        if entry_t.time() > LAST_TRIGGER:
            return None
        long = side == "UP"
        if aligned:
            cols = {ctx[m]["color"] for m in (1, 3, 5, 15)}
            if cols != ({"GREEN"} if long else {"RED"}):
                return None
        if stop_mode == "mid":
            stop = (rec["h"] + rec["l"]) / 2
        else:
            stop = rec["l"] if long else rec["h"]
        return entry_t, long, stop
    return rule


def _fade15(day_bars, ctx):
    rec = ctx[15]
    if rec["status"] != oc.VALID or rec["range"] <= 0:
        return None
    hit = _first_close_break(day_bars, rec, 15)
    if not hit:
        return None
    _c, side, i, tfc = hit
    conf_end = tfc[i].t + dt.timedelta(minutes=15)
    until = conf_end + dt.timedelta(minutes=FADE_WINDOW_MIN)
    for j in range(i + 1, len(tfc)):
        b = tfc[j]
        b_end = b.t + dt.timedelta(minutes=15)
        if b_end > until:
            return None
        if rec["l"] <= b.c <= rec["h"]:
            if b_end.time() > LAST_TRIGGER:
                return None
            seg = tfc[i: j + 1]
            long = side == "DOWN"   # fade: failed down-break → long
            stop = min(x.l for x in seg) if long else max(x.h for x in seg)
            return b_end, long, stop
    return None


def _drive15(day_bars, ctx):
    rec = ctx[15]
    if rec["status"] != oc.VALID or rec["color"] == "DOJI":
        return None
    long = rec["color"] == "GREEN"
    return rec["end"], long, (rec["l"] if long else rec["h"])


def _orb15_by_width(lo: Optional[float], hi: Optional[float]) -> Callable:
    """ORB15 only when today's 15M range percentile (vs the previous
    TRAILING_DAYS sessions — causal) is in [lo, hi)."""
    base = _orb(15)

    def rule(day_bars, ctx):
        p = ctx.get("or15_pctile")
        if p is None or (lo is not None and p < lo) or (hi is not None and p >= hi):
            return None
        return base(day_bars, ctx)
    return rule


TRAILING_DAYS = 20

RULES: Dict[str, Callable] = {
    "ORB5": _orb(5),
    "ORB15": _orb(15),
    "ORB15_ALIGNED": _orb(15, aligned=True),
    "ORB15_MID": _orb(15, stop_mode="mid"),
    "FADE15": _fade15,
    "DRIVE15": _drive15,
}
# Round 2 (added after round 1 found no edge): Crabel's narrow-range idea,
# with fixed cut-offs. More tests → higher false-positive risk; same bar.
ROUND2_RULES: Dict[str, Callable] = {
    "ORB15_NARROW": _orb15_by_width(None, 30),
    "ORB15_WIDE": _orb15_by_width(70, None),
}
# Round 3 (2026-10-20): accumulation → manipulation → distribution ("AMD",
# smart-money liquidity sweep). Fixed before the first run, same bar.
AMD_RANGE_END = dt.time(10, 15)
SWEEP_RECLAIM_MIN = 30


def _sweep_reclaim(levels: Callable) -> Callable:
    """Manipulation → distribution: the first 5-min candle that trades
    through a level (the sweep) must close back inside within
    SWEEP_RECLAIM_MIN; then trade the other way, stop beyond the sweep's
    extreme. A sweep that does not reclaim is an accepted break — no trade."""
    def rule(day_bars, ctx):
        lv = levels(day_bars, ctx)
        if not lv:
            return None
        hi, lo, start = lv
        tfc = oc._tf_candles([b for b in day_bars if b.t >= start], 5)
        for i, b in enumerate(tfc):
            if (b.t + dt.timedelta(minutes=5)).time() > LAST_TRIGGER:
                return None
            up, down = b.h > hi, b.l < lo
            if not (up or down):
                continue
            if up and down:
                return None
            sweep_end = b.t + dt.timedelta(minutes=5)
            ext = b.h if up else b.l
            for c in tfc[i:]:
                c_end = c.t + dt.timedelta(minutes=5)
                if c_end - sweep_end > dt.timedelta(minutes=SWEEP_RECLAIM_MIN) or c_end.time() > LAST_TRIGGER:
                    return None
                ext = max(ext, c.h) if up else min(ext, c.l)
                if (up and c.c < hi) or (down and c.c > lo):
                    return c_end, down, ext
            return None
        return None
    return rule


def _opening_hour(day_bars, ctx):
    """Accumulation = 09:15–10:15 range; sweeps counted from 10:15."""
    acc = [b for b in day_bars if b.t.time() < AMD_RANGE_END]
    if len(acc) < 30:
        return None
    return max(b.h for b in acc), min(b.l for b in acc), acc[0].t.replace(
        hour=AMD_RANGE_END.hour, minute=AMD_RANGE_END.minute)


def _prev_day(day_bars, ctx):
    """Liquidity pools = previous session high/low; the day must open inside."""
    prev = ctx.get("prev_hl")
    if not prev or not day_bars:
        return None
    hi, lo = prev
    if not lo < day_bars[0].o < hi:
        return None
    return hi, lo, day_bars[0].t


ROUND3_RULES: Dict[str, Callable] = {
    "AMD_OPEN_HOUR": _sweep_reclaim(_opening_hour),
    "AMD_PREV_DAY": _sweep_reclaim(_prev_day),
}
DESCRIPTIONS = {
    "ORB5": "First 5-min close beyond the 5M opening range; stop at the other side.",
    "ORB15": "First 15-min close beyond the 15M opening range; stop at the other side.",
    "ORB15_ALIGNED": "ORB15, only when 1M/3M/5M/15M candles share one colour and the break agrees.",
    "ORB15_MID": "ORB15 with the stop at the opening-range midpoint.",
    "FADE15": "A confirmed 15M break that closes back inside within 30 min, traded the other way; stop beyond the failed break.",
    "DRIVE15": "At 09:30 go with the 15M candle's colour; stop at the other end of the candle.",
    "ORB15_NARROW": "ORB15 only when the 15M range is in the bottom 30% of the previous 20 sessions.",
    "ORB15_WIDE": "ORB15 only when the 15M range is in the top 30% of the previous 20 sessions.",
    "AMD_OPEN_HOUR": "After 10:15, price sweeps the 09:15–10:15 range and closes back inside within 30 min; trade back the other way, stop beyond the sweep.",
    "AMD_PREV_DAY": "Price sweeps the previous day's high/low and closes back inside within 30 min; trade back the other way, stop beyond the sweep.",
}


# ── engine ──────────────────────────────────────────────────────────────────

def _context(day, day_bars):
    return {m: oc.build_opening_candle(day, day_bars, tf, m) for tf, m in oc.TIMEFRAMES}


def run(sessions: Dict[dt.date, List[oc.Bar]], rules: Optional[Dict[str, Callable]] = None,
        index: str = "NIFTY") -> Dict[str, Dict[str, List[Dict]]]:
    """{rule: {"trades": [...], "control": [...]}} over complete sessions only."""
    rules = rules or RULES
    out = {name: {"trades": [], "control": []} for name in rules}
    trail: List[float] = []   # previous sessions' 15M range, % of open
    prev_hl = None            # previous complete session's (high, low)
    for day in sorted(sessions):
        bars = sessions[day]
        if not oc.session_complete(day, bars):
            continue
        ctx = _context(day, bars)
        ctx["prev_hl"] = prev_hl
        prev_hl = (max(b.h for b in bars), min(b.l for b in bars))
        r15 = ctx[15]
        w = r15["range"] / r15["o"] * 100 if r15["status"] == oc.VALID else None
        ctx["or15_pctile"] = (sum(x < w for x in trail) / len(trail) * 100
                              if w is not None and len(trail) >= TRAILING_DAYS else None)
        if w is not None:
            trail = (trail + [w])[-TRAILING_DAYS:]
        for name, rule in rules.items():
            plan = rule(bars, ctx)
            if not plan:
                continue
            entry_t, long, stop = plan
            k0 = _entry_index(bars, entry_t)
            if k0 is None:
                continue
            entry = bars[k0].o
            risk = (entry - stop) if long else (stop - entry)
            if risk <= 0:
                continue  # price already through the stop at entry
            res = simulate(bars, k0, long, entry, stop, risk)
            out[name]["trades"].append({"idx": index, "date": day, "time": entry_t.time(),
                                        "dir": "CE" if long else "PE", "risk_pts": round(risk, 2), **res})
            # control: same minute + same stop distance, random side
            for seed in range(CONTROL_SEEDS):
                rl = random.Random(f"{index}{day}{name}{seed}").random() < 0.5
                cstop = entry - risk if rl else entry + risk
                c = simulate(bars, k0, rl, entry, cstop, risk)
                out[name]["control"].append({"date": day, "seed": seed, "risk_pts": round(risk, 2), **c})
    return out


def _metrics(rows: Sequence[Dict], cost_pts: float) -> Dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    gross = [r["Rs"] for r in rows]
    net = [r["Rs"] - cost_pts / r["risk_pts"] for r in rows]
    pts = [r["Rs"] * r["risk_pts"] - cost_pts for r in rows]
    wins = sum(x > 0 for x in net)
    gain, loss = sum(x for x in net if x > 0), -sum(x for x in net if x < 0)
    eq = peak = dd = 0.0
    for x in net:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    sd = st.pstdev(net) if n > 1 else 0.0
    return {
        "n": n,
        "win_pct": round(wins / n * 100, 1),
        "gross_r": round(st.mean(gross), 3),
        "net_r": round(st.mean(net), 3),
        "net_pts": round(st.mean(pts), 1),
        "pf": round(gain / loss, 2) if loss else None,
        "max_dd_r": round(dd, 1),
        "t_stat": round(st.mean(net) / (sd / math.sqrt(n)), 2) if sd else None,
        "stop_pct": round(sum(r["out"] == "STOP" for r in rows) / n * 100, 1),
        "avg_risk_pts": round(st.mean(r["risk_pts"] for r in rows), 1),
    }


def summarize(result: Dict[str, Dict[str, List[Dict]]], index: str = "NIFTY") -> Dict[str, Dict]:
    cost = COST_PTS.get(index, 4.0)
    out = {}
    for name, rr in result.items():
        tr, ctl = rr["trades"], rr["control"]
        days = sorted({r["date"] for r in tr})
        full = _metrics(tr, cost)
        ctl_gross = round(st.mean(r["Rs"] for r in ctl), 3) if ctl else None
        thirds, split = [], {}
        if len(days) >= 9:
            cuts = [days[len(days) // 3], days[2 * len(days) // 3]]
            spans = [(days[0], cuts[0]), (cuts[0], cuts[1]), (cuts[1], dt.date.max)]
            for a, b in spans:
                t = [r for r in tr if a <= r["date"] < b]
                c = [r for r in ctl if a <= r["date"] < b]
                m = _metrics(t, cost)
                cg = st.mean(r["Rs"] for r in c) if c else None
                thirds.append({"from": a, "to": min(b, days[-1]), **m,
                               "excess_r": round(m["gross_r"] - cg, 3) if m["n"] and cg is not None else None})
            cut = days[int(len(days) * IS_FRACTION)]
            for label, sel in (("in_sample", lambda d: d < cut), ("out_of_sample", lambda d: d >= cut)):
                t = [r for r in tr if sel(r["date"])]
                c = [r for r in ctl if sel(r["date"])]
                m = _metrics(t, cost)
                cg = st.mean(r["Rs"] for r in c) if c else None
                split[label] = {**m, "excess_r": round(m["gross_r"] - cg, 3) if m["n"] and cg is not None else None,
                                "from": min((r["date"] for r in t), default=None),
                                "to": max((r["date"] for r in t), default=None)}
        verdict = _verdict(full, ctl_gross, thirds, split)
        out[name] = {"desc": DESCRIPTIONS.get(name, ""), "full": full, "control_gross_r": ctl_gross,
                     "excess_r": round(full["gross_r"] - ctl_gross, 3) if full.get("n") and ctl_gross is not None else None,
                     "thirds": thirds, "split": split, "verdict": verdict}
    return out


def _verdict(full, ctl_gross, thirds, split) -> str:
    """Pre-registered bar: net edge in BOTH in- and out-of-sample, beats the
    random-direction control in EVERY third, and full-sample net t ≥ 2."""
    if not full.get("n") or full["n"] < 60:
        return "TOO FEW TRADES"
    ok_split = all(split.get(k, {}).get("net_r", -1) > 0 for k in ("in_sample", "out_of_sample"))
    ok_thirds = bool(thirds) and all((t.get("excess_r") or -1) > 0 for t in thirds)
    ok_t = (full.get("t_stat") or 0) >= 2
    if full["net_r"] > 0 and ok_split and ok_thirds and ok_t:
        return "EDGE (passes all checks)"
    if full["net_r"] > 0 and (ok_split or ok_thirds):
        return "WEAK / INCONSISTENT"
    return "NO EDGE after costs"


def expansion_table(sessions: Dict[dt.date, List[oc.Bar]]) -> Dict:
    """Non-directional: does the 15M opening-range width (percentile vs the
    previous TRAILING_DAYS sessions) foretell the REST-OF-DAY range
    (09:30–15:29 high–low) relative to its own trailing average? Split in/out
    of sample by date so a pattern has to hold in both halves."""
    rows, trail_w, trail_rest = [], [], []
    for day in sorted(sessions):
        bars = sessions[day]
        if not oc.session_complete(day, bars):
            continue
        r15 = oc.build_opening_candle(day, bars, "15M", 15)
        if r15["status"] != oc.VALID:
            continue
        w = r15["range"] / r15["o"] * 100
        after = [b for b in bars if b.t >= r15["end"]]
        rest_pts = max(b.h for b in after) - min(b.l for b in after)
        rest = rest_pts / r15["c"] * 100
        if len(trail_w) >= TRAILING_DAYS:
            pct = sum(x < w for x in trail_w) / len(trail_w) * 100
            rows.append({"date": day, "pct": pct, "ratio": rest / (sum(trail_rest) / len(trail_rest)),
                         "rest_pts": rest_pts, "or_pts": r15["range"]})
        trail_w = (trail_w + [w])[-TRAILING_DAYS:]
        trail_rest = (trail_rest + [rest])[-TRAILING_DAYS:]
    if not rows:
        return {}
    cut = rows[int(len(rows) * IS_FRACTION)]["date"]
    buckets = [("narrow <30%", 0, 30), ("middle", 30, 70), ("wide ≥70%", 70, 101)]
    out = {}
    for label, sel in (("all", lambda d: True), ("in_sample", lambda d: d < cut), ("out_of_sample", lambda d: d >= cut)):
        part = [r for r in rows if sel(r["date"])]
        out[label] = []
        for name, lo, hi in buckets:
            grp = [r for r in part if lo <= r["pct"] < hi]
            g = [r["ratio"] for r in grp]
            out[label].append({"bucket": name, "n": len(g),
                               "median_ratio": round(st.median(g), 2) if g else None,
                               "expanded_pct": round(sum(x > 1 for x in g) / len(g) * 100, 1) if g else None,
                               "median_rest_pts": round(st.median(r["rest_pts"] for r in grp)) if grp else None,
                               "median_or_pts": round(st.median(r["or_pts"] for r in grp)) if grp else None})
    return out


CACHE_KEY = "opening_candle_backtest:v1:{index}"


def stored_summary(index: str) -> Optional[Dict]:
    """Latest stored backtest summary for ``index`` (written by the
    ``opening_candle_backtest`` management command), or None."""
    from django.core.cache import cache

    return cache.get(CACHE_KEY.format(index=index.upper()))


def load_sessions(path: str) -> Dict[dt.date, List[oc.Bar]]:
    import json

    with open(path) as fh:
        return oc.bars_by_session(json.load(fh))
