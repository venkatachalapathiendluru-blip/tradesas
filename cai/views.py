"""
cai.views — read-only CAI dashboards + manually triggered audit runs.
"""
from __future__ import annotations

import logging
import datetime

from django.conf import settings
# Internal research loop: staff only (any registered user could queue audits and
# backtests or record the human validation decision).
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib import messages
from django.db.models import Case, IntegerField, Value, When
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone

from cai import ai_service, analytics

logger = logging.getLogger(__name__)


@staff_member_required
def dashboard(request):
    """Overview: latest audit run per index, open findings, top action items."""
    import datetime

    import pytz
    from django.utils import timezone

    from cai.models import ActionItem, AIAuditRun, AIFinding, MissedOpportunity, ValidationRequest

    findings_by_state = {
        state: AIFinding.objects.filter(status=state).count()
        for state in ("NEW", "RESEARCH", "VALIDATING", "VALIDATED")
    }
    validation_states = (
        "PENDING", "BACKTEST_IN_PROGRESS", "BACKTEST_FAILED",
        "BASELINE_COMPARISON", "HUMAN_REVIEW", "PAPER_VALIDATION",
        "VALIDATED", "REJECTED", "BLOCKED",
    )
    validations_by_state = {
        state: ValidationRequest.objects.filter(status=state).count()
        for state in validation_states
    }
    top_findings = (
        AIFinding.objects.exclude(status="CLOSED")
        .order_by("-created_at")[:8]
    )
    open_actions = ActionItem.objects.filter(status="OPEN").order_by("-created_at")[:8]

    # ── CAI LOOP presentation sections (read-only, real data only) ──────
    # 1. LIVE AI SHADOW — advisory observations + provider health
    try:
        from marketdata.live_ai_shadow import is_enabled, latest_observations
        live_enabled = is_enabled()
        live_observations = latest_observations(limit=8) if live_enabled else []
    except Exception:  # noqa: BLE001
        live_enabled, live_observations = False, []

    # 2. TODAY'S AUDIT — is the latest run for each index from today (IST)?
    today = timezone.now().astimezone(pytz.timezone("Asia/Kolkata")).date()
    today_run_by_index = {}
    for run in AIAuditRun.objects.filter(session_date=today).order_by("-id"):
        today_run_by_index.setdefault(run.index, run)
    today_runs = [
        {"idx": idx, "run": today_run_by_index.get(idx)}
        for idx in analytics.INDEXES
    ]

    # 3. NEEDS ATTENTION — open findings awaiting triage (NEW/RESEARCH)
    needs_attention = (
        AIFinding.objects.filter(status__in=("NEW", "RESEARCH", "VALIDATING"))
        .annotate(
            severity_rank=Case(
                When(severity="CRITICAL", then=Value(0)),
                When(severity="HIGH", then=Value(1)),
                When(severity="MEDIUM", then=Value(2)),
                When(severity="LOW", then=Value(3)),
                default=Value(4),
                output_field=IntegerField(),
            )
        )
        .order_by("severity_rank", "-created_at")[:8]
    )
    needs_attention_count = AIFinding.objects.filter(
        status__in=("NEW", "RESEARCH", "VALIDATING")
    ).count()

    # 4 / 5. PATTERNS — recurring / pattern-discovery findings
    pattern_findings = (
        AIFinding.objects.filter(finding_type="PATTERN_DISCOVERY")
        .exclude(status="CLOSED")
        .order_by("-created_at")[:6]
    )
    recurring_findings = (
        AIFinding.objects.filter(is_recurring=True)
        .exclude(status="CLOSED")
        .order_by("-occurrences")[:6]
    )

    # 6. VALIDATION — recent validation requests (real lifecycle state)
    recent_validations = ValidationRequest.objects.order_by("-created_at")[:6]

    # 7. IMPROVEMENTS — action items ledger summary
    action_items = ActionItem.objects.order_by("-created_at")[:6]
    action_stats = {
        "open": ActionItem.objects.filter(status="OPEN").count(),
        "in_progress": ActionItem.objects.filter(status="IN_PROGRESS").count(),
        "done": ActionItem.objects.filter(status="DONE").count(),
    }

    # 8. AI ENGINE — provider reachability
    try:
        engine_health = ai_service.engine_health()
    except Exception:  # noqa: BLE001
        engine_health = {
            "nvidia": {"available": False, "model": ""},
            "ollama": {"configured": False, "available": False, "model": ""},
        }

    return render(
        request,
        "cai/dashboard.html",
        {
            "active_nav": "cai",
            "cai_enabled": bool(getattr(settings, "CAI_ENABLED", True)),
            "findings_by_state": findings_by_state,
            "validations_by_state": validations_by_state,
            "open_validations": sum(
                validations_by_state[s]
                for s in ("PENDING", "BACKTEST_IN_PROGRESS", "BACKTEST_FAILED",
                          "BASELINE_COMPARISON", "HUMAN_REVIEW", "PAPER_VALIDATION")
            ),
            "total_findings": AIFinding.objects.count(),
            "open_action_items": ActionItem.objects.filter(status="OPEN").count(),
            "total_missed": MissedOpportunity.objects.filter(
                status__in=("NEW", "PROMOTED")
            ).count(),
            "top_findings": top_findings,
            "open_actions": open_actions,
            # CAI LOOP presentation data
            "today": today,
            "today_runs": today_runs,
            "live_enabled": live_enabled,
            "live_observations": live_observations,
            "needs_attention": needs_attention,
            "needs_attention_count": needs_attention_count,
            "pattern_findings": pattern_findings,
            "recurring_findings": recurring_findings,
            "recent_validations": recent_validations,
            "action_items": action_items,
            "action_stats": action_stats,
            "engine_health": engine_health,
        },
    )


@staff_member_required
def findings(request):
    """Filterable findings ledger (severity / type / status)."""
    from cai.models import AIFinding

    findings_qs = AIFinding.objects.select_related("audit_run", "related_signal").order_by("-created_at")
    ftype = request.GET.get("type", "")
    status = request.GET.get("status", "")
    if ftype in dict(AIFinding.FINDING_TYPES):
        findings_qs = findings_qs.filter(finding_type=ftype)
    if status in AIFinding.STATUS_FLOW:
        findings_qs = findings_qs.filter(status=status)
    return render(
        request,
        "cai/findings.html",
        {
            "active_nav": "cai",
            "findings": findings_qs[:200],
            "cur_type": ftype,
            "cur_status": status,
            "types": dict(AIFinding.FINDING_TYPES),
            "statuses": [(s, s.replace("_", " ").title()) for s in AIFinding.STATUS_FLOW],
        },
    )


@staff_member_required
def finding_detail(request, finding_id):
    from cai.models import AIFinding, ActionItem, BacktestValidation, ValidationRequest

    finding = get_object_or_404(AIFinding.objects.select_related("audit_run", "related_signal"), pk=finding_id)
    actions = ActionItem.objects.filter(finding=finding).order_by("-created_at")
    validations = BacktestValidation.objects.filter(action_item__finding=finding)
    validation_requests = ValidationRequest.objects.filter(finding=finding).order_by("-created_at")

    # Lifecycle stepper (presentation-only; backend STATUS_FLOW untouched)
    flow = AIFinding.STATUS_FLOW
    if finding.status in flow:
        idx = flow.index(finding.status)
        lifecycle_before = [s.replace("_", " ").title() for s in flow[max(0, idx - 3):idx]]
        lifecycle_after = [s.replace("_", " ").title() for s in flow[idx + 1:idx + 4]]
    else:
        lifecycle_before, lifecycle_after = [], []

    return render(
        request,
        "cai/finding_detail.html",
        {
            "active_nav": "cai",
            "finding": finding,
            "actions": actions,
            "validations": validations,
            "validation_requests": validation_requests,
            "has_open_request": validation_requests.filter(
                status__in=("PENDING", "BACKTEST_IN_PROGRESS")
            ).exists(),
            "lifecycle_before": lifecycle_before,
            "lifecycle_after": lifecycle_after,
        },
    )


@staff_member_required
def create_validation(request, finding_id):
    """Manual trigger — create a durable backtest-validation request for a finding."""
    from cai.models import AIFinding
    from cai.validation import create_validation_request

    if request.method != "POST":
        return HttpResponseRedirect(reverse("cai:findings"))
    finding = get_object_or_404(AIFinding, pk=finding_id)
    created = create_validation_request(
        finding, created_by=f"human:{request.user.username}"[:64]
    )
    if created:
        logger.info("cai: validation request %s for finding %s", created.request_id, finding_id)
    return HttpResponseRedirect(reverse("cai:finding_detail", args=[finding_id]))


@staff_member_required
def run_validation(request, request_id):
    """Queue the deterministic backtest so it cannot block a web request."""
    from cai.models import ValidationRequest

    if request.method != "POST":
        return HttpResponseRedirect(reverse("cai:findings"))
    vr = get_object_or_404(ValidationRequest, request_id=request_id)
    if vr.status not in ("PENDING", "BACKTEST_FAILED"):
        messages.info(request, f"Validation {request_id} is already {vr.get_status_display()}.")
    else:
        try:
            from cai.tasks import run_single_validation

            queued = run_single_validation.delay(vr.request_id)
            logger.info("cai: validation %s queued by %s as task %s", request_id, request.user.username, queued.id)
            messages.success(request, f"Backtest queued for {request_id}. Results will appear after the Celery worker finishes.")
        except Exception:
            logger.exception("cai: could not queue validation %s", request_id)
            messages.error(request, "Backtest could not be queued. Check the Celery worker and broker.")
    finding_id = vr.finding_id or 0
    if not finding_id:
        return HttpResponseRedirect(reverse("cai:findings"))
    return HttpResponseRedirect(reverse("cai:finding_detail", args=[finding_id]))


@staff_member_required
def human_decision(request, request_id):
    """Human-only gate on a validation request (VALIDATED / REJECTED / PAPER_VALIDATION)."""
    from cai.models import ValidationRequest
    from cai.validation import apply_human_decision

    if request.method != "POST":
        return HttpResponseRedirect(reverse("cai:findings"))
    vr = get_object_or_404(ValidationRequest, request_id=request_id)
    new_status = (request.POST.get("status") or "").upper()
    note = (request.POST.get("note") or "").strip()[:500]
    if not apply_human_decision(vr, new_status, actor=request.user.username, note=note):
        logger.warning("cai: illegal human transition %s → %s", vr.status, new_status)
    finding_id = vr.finding_id or 0
    if not finding_id:
        return HttpResponseRedirect(reverse("cai:findings"))
    return HttpResponseRedirect(reverse("cai:finding_detail", args=[finding_id]))


@staff_member_required
def engine_status(request):
    from cai.models import EngineCallLog

    return render(
        request,
        "cai/engine_status.html",
        {
            "active_nav": "cai",
            "health": ai_service.engine_health(),
            "last_calls": EngineCallLog.objects.order_by("-created_at")[:15],
        },
    )


@staff_member_required
def training_data(request):
    """READ-ONLY Signal-Context training-data quality view (real data only).

    Never fabricates rows, never writes observations, and exposes no secrets.
    Surfaces derived dataset metrics + recent labelled signal-context rows so
    the human can judge when a real improvement is warranted.
    """
    import datetime

    from django.utils import timezone

    from marketdata.signal_context import (
        build_training_dataset,
        discover_context_patterns,
        latest_signal_context,
        training_data_quality_report,
    )

    days = min(int(request.GET.get("days", 90)), 365)
    index = request.GET.get("index", "ALL").upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX", "ALL"):
        index = "ALL"

    report = training_data_quality_report(index=index, days=days)
    labelled = [
        r for r in build_training_dataset(index=index, days=days)
        if r["outcome_label"] != "PENDING"
    ]
    labelled = sorted(labelled, key=lambda r: r["decision_time_ist"], reverse=True)
    patterns = discover_context_patterns(index=index, days=days)
    recent = latest_signal_context(index if index != "ALL" else None, limit=12)

    return render(
        request,
        "cai/training_data.html",
        {
            "active_nav": "cai",
            "report": report,
            "labelled": labelled[:50],
            "labelled_total": len(labelled),
            "patterns": patterns,
            "recent": recent,
            "days": days,
            "index": index,
            "signal_context_enabled": getattr(settings, "SIGNAL_CONTEXT_SHADOW_ENABLED", False),
            "policy_result": "NO_DECISION",
        },
    )


@staff_member_required
def run_audit(request):
    """Queue a manual session audit; provider calls must not hold the web request."""
    if request.method != "POST":
        return HttpResponseRedirect(reverse("cai:dashboard"))
    if not getattr(settings, "CAI_ENABLED", True):
        messages.error(request, "CAI processing is disabled; no audit was queued.")
        return HttpResponseRedirect(reverse("cai:dashboard"))
    index = request.POST.get("index", "ALL").upper()
    if index != "ALL" and index not in analytics.INDEXES:
        messages.error(request, "Choose a supported index.")
        return HttpResponseRedirect(reverse("cai:dashboard"))
    session_date = request.POST.get("session_date") or None
    if session_date:
        try:
            parsed_date = datetime.date.fromisoformat(session_date)
        except ValueError:
            messages.error(request, "Enter a valid audit date.")
            return HttpResponseRedirect(reverse("cai:dashboard"))
        if parsed_date > timezone.localdate():
            messages.error(request, "An audit date cannot be in the future.")
            return HttpResponseRedirect(reverse("cai:dashboard"))
    # Opt-in, bounded cross-session recurrence window ending at the audit date.
    history_days = (request.POST.get("history_days") or "").strip()
    if history_days:
        try:
            history_days = int(history_days)
        except ValueError:
            history_days = 0
        if not 1 <= history_days <= HISTORY_WINDOW_MAX_DAYS:
            messages.error(request, f"History window must be 1–{HISTORY_WINDOW_MAX_DAYS} days.")
            return HttpResponseRedirect(reverse("cai:dashboard"))
    try:
        from cai.tasks import run_session_audit as audit_task

        queued = audit_task.delay(session_date=session_date, index=index, trigger="MANUAL")
        messages.success(request, f"Audit queued for {index}. Task: {queued.id}")
        if history_days:
            from cai.tasks import discover_patterns as patterns_task

            end = session_date or str(timezone.localdate())
            hq = patterns_task.delay(index=index, days=history_days,
                                     episode_history=True, end_date=end)
            messages.success(
                request,
                f"Historical recurrence queued for {index}, {history_days}d ending {end}. Task: {hq.id}",
            )
    except Exception:
        logger.exception("cai: could not queue manual audit for %s", index)
        messages.error(request, "Audit could not be queued. Check the Celery worker and broker.")
    return HttpResponseRedirect(reverse("cai:dashboard"))


#: Upper bound for a manually requested history window — the existing
#: weekly pattern-discovery default (``cai.discover_patterns`` days=90).
HISTORY_WINDOW_MAX_DAYS = 90
