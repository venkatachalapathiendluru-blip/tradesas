"""
VPIE Celery tasks — marketdata/vpie_tasks.py

All tasks are gated by settings.VPIE_ENABLED and swallow all exceptions
so they can never affect the existing Celery worker.
"""

import logging
from celery import shared_task

logger = logging.getLogger(__name__)
INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")


def _enabled() -> bool:
    from django.conf import settings

    return getattr(settings, "VPIE_ENABLED", True)


@shared_task(name="marketdata.vpie_reset_session", ignore_result=True)
def vpie_reset_session():
    """Reset VPIE Redis accumulators at market open (9:15 AM).  Idempotent."""
    if not _enabled():
        return
    from marketdata.services.volume_profile_engine import reset_session

    for idx in INDICES:
        try:
            reset_session(idx)
        except Exception as exc:
            logger.warning("VPIE reset error %s: %s", idx, exc)
    logger.info("VPIE: session data reset for all indices")


@shared_task(name="marketdata.vpie_cleanup_ticks", ignore_result=True)
def vpie_cleanup_ticks():
    """
    Safety-net prune: remove ZSET entries older than 60 min.
    ingest_tick() already does this per tick; this task handles edge cases
    (e.g. burst of ticks without pruning completing in time).
    """
    if not _enabled():
        return
    try:
        import time
        from marketdata.services.volume_profile_engine import (
            _r,
            _k_ticks,
            ZSET_MAX_AGE_MS,
        )

        rc = _r()
        if rc is None:
            return
        now_ms = int(time.time() * 1000)
        cutoff = now_ms - ZSET_MAX_AGE_MS
        for idx in INDICES:
            removed = rc.zremrangebyscore(_k_ticks(idx), 0, cutoff)
            if removed:
                logger.debug("VPIE: pruned %d old ticks for %s", removed, idx)
    except Exception as exc:
        logger.warning("VPIE cleanup error: %s", exc)
