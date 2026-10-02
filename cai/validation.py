"""
cai.validation — deterministic backtest validation bridge.

The bridge converts a finding's *proposal* into a durable ``ValidationRequest``
and — when the proposal is testable — runs a baseline-vs-variant comparison on
the canonical deterministic engine (``marketdata.backtest_engine.run_backtest``).

Authority model (unchanged from the rest of the CAI platform):

    AI/Finding MAY propose  ·  canonical engine MEASURES  ·  a human DECIDES

Design constraints enforced here:

- Only EXISTING canonical strategy parameters may be proposed for testing:
  ``vix_cap`` and ``ce_only``. The ``days`` argument selects the comparison
  window and is held equal for baseline and variant; it is not a strategy
  improvement under test.
- A baseline is NEVER fabricated.  If the baseline run fails or produces no
  trade sample, the request is marked ``BLOCKED`` (a human decides) — the
  bridge will not silently substitute an estimate.
- A backtest that improves metrics NEVER makes the request ``VALIDATED``.
  The bridge only records the deterministic comparison and moves the request
  to ``HUMAN_REVIEW``.  Only a human (via ``apply_human_decision``) can reach
  ``VALIDATED`` / ``REJECTED`` / ``PAPER_VALIDATION``.
- Coefficients/thresholds come from existing settings or the engine output;
  the bridge defines no new trading thresholds beyond a guard rail on the
  minimum trade sample size (``settings.CAI_VALIDATION_MIN_TRADES``).
- This module imports no broker / execution / autotrade code and never
  mutates production parameters or live trades.
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.utils import timezone

from marketdata import backtest_engine

logger = logging.getLogger(__name__)

# ``days`` is the evaluation window, not a strategy control. Keep that window
# fixed for baseline and variant so the measured samples remain comparable.
KNOWN_KNOBS = ("vix_cap", "ce_only")
INDEXES = ("NIFTY", "SENSEX", "BANKNIFTY")

# Proposal shapes we accept for a knob (each resolves to the same thing):
#   {"vix_cap": 18.0}
#   {"parameter": "vix_cap", "to": 18.0, "from": 20.0, "action": "DECREASE", ...}
#   {"component": "vix_cap", "to": 18.0, "from": 20.0, ...}
_ACCEPTED_PROPOSAL_KEYS = {
    "parameter", "component", "action", "from", "to",
    "rationale", "notes", "window_days", *KNOWN_KNOBS,
}


def default_baseline_params(window_days: int) -> dict:
    """Unchanged-default knobs for the baseline run."""
    return {"days": int(window_days), "vix_cap": 20.0, "ce_only": False}


def resolve_variant_params(proposal: dict, window_days: int = 90) -> tuple[dict | None, str]:
    """Resolve a finding ``proposal`` to canonical knob overrides.

    Returns ``(variant_params, "")`` on success, or ``(None, reason)`` when the
    proposal is not testable by the canonical engine.  The reason is a
    complete sentence — it is stored verbatim as the request's
    ``failure_reason`` and shown to the deciding human.
    """
    raw = proposal or {}
    if not isinstance(raw, dict):
        return None, "Proposal is not a JSON object — not testable by the canonical engine."
    unknown = set(raw) - _ACCEPTED_PROPOSAL_KEYS
    if unknown:
        return None, (
            f"Proposal references parameters the canonical engine cannot test "
            f"({', '.join(sorted(unknown))}). Only {', '.join(KNOWN_KNOBS)} are testable."
        )
    if raw.get("action") == "ADD":
        return None, (
            "Proposal is a new-component ADD, which the canonical deterministic "
            "engine cannot test (it has no such switch). Human decision required."
        )

    overrides: dict = {}
    for knob in KNOWN_KNOBS:
        if raw.get(knob) is not None:
            overrides[knob] = raw[knob]
    pointed = str(raw.get("parameter") or raw.get("component") or "").strip().lower()
    if pointed in KNOWN_KNOBS and overrides.get(pointed) is None:
        overrides[pointed] = raw.get("to")

    if not overrides:
        return None, (
            "Proposal carries no concrete value for a canonical engine parameter "
            f"(accepted: {', '.join(KNOWN_KNOBS)}). Human decision required."
        )

    # Validate value domains (engine-contract ranges only).
    if overrides.get("vix_cap") is not None:
        try:
            cap = float(overrides["vix_cap"])
        except (TypeError, ValueError):
            return None, "Proposed 'vix_cap' is not a number."
        if not 5.0 < cap <= 60.0:
            return None, "Proposed 'vix_cap' must be within (5, 60]."
        overrides["vix_cap"] = cap
    if overrides.get("ce_only") is not None and not isinstance(overrides["ce_only"], bool):
        return None, "Proposed 'ce_only' must be a boolean."

    baseline_params = default_baseline_params(int(window_days))
    variant_params = dict(baseline_params)
    variant_params.update(overrides)
    if variant_params == baseline_params:
        return None, "Proposal equals the default engine configuration — no hypothesis to test."
    # Store ONLY the overridden knobs (keeps the stored params self-documenting).
    return overrides, ""


def _associate_action_item(request) -> None:
    """Ensure the validation can attach its proof to a BACKTEST action item."""
    from cai.models import ActionItem

    if request.action_item and request.action_item.pk:
        return
    if request.finding_id and request.finding_id is not None:
        action = (
            ActionItem.objects.filter(
                finding_id=request.finding_id, action_type="BACKTEST", status="OPEN"
            ).first()
            or ActionItem.objects.filter(finding_id=request.finding_id, action_type="BACKTEST").first()
        )
        if action is None:
            action = ActionItem.objects.create(
                finding_id=request.finding_id,
                title=f"Validation: {request.hypothesis[:120] or request.request_id}",
                action_type="BACKTEST",
                status="OPEN",
                hypothesis=request.hypothesis,
                proposal=dict(request.variant_params or {}),
            )
        request.action_item = action
        request.save(update_fields=["action_item"])


def create_validation_request(finding, *, created_by="caipipeline", window_days=None) -> object | None:
    """Create a durable ``ValidationRequest`` for a finding.

    Returns the request, or ``None`` when an identical open request already
    exists (the partial-unique constraint protects idempotency).
    """
    from cai.models import ValidationRequest

    if window_days is None:
        window_days = int(getattr(settings, "CAI_VALIDATION_WINDOW_DAYS", 90))

    existing = ValidationRequest.objects.filter(
        finding=finding,
        status__in=("PENDING", "BACKTEST_IN_PROGRESS"),
    ).order_by("-created_at").first()
    if existing:
        return existing

    index = (finding.index or "NIFTY").upper()
    variant_params, reason = resolve_variant_params(finding.proposal, window_days=window_days)

    if index not in INDEXES:
        status, failure_reason = "BLOCKED", (
            f"Index '{finding.index}' is not covered by the canonical backtest engine."
        )
        variant_params = {}
    elif variant_params is not None:
        status, failure_reason = "PENDING", ""
    else:
        status, failure_reason = "BLOCKED", reason

    baseline_params = default_baseline_params(window_days)

    request = ValidationRequest.objects.create(
        finding=finding,
        index=index,
        hypothesis=finding.hypothesis or finding.title,
        window_days=baseline_params["days"],
        baseline_params=baseline_params,
        variant_params=variant_params or {},
        status=status,
        created_by=created_by[:64],
        failure_reason=failure_reason,
        note=(
            "Proposed change referenced a non-testable parameter. "
            "Human decision required (BLOCKED_NEEDS_DECISION)."
            if status == "BLOCKED" else ""
        ),
    )
    _associate_action_item(request)
    return request


def _metrics(result: dict) -> dict:
    """Frozen snapshot of the canonical engine's metrics (no invented ones)."""
    keys = (
        "total_trades", "wins", "losses", "accuracy_pct",
        "direction_accuracy_pct", "avg_pnl_pct", "max_win_streak",
        "max_loss_streak", "equity_final", "data_quality", "bhav_days",
    )
    return {k: result.get(k) for k in keys if k in result}


def _deltas(baseline: dict, variant: dict) -> dict:
    """Numeric delta per shared metric.  counts → int delta; pcts → 1 decimal."""
    out: dict = {}
    for key in ("total_trades", "wins", "losses", "max_win_streak", "max_loss_streak", "bhav_days"):
        if key in baseline and key in variant:
            try:
                out[key] = int(variant[key]) - int(baseline[key])
            except (TypeError, ValueError):
                pass
    for key in ("accuracy_pct", "direction_accuracy_pct", "avg_pnl_pct", "equity_final"):
        if key in baseline and key in variant and baseline[key] is not None and variant[key] is not None:
            try:
                out[key] = round(float(variant[key]) - float(baseline[key]), 1)
            except (TypeError, ValueError):
                pass
    return out


def _deterministic_verdict(baseline: dict, variant: dict) -> str:
    """Engine-only assessment of baseline-vs-variant (never the human gate)."""
    if baseline.get("data_quality") != variant.get("data_quality"):
        return "INCONCLUSIVE"  # unlike data tiers cannot support a fair comparison
    min_trades = int(getattr(settings, "CAI_VALIDATION_MIN_TRADES", 10))
    b_trades = int(baseline.get("total_trades", 0) or 0)
    v_trades = int(variant.get("total_trades", 0) or 0)
    if b_trades < min_trades or v_trades < min_trades:
        return "INCONCLUSIVE"  # sample too small to trust
    try:
        b_acc = float(baseline.get("accuracy_pct") or 0)
        v_acc = float(variant.get("accuracy_pct") or 0)
        b_pnl = float(baseline.get("avg_pnl_pct") or 0)
        v_pnl = float(variant.get("avg_pnl_pct") or 0)
    except (TypeError, ValueError):
        return "INCONCLUSIVE"
    if v_trades >= b_trades and v_acc >= b_acc and v_pnl > b_pnl:
        return "VALIDATED"
    return "REJECTED"


def filter_verdict(baseline: dict, retained: dict, excluded: dict) -> tuple[str, str]:
    """Verdict for an EXCLUSION (filter) candidate — ``(verdict, result_code)``.

    Same clauses as :func:`_deterministic_verdict` with ONE inapplicable clause
    removed: "variant trades >= baseline trades" cannot hold for a filter by
    definition (it removes trades).  That cost is reported explicitly as the
    excluded cohort instead of being used as a rejection.  Everything else is
    reused unchanged: equal data tier, ``CAI_VALIDATION_MIN_TRADES`` (applied to
    the RETAINED cohort, which implies it for the baseline), accuracy not lower
    and average P&L % strictly higher.  No new threshold is introduced.

    Callers must evaluate on a walk-forward window (sessions after the
    candidate's discovery cutoff) so the filter is not tested on the episodes
    that defined it.
    """
    if baseline.get("data_quality") != retained.get("data_quality"):
        return "INCONCLUSIVE", "INSUFFICIENT_EVIDENCE:DATA_TIER_MISMATCH"
    if int(excluded.get("total_trades", 0) or 0) == 0:
        return "INCONCLUSIVE", "INSUFFICIENT_EVIDENCE:FILTER_EXCLUDED_NOTHING"
    min_trades = int(getattr(settings, "CAI_VALIDATION_MIN_TRADES", 10))
    if int(retained.get("total_trades", 0) or 0) < min_trades:
        return "INCONCLUSIVE", "INSUFFICIENT_EVIDENCE:RETAINED_BELOW_CAI_VALIDATION_MIN_TRADES"
    b_acc, r_acc = baseline.get("accuracy_pct"), retained.get("accuracy_pct")
    b_pnl, r_pnl = baseline.get("avg_pnl_pct"), retained.get("avg_pnl_pct")
    if None in (b_acc, r_acc, b_pnl, r_pnl):
        return "INCONCLUSIVE", "INSUFFICIENT_EVIDENCE:METRIC_UNAVAILABLE"
    if float(r_acc) >= float(b_acc) and float(r_pnl) > float(b_pnl):
        return "VALIDATED", "SUPPORTED"
    return "REJECTED", "REJECTED_BY_EXISTING_RULE"


def run_validation(request) -> bool:
    """Run the deterministic baseline-vs-variant backtest for a request.

    Only legal from ``PENDING`` or a failed ``BACKTEST_FAILED`` retry.
    On completion the request is moved to ``HUMAN_REVIEW`` — it is never
    auto-``VALIDATED``.  Returns True when the comparison completed.
    """
    from cai.models import ActionItem, BacktestValidation

    if request.status not in ("PENDING", "BACKTEST_FAILED"):
        logger.info("cai.validation: %s skipped (status %s)", request.request_id, request.status)
        return False

    request.advance_status("BACKTEST_IN_PROGRESS")
    request.started_at = timezone.now()
    request.failure_reason = ""
    request.save(update_fields=["status", "started_at", "failure_reason"])

    bp = dict(request.baseline_params or default_baseline_params(request.window_days))
    vp = dict(request.variant_params or {})

    def _run(label, params):
        return backtest_engine.run_backtest(
            index=request.index,
            days=int(params.get("days", bp.get("days", 90))),
            vix_cap=float(params.get("vix_cap", bp.get("vix_cap", 20.0))),
            ce_only=bool(params.get("ce_only", bp.get("ce_only", False))),
        )

    try:
        baseline = _run("baseline", bp)
    except Exception as exc:  # noqa: BLE001 — sanitise before persisting
        logger.exception("cai.validation: %s baseline failed", request.request_id)
        request.advance_status("BACKTEST_FAILED")
        request.failure_reason = f"Baseline backtest failed: {str(exc)[:480]}"
        request.finished_at = timezone.now()
        request.save(update_fields=["status", "failure_reason", "finished_at"])
        return False

    if "error" in baseline:
        # Baseline unavailable → NEVER fabricate; never auto-approve; hand to a human.
        # BLOCKED is only machine-legal from BACKTEST_FAILED, so move there first
        # (the run did fail) and then into the human gate — never straight from
        # BACKTEST_IN_PROGRESS, which the status machine correctly rejects.
        request.advance_status("BACKTEST_FAILED")
        request.advance_status("BLOCKED")
        request.failure_reason = (
            "Baseline backtest unavailable (never a fabricated baseline): " + baseline["error"]
        )
        request.finished_at = timezone.now()
        request.save(update_fields=["status", "failure_reason", "finished_at"])
        return False

    try:
        variant = _run("variant", vp)
    except Exception as exc:  # noqa: BLE001
        logger.exception("cai.validation: %s variant failed", request.request_id)
        request.advance_status("BACKTEST_FAILED")
        request.failure_reason = f"Variant backtest failed: {str(exc)[:480]}"
        request.finished_at = timezone.now()
        request.save(update_fields=["status", "failure_reason", "finished_at"])
        return False

    if "error" in variant:
        request.advance_status("BACKTEST_FAILED")
        request.failure_reason = f"Variant backtest unavailable: {variant['error']}"
        request.finished_at = timezone.now()
        request.save(update_fields=["status", "failure_reason", "finished_at"])
        return False

    # Persist both canonical runs
    baseline_run = backtest_engine.save_backtest_result(baseline)
    variant_run = backtest_engine.save_backtest_result(variant)

    _associate_action_item(request)
    verdict = _deterministic_verdict(baseline, variant)
    deltas = _deltas(baseline, variant)

    bv = BacktestValidation.objects.create(
        action_item=request.action_item,
        index=request.index,
        period_days=request.window_days,
        run_method="FULL_REPLAY",
        data_quality=variant.get("data_quality", baseline.get("data_quality", "yfinance+BS")),
        backtest_run=variant_run,
        baseline_metrics=_metrics(baseline),
        variant_metrics=_metrics(variant),
        deltas=deltas,
        verdict=verdict,
        note=(
            "Deterministic engine comparison only. Metrics-level verdict; the "
            "human review gate still applies — never auto-approved for production."
        ),
    )
    # If a later (retry) validation overwrote the ref, keep the proof chain honest.
    request.baseline_run = baseline_run
    request.variant_run = variant_run
    request.backtest_validation = bv

    changed = {k: v for k, v in vp.items() if v != bp.get(k)}
    request.note = (
        f"Knobs: {', '.join(f'{k} {bp.get(k)} → {changed[k]}' for k in changed) if changed else 'n/a'} · "
        f"trades {baseline.get('total_trades', '?')} → {variant.get('total_trades', '?')} · "
        f"acc {baseline.get('accuracy_pct', '?')}% → {variant.get('accuracy_pct', '?')}% · "
        f"avg P&L {baseline.get('avg_pnl_pct', '?')}% → {variant.get('avg_pnl_pct', '?')}% · "
        f"engine verdict: {verdict}. Awaiting human review — not auto-approved."
    )

    request.advance_status("BASELINE_COMPARISON")
    request.advance_status("HUMAN_REVIEW")
    request.finished_at = timezone.now()
    request.save(update_fields=[
        "baseline_run", "variant_run", "backtest_validation", "note", "finished_at", "updated_at",
    ])
    logger.info(
        "cai.validation: %s done (baseline %s trades, variant %s trades, verdict=%s)",
        request.request_id, baseline.get("total_trades"), variant.get("total_trades"), verdict,
    )
    return True


def apply_human_decision(request, new_status: str, actor: str = "", note: str = "") -> bool:
    """Human-only gate.  Valid from HUMAN_REVIEW / PAPER_VALIDATION."""
    legal = {"VALIDATED", "REJECTED", "PAPER_VALIDATION", "BLOCKED"}
    if request.status == "PAPER_VALIDATION":
        legal.remove("PAPER_VALIDATION")
    if new_status not in legal or not request.advance_status(new_status):
        return False
    parts = []
    if actor:
        parts.append(f"decided by {actor}: {new_status.lower().replace('_', ' ')}")
    if note:
        parts.append(note)
    if parts:
        request.note = ((request.note or "") + "\n" + " · ".join(parts)).strip()
        request.save(update_fields=["note", "updated_at"])
    return True


def drain_validation_queue(limit: int = 5) -> dict:
    """Process queued requests (PENDING / retryable BACKTEST_FAILED)."""
    from cai.models import ValidationRequest

    queued = ValidationRequest.objects.filter(
        status__in=("PENDING", "BACKTEST_FAILED")
    ).order_by("created_at")[: max(limit, 1)]
    out = {"attempted": 0, "completed": 0, "failed": 0, "blocked": 0, "requests": []}
    for request in queued:
        out["attempted"] += 1
        before = request.status
        if run_validation(request):
            request.refresh_from_db()
            if request.status == "HUMAN_REVIEW":
                out["completed"] += 1
            elif request.status == "BLOCKED":
                out["blocked"] += 1
        else:
            request.refresh_from_db()
            if request.status == "BLOCKED":
                out["blocked"] += 1
            elif request.status == "BACKTEST_IN_PROGRESS":  # guard: not ours anymore
                out["failed"] += 1
            elif before == request.status:
                out["failed"] += 1
            else:
                out["failed"] += 1
        out["requests"].append(
            {"request_id": request.request_id, "finding": request.finding_id, "status": request.status}
        )
    return out
