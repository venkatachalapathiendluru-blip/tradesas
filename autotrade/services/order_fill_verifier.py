"""
Order Fill Verifier — confirms actual fill price/quantity from broker
after a market order is placed.

Polls Upstox /order/details until the order reaches a terminal state
(complete, partial, rejected, cancelled) or the poll limit is reached.

Handles partial fills by placing a follow-up order for the remainder.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

MAX_POLL_ATTEMPTS = 5
POLL_INTERVAL_S = 1.5  # total max wait: 5 × 1.5 = 7.5 seconds

# Upstox v2 order status strings (lowercase)
_TERMINAL_FILLED = {"complete"}
_TERMINAL_DEAD = {"rejected", "cancelled"}
_TERMINAL_TRADED = {"traded"}  # some Upstox versions use this
_PARTIAL_KEYWORDS = {"partial"}


@dataclass
class FillResult:
    order_id: str
    status: str  # FILLED | PARTIAL | REJECTED | TIMEOUT | ERROR
    filled_qty: int = 0
    fill_price: float = 0.0
    remaining_qty: int = 0
    is_partial: bool = False
    reject_reason: str = ""
    raw_response: dict = field(default_factory=dict)


def verify_fill(svc, order_id: str, expected_qty: int) -> FillResult:
    """
    Poll broker until the order reaches a terminal state.
    Uses svc.get_order_status(order_id) which maps to Upstox GET /order/details.
    Returns FillResult describing what actually happened.
    """
    if not order_id:
        return FillResult(
            order_id="", status="ERROR", reject_reason="No order ID provided"
        )

    for attempt in range(MAX_POLL_ATTEMPTS):
        try:
            resp = svc.get_order_status(order_id)
            if resp.get("status") != "success":
                logger.debug(
                    "Order status fetch failed (attempt %d): %s", attempt + 1, resp
                )
                time.sleep(POLL_INTERVAL_S)
                continue

            data = resp.get("data", {})
            # Upstox sometimes returns data as a list (order history, oldest
            # first) — the latest state is the last entry.
            if isinstance(data, list):
                data = data[-1] if data else {}

            raw_status = str(data.get("status", "")).lower().strip()
            filled_qty = int(data.get("filled_quantity", 0) or 0)
            avg_price = float(data.get("average_price", 0) or 0)

            # Fully filled
            if raw_status in _TERMINAL_FILLED or raw_status in _TERMINAL_TRADED:
                return FillResult(
                    order_id=order_id,
                    status="FILLED",
                    filled_qty=filled_qty or expected_qty,
                    fill_price=avg_price,
                    raw_response=data,
                )

            # Explicit partial fill status
            if any(kw in raw_status for kw in _PARTIAL_KEYWORDS):
                remaining = max(0, expected_qty - filled_qty)
                return FillResult(
                    order_id=order_id,
                    status="PARTIAL",
                    filled_qty=filled_qty,
                    fill_price=avg_price,
                    remaining_qty=remaining,
                    is_partial=True,
                    raw_response=data,
                )

            # Filled qty > 0 but < expected (implicit partial)
            if 0 < filled_qty < expected_qty:
                remaining = expected_qty - filled_qty
                return FillResult(
                    order_id=order_id,
                    status="PARTIAL",
                    filled_qty=filled_qty,
                    fill_price=avg_price,
                    remaining_qty=remaining,
                    is_partial=True,
                    raw_response=data,
                )

            # Cancelled after filling everything that was asked: a fill, not a reject.
            if raw_status in _TERMINAL_DEAD and filled_qty >= expected_qty > 0:
                return FillResult(
                    order_id=order_id,
                    status="FILLED",
                    filled_qty=filled_qty,
                    fill_price=avg_price,
                    raw_response=data,
                )

            # Rejected or cancelled with nothing filled
            if raw_status in _TERMINAL_DEAD:
                reason = (
                    data.get("status_message")
                    or data.get("rejection_reason")
                    or raw_status
                )
                return FillResult(
                    order_id=order_id,
                    status="REJECTED",
                    reject_reason=str(reason)[:200],
                    raw_response=data,
                )

            # Still pending / open — keep polling
            logger.debug(
                "Order %s status=%s filled=%d (attempt %d) — polling",
                order_id,
                raw_status,
                filled_qty,
                attempt + 1,
            )
            time.sleep(POLL_INTERVAL_S)

        except Exception as e:
            logger.warning(
                "verify_fill error attempt %d for %s: %s", attempt + 1, order_id, e
            )
            time.sleep(POLL_INTERVAL_S)

    return FillResult(
        order_id=order_id,
        status="TIMEOUT",
        reject_reason=f"Order not confirmed after {MAX_POLL_ATTEMPTS} polls ({MAX_POLL_ATTEMPTS * POLL_INTERVAL_S:.1f}s)",
    )


def handle_partial_fill(
    svc, instrument_key: str, remaining_qty: int, tag: Optional[str] = None
) -> Optional[str]:
    """
    Place a follow-up market BUY for the remaining unFilled quantity.
    Returns new order_id on success, None when the broker refused it.
    Raises SubmissionUncertain when the outcome is unclear (the order may
    exist) — the caller must not treat that as a refusal or retry blindly.
    """
    from autotrade.services.order_outcome import UNKNOWN, SubmissionUncertain, classify_reply

    if remaining_qty <= 0:
        return None
    resp = svc.place_market_buy(instrument_key, remaining_qty, **({"tag": tag} if tag else {}))
    new_id, outcome = classify_reply(resp)
    if new_id:
        logger.info("Partial fill retry: placed %s for %d units", new_id, remaining_qty)
        return new_id
    if outcome == UNKNOWN:
        raise SubmissionUncertain(f"partial-fill follow-up BUY outcome unclear: {str(resp)[:160]}")
    logger.warning("Partial fill retry order rejected: %s", resp)
    return None
