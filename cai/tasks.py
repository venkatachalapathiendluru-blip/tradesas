"""
cai.tasks — Celery entry points for the continuous-improvement loop.

Scheduled from ``CELERY_BEAT_SCHEDULE``:
- ``cai.run_session_audit``  — daily ~16:10, trailing session's evidence audit
- ``cai.discover_patterns``  — Sunday 06:30, recurring-pattern research pass
- ``cai.monitor_findings``   — daily 16:30, advances/stales adoption findings

Safe by construction: these tasks only READ signals/bars/outcomes and WRITE
the cai ledger.  They never place orders or mutate production parameters.
"""
from __future__ import annotations

import logging

from celery import shared_task
from django.utils import timezone

from cai import analytics

logger = logging.getLogger(__name__)


@shared_task(name="cai.run_session_audit", bind=True, acks_late=True, max_retries=0)
def run_session_audit(self, session_date=None, index="ALL", trigger="SCHEDULED"):
    """Audit the trailing (or given) trading session for all indices."""
    runs = analytics.run_session_audit(
        session_date=session_date, index=index, trigger=trigger
    )
    # Scheduled run: also audit recent sessions that were missed (machine or
    # Celery down at 16:10). Manual / dated runs audit only what was asked.
    if session_date is None and trigger == "SCHEDULED" and index == "ALL" and runs:
        try:
            for d in analytics.missed_audit_sessions(runs[0].session_date):
                logger.info("cai: catch-up audit for missed session %s", d)
                runs += analytics.run_session_audit(session_date=d, index="ALL", trigger="SCHEDULED")
        except Exception:  # noqa: BLE001 — catch-up must never break the day's audit
            logger.exception("cai: catch-up audit failed")
    task_id = getattr(getattr(self, "request", None), "id", "") or ""
    if task_id and runs:
        from cai.models import AIAuditRun

        AIAuditRun.objects.filter(pk__in=[r.pk for r in runs]).update(celery_task_id=task_id)
    return [
        {
            "run_id": r.pk,
            "index": r.index,
            "session_date": str(r.session_date),
            "status": r.status,
            "findings": r.findings_created,
            "missed": r.missed_opportunities_detected,
            "provider": r.provider,
        }
        for r in runs
    ]


@shared_task(name="cai.discover_patterns", acks_late=True, max_retries=0)
def discover_patterns(index="ALL", days=90, episode_history=False, end_date=None):
    """Weekly recurring-pattern research pass over trailing signals.

    ``episode_history=True`` opts in to cross-session Phase 2C recurrence over
    closed TradeEpisodes; ``end_date`` is an ISO date string.
    """
    created = analytics.discover_recurring_patterns(
        index=index, days=days, episode_history=episode_history, end_date=end_date
    )
    return {"patterns_created": len(created)}


@shared_task(name="cai.learning_cycle", acks_late=True, max_retries=0)
def learning_cycle(index="ALL", end_date=None, days=None):
    """Automated learning loop: patterns → candidates → replay validation → shadow → monitoring.

    Idempotent: re-running (or a retry) over the same history writes nothing new.
    Research evidence only — never touches strategy, risk, AutoTrade or a broker.
    """
    from cai.learning import run_learning_cycle

    reports = run_learning_cycle(index=index, end_date=end_date, days=days)
    return [
        {k: r.get(k) for k in ("index", "status", "episodes", "candidates", "discovered",
                               "transitions", "error")}
        for r in reports
    ]


@shared_task(name="cai.monitor_findings", acks_late=True, max_retries=0)
def monitor_findings():
    """Advance adoption findings and stale-out patterns that stopped recurring."""
    from cai.models import AIFinding

    moves = {"advanced_to_research": 0, "closed_non_recurring": 0, "occurrences_bumped": 0}

    # 1. NEW findings older than 14 days move to RESEARCH (quiet triage).
    from datetime import timedelta
    stale = AIFinding.objects.filter(status="NEW", created_at__lte=timezone.now() - timedelta(days=14))
    for finding in stale:
        finding.advance_status("RESEARCH")
        finding.save(update_fields=["status"])
        moves["advanced_to_research"] += 1

    # 2. Pattern findings under adoption: re-check the cohort still recurs.
    from django.utils.timezone import make_aware
    for finding in AIFinding.objects.filter(
        finding_type__in=("PATTERN_DISCOVERY", "STRATEGY_BEHAVIOR"),
        status__in=("IMPLEMENTED", "MONITORING"),
    ).exclude(proposal={}):
        bundle = analytics.audit_engine.build_pattern_bundle(finding.index, days=90)
        still_recurring = any(
            p.get("dimension") == (finding.proposal.get("component") or "").split(".")[0]
            and p.get("key") == (finding.proposal.get("component") or "").split(".")[-1]
            and (finding.is_recurring or p.get("flag") == "UNDERPERFORMING")
            for p in (bundle.get("patterns") or [])
        )
        finding.occurrences = (finding.occurrences or 1) + 1
        if still_recurring:
            finding.is_recurring = True
            finding.save(update_fields=["occurrences", "is_recurring"])
            moves["occurrences_bumped"] += 1
        elif finding.created_at <= timezone.now() - timedelta(days=14):
            finding.status = "CLOSED"
            finding.summary = (finding.summary or "") + " [no longer recurring after 14d]"
            finding.save(update_fields=["status", "summary"])
            moves["closed_non_recurring"] += 1
        else:
            finding.save(update_fields=["occurrences"])
    return moves


@shared_task(name="cai.run_backtest_validations", acks_late=True, max_retries=0)
def run_backtest_validations(limit=5):
    """Drain the ValidationRequest queue (PENDING / retryable FAILED requests).

    Runs the deterministic baseline-vs-variant backtest for each queued
    request using the canonical ``marketdata.backtest_engine``.  Results are
    always parked at ``HUMAN_REVIEW`` — never auto-applied to production.
    """
    from cai import validation

    return validation.drain_validation_queue(limit=int(limit))


@shared_task(name="cai.run_single_validation", acks_late=True, max_retries=0)
def run_single_validation(request_id):
    """Queue-safe manual trigger for one specific validation request."""
    from cai.models import ValidationRequest
    from cai.validation import run_validation as validate

    try:
        request = ValidationRequest.objects.get(request_id=str(request_id))
    except ValidationRequest.DoesNotExist:
        logger.warning("cai: validation request %s no longer exists", request_id)
        return {"request_id": str(request_id), "status": "MISSING"}
    completed = validate(request)
    request.refresh_from_db()
    return {
        "request_id": request.request_id,
        "status": request.status,
        "completed": bool(completed),
    }


@shared_task(name="cai.evaluate_live_observations", acks_late=True, max_retries=0)
def evaluate_live_observations(session_date=None, index="ALL", limit=300):
    """Post-market CAI grading of the day's live AI shadow observations.

    Deterministic learning-loop pass (no LLM): grades every observation as
    USEFUL / PARTIALLY_USEFUL / FALSE_ALERT / MISSED_EVENT /
    INSUFFICIENT_EVIDENCE / DATA_DEGRADED and links each row to its CAI audit
    run.  Purely advisory bookkeeping — never touches trading state.
    """
    from cai import analytics

    return analytics.evaluate_live_observations(session_date, index, limit=limit)
