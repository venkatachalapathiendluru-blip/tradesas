"""
Institutional Data Engine — Celery tasks.

  marketdata.ide_download_participant_data  — 5:30 PM weekdays, NSE EOD download
  marketdata.ide_warmup_cache               — every 5 min during market hours
"""

from __future__ import annotations

import logging
from datetime import date

from celery import shared_task
from django.conf import settings

logger = logging.getLogger(__name__)

_INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")


@shared_task(name="marketdata.ide_download_participant_data", ignore_result=True)
def ide_download_participant_data() -> None:
    """
    Download NSE participant-wise OI CSV for today and persist to DB.
    Runs at 5:30 PM IST — NSE publishes EOD data around 5:00 PM.
    """
    if not getattr(settings, "IDE_ENABLED", True):
        return

    from .services.institutional_data_engine import download_participant_data

    today = date.today()
    if today.weekday() >= 5:  # Saturday / Sunday
        return

    try:
        ok = download_participant_data(today)
        if ok:
            # Invalidate cached results so next request picks up fresh data
            from .services.institutional_data_engine import invalidate_cache

            invalidate_cache()
            logger.info("IDE: participant data downloaded for %s", today)
        else:
            logger.warning("IDE: participant data download failed for %s", today)
    except Exception as exc:
        logger.warning("IDE download task error: %s", exc)


@shared_task(name="marketdata.ide_warmup_cache", ignore_result=True)
def ide_warmup_cache() -> None:
    """
    Pre-compute and cache IDE results for all indices.
    Ensures the card and API load instantly without blocking.
    """
    if not getattr(settings, "IDE_ENABLED", True):
        return

    from .services.institutional_data_engine import (
        invalidate_cache,
        run_ide,
        _IDE_CACHE,
    )
    import time

    for idx in _INDICES:
        try:
            invalidate_cache(idx)
            result = run_ide(idx)
            _IDE_CACHE[idx] = (time.time(), result)
            logger.debug(
                "IDE cache warmed %s: %s %d/100",
                idx,
                result.get("sentiment"),
                result.get("score", 0),
            )
        except Exception as exc:
            logger.debug("IDE warmup failed for %s: %s", idx, exc)
