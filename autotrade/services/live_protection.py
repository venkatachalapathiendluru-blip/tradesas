"""Broker-side stop orders for live positions (audit B2/B6, 22 Oct 2026).

One implementation for every path that places or replaces a stop — the entry
stop (automatic + manual quick-execute), the 2-minute protector, trailing
promotion and the manual "update SL" view — so an unclear broker reply is
treated the same way everywhere:

* A stop is placed with this trade's tag (``order_outcome.order_tag("S", id)``)
  so it can be found in today's order book when the placement reply is lost.
* Unclear placement → adopt the tagged stop if the book lists it working;
  otherwise hold and flag (the protector adopts or places it next cycle).
  Never a second placement in the same pass.
* Every replacement — protector, trailing promotion, post-T1 resize, manual
  update — first runs ``stop_guard`` on the broker's books, also when no stop
  id is recorded: positions must list a held quantity, the order book must be
  readable, no exit SELL may be working or unresolved (lost reply) and no
  unattributed stop may be working. This trade's own tagged stop found in the
  book is adopted and replaced, never doubled.
* Replacement retires the old stop first and only on CONFIRMED evidence
  (cancel success, or the order book / order details showing it cancelled or
  rejected). Unconfirmed → the old stop is kept and nothing new is placed, so
  two working stops can never sell the position twice (a short).
* Refused (4xx / not sent) is definite: the previous level may be restored.
* ``sl_verified`` is set only on broker evidence that the stop is WORKING
  (the order book lists it trigger-pending/open) — an accepted placement is
  not enough. Until then the position counts as unprotected and
  ``live_policy`` refuses new live entries. Every path that can leave a
  position without a confirmed stop raises a safety alert with the recovery
  steps (services.safety_alerts). (24 Oct 2026.)

Works on a small set of broker operations (``StopOps``) built from either a
BrokerAdapter or an UpstoxOrderService.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from autotrade.services.order_outcome import (
    ACCEPTED, UNKNOWN, SubmissionUncertain, classify_reply, held_quantity, is_stop,
    order_row, order_tag, status_of, working_orders,
)

logger = logging.getLogger(__name__)

PROTECTED, FLATTENED, UNPROTECTED = "PROTECTED", "FLATTENED", "UNPROTECTED"
SL_LIMIT_FACTOR = 0.97  # SL-Limit 3 % under the trigger (unchanged from tasks.py)


@dataclass
class StopOps:
    instrument_key: str
    cancel: Callable[[str], bool]                                  # True = broker confirmed
    place: Callable[[float, float, int, str], tuple[str, str]]     # → (order_id, outcome)
    order_book: Callable[[], tuple[bool, list]]                    # → (ok, rows)
    order_status: Callable[[str], str] | None = None               # lower-case status or ""
    positions: Callable[[], tuple[bool, list]] | None = None       # → (ok, rows); None = unreadable


def ops_for_adapter(adapter, instrument_key: str, product: str = "MIS") -> StopOps:
    def place(trigger, limit, qty, tag):
        try:
            oid = adapter.place_sl_sell(instrument_key, qty, trigger, limit, product=product, tag=tag)
        except SubmissionUncertain:
            return "", UNKNOWN
        except Exception as exc:  # noqa: BLE001 - non-Upstox adapters raise on refusal (previous meaning)
            logger.error("stop placement raised for %s: %s", instrument_key, exc)
            return "", "REJECTED"
        return (str(oid), ACCEPTED) if oid else ("", "REJECTED")

    def book():
        try:
            return adapter.order_book()
        except NotImplementedError:
            return False, []

    svc_factory = getattr(adapter, "_service", None)

    def positions():
        if not callable(svc_factory):
            return False, []        # broker without a positions read here
        return svc_factory().get_positions_checked()

    return StopOps(instrument_key, lambda oid: bool(adapter.cancel_order(oid)), place, book,
                   positions=positions)


def ops_for_service(svc, instrument_key: str, product_code: str = "I") -> StopOps:
    def cancel(oid):
        resp = svc.cancel_order(oid)
        return isinstance(resp, dict) and resp.get("status") == "success"

    def place(trigger, limit, qty, tag):
        try:
            reply = svc.place_sl_sell(instrument_key, qty, trigger, limit, product=product_code, tag=tag)
        except Exception as exc:  # noqa: BLE001 - a raise after sending is an unclear outcome
            logger.error("stop placement raised for %s: %s", instrument_key, exc)
            return "", UNKNOWN
        return classify_reply(reply)

    def status(oid):
        resp = svc.get_order_status(oid)
        if not (isinstance(resp, dict) and resp.get("status") == "success"):
            return ""
        data = resp.get("data")
        if isinstance(data, list):
            data = data[-1] if data else {}
        return status_of(data) if isinstance(data, dict) else ""

    return StopOps(instrument_key, cancel, place, svc.get_order_book_checked, status,
                   positions=svc.get_positions_checked)


def _note(trade, text):
    trade.notes = f"{trade.notes} | {text}" if trade.notes else text


WORKING_STOP_STATUSES = ("trigger pending", "open")


def _confirm_working(trade, ops: StopOps, order_id: str) -> bool:
    """Mark the stop verified only if the broker's order book lists it working."""
    try:
        ok, book = ops.order_book()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Trade %s: stop %s not verified (order book error: %s)", trade.id, order_id, exc)
        return False
    row = order_row(book, order_id) if ok else None
    if not row or status_of(row) not in WORKING_STOP_STATUSES:
        return False
    trade.sl_verified = True
    trade.save(update_fields=["sl_verified"])
    return True


def _alert_unprotected(trade, what: str) -> None:
    from autotrade.services.safety_alerts import RECOVERY_STOP, safety_alert

    safety_alert(
        f"stop:{trade.id}:{what}",
        f"Live trade #{trade.id} {getattr(trade, 'index', '')} {getattr(trade, 'strike', '')} "
        f"{getattr(trade, 'option_type', '')}: {what}. "
        "The position may have NO working stop-loss. " + RECOVERY_STOP.format(tag=order_tag("S", trade.id)),
        user=getattr(trade, "user", None),
    )


def _set_stop(trade, order_id: str, note: str) -> None:
    trade.sl_order_id = order_id
    trade.sl_verified = False       # protector verifies it at the broker
    _note(trade, note)
    trade.save(update_fields=["sl_order_id", "sl_verified", "notes"])


def retire_order(ops: StopOps, order_id: str) -> tuple[str, str]:
    """Cancel one resting order and prove it is dead.

    DEAD (cancel confirmed, or the broker shows it cancelled/rejected),
    TRIGGERED (it executed), ALIVE (still working) or UNKNOWN (no evidence)."""
    try:
        if ops.cancel(order_id):
            return "DEAD", "cancel confirmed"
    except Exception as exc:  # noqa: BLE001 - a raising cancel is an unconfirmed one
        logger.warning("cancel %s raised: %s", order_id, exc)
    ok, book = ops.order_book()
    row = order_row(book, order_id) if ok else None
    st = status_of(row) if row else ""
    if not st and ops.order_status:
        st = ops.order_status(order_id)
    if st in ("cancelled", "rejected"):
        return "DEAD", f"broker shows it {st}"
    if st == "complete":
        return "TRIGGERED", "broker shows it executed"
    if st:
        return "ALIVE", f"still {st} at the broker"
    return "UNKNOWN", "cancel unconfirmed and no broker record of its state"


def find_own_working_stop(ops: StopOps, trade, exclude: str = "") -> tuple[bool, str]:
    """(order book readable, id of this trade's tagged working stop or "")."""
    ok, book = ops.order_book()
    if not ok:
        return False, ""
    tag = order_tag("S", trade.id)
    for o in working_orders(book, ops.instrument_key, "SELL"):
        oid = str(o.get("order_id") or "")
        if is_stop(o) and str(o.get("tag") or "") == tag and oid and oid != exclude:
            return True, oid
    return True, ""


@dataclass
class GuardResult:
    ok: bool
    detail: str = ""
    held: int = 0
    own_stop: str = ""        # this trade's stop working at the broker ("" = none listed)


def _other_open_trades(trade) -> tuple[set, set]:
    """(stop order ids, trade ids) of the user's OTHER open live trades on the
    contract. Raises when they can't be loaded — the guard then blocks."""
    from autotrade.models import AutoTrade

    rows = AutoTrade.objects.filter(
        user_id=trade.user_id, paper_trade=False, status="OPEN",
        instrument_token=trade.instrument_token,
    ).exclude(pk=trade.pk).values_list("id", "sl_order_id")
    return {str(sl) for _i, sl in rows if sl}, {int(i) for i, _sl in rows}


def stop_guard(trade, ops: StopOps) -> GuardResult:
    """May a stop be placed for this trade now? Decided from the broker's own
    books, never assumed:

    * positions unreadable, contract not listed, malformed quantity, or flat
      → no (a stop SELL on a flat position opens a short);
    * order book unreadable → no;
    * an earlier exit SELL of this trade whose reply was lost and which the
      book does not list → no: it may exist and fill, and a stop next to it
      could sell twice. The position stays without a new stop until the SELL
      is resolved at the broker (critical log, manual) — deliberately
      unprotected rather than possibly short;
    * a SELL working on the contract that is not this trade's stop / bracket
      target or another open trade's → no (an exit is in flight);
    * an unattributed working stop → no (critical).
    Otherwise yes, with the broker-held quantity and this trade's own working
    stop (recorded id or its tag) so callers replace it instead of doubling."""
    from autotrade.services.live_exit import unresolved_exit_tags

    if ops.positions is None:
        return GuardResult(False, "broker positions can't be read for this broker — no stop placed blind")
    ok_pos, positions = ops.positions()
    if not ok_pos:
        return GuardResult(False, "broker positions unreadable — no stop placed blind")
    held = held_quantity(positions, ops.instrument_key)
    if held is None:
        return GuardResult(False, "contract not listed in broker positions, or its quantity is malformed — "
                                  "no stop placed blind")
    if held <= 0:
        return GuardResult(False, "broker holds no position — no stop placed")
    ok_book, book = ops.order_book()
    if not ok_book:
        return GuardResult(False, "order book unreadable — no stop placed blind")
    lost = unresolved_exit_tags(trade, book)
    if lost:
        logger.critical("Trade %s: exit SELL %s unresolved — no stop placed; position may be unprotected "
                        "until it is confirmed at the broker", trade.id, ", ".join(lost))
        return GuardResult(False, f"exit SELL {', '.join(lost)} outcome unknown and not in today's order book — "
                                  "no stop placed (it could sell twice); confirm at the broker (manual)")
    try:
        other_ids, other_trades = _other_open_trades(trade)
    except Exception as exc:  # noqa: BLE001
        return GuardResult(False, f"other open trades could not be loaded ({exc}) — no stop placed")
    other_tags = {order_tag(k, i) for i in other_trades for k in ("S", "G")}
    own_tag, own_target = order_tag("S", trade.id), order_tag("G", trade.id)
    recorded = str(getattr(trade, "sl_order_id", "") or "")
    own_stop = ""
    for o in working_orders(book, ops.instrument_key, "SELL"):
        oid, tag = str(o.get("order_id") or ""), str(o.get("tag") or "")
        if oid and is_stop(o) and (oid == recorded or tag == own_tag):
            if not own_stop or oid == recorded:
                own_stop = oid
            continue
        if oid in other_ids or tag in other_tags or tag == own_target:
            continue   # other trades' stops/targets, or this trade's own bracket target
        if is_stop(o):
            logger.critical("Trade %s: unattributed working stop %s on %s — no second stop placed",
                            trade.id, oid, ops.instrument_key)
            return GuardResult(False, f"unattributed working stop {oid} on the contract — no stop placed")
        return GuardResult(False, f"SELL {oid} working on the contract — no stop placed")
    return GuardResult(True, "", held, own_stop)


def place_stop(trade, ops: StopOps, trigger: float, qty: int) -> tuple[str, str]:
    """(order id, PLACED | ADOPTED | UNKNOWN | REJECTED). Never places twice."""
    trigger = float(trigger)
    oid, outcome = ops.place(trigger, round(trigger * SL_LIMIT_FACTOR, 2), int(qty), order_tag("S", trade.id))
    if oid:
        return oid, "PLACED"
    if outcome == UNKNOWN:
        _readable, found = find_own_working_stop(ops, trade)
        return (found, "ADOPTED") if found else ("", UNKNOWN)
    return "", "REJECTED"


def replace_stop(trade, ops: StopOps, trigger: float, qty: int, *,
                 restore_trigger: float | None = None, reason: str = "") -> tuple[str, str]:
    """Move this trade's broker stop to ``trigger`` for ``qty`` (capped at the
    broker-held quantity).

    Returns (state, detail): REPLACED, RESTORED (new refused, old level
    re-placed), KEPT (old stop not proven dead — untouched, nothing placed),
    TRIGGERED (old stop executed), BLOCKED (``stop_guard`` refused — nothing
    touched), UNKNOWN (replacement reply unclear — no stop recorded, nothing
    re-placed) or UNPROTECTED (refused, no restore)."""
    guard = stop_guard(trade, ops)
    if not guard.ok:
        return "BLOCKED", guard.detail
    qty = min(int(qty), guard.held)
    if qty <= 0:
        return "BLOCKED", "nothing to protect"
    # The recorded stop and this trade's tagged working stop (they differ
    # after an unclear reply) are both retired before anything new is placed.
    old = str(trade.sl_order_id or "") or guard.own_stop
    for prior in sorted({old, guard.own_stop} - {""}):
        state, why = retire_order(ops, prior)
        if state == "TRIGGERED":
            return "TRIGGERED", f"old stop {prior} executed — no replacement"
        if state != "DEAD":
            logger.warning("Trade %s: stop %s not replaced — %s", trade.id, prior, why)
            return "KEPT", f"old stop {prior} kept ({why}); no replacement placed"
    oid, how = place_stop(trade, ops, trigger, qty)
    if oid:
        _set_stop(trade, oid, f"stop {how.lower()} {oid} @ ₹{float(trigger):.2f} x{qty}" + (f": {reason}" if reason else ""))
        _confirm_working(trade, ops, oid)
        return "REPLACED", oid
    if how == UNKNOWN:
        _set_stop(trade, "", f"STOP UNKNOWN: replacement reply unclear{f' ({reason})' if reason else ''} — "
                             "protector adopts or places it; nothing re-placed")
        logger.critical("Trade %s: stop replacement outcome unknown — no stop recorded", trade.id)
        _alert_unprotected(trade, "stop replacement reply unclear (old stop already cancelled)")
        return UNKNOWN, "replacement outcome unknown"
    if old and restore_trigger:
        oid2, how2 = place_stop(trade, ops, restore_trigger, qty)
        if oid2:
            _set_stop(trade, oid2, f"SL RECREATE FAILED ({reason or 'refused'}); prior SL restored → {oid2}")
            _confirm_working(trade, ops, oid2)
            return "RESTORED", oid2
        if how2 == UNKNOWN:
            _set_stop(trade, "", "STOP UNKNOWN: restore reply unclear — protector adopts or places it")
            logger.critical("Trade %s: stop restore outcome unknown — no stop recorded", trade.id)
            _alert_unprotected(trade, "stop restore reply unclear after a refused replacement")
            return UNKNOWN, "restore outcome unknown"
    _set_stop(trade, "", f"SL RECREATE FAILED ({reason or 'refused'}); RESTORE FAILED — POSITION MAY BE UNPROTECTED")
    logger.critical("Trade %s: NO broker SL for an open position. Manual intervention required.", trade.id)
    _alert_unprotected(trade, "stop replacement refused and the previous stop could not be restored")
    return UNPROTECTED, "refused"


def place_entry_stop(adapter, trade, instrument_key, qty, sl_price, product="MIS") -> str:
    """Stop right after an accepted BUY; return PROTECTED, FLATTENED or UNPROTECTED.

    Refused → the position is flattened through the shared exit routine (fill
    confirmed before the record closes). Unclear → held and flagged; the
    protector adopts the tagged stop or places one next cycle."""
    ops = ops_for_adapter(adapter, instrument_key, product)
    oid, how = place_stop(trade, ops, float(sl_price), qty)
    if oid:
        trade.sl_order_id = oid
        trade.sl_verified = False
        if how == "ADOPTED":
            _note(trade, f"stop {oid} adopted from the order book after an unclear reply")
        trade.save(update_fields=["sl_order_id", "sl_verified", "notes"])
        _confirm_working(trade, ops, oid)
        return PROTECTED
    if how == UNKNOWN:
        _note(trade, "STOP UNKNOWN: placement reply unclear and no tagged stop listed — not flattened "
                     "(a listed-late stop plus a market sell could short); protector adopts or places it")
        trade.save(update_fields=["notes"])
        logger.critical("Trade %d: stop outcome unknown — held and flagged", trade.id)
        _alert_unprotected(trade, "entry stop-loss reply unclear and no tagged stop listed")
        return UNPROTECTED
    logger.critical("Trade %d: broker refused the stop — flattening", trade.id)
    return _flatten(adapter, trade, instrument_key, qty, product)


def _flatten(adapter, trade, instrument_key, qty, product) -> str:
    """Never leave a live position without a stop — sell it, confirm the fill."""
    from autotrade.services.broker_adapter import UpstoxAdapter

    if not isinstance(adapter, UpstoxAdapter):
        return _flatten_unverified(adapter, trade, instrument_key, qty, product)
    from autotrade.services.live_exit import CLOSED, exit_live_position
    from autotrade.tasks import _close_trade

    res = exit_live_position(trade, adapter, kind="F", require_held=True)
    if res.state == CLOSED:
        _note(trade, f"SL placement refused — position flattened ({res.detail})")
        trade.save(update_fields=["notes"])
        _close_trade(trade, res.exit_price, "SL_FAIL")
        return FLATTENED
    _note(trade, f"URGENT: stop refused and flatten not confirmed ({res.state}: {res.detail}). "
                 "Live position may be OPEN with no stop — manual broker action required.")
    trade.save(update_fields=["notes"])
    logger.critical("EMERGENCY: trade %d has no stop and its flatten is %s: %s", trade.id, res.state, res.detail)
    _alert_unprotected(trade, f"stop refused and the flatten is not confirmed ({res.state})")
    return UNPROTECTED


def _flatten_unverified(adapter, trade, instrument_key, qty, product) -> str:
    """Brokers this app can't read the order book / positions of (not
    Upstox): a flatten SELL's fill could never be confirmed, so none is sent
    and the trade is never marked CLOSED on an accepted SELL. Live entry is
    blocked for these brokers (services.live_policy); this only fires for a
    position opened before that block."""
    _note(trade, "URGENT: stop refused and this broker's fills can't be confirmed here — no flatten SELL sent. "
                 "Live position may be OPEN with no stop — manual broker action required.")
    trade.save(update_fields=["notes"])
    logger.critical("EMERGENCY: trade %d has no stop; broker %s can't confirm a flatten — manual action",
                    trade.id, getattr(getattr(adapter, "profile", None), "broker", "?"))
    _alert_unprotected(trade, "stop refused on a broker whose fills can't be confirmed here")
    return UNPROTECTED
