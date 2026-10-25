"""One live exit routine for every close path (audit B6, 22 Oct 2026).

Target, trailing stop, time stop, software stop, manual exit, drawdown close,
end-of-day close, the reconciler and the stop-refused flatten all call
``exit_live_position``. It decides from the broker's own books, never from
"the SELL was accepted":

1. Positions must be readable and must LIST the contract with a valid
   numeric quantity. A missing row, an identifier that doesn't match, or a
   missing / malformed quantity proves nothing → BLOCKED, protection and
   record untouched. Only a listed row with quantity 0 proves flat.
2. Today's order book must be readable. A working exit SELL on the contract
   (lost reply, slow fill) → PENDING, no second SELL.
3. Flat → refused while this trade's own entry BUY is working or unresolved
   (it could still fill into an untracked position). Otherwise this trade's
   resting orders are retired (confirmed) and the trade is CLOSED at the
   average of its tagged exit fills — or with the price left unresolved when
   the book can't prove it. Never an invented price.
4. Held → what this trade's own tagged SELLs already sold is taken off the
   local remainder first (positions may lag the order book — how long is not
   documented); if they cover it, no SELL is sent. An unreadable filled
   quantity on one of those SELLs → PENDING. Then this trade's stop is
   retired on confirmed evidence only, and one tagged market SELL goes out
   for min(unsold remainder, broker held). Its fill is confirmed (order
   details) before CLOSED; a partial fill or a refusal puts a stop back on
   what is still held (through the shared stop guard); an unclear reply is
   PENDING.

``exit_preflight`` runs the same checks for the T1 half-exit SELL.

Upstox only (needs the order book); other brokers keep their previous path.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from autotrade.services.order_outcome import (
    TERMINAL_STATUSES, SubmissionUncertain, exit_fills, exit_sold_strict, held_quantity,
    is_stop, order_tag, own_resting_sells, status_of, working_orders,
)

logger = logging.getLogger(__name__)

CLOSED, PENDING, BLOCKED, PARTIAL, REJECTED = "CLOSED", "PENDING", "BLOCKED", "PARTIAL", "REJECTED"


@dataclass
class ExitResult:
    state: str
    exit_price: float | None = None     # broker-evidenced average; None = unresolved
    detail: str = ""
    order_id: str = ""


class ExitNotConfirmed(RuntimeError):
    """The position is not proven closed; the trade stays OPEN."""

    def __init__(self, result: ExitResult):
        super().__init__(f"live exit {result.state}: {result.detail}")
        self.result = result


def _note(trade, text):
    trade.notes = f"{trade.notes} | {text}" if trade.notes else text
    trade.save(update_fields=["notes"])


EXIT_UNKNOWN_MARK = "EXIT_SELL_UNKNOWN"


def unresolved_exit_tags(trade, book) -> list:
    """Tags of this trade's SELLs whose placement reply was lost and which the
    order book does not list yet: exit / flatten SELLs (notes marker) and a
    T1 SELL in state UNKNOWN. Until listed, such a SELL may still exist."""
    import re

    marked = set(re.findall(rf"{EXIT_UNKNOWN_MARK} (TA[XF]\d+)", getattr(trade, "notes", "") or ""))
    if str(getattr(trade, "t1_exit_state", "") or "") == "UNKNOWN":
        marked.add(order_tag("T", trade.id))
    listed = {str(o.get("tag") or "") for o in book or []}
    return sorted(marked - listed)


_unresolved_exit_tags = unresolved_exit_tags


def _entry_unresolved(trade, book) -> str:
    """Why this trade's entry BUY may still fill, or "": a working BUY with
    its tag or recorded id, or an entry outcome still unresolved."""
    tag, recorded = order_tag("B", trade.id), str(getattr(trade, "buy_order_id", "") or "")
    for o in working_orders(book, trade.instrument_token, "BUY"):
        if str(o.get("tag") or "") == tag or (recorded and str(o.get("order_id") or "") == recorded):
            return f"entry BUY {o.get('order_id')} is still working"
    state = str(getattr(trade, "execution_state", "") or "")
    if state in ("UNKNOWN", "SUBMITTING", "VALIDATING"):
        return f"entry BUY outcome is unresolved ({state})"
    return ""


def _blocking_sells(book, trade, own_ids) -> list:
    """Working SELLs on the contract that may be an exit in flight: anything
    that is not this trade's resting order and not another trade's stop or
    resting target (those stay; selling this trade's share is still safe)."""
    out = []
    for o in working_orders(book, trade.instrument_token, "SELL"):
        oid = str(o.get("order_id") or "")
        if oid in own_ids or is_stop(o) or str(o.get("tag") or "").startswith("TAG"):
            continue
        out.append(o)
    return out


def _closed(trade, book, remaining, detail, fallback=None) -> ExitResult:
    if remaining <= 0:
        # Nothing was left on the record (T1 sold it all): the remainder term
        # of the P&L is zero, so the entry price books exactly that — no fill
        # price is implied.
        return ExitResult(CLOSED, float(trade.entry_price or 0) or None, detail + " (nothing left open)")
    qty, px = exit_fills(book, trade)
    price = px if (px and qty == remaining) else None
    if price is None and fallback and fallback[0] == remaining and fallback[1]:
        price = round(float(fallback[1]), 2)       # this one order closed it all
    if price is None:
        detail += " — exit fill price unresolved (no broker fills covering the remainder)"
    return ExitResult(CLOSED, price, detail)


def _reprotect(trade, ops, qty, why) -> None:
    from autotrade.services.live_protection import place_stop, stop_guard

    trigger = float(trade.trailing_sl_price or trade.sl_price or 0)
    if qty <= 0 or trigger <= 0:
        logger.critical("Trade %d: %s — cannot re-place a stop (qty %s, trigger %s)", trade.id, why, qty, trigger)
        return
    guard = stop_guard(trade, ops)
    if not guard.ok:
        _note(trade, f"{why}; stop NOT re-placed ({guard.detail}) — protector retries")
        logger.critical("Trade %d: %s and the stop guard refused a stop: %s", trade.id, why, guard.detail)
        return
    if guard.own_stop:
        trade.sl_order_id = guard.own_stop
        trade.save(update_fields=["sl_order_id"])
        _note(trade, f"{why}; own stop {guard.own_stop} still working — kept")
        return
    qty = min(qty, guard.held)
    oid, how = place_stop(trade, ops, trigger, qty)
    trade.sl_order_id = oid
    trade.sl_verified = False
    trade.save(update_fields=["sl_order_id", "sl_verified"])
    if oid:
        _note(trade, f"{why}; stop re-placed {oid} x{qty}")
    else:
        _note(trade, f"{why}; stop re-place {how} — protector retries")
        logger.critical("Trade %d: %s and the stop could not be re-placed (%s)", trade.id, why, how)


def _read_books(trade, svc):
    """(blocked ExitResult or None, held, book)."""
    key = trade.instrument_token
    ok_pos, positions = svc.get_positions_checked()
    if not ok_pos:
        return ExitResult(BLOCKED, detail="broker positions unreadable — exit withheld, stop kept"), None, None
    held = held_quantity(positions, key)
    if held is None:
        return ExitResult(BLOCKED, detail=f"no broker position row for {key}, or its quantity is malformed — "
                                          "cannot prove held or flat; exit withheld, stop kept"), None, None
    if held < 0:
        logger.critical("Trade %d: broker shows a SHORT %d in %s — manual review", trade.id, held, key)
        return ExitResult(BLOCKED, detail=f"broker shows a SHORT {held} — manual review"), None, None
    ok_book, book = svc.get_order_book_checked()
    if not ok_book:
        return ExitResult(BLOCKED, detail="order book unreadable — exit withheld, stop kept"), None, None
    return None, held, book


def exit_preflight(trade, adapter, qty: int) -> tuple[bool, str]:
    """May the T1 half-exit SELL ``qty`` go out now? Same broker evidence as
    the final exit: positions list a held quantity ≥ qty, the order book is
    readable, no SELL is working or unresolved beyond this trade's resting
    stop / target, and none of this trade's tagged exit SELLs has sold
    anything (an exit is then under way — T1 would sell twice)."""
    blocked, held, book = _read_books(trade, adapter._service())
    if blocked:
        return False, blocked.detail
    lost = unresolved_exit_tags(trade, book)
    if lost:
        return False, f"SELL {', '.join(lost)} outcome unknown and not in today's order book"
    own_ids = {str(o.get("order_id") or "") for o in own_resting_sells(book, trade)}
    blocking = _blocking_sells(book, trade, own_ids)
    if blocking:
        return False, "SELL " + ", ".join(str(o.get("order_id")) for o in blocking) + " still working on the contract"
    sold = exit_sold_strict(book, trade)
    if sold is None:
        return False, "an exit SELL of this trade has an unreadable filled quantity"
    if sold > 0:
        return False, f"this trade's exit SELLs already sold {sold} — exit under way"
    if held < qty:
        return False, f"broker holds {held} < T1 quantity {qty}"
    return True, ""


def exit_live_position(trade, adapter, *, kind: str = "X", require_held: bool = False) -> ExitResult:
    from autotrade.services.live_protection import ops_for_adapter, retire_order
    from autotrade.services.order_fill_verifier import verify_fill

    svc = adapter._service()
    key = trade.instrument_token
    blocked, held, book = _read_books(trade, svc)
    if blocked:
        return blocked

    own = own_resting_sells(book, trade)
    own_ids = {str(o.get("order_id") or "") for o in own}
    blocking = _blocking_sells(book, trade, own_ids)
    if blocking:
        ids = ", ".join(str(o.get("order_id")) for o in blocking)
        return ExitResult(PENDING, detail=f"SELL {ids} still working on the contract — no new SELL until it resolves")

    remaining = trade.remaining_open_qty()
    ops = ops_for_adapter(adapter, key, trade.product_type or "MIS")

    def _retire_own(ids) -> ExitResult | None:
        for oid in sorted(ids):
            state, why = retire_order(ops, oid)
            if state == "TRIGGERED":
                return ExitResult(PENDING, detail=f"resting SELL {oid} executed — re-checked next cycle")
            if state != "DEAD":
                logger.critical("Trade %d: resting SELL %s not cancelled — %s", trade.id, oid, why)
                return ExitResult(BLOCKED, detail=f"resting SELL {oid} not cancelled ({why}) — no SELL and no "
                                                  "close (it may fill: no naked short)")
        if trade.sl_order_id:
            trade.sl_order_id = ""
            trade.save(update_fields=["sl_order_id"])
        return None

    if remaining <= 0:
        stop = _retire_own(own_ids | ({str(trade.sl_order_id)} if trade.sl_order_id else set()))
        if stop:
            return stop
        return _closed(trade, book, remaining, "record has nothing open; own resting orders retired")

    if held == 0:
        if require_held:
            return ExitResult(PENDING, detail="broker lists no quantity for the contract yet")
        entry = _entry_unresolved(trade, book)
        if entry:
            logger.critical("Trade %d: broker shows flat but %s — not closed", trade.id, entry)
            return ExitResult(BLOCKED, detail=f"broker shows flat but {entry} — it could still fill; not closed")
        stop = _retire_own(own_ids)
        if stop:
            return stop
        return _closed(trade, book, remaining, "broker shows the contract flat; no new SELL")

    # An earlier exit SELL whose reply was lost: until the order book lists
    # its tag (then it is tracked like any order) no new SELL is sent — how
    # long after a lost reply Upstox may still list the order is not
    # documented, so "it never arrived" is never assumed here.
    for tag in unresolved_exit_tags(trade, book):
        logger.critical("Trade %d: exit SELL %s outcome unresolved — no new SELL", trade.id, tag)
        return ExitResult(PENDING, detail=f"earlier SELL {tag} outcome unknown and not in today's order "
                                          "book — no new SELL; confirm at the broker (manual)")

    # What this trade's own tagged SELLs already sold comes off the remainder
    # before anything is sized from positions, which may not show it yet.
    sold = exit_sold_strict(book, trade)
    if sold is None:
        logger.critical("Trade %d: an exit SELL's filled quantity is unreadable — no new SELL", trade.id)
        return ExitResult(PENDING, detail="filled quantity of an earlier exit SELL unreadable — no new SELL "
                                          "until the order book is readable")
    unsold = remaining - sold
    if unsold <= 0:
        stop = _retire_own(own_ids)
        if stop:
            return stop
        return _closed(trade, book, remaining, f"this trade's tagged SELLs already sold {sold} ≥ remainder "
                                               f"{remaining}; no new SELL")
    qty = min(unsold, held)
    if qty <= 0:
        logger.critical("Trade %d: record has nothing open but broker holds %d", trade.id, held)
        return ExitResult(BLOCKED, detail=f"record has nothing open but the broker holds {held} — manual review")

    # Retire this trade's resting orders (stop / fast target) — confirmed only.
    stop = _retire_own(own_ids | ({str(trade.sl_order_id)} if trade.sl_order_id else set()))
    if stop:
        return stop

    try:
        sell_id = adapter.place_market_sell(key, qty, product=trade.product_type or "MIS",
                                            tag=order_tag(kind, trade.id))
    except SubmissionUncertain as exc:
        _note(trade, f"{EXIT_UNKNOWN_MARK} {order_tag(kind, trade.id)} ({str(exc)[:120]}) — no new SELL "
                     "until the order book resolves it")
        logger.critical("Trade %d: exit SELL outcome unknown — reconciled from the order book next cycle", trade.id)
        from autotrade.services.safety_alerts import RECOVERY_STOP, safety_alert

        safety_alert(
            f"exit_unknown:{trade.id}:{kind}",
            f"Live trade #{trade.id} {trade.index} {trade.strike} {trade.option_type}: exit SELL "
            f"{order_tag(kind, trade.id)} got no clear broker reply. Its stop was already retired, so the "
            "position may be OPEN with no stop until the order is found. No second SELL is sent. "
            + RECOVERY_STOP.format(tag=order_tag(kind, trade.id)),
            user=getattr(trade, "user", None),
        )
        return ExitResult(PENDING, detail="exit SELL outcome unclear")
    if not sell_id:
        _reprotect(trade, ops, qty, "exit SELL refused by the broker")
        return ExitResult(REJECTED, detail="broker refused the exit SELL; stop re-placed")
    _note(trade, f"EXIT SELL {sell_id} x{qty} (tag {order_tag(kind, trade.id)})")

    fill = verify_fill(svc, sell_id, qty)
    if fill.status == "FILLED" and int(fill.filled_qty or 0) >= qty:
        ok_book2, book2 = svc.get_order_book_checked()
        return _closed(trade, book2 if ok_book2 else [], remaining,
                       f"exit SELL {sell_id} filled x{qty}",
                       fallback=(int(fill.filled_qty or 0) + sold, fill.fill_price if not sold else None))
    if fill.status == "PARTIAL":
        if status_of(fill.raw_response or {}) not in TERMINAL_STATUSES:
            # The remainder is still working: a stop now could sell it twice.
            return ExitResult(PENDING, detail=f"exit SELL {sell_id} partly filled {fill.filled_qty}/{qty} "
                                              "and still working — no stop, no new SELL", order_id=sell_id)
        left = qty - int(fill.filled_qty or 0)
        _reprotect(trade, ops, left, f"exit SELL {sell_id} partly filled {fill.filled_qty}/{qty}")
        return ExitResult(PARTIAL, detail=f"exit SELL {sell_id} filled {fill.filled_qty}/{qty}", order_id=sell_id)
    if fill.status == "REJECTED":
        _reprotect(trade, ops, qty, f"exit SELL {sell_id} {fill.reject_reason or 'rejected'}")
        return ExitResult(REJECTED, detail=f"exit SELL {sell_id} rejected", order_id=sell_id)
    return ExitResult(PENDING, detail=f"exit SELL {sell_id} accepted; fill not confirmed — no new SELL "
                                      "until it resolves", order_id=sell_id)
