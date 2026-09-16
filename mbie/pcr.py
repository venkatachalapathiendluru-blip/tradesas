"""
Canonical PCR (Put-Call Ratio) calculation.
This function provides a single source of truth for PCR computation
across the codebase, preserving existing trading behavior.
"""

from typing import Optional


def compute_pcr(total_put_oi: float, total_call_oi: float) -> Optional[float]:
    """
    Calculate Put-Call Ratio (PCR) as Put OI / Call OI.

    Args:
        total_put_oi: Total Put Open Interest (non-negative)
        total_call_oi: Total Call Open Interest (non-negative)

    Returns:
        PCR value rounded to 2 decimal places, or None if both inputs are None.
        If total_call_oi is 0, returns total_put_oi rounded to 2 decimal places
        (to match existing services.py behavior and preserve trading signals).
        Note: This is not a mathematical ratio when call OI is zero, but it
        preserves the existing behavior used in the option chain data cache.

    Examples:
        >>> compute_pcr(100, 50)
        2.0
        >>> compute_pcr(0, 50)
        0.0
        >>> compute_pcr(100, 0)
        100.0
        >>> compute_pcr(0, 0)
        0.0
    """
    # Handle None inputs by treating as 0 (preserving existing behavior where missing OI is treated as 0)
    if total_put_oi is None:
        total_put_oi = 0.0
    if total_call_oi is None:
        total_call_oi = 0.0

    # Avoid division by zero by using max(total_call_oi, 1.0) to match services.py behavior
    # This preserves existing trading behavior where call OI=0 results in PCR = put_oi (not a true ratio)
    divisor = max(total_call_oi, 1.0)
    pcr = total_put_oi / divisor
    return round(pcr, 2)