"""
Position Reconciler — compares broker live positions against DB records.

Run every 2 minutes during market hours via Celery task.

Detects and auto-corrects:
  - DB=OPEN but broker shows qty=0 (closed externally — margin call, circuit breaker)
  - DB=OPEN but buy order was rejected (order never filled)
  - DB qty ≠ broker qty (partial fill not tracked)

On any mismatch: auto-correct the DB and log an alert for the user.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Dict, List

from django.utils import timezone

logger = logging.getLogger(__name__)


@dataclass
class BrokerPosition:
    instrument_key: str
    quantity: int
    avg_price: float
    ltp: float = 0.0
    pnl: float = 0.0


@dataclass
class ReconcileResult:
    user_id: int
    checked: int = 0
    corrected: int = 0
    alerts: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def _normalize_instrument_id(raw) -> str:
    """
    Comparable ``EXCHANGE|TOKEN`` (upper-case) for broker-vs-DB matching.

    The exchange is kept so NSE_FO|123 never equals BSE_FO|123 (the numeric
    token alone is not unique across exchanges). Upstox documents
    ``instrument_token`` in pipe form for positions and orders; a bare token
    can't be attributed safely and normalizes to "" (never matches — a
    missing match blocks decisions instead of reading as flat).
    """
    from autotrade.services.order_outcome import contract_id

    return contract_id(raw)


def _parse_broker_positions(rows: list) -> Dict[str, BrokerPosition]:
    """
    Parse the list returned by svc.get_positions() into a dict keyed by
    instrument_token (normalized to EXCHANGE|TOKEN).
    Only MIS (intraday) positions are considered.
    """
    positions: Dict[str, BrokerPosition] = {}
    for row in rows or []:
        product = str(row.get("product", "")).upper()
        if product not in ("I", "MIS", "INTRADAY"):
            continue
        # Upstox v2 uses instrument_token as the key field in positions
        ikey = _normalize_instrument_id(
            row.get("instrument_token") or row.get("instrument_key") or ""
        )
        if not ikey:
            continue
        qty = int(row.get("quantity", 0) or 0)
        positions[ikey] = BrokerPosition(
            instrument_key=ikey,
            quantity=qty,
            avg_price=float(row.get("average_price", 0) or 0),
            ltp=float(row.get("last_price", 0) or row.get("ltp", 0) or 0),
            pnl=float(row.get("pnl", 0) or 0),
        )
    return positions


def _close_trade_from_reconciler(trade, exit_price: float, reason: str) -> None:
    """Thin wrapper to close a trade from the reconciler without circular import."""
    from autotrade.tasks import _close_trade

    _close_trade(trade, exit_price, reason)


def reconcile_user(profile) -> ReconcileResult:
    """
    Reconcile all live OPEN trades for one user against broker positions.
    Skips paper-mode profiles (no broker to compare against).
    """
    from autotrade.models import AutoTrade

    result = ReconcileResult(user_id=profile.user_id)

    if profile.paper_mode:
        return result
    if not profile.upstox_access_token:
        return result

    try:
        from autotrade.services.upstox_orders import UpstoxOrderService

        svc = UpstoxOrderService(profile.upstox_access_token)
    except Exception as e:
        result.errors.append(f"Broker service creation failed: {e}")
        return result

    # Fetch broker position list; ok=False keeps a failed read from looking
    # like "no positions" (checked read, audit B1).
    try:
        positions_ok, broker_rows = svc.get_positions_checked()
        broker_by_key = _parse_broker_positions(broker_rows)
    except Exception as e:
        result.errors.append(f"get_positions failed: {e}")
        return result
    if not positions_ok:
        # No per-trade decision on an unreadable book: an empty list would
        # otherwise make every open trade look "missing at the broker".
        result.errors.append("broker positions unreadable — reconciliation skipped")
        return result

    open_trades = list(
        AutoTrade.objects.filter(user=profile.user, status="OPEN", paper_trade=False)
    )
    result.checked = len(open_trades)

    for trade in open_trades:
        try:
            _reconcile_trade(svc, trade, broker_by_key, result)
        except Exception as e:
            err = f"Trade {trade.id} reconcile error: {e}"
            logger.error(err)
            result.errors.append(err)

    if positions_ok:
        _report_untracked_positions(profile, broker_rows, result)
    return result


def _report_untracked_positions(profile, rows, result: ReconcileResult) -> None:
    """Broker holdings with no local live trade — e.g. a fill whose BUY reply
    was lost (audit B1/B2). Alert only; never trade on them."""
    from autotrade.models import AutoTrade

    tracked = {
        _normalize_instrument_id(k)
        for k in AutoTrade.objects.filter(
            user=profile.user, paper_trade=False, status__in=("OPEN", "PENDING", "BROKER_FAILED")
        ).values_list("instrument_token", flat=True)
    }
    for row in rows or []:
        raw = row.get("instrument_token") or row.get("instrument_key") or ""
        qty = int(row.get("quantity") or 0)
        if qty and _normalize_instrument_id(raw) not in tracked:
            msg = (f"UNTRACKED broker position: {qty} x {raw} (user {profile.user_id}) has no local "
                   "live trade — manual review, no automatic action")
            logger.critical(msg)
            result.alerts.append(msg)


def _reconcile_trade(
    svc, trade, broker_by_key: Dict[str, BrokerPosition], result: ReconcileResult
) -> None:
    from autotrade.models import AutoTrade

    # Both sides normalized to EXCHANGE|TOKEN (case-insensitive); the exchange
    # is kept so NSE_FO|123 never matches BSE_FO|123. No match → the trade is
    # treated as not listed (Case 2/3), never as flat.
    broker_pos = broker_by_key.get(_normalize_instrument_id(trade.instrument_token))

    # ── Case 1: Broker says qty=0 → position squared off externally ──────────
    # Closed through the shared exit routine: it retires this trade's resting
    # stop (confirmed) and books the broker's own fill price — or leaves the
    # price unresolved — instead of the LTP / entry price.
    if broker_pos is not None and broker_pos.quantity == 0:
        from autotrade.services.broker_adapter import UpstoxAdapter
        from autotrade.services.live_exit import CLOSED, exit_live_position

        res = exit_live_position(trade, UpstoxAdapter(trade.user.autotrade_profile), kind="X")
        if res.state != CLOSED:
            msg = (f"[Reconciler] Trade {trade.id}: broker qty=0 but not closed — {res.state}: {res.detail}")
            logger.critical(msg)
            result.alerts.append(msg)
            return
        price = res.exit_price
        msg = (
            f"[Reconciler] Trade {trade.id} ({trade.index} {trade.strike} "
            f"{trade.option_type}): broker qty=0 — closed externally. "
            + (f"DB closing at broker fill ₹{price:.2f}." if price else "Exit price UNRESOLVED.")
        )
        logger.warning(msg)
        result.alerts.append(msg)
        _close_trade_from_reconciler(trade, price, "MANUAL")
        result.corrected += 1
        return

    # ── Case 2: No broker record — check if original buy order was rejected ───
    if broker_pos is None and trade.buy_order_id:
        try:
            order_resp = svc.get_order_status(trade.buy_order_id)
            data = order_resp.get("data", {})
            if isinstance(data, list):
                data = data[0] if data else {}
            order_status = str(data.get("status", "")).lower()
            _filled = int(data.get("filled_quantity") or 0)
            if order_status in ("rejected", "cancelled") and _filled > 0:
                # A cancelled order can still have filled part — never "unfilled".
                msg = (
                    f"[Reconciler] Trade {trade.id}: buy order {trade.buy_order_id} was "
                    f"{order_status} after filling {_filled} — not marked FAILED; contract "
                    "not listed in broker positions — manual review"
                )
                logger.critical(msg)
                result.alerts.append(msg)
                return
            if order_status in ("rejected", "cancelled"):
                msg = (
                    f"[Reconciler] Trade {trade.id}: buy order "
                    f"{trade.buy_order_id} was {order_status}. Marking FAILED."
                )
                logger.warning(msg)
                result.alerts.append(msg)
                trade.status = "FAILED"
                trade.notes = (
                    trade.notes or ""
                ) + f" | Order {order_status} (reconciler)"
                trade.last_reconciled_at = timezone.now()
                trade.save(update_fields=["status", "notes", "last_reconciled_at"])
                result.corrected += 1
                return
        except Exception as oe:
            logger.debug("Order status check failed for trade %d: %s", trade.id, oe)

    # ── Case 3: Quantity mismatch (partial fill not tracked) ──────────────────
    # Compare against the AUTHORITATIVE remaining open quantity so a confirmed
    # T1 half-exit (broker confirms 50 sold of 100, but the buy leg was a full
    # 100) is not mis-flagged as a buy-leg partial fill. A mismatch is only real
    # when broker qty < the remaining open qty per DB facts.
    _expected_qty = trade.remaining_open_qty()
    if (
        broker_pos is not None
        and 0 < broker_pos.quantity < _expected_qty
        and not trade.is_partial_fill
    ):
        msg = (
            f"[Reconciler] Trade {trade.id}: expected qty={_expected_qty} but "
            f"broker qty={broker_pos.quantity} — possible partial fill."
        )
        logger.warning(msg)
        result.alerts.append(msg)
        trade.is_partial_fill = True
        trade.notes = (trade.notes or "") + (
            f" | Qty mismatch at reconcile: expected={_expected_qty} broker={broker_pos.quantity}"
        )
        trade.last_reconciled_at = timezone.now()
        trade.save(update_fields=["is_partial_fill", "notes", "last_reconciled_at"])
        return

    # ── Case 4: All good ───────────────────────────────────────────────────────
    trade.last_reconciled_at = timezone.now()
    trade.save(update_fields=["last_reconciled_at"])


def reconcile_all_live_users() -> dict:
    """
    Run reconciliation for every live-mode enabled user that has open trades.
    Called by the Celery task every 2 minutes.
    """
    from autotrade.models import AutoTradeProfile

    profiles = AutoTradeProfile.objects.filter(paper_mode=False, enabled=True).exclude(
        upstox_access_token=""
    )

    total_checked = 0
    total_corrected = 0
    all_alerts: List[str] = []

    for profile in profiles:
        res = reconcile_user(profile)
        total_checked += res.checked
        total_corrected += res.corrected
        all_alerts += res.alerts

    return {
        "profiles_checked": profiles.count(),
        "trades_checked": total_checked,
        "trades_corrected": total_corrected,
        "alerts": all_alerts,
    }
