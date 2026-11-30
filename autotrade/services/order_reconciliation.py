"""
Submission-uncertainty reconciliation (Step 7/8 of the safety contract).

When a broker order API times out, the system must never blindly re-submit.
The submission claim (execution:idempotency:scope:key, held PENDING) keeps the
request key reserved, then this module reconciles broker order history against
the uncertain submission before any later submission is considered.

REST order status/history remains the reconciliation fallback; broker push
fill events (portfolio_feed) remain the higher-authority source above it.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# Minimum age before a missing BUY counts as "not filled" (the order may
# not be listed yet).
RECONCILE_WINDOW_S = 60 * 15


def _broker_books(profile) -> tuple[bool, list, bool, list]:
    """(order book ok, today's orders, positions ok, positions) — one read
    each from the documented endpoints; any failure reads as not ok."""
    token = getattr(profile, "upstox_access_token", "")
    if not token:
        return False, [], False, []
    try:
        from autotrade.services.upstox_orders import UpstoxOrderService

        svc = UpstoxOrderService(token)
        ok_book, book = svc.get_order_book_checked()
        ok_pos, positions = svc.get_positions_checked()
        return ok_book, book, ok_pos, positions
    except Exception as exc:  # noqa: BLE001 - boundary keeps the sweep safe
        logger.warning("Broker books unavailable for reconciliation: %s", exc)
        return False, [], False, []


def _taken_buy_ids(trade) -> set | None:
    """BUY order ids already owned by the user's other trades, or None when
    they can't be loaded (callers fail closed — never "nobody owns it")."""
    try:
        from autotrade.models import AutoTrade

        return {
            str(i) for i in AutoTrade.objects.filter(user_id=trade.user_id)
            .exclude(pk=trade.pk).exclude(buy_order_id="").values_list("buy_order_id", flat=True)
        }
    except Exception as exc:  # noqa: BLE001
        logger.error("Could not load matched BUY ids for trade %s: %s", getattr(trade, "id", "?"), exc)
        return None


def match_buy(book: list, trade) -> tuple[dict | None, str]:
    """This trade's BUY in today's order book: (row, how) with how = "tag",
    "order_id" (the exact BUY id this trade recorded), "none", or
    "ambiguous: …" (never guessed).

    A trade is never matched to a BUY by quantity alone: an untagged BUY of
    the same size may be the user's own manual order. A trade that recorded
    no order id and whose tag the book doesn't list stays for manual review."""
    from autotrade.services.order_outcome import order_tag, same_contract

    buys = [
        o for o in book or []
        if same_contract(o, trade.instrument_token)
        and str(o.get("transaction_type") or "").upper() == "BUY"
        and o.get("order_id")
    ]
    tag = order_tag("B", trade.id)
    own = [o for o in buys if str(o.get("tag") or "") == tag]
    if len(own) == 1:
        return own[0], "tag"
    if own:
        return None, "ambiguous: several BUYs carry this trade's tag"
    recorded = str(getattr(trade, "buy_order_id", "") or "")
    if recorded:
        rows = [o for o in buys if str(o.get("order_id")) == recorded]
        if not rows:
            return None, "none"
        taken = _taken_buy_ids(trade)
        if taken is None:
            return None, "ambiguous: matched BUY ids of other trades could not be loaded"
        if recorded in taken:
            return None, f"ambiguous: BUY {recorded} is also recorded on another trade"
        return rows[0], "order_id"
    if f"tag={tag}" in str(getattr(trade, "notes", "") or ""):
        return None, "none"            # tagged before submit; the book doesn't list it
    return None, "ambiguous: untagged trade with no recorded order id — manual review"


def search_recent_buy(
    profile, instrument_key: str, qty: int, window_s: int = RECONCILE_WINDOW_S
):
    """Boundary: the single matching BUY (dict) in today's broker order book
    (documented /order/retrieve-all), or None — also when several match.

    The date-range history this used does not exist in the Upstox docs; it
    always came back empty. Kept for callers; it matches by tag only (a
    quantity-only match could adopt the user's own manual BUY)."""
    from types import SimpleNamespace

    ok, book, _ok_pos, _pos = _broker_books(profile)
    if not ok:
        return None
    probe = SimpleNamespace(id=0, pk=None, user_id=None, instrument_token=instrument_key, quantity=qty)
    row, how = match_buy(book, probe)
    return row if how == "tag" else None


def _ist_day(dt):
    import pytz
    from django.utils import timezone

    return timezone.localtime(dt, pytz.timezone("Asia/Kolkata")).date()


def _others_open_qty(trade) -> int:
    try:
        from autotrade.models import AutoTrade

        return sum(
            t.remaining_open_qty() for t in AutoTrade.objects.filter(
                user_id=trade.user_id, paper_trade=False, status="OPEN",
                instrument_token=trade.instrument_token,
            ).exclude(pk=trade.pk)
        )
    except Exception:  # noqa: BLE001
        return 0


def _protect_now(profile, trade) -> None:
    """A recovered fill gets its broker stop now, not at the next sweep."""
    try:
        from autotrade.services.sl_protector import protect_trade
        from autotrade.services.upstox_orders import UpstoxOrderService

        result = protect_trade(UpstoxOrderService(profile.upstox_access_token), trade)
        logger.warning("Recovered trade %s stop: %s %s", trade.id, result.action, result.detail)
    except Exception as exc:  # noqa: BLE001
        logger.critical("Recovered trade %s: stop placement failed: %s — protector retries", trade.id, exc)


def reconcile_unknown_submissions() -> int:
    """Resolve execution_state=UNKNOWN entry BUYs from broker evidence only.

    * Prior-day trades are never judged against today's order book — they stay
      UNKNOWN (critical log) for a manual broker review.
    * This trade's BUY found by its tag (never by quantity alone; an
      unreadable filled quantity leaves it UNKNOWN): refused/cancelled with nothing filled → REJECTED/FAILED;
      filled (fully or partly) or still working → OPEN/ACCEPTED so fill
      verification and stop protection manage it, and a fill gets its stop
      immediately. A partial fill is recorded, never treated as unfilled.
    * No BUY of ours: REJECTED/FAILED only after the reconcile window, with
      positions readable and showing nothing beyond the user's other open
      trades on the contract. Anything ambiguous or contradictory stays
      UNKNOWN with a critical log; nothing is ever re-submitted here.
    """
    from django.utils import timezone

    from autotrade.models import AutoTrade
    from autotrade.services.order_outcome import filled_strict, held_quantity, status_of

    unknowns = AutoTrade.objects.filter(
        execution_state="UNKNOWN",
        paper_trade=False,
        buy_order_id="",
    ).select_related("user__autotrade_profile")

    now = timezone.now()
    recovered = 0
    for trade in unknowns:
        try:
            created = getattr(trade, "created_at", None)
            if created is None or _ist_day(created) != _ist_day(now):
                logger.critical(
                    "UNKNOWN trade %s is not from today — today's order book cannot resolve it; "
                    "manual broker review", trade.id,
                )
                continue
            profile = trade.user.autotrade_profile
            ok_book, book, ok_pos, positions = _broker_books(profile)
            if not ok_book:
                continue
            row, how = match_buy(book, trade)
            if how.startswith("ambiguous"):
                logger.critical("UNKNOWN trade %s: %s — left UNKNOWN", trade.id, how)
                continue
            if row is not None:
                oid, st, filled = str(row["order_id"]), status_of(row), filled_strict(row)
                if filled is None:
                    logger.critical("UNKNOWN trade %s: BUY %s filled quantity unreadable — left UNKNOWN", trade.id, oid)
                    continue
                trade.buy_order_id = oid
                if st in ("rejected", "cancelled") and filled == 0:
                    trade.execution_state = "REJECTED"
                    trade.status = "FAILED"
                    trade.notes = (trade.notes or "") + f" | reconciled: broker order {oid} was {st}, nothing filled"
                    trade.save(update_fields=["buy_order_id", "execution_state", "status", "notes"])
                    continue
                trade.execution_state = "ACCEPTED"
                trade.status = "OPEN"
                fields = ["buy_order_id", "execution_state", "status", "notes"]
                trade.notes = (trade.notes or "") + (
                    f" | reconciled ({how}): broker order {oid} {st or 'listed'}, filled {filled}/{trade.quantity}"
                )
                if 0 < filled < int(trade.quantity):
                    trade.is_partial_fill = True
                    trade.fill_qty_actual = filled
                    fields += ["is_partial_fill", "fill_qty_actual"]
                trade.save(update_fields=fields)
                recovered += 1
                logger.info("Reconciled uncertain submission trade=%s order=%s (%s)", trade.id, oid, how)
                if filled > 0:
                    _protect_now(profile, trade)
                continue
            if not ok_pos or (now - created).total_seconds() < RECONCILE_WINDOW_S:
                continue
            held = held_quantity(positions, trade.instrument_token)
            if held is not None and held > _others_open_qty(trade):
                logger.critical(
                    "UNKNOWN trade %s: broker holds %s of %s with no BUY of ours in today's book — manual review",
                    trade.id, held, trade.instrument_token,
                )
                continue
            trade.execution_state = "REJECTED"
            trade.status = "FAILED"
            trade.notes = (trade.notes or "") + (
                " | reconciled: no BUY of this trade in today's broker order book and no unexplained "
                "position — not filled"
            )
            trade.save(update_fields=["execution_state", "status", "notes"])
        except Exception as exc:
            logger.warning("Reconcile failed trade=%s: %s", getattr(trade, "id", "?"), exc)
    return recovered
