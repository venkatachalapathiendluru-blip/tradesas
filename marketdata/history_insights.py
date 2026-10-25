"""Option-buyer statistics for the Session History page.

Pure functions over records that have already been through
``session_classification.apply_classification`` (so every record carries
``session_type``, ``pct_change``, ``range_pts``, ``day_range_pct``,
``gap_pts``, ``trend_quality``). Nothing here queries the database.

The questions an option buyer asks of history:
  * How often does a session move enough to matter?          (tradable %)
  * Did the day move as much as options were pricing?        (implied)
  * How big is a typical day, and in which VIX regime?       (range, vix_regimes)
  * Which weekday — and expiry day — stands out?             (by_weekday)
  * How are daily moves distributed?                         (distribution)
  * Do opening gaps run or fill?                             (gaps, gap_follow)
  * What happens the day after a big move?                   (after_big_move)
  * How did past days like today behave?                     (today_context)

"Tradable" (close beyond ±0.3%) only says the index moved enough to matter;
it does not mean a bought option paid for its premium. The VIX-implied move
(what options were pricing for the day) is the closer proxy for that.

Each record must also carry ``open/high/low/close``, ``prev_close`` (the
previous stored close, or None), ``vix`` (or None) and ``is_expiry`` (from
``expiry_calendar.historical_expiry_dates`` — era-aware, holiday-adjusted).
Rows missing vix/prev_close are left out of the stats that need them; every
rate carries its own sample size ``n``.
"""

import math
from statistics import median

# Current weekly-expiry weekday per index (Mon=0). Kept for importers; the
# insights themselves take is_expiry from each record (era-aware).
EXPIRY_WEEKDAY = {"NIFTY": 1, "SENSEX": 3, "BANKNIFTY": 1}
MONTHLY_ONLY = {"BANKNIFTY"}

WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri"]
WEEKDAY_SLUGS = ["monday", "tuesday", "wednesday", "thursday", "friday"]  # history ?filter= values

# Daily % change buckets (lower bound inclusive, upper exclusive).
BUCKETS = [
    ("≤ −1.5%", None, -1.5, "bear"),
    ("−1.5 to −1%", -1.5, -1.0, "bear"),
    ("−1 to −0.5%", -1.0, -0.5, "bear"),
    ("−0.5 to −0.3%", -0.5, -0.3, "bear"),
    ("Flat ±0.3%", -0.3, 0.3, "neut"),
    ("0.3 to 0.5%", 0.3, 0.5, "bull"),
    ("0.5 to 1%", 0.5, 1.0, "bull"),
    ("1 to 1.5%", 1.0, 1.5, "bull"),
    ("≥ 1.5%", 1.5, None, "bull"),
]

GAP_THRESHOLD_PCT = 0.3  # an open this far from the previous close counts as a gap
BIG_MOVE_PCT = 1.0       # a close-to-close move this large counts as a big day
TRADING_DAYS = 252

# Best/worst weekday is only flagged when the group is big enough and really
# differs from the period average — otherwise it is noise dressed as an edge.
WEEKDAY_MIN_SESSIONS = 20
WEEKDAY_MIN_EDGE_PTS = 5.0
TODAY_MIN_SESSIONS = 30
MIN_SAMPLE = 20

# India VIX regimes (lower bound inclusive, upper exclusive).
VIX_REGIMES = [
    ("VIX < 12", None, 12.0),
    ("VIX 12–15", 12.0, 15.0),
    ("VIX 15–20", 15.0, 20.0),
    ("VIX ≥ 20", 20.0, None),
]


def _pct(part, whole):
    return round(part / whole * 100, 1) if whole else 0.0


def _avg(values):
    return round(sum(values) / len(values)) if values else 0


def _is_last_weekday_of_month(d, weekday):
    from datetime import timedelta

    return d.weekday() == weekday and (d + timedelta(days=7)).month != d.month


def _bucket_for(pct):
    for label, lo, hi, tone in BUCKETS:
        if (lo is None or pct >= lo) and (hi is None or pct < hi):
            return label
    return BUCKETS[-1][0]


def _f(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _implied_move(r):
    """VIX-implied 1-day move in points, or None without vix/prev_close."""
    vix = _f(getattr(r, "vix", None))
    prev = _f(getattr(r, "prev_close", None))
    if not vix or vix <= 0 or not prev or prev <= 0:
        return None
    return prev * vix / 100 / math.sqrt(TRADING_DAYS)


def _beats(r):
    """(implied pts, range beat, close beat) or None when implied is unknown."""
    imp = _implied_move(r)
    if imp is None:
        return None
    h, lo, c = (_f(getattr(r, k, None)) for k in ("high", "low", "close"))
    if h is None or lo is None or c is None:
        return None
    return imp, (h - lo) >= imp, abs(c - float(r.prev_close)) >= imp


def _vix_regime(vix):
    v = _f(vix)
    if v is None or v <= 0:
        return None
    for label, lo, hi in VIX_REGIMES:
        if (lo is None or v >= lo) and (hi is None or v < hi):
            return label
    return VIX_REGIMES[-1][0]


def _is_tradable(r):
    return r.session_type in ("CE", "PE")


def _beat_stats(grp):
    beats = [b for b in (_beats(r) for r in grp) if b]
    m = len(beats)
    return {
        "beat_n": m,
        "range_beat_pct": _pct(sum(1 for b in beats if b[1]), m),
        "close_beat_pct": _pct(sum(1 for b in beats if b[2]), m),
        "avg_implied_pts": _avg([b[0] for b in beats]),
    }


def _implied_section(rows):
    st = _beat_stats(rows)
    m = st["beat_n"]
    with_vix = [r for r in rows if _beats(r)]
    out = {
        "n": m,
        "range_beat_pct": st["range_beat_pct"],
        "close_beat_pct": st["close_beat_pct"],
        "avg_implied_pts": st["avg_implied_pts"],
        "avg_range_pts": _avg([float(r.high) - float(r.low) for r in with_vix]),
    }
    if m < MIN_SAMPLE:
        out["verdict"] = (
            f"Only {m} sessions have VIX data here — too few to judge whether "
            "days moved as much as options were pricing."
        )
        return out
    rb, cb = out["range_beat_pct"], out["close_beat_pct"]
    parts = [
        f"The day's high–low range reached the VIX-implied move "
        f"(avg ±{out['avg_implied_pts']} pts) on {rb}% of {m} sessions; "
        f"the close finished that far from the previous close on {cb}%."
    ]
    if rb < 50:
        parts.append(
            "Ranges were often smaller than options were pricing — historically "
            "time decay worked against buyers more often than not."
        )
    if cb < 35:
        parts.append(
            "Big closes were rare: the intraday swing, not the close, is where "
            "moves showed up in this period."
        )
    elif cb >= 50:
        parts.append("Moves often held into the close in this period.")
    out["verdict"] = " ".join(parts)
    return out


def _vix_regimes(rows, current_label):
    out = []
    for label, lo, hi in VIX_REGIMES:
        grp = [r for r in rows if _vix_regime(getattr(r, "vix", None)) == label]
        g = len(grp)
        st = _beat_stats(grp)
        out.append({
            "label": label,
            "lo": lo,
            "hi": hi,
            "n": g,
            "tradable_pct": _pct(sum(1 for r in grp if _is_tradable(r)), g),
            "avg_range": _avg([float(r.range_pts or 0) for r in grp]),
            "range_beat_pct": st["range_beat_pct"],
            "close_beat_pct": st["close_beat_pct"],
            "beat_n": st["beat_n"],
            "avg_implied_pts": st["avg_implied_pts"],
            "is_current": current_label == label,
            "few": g < MIN_SAMPLE,
        })
    return out


def _gap_follow(rows):
    sides = {"up": [], "down": []}
    for r in rows:
        prev = _f(getattr(r, "prev_close", None))
        o = _f(getattr(r, "open", None))
        if not prev or o is None:
            continue
        gap = o - prev
        gp = round(gap / prev * 100, 2)  # same rounding as the displayed gap %
        if gp >= GAP_THRESHOLD_PCT:
            sides["up"].append((r, gap, prev))
        elif gp <= -GAP_THRESHOLD_PCT:
            sides["down"].append((r, gap, prev))
    out = {}
    for side, items in sides.items():
        g = len(items)
        if side == "up":
            cont = sum(1 for r, _, _ in items if float(r.close) > float(r.open))
            fill = sum(1 for r, _, p in items if float(r.low) <= p)
        else:
            cont = sum(1 for r, _, _ in items if float(r.close) < float(r.open))
            fill = sum(1 for r, _, p in items if float(r.high) >= p)
        d = {
            "n": g,
            "continued_pct": _pct(cont, g),
            "filled_pct": _pct(fill, g),
            "avg_gap_pts": _avg([abs(gap) for _, gap, _ in items]),
        }
        word = "gap-up" if side == "up" else "gap-down"
        if g < MIN_SAMPLE:
            d["note"] = f"Only {g} {word} opens — too few to read."
        elif d["filled_pct"] >= 50:
            d["note"] = (
                f"{d['filled_pct']}% of {word} opens came back to the previous "
                "close at some point — chasing the open was often met by a fill."
            )
        elif d["continued_pct"] >= 55:
            d["note"] = (
                f"{d['continued_pct']}% of {word} opens kept going from the open "
                "to the close in the gap's direction."
            )
        else:
            d["note"] = f"{word.capitalize()} opens showed no clear follow-through or fill tendency."
        out[side] = d
    return out


def _after_big_move(rows, avg_range):
    ordered = sorted(rows, key=lambda r: r.date)
    sides = {"up": [], "down": []}
    for cur, nxt in zip(ordered, ordered[1:]):
        pct = float(cur.pct_change)
        if pct >= BIG_MOVE_PCT:
            sides["up"].append(nxt)
        elif pct <= -BIG_MOVE_PCT:
            sides["down"].append(nxt)
    out = {}
    for side, nxts in sides.items():
        g = len(nxts)
        same_t, rev_t = ("CE", "PE") if side == "up" else ("PE", "CE")
        same = sum(1 for r in nxts if r.session_type == same_t)
        rev = sum(1 for r in nxts if r.session_type == rev_t)
        nr = [float(r.range_pts or 0) for r in nxts]
        ratio = round(sum(nr) / g / avg_range, 2) if g and avg_range else None
        d = {
            "n": g,
            "next_same_pct": _pct(same, g),
            "next_reverse_pct": _pct(rev, g),
            "next_flat_pct": _pct(g - same - rev, g),
            "next_range_ratio": ratio,
        }
        word = "≥1% up" if side == "up" else "≥1% down"
        if g < MIN_SAMPLE:
            d["note"] = f"Only {g} days after a {word} close — too few to read."
        else:
            size = (
                "wider than" if ratio and ratio >= 1.1
                else "narrower than" if ratio and ratio <= 0.9 else "about as wide as"
            )
            d["note"] = (
                f"After a {word} day the next session continued {d['next_same_pct']}%, "
                f"reversed {d['next_reverse_pct']}%, stayed flat {d['next_flat_pct']}% — "
                f"with a range {size} an average day."
            )
        out[side] = d
    return out


def _today_context(rows, today_ctx):
    if not today_ctx:
        return None
    is_exp = bool(today_ctx.get("is_expiry"))
    regime = _vix_regime(today_ctx.get("vix"))
    grp = [r for r in rows if bool(getattr(r, "is_expiry", False)) == is_exp]
    if regime:
        grp = [r for r in grp if _vix_regime(getattr(r, "vix", None)) == regime]
    g = len(grp)
    day = "expiry day" if is_exp else "non-expiry day"
    label = f"{regime} · {day}" if regime else f"{day} · VIX unknown"
    st = _beat_stats(grp)
    tradable_pct = _pct(sum(1 for r in grp if _is_tradable(r)), g)
    enough = g >= TODAY_MIN_SESSIONS
    if not enough:
        note = f"Only {g} past sessions like this ({label}) — too few cases to lean on."
    else:
        note = (
            f"In {g} past sessions like this ({label}), {tradable_pct}% moved enough "
            f"to matter and the range reached the VIX-implied move on "
            f"{st['range_beat_pct']}%. Historical context, not a forecast."
        )
    return {
        "label": label,
        "regime": regime,
        "is_expiry": is_exp,
        "n": g,
        "tradable_pct": tradable_pct,
        "range_beat_pct": st["range_beat_pct"],
        "beat_n": st["beat_n"],
        "enough": enough,
        "note": note,
    }


def compute_buyer_insights(records, index="NIFTY", today_ctx=None):
    """Return a dict of option-buyer statistics, or None when no usable rows.

    ``today_ctx`` (optional): {"vix", "date", "is_expiry", "weekday"} for the
    "days like today" card. Pure: no DB access, no clock reads.
    """
    rows = [
        r for r in records
        if getattr(r, "pct_change", None) is not None and r.date.weekday() < 5
    ]
    n = len(rows)
    if not n:
        return None

    def is_expiry(r):
        return bool(getattr(r, "is_expiry", False))

    ranges = [float(r.range_pts or 0) for r in rows]
    abs_pts = [abs(float(r.points or 0)) for r in rows]
    tradable = [r for r in rows if _is_tradable(r)]
    big_range = [r for r in rows if (r.day_range_pct or 0) >= 1.0]
    trend_days = [r for r in rows if (r.trend_quality or "").upper() == "TREND"]
    period_tradable = _pct(len(tradable), n)
    avg_range = _avg(ranges)

    # ── gaps (open vs the record's own previous close) ─────────────────
    gap_up = gap_dn = 0
    for r in rows:
        prev = _f(getattr(r, "prev_close", None))
        o = _f(getattr(r, "open", None))
        if not prev or o is None:
            continue
        gap_pct = round((o - prev) / prev * 100, 2)
        if gap_pct >= GAP_THRESHOLD_PCT:
            gap_up += 1
        elif gap_pct <= -GAP_THRESHOLD_PCT:
            gap_dn += 1

    # ── by weekday ─────────────────────────────────────────────────────
    by_wd = []
    for wd, name in enumerate(WEEKDAY_NAMES):
        grp = [r for r in rows if r.date.weekday() == wd]
        g = len(grp)
        ce = sum(1 for r in grp if r.session_type == "CE")
        pe = sum(1 for r in grp if r.session_type == "PE")
        by_wd.append({
            "name": name,
            "slug": WEEKDAY_SLUGS[wd],
            "sessions": g,
            "ce_pct": _pct(ce, g),
            "pe_pct": _pct(pe, g),
            "flat_pct": _pct(g - ce - pe, g),
            "tradable_pct": _pct(ce + pe, g),
            "avg_range": _avg([float(r.range_pts or 0) for r in grp]),
            "avg_move": _avg([abs(float(r.points or 0)) for r in grp]),
            "expiry_sessions": sum(1 for r in grp if is_expiry(r)),
            "is_expiry_day": False,
        })
    # The weekday that held most expiries in this period (eras differ).
    top_exp = max(by_wd, key=lambda w: w["expiry_sessions"])
    if top_exp["expiry_sessions"]:
        top_exp["is_expiry_day"] = True

    eligible = [w for w in by_wd if w["sessions"] >= WEEKDAY_MIN_SESSIONS]
    best = max(
        (w for w in eligible if w["tradable_pct"] - period_tradable >= WEEKDAY_MIN_EDGE_PTS),
        key=lambda w: (w["tradable_pct"], w["avg_range"]), default=None,
    )
    worst = min(
        (w for w in eligible if period_tradable - w["tradable_pct"] >= WEEKDAY_MIN_EDGE_PTS),
        key=lambda w: (w["tradable_pct"], w["avg_range"]), default=None,
    )
    max_range = max((w["avg_range"] for w in by_wd), default=0) or 1
    for w in by_wd:
        w["range_bar"] = round(w["avg_range"] / max_range * 100)
        w["edge_pts"] = round(w["tradable_pct"] - period_tradable, 1) if w["sessions"] else 0.0
        w["few"] = w["sessions"] < WEEKDAY_MIN_SESSIONS
        w["is_best"] = best is not None and w is best
        w["is_worst"] = worst is not None and w is worst

    # ── expiry vs non-expiry ────────────────────────────────────────────
    exp_rows = [r for r in rows if is_expiry(r)]
    non_rows = [r for r in rows if not is_expiry(r)]
    # Holiday rollbacks move a few expiries off the usual weekday, and long
    # periods span schedule changes — name the weekday only when it dominates.
    expiry_label = "Expiry days"
    if exp_rows:
        top_n = top_exp["expiry_sessions"]
        if top_n == len(exp_rows):
            expiry_label = f"Expiry days ({top_exp['name']})"
        elif top_n >= 0.8 * len(exp_rows):
            expiry_label = f"Expiry days (mostly {top_exp['name']})"

    def _grp(grp):
        g = len(grp)
        t = sum(1 for r in grp if _is_tradable(r))
        st = _beat_stats(grp)
        return {
            "sessions": g,
            "n": g,
            "tradable_pct": _pct(t, g),
            "avg_range": _avg([float(r.range_pts or 0) for r in grp]),
            "avg_move": _avg([abs(float(r.points or 0)) for r in grp]),
            "range_beat_pct": st["range_beat_pct"],
            "beat_n": st["beat_n"],
        }

    # ── distribution ───────────────────────────────────────────────────
    counts = {label: 0 for label, *_ in BUCKETS}
    for r in rows:
        counts[_bucket_for(float(r.pct_change))] += 1
    peak = max(counts.values()) or 1
    distribution = [
        {"label": label, "count": counts[label], "pct": _pct(counts[label], n),
         "bar": round(counts[label] / peak * 100), "tone": tone}
        for label, _lo, _hi, tone in BUCKETS
    ]

    current_regime = _vix_regime((today_ctx or {}).get("vix"))

    return {
        "sessions": n,
        "n": n,
        "tradable_pct": period_tradable,
        "flat_pct": _pct(n - len(tradable), n),
        "tradable_note": (
            "Tradable = closed more than ±0.3% from the previous close — the index "
            "moved enough to matter. It does not mean a bought option paid for its "
            "premium; the VIX-implied move check is the closer proxy for that."
        ),
        "avg_range": avg_range,
        "median_range": round(median(ranges)) if ranges else 0,
        "avg_move": _avg(abs_pts),
        "big_range_pct": _pct(len(big_range), n),
        "trend_pct": _pct(len(trend_days), n),
        "gap_up_pct": _pct(gap_up, n),
        "gap_dn_pct": _pct(gap_dn, n),
        "gap_pct": _pct(gap_up + gap_dn, n),
        "by_weekday": by_wd,
        "best_day": best["name"] if best else None,
        "worst_day": worst["name"] if worst else None,
        "min_sessions_note": (
            f"A weekday is flagged best/worst only with ≥{WEEKDAY_MIN_SESSIONS} sessions "
            f"and a tradable rate ≥{WEEKDAY_MIN_EDGE_PTS:g} points from the period "
            f"average ({period_tradable}%)."
            + ("" if (best or worst) else " No weekday clears that bar here.")
        ),
        "expiry_label": expiry_label,
        "expiry": _grp(exp_rows),
        "non_expiry": _grp(non_rows),
        "distribution": distribution,
        "implied": _implied_section(rows),
        "vix_regimes": _vix_regimes(rows, current_regime),
        "gap_follow": _gap_follow(rows),
        "after_big_move": _after_big_move(rows, avg_range),
        "today_context": _today_context(rows, today_ctx),
    }


def weekday_story(rows, prev_type_by_date, day_name, recent_n=8):
    """What happened on one weekday in the period — the card shown when the
    history page is filtered to a weekday (e.g. every Monday of the last year).

    ``rows``: that weekday's completed sessions (same shape as
    compute_buyer_insights). ``prev_type_by_date``: date -> session_type
    ("CE"/"PE"/other) of the PREVIOUS trading session, so "after a down Friday
    Monday fell x%" uses the real prior session, holidays included.
    Pure: no DB access, no clock reads. None when there are no usable rows.
    """
    rows = sorted((r for r in rows if getattr(r, "pct_change", None) is not None),
                  key=lambda r: r.date)
    n = len(rows)
    if not n:
        return None
    up = [r for r in rows if r.session_type == "CE"]
    down = [r for r in rows if r.session_type == "PE"]

    def _gap_pct(r):
        prev = _f(getattr(r, "prev_close", None))
        return (float(r.gap_pts) / prev * 100) if prev and r.gap_pts is not None else None

    gaps = [g for g in (_gap_pct(r) for r in rows) if g is not None]
    gap_up = [g for g in gaps if g >= GAP_THRESHOLD_PCT]
    gap_down = [g for g in gaps if g <= -GAP_THRESHOLD_PCT]

    def _after(kind):
        grp = [r for r in rows if prev_type_by_date.get(r.date) == kind]
        g = len(grp)
        return {
            "n": g,
            "up_pct": _pct(sum(1 for r in grp if r.session_type == "CE"), g),
            "down_pct": _pct(sum(1 for r in grp if r.session_type == "PE"), g),
            "few": g < MIN_SAMPLE,
        }

    beat = _beat_stats(rows)
    expiry = [r for r in rows if getattr(r, "is_expiry", False)]
    big_up = max(rows, key=lambda r: r.pct_change)
    big_down = min(rows, key=lambda r: r.pct_change)
    after_up, after_down = _after("CE"), _after("PE")

    up_pct, down_pct = _pct(len(up), n), _pct(len(down), n)
    lines = [f"{day_name}s closed up on {up_pct}% and down on {down_pct}% of {n} sessions"
             f" (flat {round(100 - up_pct - down_pct, 1)}%)."]
    if beat["beat_n"]:
        lines.append(f"The day's range reached the VIX-implied move on {beat['range_beat_pct']}% of them"
                     f" — the rough bar a bought ATM option needs to clear.")
    for label, a in (("an up", after_up), ("a down", after_down)):
        if a["n"] and not a["few"]:
            lines.append(f"After {label} previous session, {day_name} rose {a['up_pct']}% / fell"
                         f" {a['down_pct']}% of the time (n={a['n']}).")
    if n < MIN_SAMPLE:
        lines.append(f"Only {n} sessions — treat these figures as anecdotes, not odds.")

    return {
        "day": day_name,
        "n": n,
        "few": n < MIN_SAMPLE,
        "up_n": len(up), "down_n": len(down), "flat_n": n - len(up) - len(down),
        "up_pct": up_pct, "down_pct": down_pct,
        "flat_pct": round(100 - up_pct - down_pct, 1),
        "avg_range": _avg([float(r.range_pts or 0) for r in rows]),
        "median_range": round(median([float(r.range_pts or 0) for r in rows])),
        "avg_move": _avg([abs(float(r.points or 0)) for r in rows]),
        "avg_up_pct": round(sum(r.pct_change for r in up) / len(up), 2) if up else 0,
        "avg_down_pct": round(sum(r.pct_change for r in down) / len(down), 2) if down else 0,
        "gap_up_pct": _pct(len(gap_up), len(gaps)),
        "gap_down_pct": _pct(len(gap_down), len(gaps)),
        "range_beat_pct": beat["range_beat_pct"],
        "close_beat_pct": beat["close_beat_pct"],
        "beat_n": beat["beat_n"],
        "expiry_n": len(expiry),
        "after_up": after_up,
        "after_down": after_down,
        "biggest_up": {"date": big_up.date, "pct": round(big_up.pct_change, 2)},
        "biggest_down": {"date": big_down.date, "pct": round(big_down.pct_change, 2)},
        "recent": [
            {"date": r.date, "pct": round(r.pct_change, 2), "range": round(float(r.range_pts or 0)),
             "type": r.session_type if r.session_type in ("CE", "PE") else "FLAT",
             "expiry": bool(getattr(r, "is_expiry", False))}
            for r in reversed(rows[-recent_n:])
        ],
        "lines": lines,
    }
