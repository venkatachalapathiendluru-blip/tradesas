"""
sniper/tasks.py

Scheduled computation of SniperLevel rows.

Why this exists: the signal engine's confidence score takes up to 25 of its
100 points from today's SniperLevel bias (_get_sniper_bias in
accounts/signal_engine.py) — but until now the ONLY code path that computed
a SniperLevel was inside the /sniper/dashboard/ page view. On any day nobody
opened that page, the algo silently scored with sniper_pts = 0, a quarter of
its range gone. A "complete automatic" platform cannot have engine inputs
that depend on a human visiting a URL.
"""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="sniper.compute_levels", bind=True, max_retries=0)
def compute_levels(self):
    """Refresh today's SniperLevel for NIFTY + SENSEX (engine input)."""
    from datetime import date

    from sniper.views import compute_sniper_for_index

    results = []
    for idx in ("NIFTY", "SENSEX"):
        try:
            compute_sniper_for_index(record_date=date.today(), index=idx, force_update=True)
            results.append(f"{idx} ok")
        except Exception as exc:
            logger.error("Sniper level compute failed for %s: %s", idx, exc)
            results.append(f"{idx} failed")
    return ", ".join(results)
