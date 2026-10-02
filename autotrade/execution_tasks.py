"""
Institutional-grade execution safety Celery tasks.

  autotrade.verify_pending_fills   — every 1 min: confirm order fills from broker
  autotrade.reconcile_positions    — every 2 min: broker vs DB reconciliation
  autotrade.protect_sl_orders      — every 2 min: verify + recreate missing SL orders
  autotrade.check_circuit_breakers — every 1 min: health probes, auto-reset breakers

All tasks are guarded by:
  - settings.EXECUTION_GUARD_ENABLED feature flag (default True)
  - market hours check (9:15 AM – 3:30 PM IST, Mon–Fri)
  - individual exception handling (never bring down Celery worker)
"""

import logging
from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


def _is_market_hours() -> bool:
    import pytz

    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False
    h, m = now.hour, now.minute
    # NSE F&O closes 15:40 since 2026-08-03 (was 15:30).
    return (h == 9 and m >= 15) or (10 <= h <= 14) or (h == 15 and m <= 40)


def _guard_enabled() -> bool:
    try:
        from django.conf import settings

        return getattr(settings, "EXECUTION_GUARD_ENABLED", True)
    except Exception:
        return True


# ── 1. Order fill verification ────────────────────────────────────────────────


@shared_task(name="autotrade.verify_pending_fills", bind=True, max_retries=0)
def verify_pending_fills(self):
    """
    For every live OPEN trade where fill_verified=False, poll the broker to
    confirm actual fill price and quantity. Handle partial fills and rejections.
    """
    if not _is_market_hours():
        return "outside market hours"
    if not _guard_enabled():
        return "execution guard disabled"

    # Reconcile submission-uncertainty first (broker order history) so a
    # recovered buy order can re-enter the fill-verification loop below.
    try:
        from autotrade.services.order_reconciliation import reconcile_unknown_submissions

        reconcile_unknown_submissions()
    except Exception as exc:  # noqa: BLE001
        logger.warning("reconcile_unknown_submissions failed: %s", exc)

    from autotrade.models import AutoTrade
    from autotrade.services.upstox_orders import UpstoxOrderService
    from autotrade.services.order_fill_verifier import verify_fill, handle_partial_fill

    unverified = (
        AutoTrade.objects.filter(status="OPEN", paper_trade=False, fill_verified=False)
        .exclude(buy_order_id="")
        .select_related("user__autotrade_profile")
    )

    verified = partial = rejected = errors = 0

    for trade in unverified:
        try:
            profile = trade.user.autotrade_profile
            if not profile.upstox_access_token:
                continue

            svc = UpstoxOrderService(profile.upstox_access_token)
            result = verify_fill(svc, trade.buy_order_id, trade.quantity)

            if result.status == "FILLED":
                trade.fill_verified = True
                trade.fill_price_actual = result.fill_price
                trade.fill_qty_actual = result.filled_qty
                trade.execution_state = "FILLED"  # ACCEPTED ≠ FILLED — escalated on confirmed fill
                trade.save(
                    update_fields=[
                        "fill_verified",
                        "fill_price_actual",
                        "fill_qty_actual",
                        "execution_state",
                    ]
                )
                verified += 1

            elif result.status == "PARTIAL":
                trade.fill_price_actual = result.fill_price
                trade.fill_qty_actual = result.filled_qty
                trade.is_partial_fill = True
                trade.execution_state = "PARTIAL"
                trade.notes = (trade.notes or "") + (
                    f" | Partial fill: {result.filled_qty}/{trade.quantity} @ ₹{result.fill_price:.2f}"
                )
                trade.save(
                    update_fields=[
                        "fill_price_actual",
                        "fill_qty_actual",
                        "is_partial_fill",
                        "execution_state",
                        "notes",
                    ]
                )
                # Attempt to fill the remainder
                new_order = handle_partial_fill(
                    svc, trade.instrument_token, result.remaining_qty
                )
                if new_order:
                    trade.notes += f" | Retry order: {new_order}"
                    trade.save(update_fields=["notes"])
                partial += 1
                logger.warning(
                    "Trade %d: partial fill %d/%d @ ₹%.2f",
                    trade.id,
                    result.filled_qty,
                    trade.quantity,
                    result.fill_price,
                )

            elif result.status == "REJECTED":
                trade.status = "FAILED"
                trade.fill_verified = True
                trade.execution_state = "REJECTED"
                trade.notes = (
                    trade.notes or ""
                ) + f" | REJECTED: {result.reject_reason}"
                trade.save(
                    update_fields=[
                        "status",
                        "fill_verified",
                        "execution_state",
                        "notes",
                    ]
                )
                rejected += 1
                logger.error(
                    "Trade %d order REJECTED: %s", trade.id, result.reject_reason
                )

            elif result.status == "TIMEOUT":
                # Leave fill_verified=False so we retry next minute
                logger.warning(
                    "Trade %d fill verification timed out — will retry", trade.id
                )

        except Exception as e:
            errors += 1
            logger.error("verify_pending_fills error for trade %d: %s", trade.id, e)

    # T1 exit-leg backstop: reconcile SUBMITTING/ACCEPTED/UNKNOWN live T1 exit
    # orders against the broker. Confirmed full fills also book the risk-free
    # second half — this covers the case where ltp dropped back below T1 so the
    # monitor path no longer re-fires, and worker crashes between submit/confirm.
    try:
        from autotrade.tasks import _verify_pending_t1_exits

        t1_counts = _verify_pending_t1_exits()
    except Exception as exc:  # noqa: BLE001
        t1_counts = {}
        logger.warning("T1 exit backstop verification failed: %s", exc)

    return (
        f"fills: verified={verified} partial={partial} rejected={rejected} errors={errors}"
        + (f" t1={t1_counts}" if t1_counts else "")
    )


# ── 2. Position reconciliation ────────────────────────────────────────────────


@shared_task(name="autotrade.reconcile_positions", bind=True, max_retries=0)
def reconcile_positions(self):
    """
    Compare broker live positions against DB records.
    Auto-close DB records that the broker shows as squared off.
    """
    if not _is_market_hours():
        return "outside market hours"
    if not _guard_enabled():
        return "execution guard disabled"

    from autotrade.services.position_reconciler import reconcile_all_live_users

    try:
        result = reconcile_all_live_users()
        if result.get("alerts"):
            logger.warning("Position reconciliation alerts: %s", result["alerts"])
        return (
            f"reconcile: profiles={result['profiles_checked']} "
            f"trades={result['trades_checked']} corrected={result['trades_corrected']}"
        )
    except Exception as e:
        logger.error("reconcile_positions task error: %s", e)
        return f"error: {e}"


# ── 3. SL order protection ────────────────────────────────────────────────────


@shared_task(name="autotrade.protect_sl_orders", bind=True, max_retries=0)
def protect_sl_orders(self):
    """
    Verify SL orders are live on the broker.
    Recreate any that are missing, rejected, or cancelled.
    Promote trailing SL (T1 hit → broker SL moves to cost).
    """
    if not _is_market_hours():
        return "outside market hours"
    if not _guard_enabled():
        return "execution guard disabled"

    from autotrade.services.sl_protector import protect_all_live_positions

    try:
        counts = protect_all_live_positions()
        return (
            f"sl_protect: verified={counts['verified']} recreated={counts['recreated']} "
            f"max_hit={counts['max_hit']} errors={counts['errors']}"
        )
    except Exception as e:
        logger.error("protect_sl_orders task error: %s", e)
        return f"error: {e}"


# ── 4. Circuit breaker health check ──────────────────────────────────────────


@shared_task(name="autotrade.check_circuit_breakers", bind=True, max_retries=0)
def check_circuit_breakers(self):
    """
    Probe Redis, WS heartbeats, and broker API.
    Trip circuit breakers on failure; auto-reset when healthy again.
    """
    if not _guard_enabled():
        return "execution guard disabled"

    from autotrade.services.execution_guard import (
        CB_BROKER,
        CB_REDIS,
        CB_WS,
        trip_circuit_breaker,
        reset_circuit_breaker,
        is_circuit_open,
        check_ws_freshness,
    )

    results = {}

    # ── Redis health ──────────────────────────────────────────────────────────
    try:
        from django_redis import get_redis_connection

        get_redis_connection("default").ping()
        if is_circuit_open(CB_REDIS)[0]:
            reset_circuit_breaker(CB_REDIS)
        results["redis"] = "healthy"
    except Exception as e:
        trip_circuit_breaker(CB_REDIS, f"Redis ping failed: {e}")
        results["redis"] = f"FAILED: {e}"

    # ── WS heartbeat (market hours only) ─────────────────────────────────────
    if _is_market_hours():
        try:
            ws_ok = any(
                check_ws_freshness(idx)[0] for idx in ["NIFTY", "SENSEX", "BANKNIFTY"]
            )
            if ws_ok:
                if is_circuit_open(CB_WS)[0]:
                    reset_circuit_breaker(CB_WS)
                results["ws"] = "healthy"
            else:
                # Heartbeat ticks come from the WS-FEED thread in MainProcess;
                # Celery workers are isolated processes so the listener never fires.
                # Check if the WS-FEED thread is actually alive before tripping.
                try:
                    from optionchain.upstox_ws import _feed as _ws_feed

                    _ws_alive = _ws_feed is not None and _ws_feed._connected
                except Exception:
                    _ws_alive = False
                if _ws_alive:
                    # WS is connected — heartbeat miss is a process-isolation artifact
                    results["ws"] = "connected (no cross-process hb)"
                else:
                    trip_circuit_breaker(CB_WS, "No index has a fresh WS heartbeat")
                    results["ws"] = "STALE"
        except Exception as e:
            results["ws"] = f"check_error: {e}"
    else:
        results["ws"] = "outside market hours"

    # ── Broker API health (probe with first available live user token) ─────────
    try:
        from autotrade.models import AutoTradeProfile
        from autotrade.services.upstox_orders import UpstoxOrderService

        profile = (
            AutoTradeProfile.objects.filter(paper_mode=False, enabled=True)
            .exclude(upstox_access_token="")
            .first()
        )
        if profile:
            svc = UpstoxOrderService(profile.upstox_access_token)
            margin = svc.get_available_margin()
            if margin is not None and margin >= 0:
                if is_circuit_open(CB_BROKER)[0]:
                    reset_circuit_breaker(CB_BROKER)
                results["broker"] = "healthy"
            else:
                trip_circuit_breaker(CB_BROKER, f"Margin API returned {margin}")
                results["broker"] = f"FAILED: margin={margin}"
        else:
            results["broker"] = "no live users"
    except Exception as e:
        trip_circuit_breaker(CB_BROKER, f"Broker health check exception: {e}")
        results["broker"] = f"EXCEPTION: {e}"

    return results
