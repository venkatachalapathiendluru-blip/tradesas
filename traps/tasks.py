"""Celery tasks for the traps module — isolated, won't affect existing tasks."""

import logging
from django.conf import settings
from django.utils import timezone
from datetime import timedelta
from celery import shared_task

logger = logging.getLogger(__name__)

INDICES = ["NIFTY", "BANKNIFTY", "SENSEX"]


def _capture_with_retry(func, index: str, retries: int = 2, delay: float = 5.0) -> int:
    """Run a capture function with minimal retry on transient failure.

    The 1-minute/5-minute beat cadence is the outer retry loop; this inner
    retry handles a single transient failure (broker hiccup, Redis blip)
    without waiting for the next tick. Dedup guards upstream ensure a retried
    run cannot double-write rows.
    """
    import time as _t
    from django.db import InterfaceError, OperationalError

    for attempt in range(retries + 1):
        try:
            return func(index) or 0
        except (InterfaceError, OperationalError) as e:
            logger.warning(
                "Capture %s(%s) attempt %d failed (DB blip): %s",
                getattr(func, "__name__", func), index, attempt + 1, e,
            )
            if attempt < retries:
                _t.sleep(delay)
        except Exception as e:
            # Non-DB errors are not retried — they are deterministic and the
            # beat cadence will retry shortly.
            logger.warning(
                "Capture %s(%s) failed: %s",
                getattr(func, "__name__", func), index, e,
            )
            return 0
    return 0


@shared_task(name="traps.snapshot_oi_flow", ignore_result=True)
def snapshot_oi_flow():
    """Snapshot option chain OI every 5 min for flow analysis."""
    from .oi_flow import take_snapshot

    total = 0
    for idx in INDICES:
        n = _capture_with_retry(take_snapshot, idx)
        total += n
    _heartbeat("hb:traps:snapshot_oi_flow")
    logger.info("OI snapshots saved: %d rows across %d indices", total, len(INDICES))


@shared_task(name="traps.fetch_intraday_candles", ignore_result=True)
def fetch_intraday_candles():
    """Refresh VWAP + Volume Profile cache from Upstox intraday candles every 2 min."""
    from .intraday_data import get_intraday_levels
    from django.core.cache import cache

    for idx in INDICES:
        try:
            cache.delete(f"intraday_levels_{idx}")  # force refresh
            result = get_intraday_levels(idx)
            if result.get("has_data"):
                logger.info(
                    "Intraday %s: VWAP=%.0f POC=%.0f candles=%d",
                    idx,
                    result["vwap"],
                    result["poc"],
                    result["candles_count"],
                )
        except Exception as e:
            logger.warning("Intraday fetch failed for %s: %s", idx, e)


@shared_task(name="traps.capture_orderflow", ignore_result=True)
def capture_orderflow():
    """Capture bid/ask/volume orderflow every 1 min for CVD computation."""
    from .cvd_engine import capture_orderflow as _capture

    total = 0
    for idx in INDICES:
        n = _capture_with_retry(_capture, idx)
        total += n
    _heartbeat("hb:traps:capture_orderflow")
    logger.info("Orderflow bars saved: %d rows across %d indices", total, len(INDICES))


@shared_task(name="traps.detect_traps", ignore_result=True)
def detect_traps():
    """Run trap detectors for all indices and save signals."""
    from .detector import detect_all_traps, save_signals

    for idx in INDICES:
        try:
            signals = detect_all_traps(idx)
            save_signals(idx, signals)
            if signals:
                logger.info("Trap signals for %s: %d detected", idx, len(signals))
        except Exception as e:
            logger.warning("Trap detection failed for %s: %s", idx, e)


@shared_task(name="traps.compute_daily_levels", ignore_result=True)
def compute_daily_levels():
    """Compute Smart Money levels at 8:45 AM daily."""
    from .smart_money import compute_and_save_levels

    for idx in INDICES:
        try:
            n = compute_and_save_levels(idx)
            logger.info("Smart money levels for %s: %d saved", idx, n)
        except Exception as e:
            logger.warning("SMC level computation failed for %s: %s", idx, e)


@shared_task(name="traps.cleanup_old_snapshots", ignore_result=True)
def cleanup_old_snapshots():
    """Delete OI snapshots and orderflow bars older than the retention window.

    Retention is settings-driven (``RETAIN_OPTION_TAPE_DAYS``, default 45) —
    the 1-minute option tape is historical market memory per
    DATA_RETENTION_POLICY_2026-09-11 and must not evaporate after 3 days.
    """
    from .models import OISnapshot, OrderFlowBar

    days = getattr(settings, "RETAIN_OPTION_TAPE_DAYS", 45)
    cutoff = timezone.now() - timedelta(days=days)
    d1, _ = OISnapshot.objects.filter(timestamp__lt=cutoff).delete()
    d2, _ = OrderFlowBar.objects.filter(timestamp__lt=cutoff).delete()
    logger.info(
        "Cleanup: deleted %d OI snapshots + %d orderflow bars older than %d days",
        d1, d2, days,
    )


@shared_task(name="traps.record_session_coverage", ignore_result=True)
def record_session_coverage():
    """EOD ledger update — persist expected/observed coverage for today's sessions.

    Runs after market close so each (index, session_date) has a definitive
    completeness record in CaptureSession. Non-trading days are skipped
    (expected_minutes == 0 → no row written).
    """
    from .session_coverage import upsert_coverage, expected_minutes
    import pytz

    ist_date = timezone.now().astimezone(pytz.timezone("Asia/Kolkata")).date()
    if expected_minutes(ist_date) == 0:
        logger.info("Session coverage: %s is not a trading day — skipped", ist_date)
        return
    for idx in INDICES:
        try:
            data = upsert_coverage(idx, ist_date)
            logger.info(
                "Session coverage %s %s → %s (%d/%d min, %.1f%%)",
                idx, ist_date, data["status"],
                data["observed_minutes"], data["expected_minutes"],
                data["completeness_pct"],
            )
        except Exception as e:
            logger.warning("Session coverage failed for %s: %s", idx, e)


def _heartbeat(key: str) -> None:
    """Record a capture-consumer heartbeat (Redis, 10-min TTL).

    Feeds the pipeline watchdog pattern already used by
    ``marketdata.pipeline_watchdog`` (hb:* keys) — lets ops see at a glance
    whether the capture consumer is actually running.
    """
    import time as _t
    from django.core.cache import cache

    try:
        cache.set(key, _t.time(), timeout=600)
    except Exception:
        pass
