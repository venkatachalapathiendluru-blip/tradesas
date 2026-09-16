"""
mbie.tasks — Celery tasks for the realtime intelligence plane (Phase 7).

Scheduling contract (matches CLAUDE.md conventions):
  - Task name is ``mbie.realtime_ai_sweep`` and MUST match the entry added to
    ``CELERY_BEAT_SCHEDULE`` in trading_assistant/settings.py.
  - The task gates itself to market hours Mon-Fri 09:15–15:30 IST so it never
    generates insights from idle/stale post-close states.
  - The AI plane is an intelligence consumer only — it never places orders,
    never publishes ticks, and never touches the execution plane.
"""
from __future__ import annotations

import pytz
from celery import shared_task
from django.utils import timezone

from mbie.realtime_ai.monitor import realtime_ai_sweep

_MARKET_OPEN_TZ = pytz.timezone("Asia/Kolkata")


def market_open(now=None) -> bool:
    """Deterministic market-hours gate (Mon-Fri 09:15–15:30 IST)."""
    now = now or timezone.now()
    if not hasattr(now, "tzinfo") or now.tzinfo is None:
        now = timezone.make_aware(now, _MARKET_OPEN_TZ)
    now = now.astimezone(_MARKET_OPEN_TZ)
    if now.weekday() >= 5:
        return False
    hm = now.hour * 60 + now.minute
    return 9 * 60 + 15 <= hm <= 15 * 60 + 30


@shared_task(name="mbie.realtime_ai_sweep")
def realtime_ai_sweep_task(*, _now=None):
    """Beat task: run one insight cycle per index when the market is open."""
    if not market_open(_now):
        return {"status": "SKIPPED", "reason": "market_closed", "results": {}}
    return {"status": "DONE", "results": realtime_ai_sweep()}