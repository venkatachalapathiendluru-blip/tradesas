"""What a broker order submission proves, and what the broker's books show.

A timeout is not a rejection. Once the request may have reached the broker
the order may exist — and may have filled. Only a failure that proves the
request never left (no connection to the proxy / broker) or an explicit
broker refusal (HTTP 4xx) is definite; everything else is UNKNOWN and must be
reconciled against the broker's own order book and positions before anything
is submitted again. (Live-readiness audit B1/B2/B6, 22 Oct 2026.)

Evidence comes only from documented Upstox v2 reads (22 Oct 2026 docs):
``GET /order/retrieve-all`` (today's orders: ``instrument_token``, ``tag``,
``status``, ``filled_quantity``, ``average_price``, ``order_type``,
``transaction_type``) and ``GET /portfolio/short-term-positions`` (net
``quantity``; a position closed today stays listed with quantity 0). The docs
show the order book both wrapped (``{"status": "success", "data": [...]}``)
and as a bare list, so both are accepted and anything else fails closed.

Every order this app places carries a per-trade tag (``order_tag``) so its
outcome can be found in the order book even when the placement reply is lost.
"""
from __future__ import annotations

import math
import re

import requests

NOT_SENT = "NOT_SENT"
REJECTED = "REJECTED"
UNKNOWN = "UNKNOWN"
ACCEPTED = "ACCEPTED"

# Order-book statuses after which an order can no longer fill. Anything else
# (open, trigger pending, put/modify pending, unrecognised) counts as working.
TERMINAL_STATUSES = frozenset({"complete", "rejected", "cancelled"})
STOP_ORDER_TYPES = frozenset({"SL", "SL-M"})

# Tag kinds: B entry BUY, S broker stop, X exit SELL, F forced flatten SELL,
# T T1 half-exit SELL, G fast-engine resting target SELL.
EXIT_FILL_KINDS = ("X", "F", "S", "G")     # sells that close the final remainder
RESTING_KINDS = ("S", "G")                 # this trade's own resting SELLs


class SubmissionUncertain(RuntimeError):
    """The broker may hold this order. Reconcile it; never re-submit blindly."""


def classify_exception(exc: BaseException) -> str:
    # ConnectTimeout / ProxyError: no connection was made (or the proxy
    # refused the CONNECT), so no request bytes reached the broker.
    if isinstance(exc, (requests.exceptions.ConnectTimeout, requests.exceptions.ProxyError)):
        return NOT_SENT
    return UNKNOWN


def classify_http(status_code: int) -> str:
    """4xx = the broker refused the request; 5xx = it may have acted on it."""
    return REJECTED if 400 <= int(status_code) < 500 else UNKNOWN


def classify_reply(resp) -> tuple[str, str]:
    """(order_id, outcome) for a raw placement reply (UpstoxOrderService._post).

    ACCEPTED only with an order id; a "success" without one, an unreadable
    reply or an UNKNOWN error is UNKNOWN. An error without an outcome (older
    callers / test stand-ins) keeps its previous meaning: refused."""
    if not isinstance(resp, dict):
        return "", UNKNOWN
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    order_id = str(resp.get("order_id") or data.get("order_id") or "")
    if order_id:
        return order_id, ACCEPTED
    if resp.get("status") == "success":
        return "", UNKNOWN
    outcome = resp.get("outcome")
    return "", outcome if outcome in (NOT_SENT, REJECTED, UNKNOWN) else REJECTED


def rows_from_reply(resp) -> tuple[bool, list]:
    """(ok, rows) from a list read. Wrapped success or a bare list of objects;
    anything else — error, missing/None data, non-object rows — is not ok, so
    a failed read can never look like "no orders" / "no positions"."""
    if isinstance(resp, list):
        rows = resp
    elif isinstance(resp, dict) and resp.get("status") == "success" and isinstance(resp.get("data"), list):
        rows = resp["data"]
    else:
        return False, []
    if not all(isinstance(r, dict) for r in rows):
        return False, []
    return True, rows


def order_tag(kind: str, trade_id) -> str:
    """Per-trade order tag, e.g. TAB123 (entry BUY of trade 123). Short on
    purpose: the docs give no tag length limit (unverified), so stay small."""
    return f"TA{kind}{int(trade_id)}"


def contract_id(raw) -> str:
    """``EXCHANGE|TOKEN`` (upper-case) or "" when the exchange is missing —
    so NSE_FO|123 never equals BSE_FO|123, and a bare token never matches."""
    s = str(raw or "").strip().upper()
    if "|" not in s:
        return ""
    exch, _, token = s.partition("|")
    return s if exch and token else ""


def row_contract(row: dict) -> str:
    return contract_id(row.get("instrument_token") or row.get("instrument_key"))


def same_contract(row: dict, instrument_key: str) -> bool:
    key = contract_id(instrument_key)
    return bool(key) and row_contract(row) == key


def strict_qty(value) -> int | None:
    """A broker quantity as an int, or None when it is missing or malformed
    (null, bool, text that isn't a whole number, NaN/inf, a fraction). A
    malformed quantity is unreadable — never read as 0."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
        return int(value)
    return None


def held_quantity(positions: list, instrument_key: str) -> int | None:
    """Net quantity in one contract, or None when it can't be read.

    Only a listed row with a valid numeric quantity proves anything: 0 on a
    matching row = flat. No row, an identifier we can't match, or a missing /
    malformed quantity on any matching row proves nothing and must block."""
    rows = [r for r in positions or [] if same_contract(r, instrument_key)]
    if not rows:
        return None
    quantities = [strict_qty(r.get("quantity")) for r in rows]
    if any(q is None for q in quantities):
        return None
    return sum(quantities)


def status_of(row: dict) -> str:
    return str(row.get("status") or "").strip().lower()


def filled_of(row: dict) -> int:
    try:
        return int(row.get("filled_quantity") or 0)
    except (TypeError, ValueError):
        return 0


def filled_strict(row: dict) -> int | None:
    """filled_quantity as an int, or None when missing or malformed — callers
    that size a SELL from it treat None as "cannot establish"."""
    return strict_qty(row.get("filled_quantity"))


def is_working(row: dict) -> bool:
    return status_of(row) not in TERMINAL_STATUSES


def is_stop(row: dict) -> bool:
    return str(row.get("order_type") or "").upper() in STOP_ORDER_TYPES


def order_row(book: list, order_id: str) -> dict | None:
    if not order_id:
        return None
    for o in book or []:
        if str(o.get("order_id") or "") == str(order_id):
            return o
    return None


def tagged(book: list, tag: str) -> list:
    return [o for o in book or [] if str(o.get("tag") or "") == tag]


def working_orders(order_book: list, instrument_key: str, side: str) -> list:
    """Not-yet-terminal orders on one contract and side, from today's book."""
    return [
        o for o in order_book or []
        if same_contract(o, instrument_key)
        and str(o.get("transaction_type") or "").upper() == side.upper()
        and is_working(o)
    ]


def own_resting_sells(book: list, trade) -> list:
    """This trade's working stop / resting target SELLs: by recorded stop id
    or by this trade's S / G tag."""
    tags = {order_tag(k, trade.id) for k in RESTING_KINDS}
    sl_id = str(getattr(trade, "sl_order_id", "") or "")
    return [
        o for o in working_orders(book, trade.instrument_token, "SELL")
        if (sl_id and str(o.get("order_id") or "") == sl_id) or str(o.get("tag") or "") in tags
    ]


def fills_summary(rows: list) -> tuple[int, float | None]:
    """(filled qty, qty-weighted average price) over order rows; the price is
    None unless every filled row carries a positive average_price."""
    qty, value, priced = 0, 0.0, True
    for o in rows:
        f = filled_of(o)
        if f <= 0:
            continue
        try:
            px = float(o.get("average_price") or 0)
        except (TypeError, ValueError):
            px = 0.0
        qty += f
        if px > 0:
            value += px * f
        else:
            priced = False
    if qty <= 0 or not priced:
        return qty, None
    return qty, round(value / qty, 2)


def exit_sell_rows(book: list, trade) -> list:
    """This trade's remainder-closing SELL rows (exit / flatten / stop / fast
    target tags), any status."""
    tags = {order_tag(k, trade.id) for k in EXIT_FILL_KINDS}
    return [
        o for o in book or []
        if str(o.get("tag") or "") in tags and str(o.get("transaction_type") or "").upper() == "SELL"
    ]


def exit_fills(book: list, trade) -> tuple[int, float | None]:
    """Quantity and average price this trade has SOLD to close its remainder
    (exit / flatten / stop / fast target SELLs carrying its tags). T1 half
    sells (tag T) are accounted separately by the T1 leg."""
    return fills_summary(exit_sell_rows(book, trade))


def exit_sold_strict(book: list, trade) -> int | None:
    """Quantity already sold by this trade's tagged remainder-closing SELLs,
    or None when any of those rows has a malformed filled quantity (then a
    safe quantity to sell cannot be established)."""
    total = 0
    for o in exit_sell_rows(book, trade):
        f = filled_strict(o)
        if f is None or f < 0:
            return None
        total += f
    return total

