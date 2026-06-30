"""
Conditional Order Engine — rules-based entry triggers for futures positions.

Checked by `check_conditional_orders_all` Celery task every 60s during market hours.
Each ConditionalOrder is single-fire: once triggered it moves to status='triggered'.

Supported trigger types:
    SPOT_ABOVE   — fire when live spot > trigger_price
    SPOT_BELOW   — fire when live spot < trigger_price
    PREMIUM_ABOVE / PREMIUM_BELOW — fire on futures/option premium level
    TIME_REACHED — fire at a specific IST time (trigger_time field)
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

import pytz

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")


def check_all_pending(user=None) -> int:
    """
    Evaluate all PENDING ConditionalOrder rows.
    If user=None, checks ALL users' orders (called from Celery).
    Returns the number of orders triggered.
    """
    from autotrade.models import ConditionalOrder
    from django.utils import timezone

    qs = ConditionalOrder.objects.filter(status="pending").select_related("user")
    if user is not None:
        qs = qs.filter(user=user)

    triggered = 0
    for order in qs:
        try:
            # Auto-expire
            if order.expires_at and timezone.now() > order.expires_at:
                order.status = "expired"
                order.save(update_fields=["status"])
                continue

            if _is_triggered(order):
                _fire(order)
                triggered += 1
        except Exception as exc:
            logger.warning(
                "[COND ORDER] Error checking order %d for %s: %s",
                order.id, order.user.username, exc,
            )

    return triggered


def _is_triggered(order) -> bool:
    """Return True if the trigger condition is currently met."""
    from optionchain import data_cache

    trigger_type = order.trigger_type
    instrument = order.instrument

    if trigger_type == "TIME_REACHED":
        if not order.trigger_time:
            return False
        now_ist = datetime.now(IST).time()
        return now_ist >= order.trigger_time

    # Price-based triggers — get live spot from cache
    idx = instrument.replace("_FUT", "").replace("_MCX", "").replace("_FUT", "")
    try:
        dc = data_cache.get(idx)
        live_price = float(dc["spot"]) if dc and dc.get("spot") else None
    except Exception:
        live_price = None

    if live_price is None:
        return False

    tp = float(order.trigger_price)

    if trigger_type == "SPOT_ABOVE":
        return live_price > tp
    if trigger_type == "SPOT_BELOW":
        return live_price < tp
    if trigger_type == "PREMIUM_ABOVE":
        return live_price > tp
    if trigger_type == "PREMIUM_BELOW":
        return live_price < tp

    return False


def _fire(order) -> None:
    """Execute the conditional order and update its status."""
    from django.utils import timezone
    from autotrade.models import ConditionalOrder

    try:
        from autotrade.services.futures_executor import execute_futures_signal
        from autotrade.models import AutoTradeProfile

        # Build a minimal synthetic signal object
        class _SyntheticSignal:
            index = order.instrument.replace("_FUT", "").replace("_MCX", "")
            direction = order.direction
            confidence = "MEDIUM"
            confidence_score = 60
            rationale = f"Conditional order #{order.id}: {order.trigger_type} @ {order.trigger_price}"
            meta = {"conditional_order_id": order.id}

        profile = AutoTradeProfile.objects.filter(user=order.user).first()
        if not profile:
            raise RuntimeError("No AutoTradeProfile for user")

        ok, msg, pos_id = execute_futures_signal(
            signal=_SyntheticSignal(),
            user=order.user,
            profile=profile,
            lots_override=order.lots,
            instrument_override=order.instrument,
            paper_override=order.paper_mode,
        )

        order.status = "triggered" if ok else "failed"
        order.trigger_note = f"{msg} (pos_id={pos_id})" if ok else msg

    except Exception as exc:
        order.status = "failed"
        order.trigger_note = str(exc)
        logger.error("[COND ORDER] Fire failed for order %d: %s", order.id, exc)

    order.triggered_at = timezone.now()
    order.save(update_fields=["status", "trigger_note", "triggered_at"])
    logger.info(
        "[COND ORDER] Order %d %s → %s: %s",
        order.id, order.trigger_type, order.status, order.trigger_note[:100],
    )
