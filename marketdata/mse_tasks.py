"""
Market Structure Engine — Celery tasks.

Tasks (feature-flag-gated at runtime):
  marketdata.mse_capture_opening_range  — runs every 5 min 9:15-9:30 AM to lock OR
  marketdata.mse_warmup_cache           — runs every 3 min to keep MSE cache warm
"""

from __future__ import annotations

import logging

from celery import shared_task
from django.conf import settings

logger = logging.getLogger(__name__)

_INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")


@shared_task(name="marketdata.mse_capture_opening_range", ignore_result=True)
def mse_capture_opening_range() -> None:
    """
    Capture and store the opening range (9:15-9:30 AM IST) for all indices.
    Runs every 5 min from 9:15 to 9:30 AM so the first pass sets it early.
    """
    if not getattr(settings, "MSE_ENABLED", True):
        return

    from .services.market_structure_engine import capture_and_store_opening_range

    for idx in _INDICES:
        try:
            result = capture_and_store_opening_range(idx)
            if result:
                logger.info(
                    "MSE OR captured %s: H=%.1f L=%.1f", idx, result[0], result[1]
                )
        except Exception as exc:
            logger.debug("MSE OR capture failed for %s: %s", idx, exc)


@shared_task(name="marketdata.mse_warmup_cache", ignore_result=True)
def mse_warmup_cache() -> None:
    """
    Pre-compute and cache MSE result for all indices every 3 minutes.
    Ensures the card loads instantly without blocking on yfinance fetch.
    """
    if not getattr(settings, "MSE_ENABLED", True):
        return

    from .services.market_structure_engine import invalidate_cache, run_mse, _MSE_CACHE
    import time

    for idx in _INDICES:
        try:
            invalidate_cache(idx)
            result = run_mse(idx)
            _MSE_CACHE[idx] = (time.time(), result)
            logger.debug(
                "MSE cache warmed %s: %s %d%%",
                idx,
                result.get("structure_type"),
                result.get("confidence", 0),
            )
        except Exception as exc:
            logger.debug("MSE warmup failed for %s: %s", idx, exc)
