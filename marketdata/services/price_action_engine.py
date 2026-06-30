"""
Price Action Engine — marketdata/services/price_action_engine.py

Derives price action signals from the VPIE volume profile output.
All functions are pure (no I/O) for fast execution and easy testing.

Signal definitions:
  POC Rejection     — price touched POC then moved away (failed test of control)
  POC Acceptance    — price consolidating near POC (balanced, institutional interest)
  VAH Breakout      — price has held above Value Area High for ≥3 ticks (bullish)
  VAL Breakdown     — price has held below Value Area Low  for ≥3 ticks (bearish)
  HVN Bounce        — price bounced from a High Volume Node (institutional support/resistance)
  LVN Acceleration  — price traversed a Low Volume Node rapidly (thin-air acceleration)

Future-ready:  Add delta_volume, bid_ask_imbalance, footprint, order_flow params
               to get_price_action_signals() without redesigning callers.
"""

from __future__ import annotations

from typing import Dict, List

# ── Sensitivity constants ─────────────────────────────────────────────────────

POC_TOUCH_TOL_PCT = 0.0015  # within 0.15% of POC = "at POC"
POC_AWAY_FACTOR = 2  # must move 2× tolerance away to count as rejected
VAH_HOLD_TICKS = 3  # ticks above VAH to confirm breakout
VAL_HOLD_TICKS = 3  # ticks below VAL to confirm breakdown
HVN_TOUCH_TOL_PCT = 0.0020  # within 0.20% of HVN = "touching HVN"
HVN_AWAY_FACTOR = 1  # must move 1× tolerance away = bounce confirmed
LVN_ACCEL_MIN_MOVE = 10  # index points traversed for LVN acceleration signal


def detect_poc_rejection(
    current_price: float, poc: float, price_history: List[float]
) -> bool:
    """
    Price recently touched POC range but is now ≥4× tolerance away.
    Indicates failed test of the control level — expect continued move.
    """
    if not poc or len(price_history) < 3:
        return False
    tol = poc * POC_TOUCH_TOL_PCT
    away_dist = tol * POC_AWAY_FACTOR
    was_at_poc = any(abs(p - poc) <= tol for p in price_history[1:8])
    now_away = abs(current_price - poc) > away_dist
    return was_at_poc and now_away


def detect_poc_acceptance(
    current_price: float, poc: float, price_history: List[float]
) -> bool:
    """
    ≥3 of the last 8 prices are within 0.15% of POC.
    Indicates institutional order flow clustering at the control level.
    """
    if not poc or len(price_history) < 3:
        return False
    tol = poc * POC_TOUCH_TOL_PCT
    near_count = sum(1 for p in price_history[:8] if abs(p - poc) <= tol)
    return near_count >= 3


def detect_vah_breakout(
    current_price: float, vah: float, price_history: List[float]
) -> bool:
    """
    Current price > VAH  AND  ≥VAH_HOLD_TICKS of last 5 prices also above VAH.
    Sustained breakout above value area = bullish institutional acceptance.
    """
    if not vah or len(price_history) < VAH_HOLD_TICKS:
        return False
    above = sum(1 for p in price_history[:5] if p > vah)
    return current_price > vah and above >= VAH_HOLD_TICKS


def detect_val_breakdown(
    current_price: float, val: float, price_history: List[float]
) -> bool:
    """
    Current price < VAL  AND  ≥VAL_HOLD_TICKS of last 5 prices also below VAL.
    Sustained breakdown below value area = bearish institutional acceptance.
    """
    if not val or len(price_history) < VAL_HOLD_TICKS:
        return False
    below = sum(1 for p in price_history[:5] if p < val)
    return current_price < val and below >= VAL_HOLD_TICKS


def detect_hvn_bounce(
    current_price: float, hvn: List[float], price_history: List[float]
) -> bool:
    """
    Price recently touched any High Volume Node then moved ≥3× tolerance away.
    HVN acts as institutional support/resistance — bounces are high-probability.
    """
    if not hvn or len(price_history) < 5:
        return False
    for level in hvn:
        tol = level * HVN_TOUCH_TOL_PCT
        was_at_hvn = any(abs(p - level) <= tol for p in price_history[1:10])
        now_away = abs(current_price - level) > tol * HVN_AWAY_FACTOR
        if was_at_hvn and now_away:
            return True
    return False


def detect_lvn_acceleration(
    current_price: float, lvn: List[float], price_history: List[float]
) -> bool:
    """
    Price moved ≥LVN_ACCEL_MIN_MOVE points in recent ticks AND a LVN level
    falls within that traversed price range.
    Low Volume Nodes offer little resistance — price accelerates through them.
    """
    if not lvn or len(price_history) < 5:
        return False
    recent = price_history[:5]
    recent_min = min(recent)
    recent_max = max(recent)
    recent_range = recent_max - recent_min
    if recent_range < LVN_ACCEL_MIN_MOVE:
        return False
    price_lo = min(current_price, recent_min)
    price_hi = max(current_price, recent_max)
    return any(price_lo <= level <= price_hi for level in lvn)


def get_price_action_signals(
    current_price: float,
    poc: float,
    vah: float,
    val: float,
    price_history: List[float],
    hvn: List[float],
    lvn: List[float],
) -> Dict:
    """
    Compute all price action signals from current volume profile state.
    Returns a flat dict suitable for JSON serialisation.

    sell_side_liquidity_sweep and buy_side_liquidity_sweep are placeholders;
    they are filled in by volume_profile_engine._compute_full_result() from
    the smart money detection layer, so they are always False here.
    """
    if not poc:
        return _empty_signals()

    return {
        "poc_rejection": detect_poc_rejection(current_price, poc, price_history),
        "poc_acceptance": detect_poc_acceptance(current_price, poc, price_history),
        "vah_breakout": detect_vah_breakout(current_price, vah, price_history),
        "val_breakdown": detect_val_breakdown(current_price, val, price_history),
        "hvn_bounce": detect_hvn_bounce(current_price, hvn, price_history),
        "lvn_acceleration": detect_lvn_acceleration(current_price, lvn, price_history),
        "sell_side_liquidity_sweep": False,  # filled by smart money layer
        "buy_side_liquidity_sweep": False,  # filled by smart money layer
    }


def _empty_signals() -> Dict:
    return {
        "poc_rejection": False,
        "poc_acceptance": False,
        "vah_breakout": False,
        "val_breakdown": False,
        "hvn_bounce": False,
        "lvn_acceleration": False,
        "sell_side_liquidity_sweep": False,
        "buy_side_liquidity_sweep": False,
    }
