"""
SL Protector — verifies SL orders are live on the broker and recreates them
if they are missing, rejected, or cancelled.

Also handles trailing SL promotion for live trades:
  - T1 hit → moves broker SL from original price to cost (entry × 1.05)
  - T2 hit → further trail is handled by the monitor_positions task

Run every 2 minutes during market hours via Celery task.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Tuple

from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_SL_RECREATIONS = 3  # safety cap — beyond this, alert for manual action

# Upstox order status strings that mean the SL order is no longer live
_DEAD_STATUSES = {"rejected", "cancelled", "complete", "traded"}
_ACTIVE_STATUSES = {
    "open",
    "pending",
    "trigger pending",
    "put order req received",
    "not modified",
    "modify pending",
}


@dataclass
class SLStatus:
    order_id: str
    is_active: bool
    status: str  # ACTIVE | TRIGGERED | CANCELLED | REJECTED | MISSING | ERROR
    detail: str = ""


@dataclass
class SLProtectResult:
    trade_id: int
    action: str  # VERIFIED | RECREATED | MAX_HIT | SKIPPED | ERROR
    detail: str = ""


# ── Order status check ────────────────────────────────────────────────────────


def check_sl_order_status(svc, order_id: str) -> SLStatus:
    """Fetch the SL order from Upstox and classify its state."""
    if not order_id:
        return SLStatus(order_id="", is_active=False, status="MISSING")
    try:
        resp = svc.get_order_status(order_id)
        if resp.get("status") != "success":
            return SLStatus(
                order_id=order_id,
                is_active=False,
                status="ERROR",
                detail=str(resp)[:120],
            )

        data = resp.get("data", {})
        if isinstance(data, list):
            data = data[0] if data else {}

        raw = str(data.get("status", "")).lower().strip()

        if raw in ("complete", "traded"):
            return SLStatus(
                order_id=order_id,
                is_active=False,
                status="TRIGGERED",
                detail=f"SL order executed: {raw}",
            )

        if raw in ("rejected", "cancelled"):
            return SLStatus(
                order_id=order_id,
                is_active=False,
                status="CANCELLED",
                detail=f"SL order {raw}",
            )

        if raw in _ACTIVE_STATUSES or "pending" in raw or "open" in raw:
            return SLStatus(
                order_id=order_id,
                is_active=True,
                status="ACTIVE",
                detail=f"SL order live: {raw}",
            )

        return SLStatus(
            order_id=order_id,
            is_active=False,
            status="ERROR",
            detail=f"Unknown status: {raw}",
        )

    except Exception as e:
        return SLStatus(
            order_id=order_id, is_active=False, status="ERROR", detail=str(e)[:100]
        )


# ── SL recreation ─────────────────────────────────────────────────────────────


def recreate_sl_order(svc, trade, reason: str = "") -> Tuple[bool, str]:
    """
    Cancel the existing SL order (if any), then place a new SL-Limit sell
    at the current stop-loss level (trailing_sl_price if set, else sl_price).

    Returns (success: bool, new_order_id_or_error: str).
    Increments trade.sl_recreated_count and saves to DB on success.
    """
    if (trade.sl_recreated_count or 0) >= MAX_SL_RECREATIONS:
        msg = (
            f"Trade {trade.id}: max SL recreations ({MAX_SL_RECREATIONS}) reached "
            f"— manual intervention required"
        )
        logger.error(msg)
        return False, msg

    sl_price = float(trade.trailing_sl_price or trade.sl_price)
    # P0-3: protect only the CURRENT OPEN quantity. If the position has booked
    # a T1 half-exit, a full-size SL would oversell (net-short) the position.
    # Guarded via getattr so trade-like stand-ins (tests) keep using .quantity.
    _remaining = getattr(trade, "remaining_open_qty", None)
    qty = _remaining() if callable(_remaining) else trade.quantity
    if qty <= 0:
        # Fully exited per broker-confirmed fills -- there is nothing left to
        # protect, and a 0-quantity SL order is a rejected/invalid order.
        return True, "fully exited (remaining qty 0) — no SL needed"

    # The broker-held quantity caps the stop too (partial fills, an exit that
    # already went through): a stop larger than the position sells it short.
    # replace_stop runs the shared stop guard first (positions listed and
    # held, no working / unresolved exit SELL, own tagged stop adopted).

    # Match the position's product: an NRML position needs an NRML ("D")
    # SL order — an intraday "I" sell against a "D" position would open
    # a fresh short instead of exiting the carry position.
    _product = "D" if (trade.product_type or "MIS") == "NRML" else "I"

    # The old stop is retired only on confirmed evidence and the new one is
    # never placed twice; a refused replacement restores the previous level
    # (live_protection.replace_stop, audit B6).
    from autotrade.services.live_protection import ops_for_service, replace_stop

    restore = float(trade.sl_price or 0) if trade.sl_order_id else None
    state, detail = replace_stop(
        trade, ops_for_service(svc, trade.instrument_token, _product), sl_price, qty,
        restore_trigger=restore or None, reason=reason,
    )
    if state != "REPLACED":
        # RESTORED: replace_stop marks it verified only if the book lists it working.
        logger.error("Trade %d: SL recreation %s: %s", trade.id, state, detail)
        return False, f"{state}: {detail}"
    new_sl_id = detail
    trade.sl_recreated_count = (trade.sl_recreated_count or 0) + 1
    # sl_verified was set by replace_stop only if the book lists the stop working;
    # otherwise the next protector pass verifies it (check_sl_order_status ACTIVE).
    trade.notes = (trade.notes or "") + (
        f" | SL recreated #{trade.sl_recreated_count} @ ₹{sl_price:.2f} → {new_sl_id}: {reason}"
    )
    trade.save(update_fields=["sl_order_id", "sl_recreated_count", "sl_verified", "notes"])
    logger.info("Trade %d: SL recreated at ₹%.2f → order %s (%s)", trade.id, sl_price, new_sl_id, reason)
    return True, new_sl_id


def _broker_held(svc, trade):
    """Broker net quantity for the trade's contract; None when positions are
    unreadable or the contract isn't listed (never read as flat)."""
    from autotrade.services.order_outcome import held_quantity

    ok, positions = svc.get_positions_checked()
    return held_quantity(positions, trade.instrument_token) if ok else None


# ── Trailing SL promotion ─────────────────────────────────────────────────────


def promote_trailing_sl_on_broker(svc, trade) -> Tuple[bool, str]:
    """
    Called when T1 has been hit (trade.trailing_sl_price > trade.sl_price).
    Cancels the old SL order at original level and places a new one at cost.
    Prevents the broker from executing the old (worse) SL when price is now safe.
    """
    if not trade.trailing_sl_price:
        return False, "No trailing SL set on trade"

    trailing = float(trade.trailing_sl_price)
    original = float(trade.sl_price)

    if trailing <= original:
        return False, "Trailing SL not better than original (unexpected)"

    logger.info(
        "Trade %d: promoting broker SL from ₹%.2f to ₹%.2f (T1 hit)",
        trade.id,
        original,
        trailing,
    )
    return recreate_sl_order(
        svc, trade, reason=f"T1 trail promotion: ₹{original:.1f}→₹{trailing:.1f}"
    )


# ── Per-trade protection ──────────────────────────────────────────────────────


def _other_trades_stops(trade) -> tuple[set, set]:
    """(stop order ids, trade ids) of OTHER open live trades on the contract."""
    try:
        from autotrade.models import AutoTrade

        rows = AutoTrade.objects.filter(
            user_id=trade.user_id, paper_trade=False, status="OPEN",
            instrument_token=trade.instrument_token,
        ).exclude(pk=trade.pk).values_list("id", "sl_order_id")
        return {str(sl) for _i, sl in rows if sl}, {int(i) for i, _sl in rows}
    except Exception:  # noqa: BLE001 - stand-in trades in tests
        return set(), set()


def _stop_placement_blocked(svc, trade):
    """Never place a stop blind (audit B6). A result to stop at, or None when
    placing a stop is safe — the shared ``live_protection.stop_guard``:
    positions unreadable / not listed / malformed / flat, order book
    unreadable, an exit SELL working, an exit SELL whose reply was lost and
    which the book doesn't list (the position then stays without a new stop
    until that SELL is confirmed at the broker — critical log, manual), or an
    unattributed working stop → no stop. This trade's own tagged stop already
    working (an unclear reply) is adopted."""
    from autotrade.services.live_protection import ops_for_service, stop_guard

    _product = "D" if (trade.product_type or "MIS") == "NRML" else "I"
    guard = stop_guard(trade, ops_for_service(svc, trade.instrument_token, _product))
    if not guard.ok:
        return SLProtectResult(trade_id=trade.id, action="SKIPPED", detail=guard.detail)
    if guard.own_stop:
        trade.sl_order_id = guard.own_stop
        trade.save(update_fields=["sl_order_id"])
        return SLProtectResult(trade_id=trade.id, action="VERIFIED", detail=f"adopted working stop {guard.own_stop}")
    return None


def _stop_oversized(svc, trade) -> str:
    """Reason to resize a working stop that would sell more than the broker
    holds (a partial fill on the entry or an exit), else ""."""
    from autotrade.services.order_outcome import filled_of, order_row

    held = _broker_held(svc, trade)
    if not held or held <= 0:
        return ""
    ok, book = svc.get_order_book_checked()
    row = order_row(book, trade.sl_order_id) if ok else None
    if not row:
        return ""
    pending = int(row.get("quantity") or 0) - filled_of(row)
    return f"stop pending {pending} > broker-held {held}" if pending > held else ""


def protect_trade(svc, trade) -> SLProtectResult:
    """
    Verify and if necessary recreate the SL order for a single live trade.
    """
    if trade.paper_trade:
        return SLProtectResult(
            trade_id=trade.id,
            action="SKIPPED",
            detail="paper trade — no broker SL needed",
        )

    if (trade.sl_recreated_count or 0) >= MAX_SL_RECREATIONS:
        return SLProtectResult(
            trade_id=trade.id,
            action="MAX_HIT",
            detail=f"Max recreations ({MAX_SL_RECREATIONS}) reached",
        )

    # If T1 was hit and trailing SL has moved to cost, update broker SL
    if (
        trade.half_exited
        and trade.trailing_sl_price
        and float(trade.trailing_sl_price) > float(trade.sl_price)
    ):
        ok, detail = promote_trailing_sl_on_broker(svc, trade)
        if ok:
            return SLProtectResult(
                trade_id=trade.id,
                action="RECREATED",
                detail=f"Trailing SL promoted: {detail}",
            )
        # Fall through to verify existing SL if promotion fails

    # No SL order ID at all → create one now
    if not trade.sl_order_id:
        blocked = _stop_placement_blocked(svc, trade)
        if blocked:
            return blocked
        ok, detail = recreate_sl_order(svc, trade, "No SL order ID in DB")
        return SLProtectResult(
            trade_id=trade.id,
            action="RECREATED" if ok else "ERROR",
            detail=detail,
        )

    # Check if existing SL is still live
    sl_status = check_sl_order_status(svc, trade.sl_order_id)

    if sl_status.status == "ACTIVE":
        _resize = _stop_oversized(svc, trade)
        if _resize:
            ok, detail = recreate_sl_order(svc, trade, f"resize: {_resize}")
            return SLProtectResult(trade_id=trade.id, action="RECREATED" if ok else "ERROR", detail=detail)
        if not trade.sl_verified:
            trade.sl_verified = True
            trade.save(update_fields=["sl_verified"])
        return SLProtectResult(
            trade_id=trade.id, action="VERIFIED", detail=sl_status.detail
        )

    if sl_status.status == "TRIGGERED":
        # SL was executed — reconciler will pick up the position closure
        return SLProtectResult(
            trade_id=trade.id,
            action="SKIPPED",
            detail="SL triggered; reconciler will close DB record",
        )

    # SL is CANCELLED/REJECTED/ERROR → recreate it (not on a flat position)
    blocked = _stop_placement_blocked(svc, trade)
    if blocked:
        return blocked
    ok, detail = recreate_sl_order(svc, trade, f"SL was {sl_status.status}")
    return SLProtectResult(
        trade_id=trade.id,
        action="RECREATED" if ok else "ERROR",
        detail=detail,
    )


# ── Protect all live positions ────────────────────────────────────────────────


def protect_all_live_positions() -> dict:
    """
    Run protect_trade() for every live OPEN trade.
    Called by Celery task every 2 minutes.
    """
    from autotrade.models import AutoTrade
    from autotrade.services.upstox_orders import UpstoxOrderService

    counts = {"verified": 0, "recreated": 0, "max_hit": 0, "skipped": 0, "errors": 0}

    live_trades = AutoTrade.objects.filter(
        status="OPEN", paper_trade=False
    ).select_related("user__autotrade_profile")

    for trade in live_trades:
        try:
            profile = trade.user.autotrade_profile
            if not profile.upstox_access_token:
                counts["skipped"] += 1
                continue
            svc = UpstoxOrderService(profile.upstox_access_token)
            result = protect_trade(svc, trade)
            key = result.action.lower()
            if key in counts:
                counts[key] += 1
            else:
                counts["skipped"] += 1
        except Exception as e:
            logger.error("protect_all_live_positions error trade %d: %s", trade.id, e)
            counts["errors"] += 1

    # ── Also protect CopiedTrade SL orders ──────────────────────────────────
    from copytrade.models import CopiedTrade

    copied_open = CopiedTrade.objects.filter(
        status="open", paper_trade=False
    ).select_related("subscription__follower__autotrade_profile")

    for ct in copied_open:
        try:
            profile = ct.subscription.follower.autotrade_profile
            if not profile or not profile.upstox_access_token:
                counts["skipped"] += 1
                continue
            svc = UpstoxOrderService(profile.upstox_access_token)
            if not ct.sl_order_id:
                counts["skipped"] += 1
                logger.info("CopiedTrade %d: no SL order ID to protect", ct.id)
                continue
            sl_status = check_sl_order_status(svc, ct.sl_order_id)
            if sl_status.status == "ACTIVE":
                counts["verified"] += 1
            elif sl_status.status == "TRIGGERED":
                ct.status = "sl_hit"
                ct.save(update_fields=["status"])
                counts["skipped"] += 1
            else:
                # Try to recreate SL
                try:
                    from marketdata.backtest_engine import LOT_MAP
                    from autotrade.services.instrument_lookup import get_instrument_key
                    lot_size = LOT_MAP.get(ct.index, 65)
                    # P0-3: protect only the CURRENT OPEN quantity — any
                    # broker-confirmed partial-exit fill reduces what is held.
                    qty = ct.remaining_open_qty(lot_size)
                    if qty <= 0:
                        counts["skipped"] += 1
                        logger.info(
                            "CopiedTrade %d: fully exited (fill=%s) — no SL needed",
                            ct.id,
                            int(ct.exit_fill_qty_actual or 0),
                        )
                        continue
                    instrument_key = get_instrument_key(
                        ct.index, ct.strike, ct.direction, ct.created_at
                    )
                    if instrument_key and ct.sl_price:
                        sl_limit = round(float(ct.sl_price) * 0.97, 2)
                        resp = svc.place_sl_sell(
                            instrument_key, qty, float(ct.sl_price), sl_limit
                        )
                        if resp.get("status") == "success":
                            new_id = resp["data"]["order_id"]
                            ct.sl_order_id = new_id
                            ct.save(update_fields=["sl_order_id"])
                            counts["recreated"] += 1
                            logger.info(
                                "CopiedTrade %d: SL recreated → %s", ct.id, new_id
                            )
                        else:
                            counts["errors"] += 1
                    else:
                        counts["skipped"] += 1
                except Exception as e:
                    logger.error("CopiedTrade %d SL recreation error: %s", ct.id, e)
                    counts["errors"] += 1
        except Exception as e:
            logger.error("protect CopiedTrade %d error: %s", ct.id, e)
            counts["errors"] += 1

    return counts
