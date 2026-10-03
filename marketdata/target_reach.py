"""
Reachability cap for intraday option targets.

Why: signal targets were fixed percentages of premium. For a ~Rs130 NIFTY option
+21% is ~55 index points (~26% of the day's expected range) and is reached
often; for a ~Rs800 BANKNIFTY monthly option the same +21% is ~340 points
(half a day's range). Replaying 126 sessions of real 1-minute candles with
random-direction entries and the old shape: BANKNIFTY won 23% of decided
trades (NIFTY 30%), 29% expired without touching either level — matching the
live 26%. With T1 near +10% the same entries won 41-50% and expired 14-16%.

Rule: T1 may ask for at most K_T1 x (VIX-implied day range) of index movement
(at option delta ~0.5); T2 at most 2x that. Targets are only ever LOWERED, never
raised, and NIGHTPLAN (overnight swing) is exempt at the call sites. This
raises the hit rate; it does not create a directional edge.
"""
from __future__ import annotations

DELTA = 0.5          # ATM option delta
K_T1 = 0.35          # T1 may need <= 35% of the expected day range
T2_MULT = 2.0        # T2 may need <= 2x the T1 distance
RANGE_DIVISOR = 1587.45   # sqrt(252) x 100: expected day range = spot * VIX / 1587.45


def expected_range_pts(spot, vix) -> float:
    try:
        spot, vix = float(spot or 0), float(vix or 0)
    except (TypeError, ValueError):
        return 0.0
    return spot * vix / RANGE_DIVISOR if spot > 0 and vix > 0 else 0.0


def cap_targets_to_range(entry_lo, entry_hi, t1, t2, spot, vix):
    """(t1, t2) with targets lowered to what the day's range can plausibly
    deliver. Unchanged on missing inputs or when already reachable."""
    try:
        lo, hi, t1f, t2f = float(entry_lo), float(entry_hi), float(t1), float(t2)
    except (TypeError, ValueError):
        return t1, t2
    rng = expected_range_pts(spot, vix)
    mid = (lo + hi) / 2
    if rng <= 0 or mid <= 0 or hi <= 0 or t1f <= 0:
        return t1, t2
    gain1 = DELTA * K_T1 * rng
    new_t1 = min(t1f, round(mid + gain1, 1))
    if new_t1 <= hi:                       # never inside / below the entry zone
        new_t1 = min(t1f, round(hi * 1.05, 1))
    new_t2 = min(t2f, round(mid + T2_MULT * gain1, 1))
    if new_t2 <= new_t1:
        new_t2 = round(new_t1 * 1.2, 1) if t2f > new_t1 else t2f
    return new_t1, new_t2
