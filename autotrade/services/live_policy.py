"""Which live (real-money) order paths may run, and when an account must stop
opening live positions (readiness review rev3, 22 Oct 2026).

Live paths blocked outright (paper is unaffected). Each stays blocked until
the missing safety piece exists — the reason text says what is missing:

* ``fast_engine`` — the bracket places full-quantity stop and target SELLs as
  soon as the LIMIT BUY is accepted, before any fill, with no broker-verified
  one-cancels-other link: an unfilled BUY, a partial fill, or the target and
  the stop both filling can leave the account short. The
  ``AUTOTRADE_FAST_LIVE_BRACKET`` switch can no longer re-enable it.
* ``copytrade`` — a follower BUY with an unclear outcome has no reconciler.
* ``fund_manager`` — client orders get no per-client trade record, so no
  fill confirmation, reconciliation or stop protection.
* ``averaging`` — an unclear or partial add (tag ``TAA{id}``) is never
  reconciled, and the stop can't be resized to a confirmed broker quantity.
* ``multi_leg`` — legs go straight to an order helper with no entry lock,
  kill re-check, stop or Paper-mode check, and SELL legs are allowed.
* every broker except Upstox — this app can't read their order book or
  positions, so it can neither confirm an exit fill nor place a stop safely.

Account entry block: a live trade that isn't settled stops new live entries
on every path until it is settled. No threshold is involved: one is enough.
"Not settled" means any of:

* entry unresolved — PENDING / BROKER_FAILED, or VALIDATING / SUBMITTING /
  UNKNOWN, or an entry BUY accepted / partly filled but not yet confirmed
  final (ACCEPTED / PARTIAL / PARTIALLY_FILLED without ``fill_verified``);
* an open trade with a broker SELL whose outcome is unknown — an exit /
  flatten SELL marked ``EXIT_SELL_UNKNOWN`` (services.live_exit) or a T1
  SELL in state UNKNOWN / SUBMITTING;
* a legacy partial-fill top-up BUY (sent before it was blocked: its fill
  was never folded into the trade, or its outcome was unknown);
* a position left by the emergency stop (``KILL_UNRESOLVED``) that the
  broker has not shown closed;
* an open live position without a broker-confirmed WORKING stop
  (``sl_order_id`` empty or ``sl_verified`` False — set only when the
  broker's book lists the stop working; services.live_protection);
* P&L that could be wrong in the daily loss limit: CLOSED with the exit price
  unresolved, or a live trade with booked P&L (CLOSED or T1 filled) whose
  entry fill price was never confirmed by the broker (``fill_price_actual``
  empty — its P&L used the decision quote), or T1 P&L booked on that basis
  (``PNL_BASIS_UNRESOLVED``).

Any error while checking refuses the entry (fail closed).

Kill switch: the profile flag is read under the entry lock, and a cache
fallback flag (set when the flag itself could not be written) is honoured
too. ``kill_recheck`` re-reads both right before a BUY is submitted, so an
entry that passed the lock just before the kill switch was activated is not
sent; any read error counts as engaged.

Entry lock: every live entry path locks the profile row and re-checks the
account and the contract (no open or unsettled live trade on the same
contract) before writing its trade row, so two paths can't both reach the
broker. That needs real row locks; on a database without SELECT FOR UPDATE
(SQLite ignores it) live entry is refused.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

BLOCKED_LIVE_PATHS = {
    "fast_engine": (
        "fast-engine live bracket is blocked: it places full-quantity stop and target SELLs before "
        "the BUY fills, with no verified broker one-cancels-other (net-short risk)"
    ),
    "copytrade": (
        "live copy trading is blocked: an unclear follower BUY has no reconciliation"
    ),
    "multi_leg": (
        "live multi-leg deploy is blocked: its legs skip the entry lock, kill-switch re-check, "
        "stop placement and Paper-mode check, and it allows SELL (option-writing) legs"
    ),
    "fund_manager": (
        "live fund-manager execution is blocked: client orders have no per-client trade record, "
        "so fills, reconciliation and stops are not managed"
    ),
    "partial_followup": (
        "live partial-fill top-up BUY is blocked: its fill can't be folded into the trade's quantity, "
        "stop and P&L, so the position is kept at the confirmed fill"
    ),
    "averaging": (
        "live averaging is blocked: an unclear or partial add is not reconciled and the stop can't "
        "be resized to a confirmed broker quantity"
    ),
}

LIVE_BROKERS = ("upstox",)

UNSETTLED_STATUSES = ("PENDING", "BROKER_FAILED")
UNSETTLED_EXEC_STATES = ("VALIDATING", "SUBMITTING", "UNKNOWN")
# Entry BUY not yet confirmed final by the broker (verify_pending_fills sets
# fill_verified once the order is filled, or cancelled/rejected after a part).
UNCONFIRMED_ENTRY_STATES = ("ACCEPTED", "PARTIAL", "PARTIALLY_FILLED")
UNRESOLVED_T1_STATES = ("UNKNOWN", "SUBMITTING")
TERMINAL_STATUSES = ("CLOSED", "FAILED", "CANCELLED")
# notes markers written by the live order paths (substring match)
EXIT_UNKNOWN_MARK = "EXIT_SELL_UNKNOWN"          # services.live_exit
TOPUP_UNKNOWN_MARK = "follow-up BUY outcome UNKNOWN"   # legacy execution_tasks rows
TOPUP_SENT_MARK = "PARTIAL_FOLLOWUP sent"        # legacy rows: top-up sent, fill never folded in
KILL_UNRESOLVED_MARK = "KILL_UNRESOLVED"         # autotrade.rms.run_emergency_stop
PNL_BASIS_MARK = "PNL_BASIS_UNRESOLVED"          # T1 P&L booked without a broker entry fill


def live_path_block(path: str) -> str:
    """Reason this live order path is blocked, or ""."""
    return BLOCKED_LIVE_PATHS.get(path, "")


def broker_live_block(profile) -> str:
    """Reason live orders are refused for this profile's broker, or ""."""
    broker = (getattr(profile, "broker", "") or "upstox").strip().lower()
    if broker in LIVE_BROKERS:
        return ""
    return (
        f"live trading is blocked for broker '{broker}': this app can't read its order book or "
        "positions, so fills can't be confirmed and stops can't be placed safely"
    )


# Written by `manage.py upstox_ip_check --record` only when the measured order
# route leaves from settings.UPSTOX_ORDER_EGRESS_IP.
EGRESS_VERIFIED_KEY = "upstox:order_egress_verified"
EGRESS_VERIFIED_TTL = 6 * 3600


def order_route() -> str:
    """"proxy" when UPSTOX_ORDER_PROXY is set, else "direct"."""
    from autotrade.services.upstox_orders import order_proxy

    return "proxy" if order_proxy() else "direct"


def order_egress_block() -> str:
    """Reason a NEW live entry is refused because the order route's public IP
    is not verified, or "". Production only (settings.IS_PRODUCTION); exits are
    never gated here — an unregistered IP is refused by Upstox itself, while
    blocking a SELL locally could strand an open position.

    UPSTOX_ORDER_EGRESS_IP alone proves nothing: a fresh record of the IP
    actually measured on the current route must match it. Whether Upstox has
    that IP registered can only be confirmed in the Upstox app itself."""
    try:
        import ipaddress

        from django.conf import settings
        from django.core.cache import cache

        if not getattr(settings, "IS_PRODUCTION", True):
            return ""
        expected = str(getattr(settings, "UPSTOX_ORDER_EGRESS_IP", "") or "").strip()
        if not expected:
            return ("live entry refused: UPSTOX_ORDER_EGRESS_IP (the static IP registered in the Upstox "
                    "app) is not configured")
        ipaddress.ip_address(expected)
        rec = cache.get(EGRESS_VERIFIED_KEY)
        if not isinstance(rec, dict):
            return ("live entry refused: the order IP is not verified — run "
                    "`manage.py upstox_ip_check --record`")
        if rec.get("ip") != expected or rec.get("route") != order_route():
            return ("live entry refused: the verified order IP or route no longer matches "
                    "UPSTOX_ORDER_EGRESS_IP / UPSTOX_ORDER_PROXY — re-run `manage.py upstox_ip_check --record`")
        return ""
    except Exception as exc:  # noqa: BLE001 - any failed check refuses the entry
        logger.error("order egress check failed: %s", exc)
        return "live entry refused: order IP check failed (fail-closed)"


def _unsettled_q():
    from django.db.models import Q

    live_open = ~Q(status__in=TERMINAL_STATUSES)
    entry_open = (
        Q(status__in=UNSETTLED_STATUSES) | Q(execution_state__in=UNSETTLED_EXEC_STATES)
    ) & live_open
    entry_unconfirmed = Q(execution_state__in=UNCONFIRMED_ENTRY_STATES, fill_verified=False) & live_open
    sell_unknown = (
        Q(notes__contains=EXIT_UNKNOWN_MARK) | Q(t1_exit_state__in=UNRESOLVED_T1_STATES)
        | Q(notes__contains=TOPUP_UNKNOWN_MARK) | Q(notes__contains=TOPUP_SENT_MARK)
        | Q(notes__contains=KILL_UNRESOLVED_MARK)
    ) & live_open
    unprotected = Q(status="OPEN") & (Q(sl_order_id="") | Q(sl_verified=False))
    unpriced_close = Q(status="CLOSED", exit_price__isnull=True)
    pnl_basis = (
        (Q(status="CLOSED") | Q(t1_exit_state__in=("FILLED", "PARTIALLY_FILLED")))
        & (Q(fill_price_actual__isnull=True) | Q(fill_price_actual__lte=0))
    ) | Q(notes__contains=PNL_BASIS_MARK)
    return entry_open | entry_unconfirmed | sell_unknown | unprotected | unpriced_close | pnl_basis


def account_entry_block(user_id, exclude_pk=None) -> str:
    """Reason new live entries are refused for this user, or ""."""
    from autotrade.models import AutoTrade

    qs = AutoTrade.objects.filter(user_id=user_id, paper_trade=False).filter(_unsettled_q())
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    row = qs.order_by("id").values(
        "id", "status", "execution_state", "exit_price", "fill_price_actual", "t1_exit_state", "notes",
        "sl_order_id", "sl_verified",
    ).first()
    if not row:
        return ""
    return f"live trade #{row['id']} {_unsettled_reason(row)} — no new live entries until it is settled"


def _unsettled_reason(row) -> str:
    notes = row.get("notes") or ""
    if row["status"] == "CLOSED" and row["exit_price"] is None:
        return "closed with its exit price unresolved (its P&L is not in the daily loss limit)"
    if KILL_UNRESOLVED_MARK in notes:
        return "was left open by the emergency stop and is not confirmed closed at the broker"
    if EXIT_UNKNOWN_MARK in notes:
        return "has an exit SELL whose broker outcome is unknown"
    if row.get("t1_exit_state") in UNRESOLVED_T1_STATES:
        return f"has a T1 SELL in state {row['t1_exit_state']}"
    if TOPUP_UNKNOWN_MARK in notes:
        return "has a partial-fill top-up BUY whose broker outcome is unknown"
    if TOPUP_SENT_MARK in notes:
        return "has a partial-fill top-up BUY whose fill was never folded into the trade"
    if row.get("status") == "OPEN" and not (row.get("sl_order_id") and row.get("sl_verified")):
        return "has no broker-confirmed working stop-loss"
    if PNL_BASIS_MARK in notes or not (row.get("fill_price_actual") or 0) > 0 and (
        row["status"] == "CLOSED" or row.get("t1_exit_state") in ("FILLED", "PARTIALLY_FILLED")
    ):
        return "booked P&L without a broker-confirmed entry fill price (daily loss limit may be wrong)"
    return f"is unresolved ({row['status']}/{row['execution_state'] or '-'})"


def contract_entry_block(user_id, index, strike, option_type, exclude_pk=None) -> str:
    """Reason a new live entry on this contract is refused (an open or
    unsettled live trade already holds it), or ""."""
    from django.db.models import Q

    from autotrade.models import AutoTrade

    qs = AutoTrade.objects.filter(
        user_id=user_id, paper_trade=False, index=str(index).upper(),
        strike=strike, option_type=str(option_type).upper(),
    ).filter(Q(status="OPEN") | _unsettled_q())
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    pk = qs.values_list("id", flat=True).first()
    if pk is None:
        return ""
    return f"live trade #{pk} already holds or is resolving {index} {strike}{option_type}"


KILL_FALLBACK_KEY = "live_kill_fallback:{uid}"


def kill_fallback_set(user_id) -> bool:
    """The cache fallback kill flag (written when the DB flag couldn't be)."""
    from django.core.cache import cache

    return bool(cache.get(KILL_FALLBACK_KEY.format(uid=user_id)))


def kill_recheck(user_id) -> str:
    """Re-read the kill switch right before a live BUY is submitted. Reason
    to NOT submit, or "". Any read error counts as engaged (fail closed)."""
    from autotrade.models import AutoTradeProfile

    try:
        row = AutoTradeProfile.objects.filter(user_id=user_id).values_list("kill_switch", flat=True).first()
        if row is None or row or kill_fallback_set(user_id):
            return "kill switch activated before submission — BUY not sent"
        return ""
    except Exception as exc:  # noqa: BLE001
        logger.error("kill switch re-check failed for user %s: %s", user_id, exc)
        return f"kill switch state unreadable ({str(exc)[:120]}) — BUY not sent (fail-closed)"


def lock_live_entry(profile, index, strike, option_type) -> str:
    """Call inside ``transaction.atomic()`` before writing a live trade row.

    Locks the profile row (held until the block ends) so every live entry
    path for this user is serialized, then re-checks broker, account and
    contract. Returns a reason to refuse, or "" to proceed."""
    from django.db import connection

    from autotrade.models import AutoTradeProfile

    if not connection.features.has_select_for_update:
        return (
            f"live entry needs database row locks (SELECT FOR UPDATE); the '{connection.vendor}' "
            "database has none, so concurrent entries can't be serialized"
        )
    if not connection.in_atomic_block:
        return "live entry check must run inside a database transaction"
    try:
        locked = AutoTradeProfile.objects.select_for_update().filter(pk=profile.pk).first()
        if locked is None or locked.kill_switch or kill_fallback_set(profile.user_id):
            return "kill switch is active (or the profile is missing) — no new live entries"
        return (
            broker_live_block(profile)
            or order_egress_block()
            or account_entry_block(profile.user_id)
            or contract_entry_block(profile.user_id, index, strike, option_type)
        )
    except Exception as exc:  # noqa: BLE001 - any failed check refuses the entry
        logger.error("live entry check failed for user %s: %s", getattr(profile, "user_id", "?"), exc)
        return f"live entry check failed — refused (fail-closed): {str(exc)[:160]}"
