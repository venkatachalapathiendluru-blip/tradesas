"""
Trade Readiness Engine — Celery tasks.

  marketdata.tre_warmup_cache — every 2 min during market hours
"""

from __future__ import annotations

import logging

from celery import shared_task
from django.conf import settings

logger = logging.getLogger(__name__)
_INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")


@shared_task(name="marketdata.tre_warmup_cache", ignore_result=True)
def tre_warmup_cache() -> None:
    """
    Pre-compute TRE for all indices every 2 min during market hours.
    Aggregates VPIE, MSE, IDE results which are themselves already cached.
    """
    if not getattr(settings, "TRE_ENABLED", True):
        return

    import time
    from .tre_engine import invalidate_cache, run_tre, _TRE_CACHE

    for idx in _INDICES:
        try:
            invalidate_cache(idx)
            result = run_tre(idx)
            _TRE_CACHE[idx] = (time.time(), result)
            logger.debug(
                "TRE cache warmed %s: %s %d/100 [%s]",
                idx,
                result.get("category"),
                result.get("score", 0),
                result.get("direction"),
            )
        except Exception as exc:
            logger.debug("TRE warmup failed for %s: %s", idx, exc)
