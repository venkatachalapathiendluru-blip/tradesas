"""Celery tasks for the traps module — isolated, won't affect existing tasks."""

import logging
from celery import shared_task

logger = logging.getLogger(__name__)

INDICES = ["NIFTY", "BANKNIFTY", "SENSEX"]


@shared_task(name="traps.snapshot_oi_flow", ignore_result=True)
def snapshot_oi_flow():
    """Snapshot option chain OI every 5 min for flow analysis."""
    from .oi_flow import take_snapshot

    total = 0
    for idx in INDICES:
        try:
            n = take_snapshot(idx)
            total += n
        except Exception as e:
            logger.warning("OI snapshot failed for %s: %s", idx, e)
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
        try:
            n = _capture(idx)
            total += n
        except Exception as e:
            logger.warning("Orderflow capture failed for %s: %s", idx, e)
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
    """Delete OI snapshots and orderflow bars older than 3 days."""
    from .models import OISnapshot, OrderFlowBar
    from django.utils import timezone
    from datetime import timedelta

    cutoff = timezone.now() - timedelta(days=3)
    d1, _ = OISnapshot.objects.filter(timestamp__lt=cutoff).delete()
    d2, _ = OrderFlowBar.objects.filter(timestamp__lt=cutoff).delete()
    logger.info("Cleanup: deleted %d OI snapshots + %d orderflow bars", d1, d2)
