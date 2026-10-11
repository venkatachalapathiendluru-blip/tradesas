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


def cap_stop(entry, sl, strategy_source="", pct=MAX_INTRADAY_SL_PCT):
    """``sl`` raised to at most ``pct`` % below ``entry``; unchanged when
    already tighter, exempt, or the inputs are unusable."""
    if str(strategy_source or "").upper() in EXEMPT_SOURCES:
        return sl
    try:
        e, s = float(entry), float(sl)
    except (TypeError, ValueError):
        return sl
    if e <= 0 or s <= 0 or s >= e:
        return sl
    floor = round(e * (1 - pct / 100), 1)
    return floor if floor > s else sl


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
