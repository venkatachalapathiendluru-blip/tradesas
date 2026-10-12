"""Maximum stop-loss distance for intraday option buys.

Evidence (2026-10-11, 39 unique paper trades 30 Sep–9 Oct): winners never sat
deeper than −9.2 % below entry before working; losers went to a median −13 %.
Stops were placed 15 % (median) to 22–30 % (VOLPROFILE / NEWS) away. Replaying
the same trades with the stop capped at 10–12 % raised the average trade from
+4.7 % to +5.0–5.4 % without cutting a single winner. 12 % keeps a margin over
the deepest winner dip. NIGHTPLAN holds overnight through the gap and is exempt.
"""
from __future__ import annotations

MAX_INTRADAY_SL_PCT = 12.0
EXEMPT_SOURCES = ("NIGHTPLAN",)

# Minimum stop distance per engine (2026-10-12). Quick Scalp placed stops 4-7 %
# below entry — inside a ₹100 option's normal noise: 3 of its 4 SL exits that
# day/week later reached T1 (12 Oct 22500 PE: stopped at −4 %, then ran to
# ₹196 vs T1 ₹114). 30-day replay, TREND+SCALP HIGH+MEDIUM: an 8 % minimum cut
# stop-outs 11 → 7, win 58 → 62.5 %, net +₹8.6k → +₹12.3k, same max drawdown.
MIN_SL_PCT = {"SCALP": 8.0}


def cap_stop(entry, sl, strategy_source="", pct=MAX_INTRADAY_SL_PCT):
    """Bound ``sl`` to the allowed band below ``entry``: never more than
    ``pct`` % (the cap) and, for engines in MIN_SL_PCT, never closer than
    their minimum. Unchanged when exempt or the inputs are unusable."""
    src = str(strategy_source or "").upper()
    if src in EXEMPT_SOURCES:
        return sl
    try:
        e, s = float(entry), float(sl)
    except (TypeError, ValueError):
        return sl
    if e <= 0 or s <= 0 or s >= e:
        return sl
    floor = round(e * (1 - pct / 100), 1)
    out = floor if floor > s else sl
    if src in MIN_SL_PCT:
        widest_allowed = round(e * (1 - MIN_SL_PCT[src] / 100), 1)
        if float(out) > widest_allowed:
            out = widest_allowed
    return out


def cap_signal_stop(entry_lo, entry_hi, sl, strategy_source=""):
    """Signal form: cap against the entry-zone mid, never at/above entry_lo."""
    try:
        lo, hi = float(entry_lo), float(entry_hi)
    except (TypeError, ValueError):
        return sl
    if lo <= 0 or hi <= 0:
        return sl
    new = cap_stop((lo + hi) / 2, sl, strategy_source)
    try:
        return new if float(new) < lo else sl
    except (TypeError, ValueError):
        return sl
