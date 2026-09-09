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

# How far back to search broker history for an uncertain submission.
RECONCILE_WINDOW_S = 60 * 15


def search_recent_buy(
    profile, instrument_key: str, qty: int, window_s: int = RECONCILE_WINDOW_S
):
    """Boundary: return a matching broker buy order (dict) or None.

    Uses REST order history (date-range) when available. Live calls can fail
    (token expired, network) — treat failure as "not found" (no fabrication of
    an order id) and log. App tests drive this with mock adapters.
    """
    token = getattr(profile, "upstox_access_token", "")
    if not token:
        return None
    try:
        from autotrade.services.upstox_orders import UpstoxOrderService

        svc = UpstoxOrderService(token)
        orders = svc.get_order_history_recent(window_s)
    except Exception as exc:
        logger.warning("Order-history reconciliation unavailable: %s", exc)
        return None
    for o in orders or []:
        _why = str(o.get("tag") or "")
        _instr = str(o.get("instrument_token") or "")
        _txn = str(o.get("transaction_type") or "").upper()
        if _txn != "BUY":
            continue
        if _instr and instrument_key and _instr != instrument_key:
            continue
        if "TA_FAST" in _why and not o.get("order_id"):
            continue
        if "TA_FAST" in _why or (o.get("order_id") and int(o.get("quantity") or 0) == int(qty)):
            return o
    return None


def reconcile_unknown_submissions() -> int:
    """Move execution_state=UNKNOWN trades survive-broker lookups.

    Broker-confirmed buy order (REST history) recovered → bump to ACCEPTED so
    verify_pending_fills can confirm the actual fill. Still missing after the
    claim TTL → left UNKNOWN (safe, inert; nothing trades on it).
    """
    from autotrade.models import AutoTrade

    unknowns = AutoTrade.objects.filter(
        execution_state="UNKNOWN",
        paper_trade=False,
        buy_order_id="",
    ).select_related("user__autotrade_profile")

    recovered = 0
    for trade in unknowns:
        try:
            profile = trade.user.autotrade_profile
            found = search_recent_buy(
                profile, trade.instrument_token, trade.quantity
            )
            if not found or not found.get("order_id"):
                continue
            trade.buy_order_id = str(found["order_id"])
            trade.execution_state = "ACCEPTED"
            trade.status = "OPEN"
            trade.notes = (trade.notes or "") + (
                f" | reconciled: found {found['order_id']} in broker history"
            )
            trade.save(update_fields=["buy_order_id", "execution_state", "status", "notes"])
            recovered += 1
            logger.info(
                "Reconciled uncertain submission trade=%s order=%s",
                trade.id, found["order_id"],
            )
        except Exception as exc:
            logger.warning("Reconcile failed trade=%s: %s", getattr(trade, "id", "?"), exc)
    return recovered