"""Option-buyer statistics for the Session History page.

Pure functions over records that have already been through
``session_classification.apply_classification`` (so every record carries
``session_type``, ``pct_change``, ``range_pts``, ``day_range_pct``,
``gap_pts``, ``trend_quality``). Nothing here queries the database.

The questions an option buyer asks of history:
  * How often does a session move enough to pay for premium?  (tradable %)
  * How big is a typical day?                                  (range, |move|)
  * Which weekday — and expiry day — gives the best odds?      (by_weekday)
  * How are daily moves distributed?                           (distribution)
  * How often does the day open with a gap?                    (gaps)
"""

from statistics import median

# Weekly-expiry weekday per index (Mon=0). SEBI Oct-2024: NIFTY weekly Tue,
# SENSEX weekly Thu, BANKNIFTY monthly only (last Tuesday).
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


def compute_buyer_insights(records, index="NIFTY"):
    """Return a dict of option-buyer statistics, or None when no usable rows."""
    rows = [
        r for r in records
        if getattr(r, "pct_change", None) is not None and r.date.weekday() < 5
    ]
    n = len(rows)
    if not n:
        return None

    exp_wd = EXPIRY_WEEKDAY.get(index, 1)
    monthly = index in MONTHLY_ONLY

    def is_expiry(d):
        return _is_last_weekday_of_month(d, exp_wd) if monthly else d.weekday() == exp_wd

    ranges = [float(r.range_pts or 0) for r in rows]
    abs_pts = [abs(float(r.points or 0)) for r in rows]
    tradable = [r for r in rows if r.session_type in ("CE", "PE")]
    big_range = [r for r in rows if (r.day_range_pct or 0) >= 1.0]
    trend_days = [r for r in rows if (r.trend_quality or "").upper() == "TREND"]

    # ── gaps ────────────────────────────────────────────────────────────
    gap_up = gap_dn = 0
    for r in rows:
        prev_close = float(r.close) - float(r.points or 0)
        if not prev_close or r.gap_pts is None:
            continue
        gap_pct = float(r.gap_pts) / prev_close * 100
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
            "is_expiry_day": (wd == exp_wd),
        })
    scored = [w for w in by_wd if w["sessions"] >= 5]
    best = max(scored, key=lambda w: (w["tradable_pct"], w["avg_range"]), default=None)
    worst = min(scored, key=lambda w: (w["tradable_pct"], w["avg_range"]), default=None)
    max_range = max((w["avg_range"] for w in by_wd), default=0) or 1
    for w in by_wd:
        w["range_bar"] = round(w["avg_range"] / max_range * 100)
        w["is_best"] = best is not None and w is best
        w["is_worst"] = worst is not None and w is worst and worst is not best

    # ── expiry vs non-expiry ────────────────────────────────────────────
    exp_rows = [r for r in rows if is_expiry(r.date)]
    non_rows = [r for r in rows if not is_expiry(r.date)]

    def _grp(grp):
        g = len(grp)
        t = sum(1 for r in grp if r.session_type in ("CE", "PE"))
        return {
            "sessions": g,
            "tradable_pct": _pct(t, g),
            "avg_range": _avg([float(r.range_pts or 0) for r in grp]),
            "avg_move": _avg([abs(float(r.points or 0)) for r in grp]),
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

    return {
        "sessions": n,
        "tradable_pct": _pct(len(tradable), n),
        "flat_pct": _pct(n - len(tradable), n),
        "avg_range": _avg(ranges),
        "median_range": round(median(ranges)) if ranges else 0,
        "avg_move": _avg(abs_pts),
        "big_range_pct": _pct(len(big_range), n),
        "trend_pct": _pct(len(trend_days), n),
        "gap_up_pct": _pct(gap_up, n),
        "gap_dn_pct": _pct(gap_dn, n),
        "gap_pct": _pct(gap_up + gap_dn, n),
        "by_weekday": by_wd,
        "best_day": best["name"] if best else None,
        "worst_day": worst["name"] if worst and worst is not best else None,
        "expiry_label": ("Monthly expiry (last " if monthly else "Weekly expiry (")
                        + WEEKDAY_NAMES[exp_wd] + ")",
        "expiry": _grp(exp_rows),
        "non_expiry": _grp(non_rows),
        "distribution": distribution,
    }
