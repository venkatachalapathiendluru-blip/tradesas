"""
Continuous trailing SL for AutoTrade positions.

Called every ~60s by the monitor_positions Celery task.
After T1 partial exit (half_exited=True), trails the SL at a fixed
percentage below the highest premium seen (high-water mark).

Trail distance: 20% below HWM by default.
"""

from __future__ import annotations

import logging
from decimal import Decimal, ROUND_HALF_UP
from typing import Tuple

logger = logging.getLogger(__name__)

# Trail at N% below the highest premium seen (e.g. 20 = 20% below HWM)
TRAIL_DISTANCE_PCT = 20

# ── Exit v2 (2026-10-08) ─────────────────────────────────────────────────────
# Closed-trade capture analysis (services/performance.py): trailing-stop exits
# kept 18% of the best move — after T1 the stop sat at cost+5% until the
# premium reached +50%, so +25% → +45% → fade exited at +5%. Time-stop exits:
# 3 trades up ₹8.4k at best closed at −₹6.8k.
#   * trail starts right after T1, 12% below the high-water mark
#   * before T1, a trade that has been up PROTECT_AT_PCT moves its stop to entry
# Paper trades always; live trades only with settings.EXIT_V2_LIVE = True.
V2_TRAIL_DISTANCE_PCT = 12
PROTECT_AT_PCT = 15
# Stop moves to entry + this %. Was 0 (break-even): a SENSEX PE up 17.7% then
# exited 4% BELOW entry after slippage (2026-10-08). +5% covers charges and
# keeps a small win when a runner fades.
PROTECT_LOCK_PCT = 5


def exit_v2_active(trade) -> bool:
    if trade.paper_trade:
        return True
    from django.conf import settings

    return bool(getattr(settings, "EXIT_V2_LIVE", False))


def protect_winner(trade, current_ltp: float) -> Tuple[bool, str]:
    """Before T1: once the premium has been PROTECT_AT_PCT above entry, lift
    the stop to entry so a trade that was green cannot end as a loss."""
    if trade.half_exited or not exit_v2_active(trade):
        return False, "not applicable"
    entry = float(trade.entry_price)
    best = max(float(trade.max_favorable_ltp or 0), float(current_ltp or 0))
    if not entry or best < entry * (1 + PROTECT_AT_PCT / 100):
        return False, "not up enough yet"
    lock = round(entry * (1 + PROTECT_LOCK_PCT / 100), 2)
    current_stop = float(trade.trailing_sl_price or trade.sl_price or 0)
    if current_stop >= lock:
        return False, "stop already at/above entry"
    trade.trailing_sl_price = Decimal(str(lock)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    trade.notes = (trade.notes or "") + (
        f" | PROTECT: was up {round((best / entry - 1) * 100)}% (best ₹{best:.1f}) → stop to entry ₹{lock:.1f}"
    )
    trade.save(update_fields=["trailing_sl_price", "notes"])
    logger.info("Trade %d: winner protected — stop ₹%.1f → ₹%.1f (best ₹%.1f)", trade.id, current_stop, lock, best)
    if not trade.paper_trade:
        _promote_on_broker(trade, lock)
    return True, f"Stop moved to entry ₹{lock:.2f}"

# Minimum improvement required to bother updating the broker SL (₹)
# Prevents excessive SL order cancellations/replacements for tiny gains
# For cheap OTM options, uses % of entry with a floor
def _min_trail_step(entry: float) -> float:
    return max(1.0, entry * 0.05)


def update_trailing_sl(trade, current_ltp: float) -> Tuple[bool, str]:
    """
    Update trailing stop-loss for a trade that has passed T1 (half_exited).

    Args:
        trade: AutoTrade instance (must have half_exited=True)
        current_ltp: Current live premium of the option

    Returns:
        (updated: bool, detail: str) — whether the trailing SL was changed
    """
    if not trade.half_exited:
        return False, "T1 not yet hit — trailing SL not active"

    entry = float(trade.entry_price)
    current = float(current_ltp)

    # Don't trail if below entry (still at risk)
    if current <= entry:
        return False, "LTP below entry — no trail"

    v2 = exit_v2_active(trade)
    distance_pct = V2_TRAIL_DISTANCE_PCT if v2 else TRAIL_DISTANCE_PCT
    # v1 waited for +50% on the remaining half; v2 trails from T1 onwards
    # (the clamp below keeps the cost+5% lock as the floor).
    trail_activation = entry if v2 else entry * 1.5
    if current < trail_activation:
        return False, f"LTP {current:.1f} below trail activation {trail_activation:.1f}"

    # Read or initialise high-water mark
    hwm = float(trade.trail_high_water or trade.entry_price)
    current_trail = float(trade.trailing_sl_price or trade.sl_price)

    # Update HWM if current LTP is higher
    if current > hwm:
        hwm = current

    # Compute new trailing SL: HWM minus trail distance
    trail_buffer = hwm * distance_pct / 100
    new_trail = round(hwm - trail_buffer, 2)

    # Clamp: never go below the previous trailing SL
    if new_trail <= current_trail:
        # Still save HWM in case it increased (even if trail doesn't move much)
        if current > float(trade.trail_high_water or 0):
            trade.trail_high_water = Decimal(str(hwm)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            trade.save(update_fields=["trail_high_water"])
            return True, f"HWM updated to ₹{hwm:.2f} (trail holds at ₹{current_trail:.2f})"
        return False, f"No trail improvement (new={new_trail:.2f} <= current={current_trail:.2f})"

    # Require a minimum step to avoid churning the broker SL
    improvement = new_trail - current_trail
    min_step = _min_trail_step(entry)
    if improvement < min_step:
        # Still persist the HWM so it's remembered
        if current > float(trade.trail_high_water or 0):
            trade.trail_high_water = Decimal(str(hwm)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            trade.save(update_fields=["trail_high_water"])
        return False, (
            f"Trail improvement ₹{improvement:.1f} below min step ₹{min_step:.1f}"
        )

    # Persist the new trailing SL
    trade.trail_high_water = Decimal(str(hwm)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    trade.trailing_sl_price = Decimal(str(new_trail)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    note = (
        f" | Trail ₹{current_trail:.1f}→₹{new_trail:.1f} "
        f"(HWM ₹{hwm:.1f}, -{distance_pct}% dist, +{improvement:.1f} gain)"
    )
    trade.notes = (trade.notes or "") + note
    trade.save(update_fields=["trail_high_water", "trailing_sl_price", "notes"])

    logger.info(
        "Trade %d: trailing SL ₹%.1f → ₹%.1f (HWM ₹%.1f, entry ₹%.1f)",
        trade.id,
        current_trail,
        new_trail,
        hwm,
        entry,
    )

    # For live trades, promote the new trail level on the broker
    if not trade.paper_trade:
        _promote_on_broker(trade, new_trail)

    return True, f"Trail updated to ₹{new_trail:.2f}"


def _promote_on_broker(trade, new_trail: float) -> None:
    """Cancel the old broker SL and place a new one at the updated trail level."""
    try:
        from autotrade.models import AutoTradeProfile
        from autotrade.services.upstox_orders import UpstoxOrderService
        from autotrade.services.sl_protector import recreate_sl_order

        profile = AutoTradeProfile.objects.filter(user=trade.user).first()
        if not profile or not profile.upstox_access_token:
            logger.debug(
                "Trade %d: no broker token — can't promote trail", trade.id
            )
            return

        svc = UpstoxOrderService(profile.upstox_access_token)
        ok, detail = recreate_sl_order(svc, trade, reason=f"Trail to ₹{new_trail:.1f}")
        if ok:
            logger.info("Trade %d: broker SL promoted to ₹%.2f", trade.id, new_trail)
        else:
            logger.warning(
                "Trade %d: broker SL promotion failed: %s", trade.id, detail
            )
    except Exception as e:
        logger.error("Trade %d: broker trail promotion error: %s", trade.id, e)
