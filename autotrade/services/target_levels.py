"""Resolve the two profit-taking levels used by the AutoTrade monitor."""


def resolve_target_levels(
    entry_price,
    target2_price,
    target1_price=None,
    entry_lo=None,
    entry_hi=None,
    overnight=False,
):
    """Return (T1, T2), validating and bounding signal-derived targets.

    Intraday targets use the project's existing reality caps: T1 at +22% and
    T2 at +50% from the signal entry midpoint. Overnight plans are exempt.
    Manual trades with one requested target split the entry-to-target distance
    in half so partial booking and the final target are distinct stages.
    """
    entry = float(entry_price or 0)
    target2 = float(target2_price or 0)
    target1 = float(target1_price or 0)
    if entry <= 0 or target2 <= entry:
        raise ValueError("Target 2 must be above the actual entry price.")

    lo = float(entry_lo or 0)
    hi = float(entry_hi or 0)
    if lo > 0 and hi >= lo and not overnight:
        mid = (lo + hi) / 2.0
        target1 = min(target1 or target2, round(mid * 1.22, 2))
        if target1 <= hi:
            target1 = round(hi * 1.05, 2)
        target2 = min(target2, round(mid * 1.50, 2))
        if target2 <= target1:
            target2 = round(target1 * 1.20, 2)

    if target1 <= 0:
        target1 = round((entry + target2) / 2.0, 2)
    if target1 <= entry:
        raise ValueError("Target 1 must be above the actual entry price.")
    if target2 <= target1:
        target2 = round(target1 * 1.20, 2)
    return round(target1, 2), round(target2, 2)
