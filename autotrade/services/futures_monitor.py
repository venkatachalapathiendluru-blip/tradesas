"""
autotrade/services/futures_monitor.py

Monitors all OPEN FuturesPosition records every 60 seconds.
Called from autotrade.tasks.monitor_positions alongside the options monitor.

Logic per position:
    LONG:  SL hit if ltp ≤ sl_price  | Target hit if ltp ≥ target_price
    SHORT: SL hit if ltp ≥ sl_price  | Target hit if ltp ≤ target_price

Also updates unrealized_pnl on each tick so the war room displays live MTM.

Trailing SL (activated after 50% of target distance reached):
    LONG:  trail_high_water = max(trail_high_water, ltp)
           new_sl = trail_high_water * (1 - TRAIL_PCT)
    SHORT: trail_low_water = min(trail_low_water, ltp)
           new_sl = trail_low_water * (1 + TRAIL_PCT)
"""

from __future__ import annotations

import logging
from typing import Optional

from django.utils import timezone

logger = logging.getLogger(__name__)

TRAIL_PCT = 0.018          # 1.8% trailing distance from high-water mark
MIN_TRAIL_STEP = 5.0       # minimum ₹5 improvement before updating SL


def monitor_open_futures() -> str:
    """
    Entry point called every 60s from monitor_positions Celery task.
    Returns a status string for logging.
    """
    from autotrade.models import FuturesPosition

    open_positions = list(
        FuturesPosition.objects.filter(status="OPEN").select_related(
            "user__autotrade_profile"
        )
    )

    if not open_positions:
        return "no open futures positions"

    closed = 0
    for pos in open_positions:
        try:
            _check_futures_position(pos)
            if pos.status == "CLOSED":
                closed += 1
        except Exception as exc:
            logger.error("[FUTURES MON] Error checking pos %d: %s", pos.id, exc)

    return f"checked {len(open_positions)} futures positions, closed {closed}"


def _check_futures_position(pos) -> None:
    """Evaluate SL, target, trailing SL for a single open FuturesPosition."""
    from autotrade.services.futures_orders import get_futures_ltp
    from autotrade.services.futures_executor import close_futures_position

    ltp = get_futures_ltp(pos.instrument, instrument_key=pos.instrument_key or "")
    if not ltp or ltp <= 0:
        return

    ltp = float(ltp)
    entry = float(pos.entry_price)
    sl = float(pos.sl_price)
    target = float(pos.target_price)
    direction = pos.direction  # "LONG" or "SHORT"

    # Update unrealized P&L on every tick
    diff = ltp - entry
    direction_mult = 1 if direction == "LONG" else -1
    unrealized = round(diff * direction_mult * pos.quantity, 2)
    if abs(unrealized - float(pos.unrealized_pnl)) > 0.01:
        pos.unrealized_pnl = unrealized
        pos.save(update_fields=["unrealized_pnl"])

    # --- Check trailing SL activation ---
    target_dist = abs(target - entry)
    halfway = entry + direction_mult * (target_dist * 0.5)
    ltp_past_halfway = (direction == "LONG" and ltp >= halfway) or \
                       (direction == "SHORT" and ltp <= halfway)

    if ltp_past_halfway:
        _update_trailing_sl(pos, ltp, direction)
        # Re-read SL after possible update
        pos.refresh_from_db(fields=["sl_price"])
        sl = float(pos.sl_price)

    # --- Check SL ---
    sl_hit = (direction == "LONG" and ltp <= sl) or \
             (direction == "SHORT" and ltp >= sl)
    if sl_hit:
        close_futures_position(pos, exit_reason="SL", exit_price=ltp)
        logger.info("[FUTURES MON] SL hit: pos=%d %s ltp=%.2f sl=%.2f", pos.id, pos.instrument, ltp, sl)
        return

    # --- Check target ---
    target_hit = (direction == "LONG" and ltp >= target) or \
                 (direction == "SHORT" and ltp <= target)
    if target_hit:
        close_futures_position(pos, exit_reason="TARGET", exit_price=ltp)
        logger.info("[FUTURES MON] Target hit: pos=%d %s ltp=%.2f tgt=%.2f", pos.id, pos.instrument, ltp, target)
        return

    # --- Publish live update via WebSocket ---
    try:
        _publish_position_update(pos, ltp, unrealized)
    except Exception:
        pass


def _update_trailing_sl(pos, ltp: float, direction: str) -> None:
    """
    Update SL using a trailing high-water-mark approach.
    Only moves SL in the favourable direction by at least MIN_TRAIL_STEP.
    """
    sl = float(pos.sl_price)

    if direction == "LONG":
        new_sl = round(ltp * (1 - TRAIL_PCT), 2)
        if new_sl > sl + MIN_TRAIL_STEP:
            pos.sl_price = new_sl
            pos.notes = (pos.notes or "") + f" | trail SL→{new_sl:.2f} @ltp {ltp:.2f}"
            pos.save(update_fields=["sl_price", "notes"])
            logger.debug("[FUTURES TRAIL] LONG pos=%d new SL=%.2f", pos.id, new_sl)
    else:  # SHORT
        new_sl = round(ltp * (1 + TRAIL_PCT), 2)
        if new_sl < sl - MIN_TRAIL_STEP:
            pos.sl_price = new_sl
            pos.notes = (pos.notes or "") + f" | trail SL→{new_sl:.2f} @ltp {ltp:.2f}"
            pos.save(update_fields=["sl_price", "notes"])
            logger.debug("[FUTURES TRAIL] SHORT pos=%d new SL=%.2f", pos.id, new_sl)


def _publish_position_update(pos, ltp: float, unrealized: float) -> None:
    """Push live position data to WebSocket channel for this user."""
    from channels.layers import get_channel_layer
    from asgiref.sync import async_to_sync

    layer = get_channel_layer()
    if not layer:
        return

    group_name = f"positions_{pos.user_id}"
    payload = {
        "type": "futures_position_update",
        "pos_id": pos.id,
        "instrument": pos.instrument,
        "direction": pos.direction,
        "ltp": round(ltp, 2),
        "entry": float(pos.entry_price),
        "sl": float(pos.sl_price),
        "target": float(pos.target_price),
        "unrealized_pnl": unrealized,
        "status": pos.status,
    }
    async_to_sync(layer.group_send)(group_name, {"type": "send_json", "data": payload})


def eod_close_all_futures(exit_reason: str = "EOD") -> int:
    """
    Force-close all open FuturesPosition records at EOD (3:28 PM).
    Returns count of positions closed.
    """
    from autotrade.models import FuturesPosition
    from autotrade.services.futures_executor import close_futures_position

    open_positions = list(FuturesPosition.objects.filter(status="OPEN"))
    closed = 0
    for pos in open_positions:
        try:
            if close_futures_position(pos, exit_reason=exit_reason):
                closed += 1
        except Exception as exc:
            logger.error("[FUTURES EOD] Failed to close pos %d: %s", pos.id, exc)

    logger.info("[FUTURES EOD] Force-closed %d positions", closed)
    return closed
