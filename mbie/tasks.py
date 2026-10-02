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

import logging

import pytz
from celery import shared_task
from django.db.models import Q
from django.utils import timezone

from mbie.realtime_ai.monitor import realtime_ai_sweep

logger = logging.getLogger(__name__)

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


# ── Trap episode writer ─────────────────────────────────────────────────────
#
# Why this exists: ``mbie.traps.services.build_trap_episode_from_signal`` was
# correct but had no production caller — only tests.  The reader at
# ``langgraph_orchestration/graph.py::retrieve_trap_evidence`` therefore always
# saw an empty list, and the trap surface was inert no matter how many
# ``TrapSignal`` rows the detector wrote.  This task is that missing writer.
#
# Safety:
#   * idempotent — ``build_trap_episode_from_signal`` is keyed on a
#     deterministic ``episode_id`` and returns the existing row on re-run;
#   * derived data only — it never edits a ``TrapSignal``;
#   * not gated on market hours, because a signal detected near the close is
#     still worth converting on the next run;
#   * never reaches the execution plane.


@shared_task(name="mbie.build_trap_episodes")
def build_trap_episodes_task(*, limit: int = 200):
    """Convert any ``TrapSignal`` that has no ``TrapEpisode`` yet.

    Returns a summary dict (not an exception) so a single malformed signal
    cannot stall the rest of the queue; per-signal failures are counted and
    named in ``errors``.
    """
    from mbie.traps.models import TrapEpisode, TrapSignal
    from mbie.traps.services import build_trap_episode_from_signal

    pending = (
        TrapSignal.objects
        .exclude(trapepisode__isnull=False)
        .order_by("created_at")
    )[: max(1, int(limit))]

    created = 0
    existing = 0
    collapsed = 0
    errors = []
    for signal in pending:
        try:
            # The queue filter above only excludes signals that already have a
            # ``trap_signal`` OneToOne row.  ``build_trap_episode_from_signal``
            # is idempotent on ``episode_id`` instead, so a pre-existing episode
            # can be found under that key even when the OneToOne is empty --
            # and the old code counted *every* such call as ``created``.  Check
            # both keys up front so the counters describe what actually happened.
            episode_id = TrapEpisode.generate_episode_id(signal)
            before = TrapEpisode.objects.filter(
                Q(trap_signal=signal) | Q(episode_id=episode_id)
            ).values_list("pk", flat=True).first()
            episode = build_trap_episode_from_signal(signal)
            if before is None:
                created += 1
            else:
                existing += 1
                if episode is not None and episode.pk != before:
                    # A different episode row was returned than the one the
                    # signal already owned: an id collision hid this signal.
                    # Surfaced rather than counted as a clean no-op.
                    collapsed += 1
        except Exception as exc:  # one bad signal must not stall the queue
            logger.warning(
                "build_trap_episodes: signal %s failed: %s", signal.pk, exc
            )
            errors.append({"trap_signal_id": signal.pk, "error": str(exc)})

    return {
        "status": "DONE" if not errors else "DONE_WITH_ERRORS",
        "scanned": len(pending),
        "created": created,
        "already_present": existing,
        "id_collisions_collapsed": collapsed,
        "errors": errors,
        "episodes_total": TrapEpisode.objects.count(),
    }


# ── Research shadow sweep ───────────────────────────────────────────────────
#
# The audit found MBIE's research stack had no production caller and no shadow
# mode.  This task is the shadow mode: it runs the P5/P12 evidence over live
# intraday data and persists evidence-only observations.  It never decides an
# entry, an exit, a strike, a quantity or a stop, and it never reaches the
# execution plane.


@shared_task(name="mbie.research_shadow_sweep")
def research_shadow_sweep_task(*, _now=None, index: str = "NIFTY", persist: bool = True):
    """One research shadow cycle, gated to market hours.

    Deliberately **not** in ``CELERY_BEAT_SCHEDULE``: research/shadow processing
    is operator-invoked only, so nothing writes to the database or spends compute
    on a schedule nobody asked for.  Run it with::

        manage.py shell -c "from mbie.tasks import research_shadow_sweep_task; \
            research_shadow_sweep_task.apply().get()"

    ``MBIE_RESEARCH_SHADOW_ENABLED=false`` disables it as a second gate.

    Returns a per-index summary.  A failure in one index is recorded and does
    not stop the others, and no failure can produce an order.
    """
    import os

    if str(os.getenv("MBIE_RESEARCH_SHADOW_ENABLED", "true")).lower() in (
        "false", "0", "no", "off",
    ):
        return {"status": "SKIPPED", "reason": "disabled_by_env", "results": {}}
    if not market_open(_now):
        return {"status": "SKIPPED", "reason": "market_closed", "results": {}}

    from mbie.shadow import run_shadow_cycle

    now = _now or timezone.now()
    results = {}
    for symbol in [s.strip().upper() for s in str(index).split(",") if s.strip()]:
        try:
            cycle = run_shadow_cycle(symbol, now, persist=persist)
            results[symbol] = {
                "observation_id": cycle.get("observation_id"),
                "event_type": cycle.get("event_type"),
                "sample_count": cycle.get("sample_count"),
                "top_score": cycle.get("top_score"),
                "data_gaps": len(cycle.get("data_gaps") or []),
                "meta_labeling": cycle.get("meta_labeling", {}).get("MBIE_decision"),
                "evidence_only": True,
            }
        except Exception as exc:
            logger.warning("research_shadow_sweep: %s failed: %s", symbol, exc)
            results[symbol] = {"error": str(exc), "evidence_only": True}
    return {"status": "DONE", "results": results}

