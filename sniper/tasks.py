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


@shared_task(name="sniper.intraday_refresh", bind=True, max_retries=0)
def intraday_refresh(self):
    """Capture the first-5-minute reference and advance the Intraday Sniper.

    Runs every minute 09:00-14:59 IST. Before 09:20 it just waits; the first
    tick after the candle closes locks in the CE/PE premiums (idempotent), and
    later ticks confirm the focus signal. Signal-only — never places orders.
    """
    from sniper.intraday.engine import compute_intraday_sniper

    results = []
    for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
        try:
            payload = compute_intraday_sniper(idx)
            status = payload.get("status") or payload.get("state")
            results.append(f"{idx}:{status}:{payload.get('signal') or '—'}")
        except Exception as exc:
            logger.error("Intraday sniper refresh failed for %s: %s", idx, exc)
            results.append(f"{idx}:ERR:{exc}")
    return ", ".join(results)
