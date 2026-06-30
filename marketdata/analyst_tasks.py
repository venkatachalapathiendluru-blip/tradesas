"""
Market Analyst AI — Celery tasks.

  marketdata.analyst_warmup_cache — every 10 min during market hours
  marketdata.analyst_morning_brief — 9:20 AM weekdays (first analysis of day)
"""

from __future__ import annotations

import logging

from celery import shared_task
from django.conf import settings

logger = logging.getLogger(__name__)
_INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")


@shared_task(name="marketdata.analyst_warmup_cache", ignore_result=True)
def analyst_warmup_cache() -> None:
    """
    Refresh Market Analyst AI for all indices every 10 minutes.
    Runs during market hours; uses LLM if ANTHROPIC_API_KEY is set,
    otherwise falls back to rule-based analysis silently.
    """
    if not getattr(settings, "ANALYST_ENABLED", True):
        return

    import time
    from .market_analyst_engine import invalidate_cache, run_analyst, _ANALYST_CACHE

    for idx in _INDICES:
        try:
            invalidate_cache(idx)
            result = run_analyst(idx)
            _ANALYST_CACHE[idx] = (time.time(), result)
            logger.info(
                "Analyst cache warmed %s: %s [%s] used_llm=%s",
                idx,
                result.get("tre_category"),
                result.get("direction"),
                result.get("used_llm"),
            )
        except Exception as exc:
            logger.debug("Analyst warmup failed for %s: %s", idx, exc)


@shared_task(name="marketdata.analyst_morning_brief", ignore_result=True)
def analyst_morning_brief() -> None:
    """
    Run the Market Analyst AI at 9:20 AM to generate the morning brief
    (5 minutes after market open, once initial price action is visible).
    Forces a fresh LLM call rather than serving cached data.
    """
    if not getattr(settings, "ANALYST_ENABLED", True):
        return

    import time
    from .market_analyst_engine import run_analyst, _ANALYST_CACHE

    for idx in _INDICES:
        try:
            result = run_analyst(idx)
            _ANALYST_CACHE[idx] = (time.time(), result)
            logger.info(
                "Analyst morning brief %s: %s | %s | used_llm=%s",
                idx,
                result.get("analyst_verdict", "")[:60],
                result.get("confidence"),
                result.get("used_llm"),
            )
        except Exception as exc:
            logger.debug("Analyst morning brief failed for %s: %s", idx, exc)
