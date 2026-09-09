"""
Broker order-event authority boundary (Step 11/12 of the safety contract).

The ONE order-event authority rule encoded here:

    BROKER FILL EVENT  >  REST RECONCILIATION  >  LOCAL ASSUMPTION

- place_order() returning an order_id is ACCEPTED, never FILLED.
- a DB trade row existing is never FILLED.
- only a broker-confirmed fill (portfolio push event or REST trade
  reconciliation) may move a trade to FILLED and set actual fill
  quantity / average price.

Live Upstox Portfolio Stream is NOT connected in this codebase yet
(live authentication must be verified separately). This
module therefore provides:

  * OrderEvent          — normalized broker event
  * normalize_order_event(req) — pure parse/boundary for a raw broker event
  * apply_order_event(trade, event) — internal-state transition (no broker I/O)
  * process_order_event(trade, event) — DB-persisted transition + warnings
  * UpstoxPortfolioFeed  — clean live adapter boundary; connect() is explicitly
    NOT called anywhere while no validated live credential exists. Tests use
    mocks; no production path connects a live portfolio stream.

Nothing here fakes a live feed. Absent real credentials the boundary stays
inert and REST reconciliation (order_fill_verifier) is the fallback.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

# Internal event kinds. Upstox wire messages use update_type='order'.
EVENT_TRADE = "TRADE"
EVENT_ORDER_ACK = "ORDER_ACK"
EVENT_ORDER_REJECT = "ORDER_REJECT"
EVENT_ORDER_CANCEL = "ORDER_CANCEL"
EVENT_ORDER_MODIFY = "ORDER_MODIFY"

_EVENT_TO_STATE = {
    "ORDER_ACK": "ACCEPTED",
    "TRADE": "FILLED",  # broker-confirmed fill (partial or full)
    "ORDER_REJECT": "REJECTED",
    "ORDER_CANCEL": "CANCELLED",
    "ORDER_MODIFY": "ACCEPTED",
}


@dataclass(frozen=True)
class OrderEvent:
    order_id: str
    kind: str                       # EVENT_TRADE / EVENT_ORDER_ACK / ...
    instrument_token: str = ""
    status: str = "ACCEPTED"
    filled_qty: Optional[int] = None    # broker-confirmed filled quantity
    avg_price: Optional[float] = None   # broker-confirmed average fill price
    message: str = ""


def normalize_order_event(payload: dict) -> Optional[OrderEvent]:
    """Pure boundary: map an arbitrary broker event dict to OrderEvent.

    Returns None for malformed / missing-fields payloads (fail closed — a
    parser error must never fabricate an authoritative fill event).
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("update_type") is not None:
        if payload["update_type"] != "order" or payload.get("transaction_type") != "BUY":
            return None
        state = str(payload.get("status") or "").lower()
        if state in ("complete", "open"):
            kind = EVENT_TRADE if payload.get("filled_quantity") else EVENT_ORDER_ACK
        else:
            kind = {"rejected": EVENT_ORDER_REJECT, "cancelled": EVENT_ORDER_CANCEL,
                    "put order req received": EVENT_ORDER_ACK,
                    "validation pending": EVENT_ORDER_ACK,
                    "trigger pending": EVENT_ORDER_ACK}.get(state)
        if not kind:
            return None
        payload = {**payload, "type": kind, "filled_qty": payload.get("filled_quantity"),
                   "avg_price": payload.get("average_price"),
                   "message": payload.get("status_message", "")}
    order_id = str(payload.get("order_id") or "").strip()
    kind = str(payload.get("type") or payload.get("kind") or "").upper()
    if not order_id or kind not in _EVENT_TO_STATE:
        return None
    filled_qty = None
    if payload.get("filled_qty") is not None:
        try:
            value = payload["filled_qty"]
            filled_qty = int(value)
            if isinstance(value, bool) or filled_qty != float(value) or filled_qty < 0:
                return None
        except (TypeError, ValueError, OverflowError):
            return None
    avg_price = None
    try:
        if payload.get("avg_price") is not None or payload.get("average_price") is not None:
            avg_price = float(
                payload["avg_price"] if payload.get("avg_price") is not None
                else payload["average_price"]
            )
    except (TypeError, ValueError, OverflowError):
        return None
    if kind == EVENT_TRADE and (
        not filled_qty or avg_price is None or not math.isfinite(avg_price) or avg_price <= 0
    ):
        return None
    return OrderEvent(
        order_id=order_id,
        kind=kind,
        instrument_token=str(payload.get("instrument_token") or ""),
        status=_EVENT_TO_STATE[kind],
        filled_qty=filled_qty,
        avg_price=avg_price,
        message=str(payload.get("message") or ""),
    )


def apply_order_event(trade, event: OrderEvent, *, persist: bool = False) -> bool:
    """Internal state transition for one broker event.

    Authority: TRADE/REJECT/CANCEL events move execution_state; ACK moves
    ACCEPTED only. ACK never sets FILLED, fill fields, or position existence.

    Returns True if anything changed. When persist is False the mutation is
    applied to the in-memory object only (caller decides DB writes).
    """
    if not event.order_id or trade.buy_order_id != event.order_id:
        # Wrong instrument/order — never apply a foreign order event.
        logger.warning(
            "Ignoring order event for %s (trade %s holds %s)",
            event.order_id, getattr(trade, "id", "?"), trade.buy_order_id,
        )
        return False
    if event.instrument_token and event.instrument_token != trade.instrument_token:
        return False
    if event.kind not in _EVENT_TO_STATE:
        return False
    old_qty = trade.fill_qty_actual or 0
    if event.kind == EVENT_TRADE:
        if (event.filled_qty is None or event.filled_qty <= 0
                or event.filled_qty > trade.quantity or event.filled_qty < old_qty
                or event.avg_price is None or not math.isfinite(event.avg_price)
                or event.avg_price <= 0):
            return False
    # A delayed acknowledgement cannot erase a fill or reopen a terminal order.
    elif old_qty or trade.execution_state in ("FILLED", "REJECTED", "CANCELLED"):
        return False

    before = (
        trade.execution_state,
        trade.fill_verified,
        trade.fill_qty_actual,
        trade.fill_price_actual,
    )
    trade.execution_state = _EVENT_TO_STATE[event.kind]
    if event.kind == EVENT_TRADE:
        # Only broker-confirmed quantities/prices may become fill facts.
        if event.filled_qty is not None:
            trade.fill_qty_actual = event.filled_qty
        if event.avg_price is not None:
            trade.fill_price_actual = event.avg_price
        trade.fill_verified = event.filled_qty == trade.quantity
        trade.is_partial_fill = event.filled_qty is not None and event.filled_qty < trade.quantity
        trade.execution_state = "PARTIALLY_FILLED" if trade.is_partial_fill else "FILLED"
        if not trade.status == "OPEN":
            trade.status = "OPEN"
    elif event.kind == EVENT_ORDER_REJECT:
        trade.status = "FAILED"
        trade.fill_verified = True
        trade.notes = (trade.notes or "") + (
            f" | ORDER_REJECT: {event.message or 'broker rejected'}"
        )
    elif event.kind == EVENT_ORDER_CANCEL:
        trade.execution_state = "CANCELLED"
    changed = before != (
        trade.execution_state,
        trade.fill_verified,
        trade.fill_qty_actual,
        trade.fill_price_actual,
    )
    return changed


def process_order_event(trade, event: OrderEvent) -> bool:
    """Persist a validated broker event onto a trade row."""
    changed = apply_order_event(trade, event)
    if not changed:
        return False
    _fields = ["execution_state", "fill_verified", "is_partial_fill"]
    if event.kind == EVENT_TRADE:
        _fields += ["fill_qty_actual", "fill_price_actual", "status"]
    elif event.kind in (EVENT_ORDER_REJECT, EVENT_ORDER_CANCEL):
        _fields += ["status", "notes"]
    trade.save(update_fields=_fields)
    logger.info(
        "Order event applied: trade=%s order=%s state=%s",
        getattr(trade, "id", "?"), event.order_id, event.status,
    )
    return True


class UpstoxPortfolioFeed:
    """
    Live broker portfolio-stream adapter BOUNDARY.

    connect() is intentionally not invoked anywhere in production while no
    validated live Upstox credential exists (token expired / not re-authed).
    Wire format below follows Upstox v2 push feed typing; actual connectivity,
    heartbeats and auth handshake are exercised only through mocks in tests.
    """

    FEED_URL = "wss://api.upstox.com/v2/feed/portfolio-stream-feed"

    def __init__(self, access_token: str):
        self.access_token = access_token
        self._closed = True
        self.reconnect_count = 0

    @property
    def connected(self) -> bool:
        return not self._closed

    async def connect(self, on_event) -> None:
        raise NotImplementedError(
            "Live portfolio stream not enabled: no validated broker credential "
            "and upstream/tests never call this path."
        )

    async def close(self) -> None:
        self._closed = True
