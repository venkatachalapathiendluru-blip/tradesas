"""
cai.analytics — the session-audit orchestration pipeline.

    evidence bundles -> deterministic analyzers -> AI reasoning -> findings
    -> action items -> audit-run ledger

Pure orchestrator: it never trades, never touches production parameters, and
caps how many findings one run may create (settings.CAI_MAX_FINDINGS_PER_RUN).
The AI *proposes*; ENGINEERING_CHANGE action items are frozen for a human.
"""
from __future__ import annotations

import datetime
import json
import logging
import re

from django.conf import settings
from django.utils import timezone

from cai import ai_service, audit_engine, episode, evidence

logger = logging.getLogger(__name__)

INDEXES = ("NIFTY", "SENSEX", "BANKNIFTY")


def latest_signal_session():
    """Most recent IST session date that produced signals (or today)."""
    from accounts.models import TradeSignal

    latest = TradeSignal.objects.order_by("-generated_at").first()
    if latest and latest.generated_at:
        dt = evidence._ist(latest.generated_at)
        if dt.date() <= evidence.session_day():
            return dt.date()
    return evidence.session_day()


CATCHUP_LOOKBACK_DAYS = 10
CATCHUP_MAX_SESSIONS = 3


def missed_audit_sessions(before, lookback_days=CATCHUP_LOOKBACK_DAYS, limit=CATCHUP_MAX_SESSIONS):
    """Recent trading sessions (strictly before *before*) with no DONE audit
    for every index — the scheduled audit only looks at one session, so a day
    the machine/Celery was down at 16:10 stayed unaudited forever (8 and 13
    Oct 2026). Oldest first, at most *limit*."""
    from cai.models import AIAuditRun
    from marketdata.expiry_calendar import is_trading_day

    days = [before - datetime.timedelta(days=k) for k in range(1, lookback_days + 1)]
    days = [d for d in days if is_trading_day(d)]
    done = {}
    for d, idx in AIAuditRun.objects.filter(session_date__in=days, status="DONE").values_list("session_date", "index"):
        done.setdefault(d, set()).add(idx)
    missing = [d for d in days if not set(INDEXES) <= done.get(d, set())]
    # Only sessions whose signals still exist: auditing a day whose signals were
    # purged (7-day retention until 15 Oct 2026) would invent a "zero signals —
    # pipeline broken" finding. The same-day audit still flags real empty days.
    from accounts.models import TradeSignal

    have = {
        dt_.date() if hasattr(dt_, "date") else dt_
        for dt_ in TradeSignal.objects.filter(
            generated_at__date__in=missing).values_list("generated_at__date", flat=True)
    }
    missing = [d for d in missing if d in have]
    return sorted(missing)[-limit:] if limit else sorted(missing)


def run_session_audit(session_date=None, index="ALL", trigger="SCHEDULED") -> list:
    """Run the full audit for one or all indices on *session_date*.

    Returns the list of created/updated ``AIAuditRun`` objects.
    """
    from cai.models import AIAuditRun, ActionItem, AIFinding, MissedOpportunity

    if settings.CAI_ENABLED is False:
        logger.info("cai: disabled — skipping session audit")
        return []

    session_date = session_date or latest_signal_session()
    if isinstance(session_date, str):
        session_date = datetime.date.fromisoformat(session_date)
    index = (index or "ALL").upper()
    if index != "ALL" and index not in INDEXES:
        logger.warning("cai: unsupported audit index %s; skipping", index)
        return []
    if session_date > evidence.session_day():
        logger.warning("cai: future audit date %s; skipping", session_date)
        return []
    indices = INDEXES if index == "ALL" else (index,)
    runs = []
    for idx in indices:
        run, _ = AIAuditRun.objects.get_or_create(
            session_date=session_date,
            index=idx,
            defaults={"trigger": trigger, "status": "PENDING"},
        )
        if (
            run.status == "RUNNING"
            and run.started_at
            and timezone.now() - run.started_at < datetime.timedelta(minutes=15)
        ):
            logger.info("cai: audit already running for %s %s; duplicate dispatch skipped", idx, session_date)
            runs.append(run)
            continue
        if run.status == "RUNNING":
            run.status = "PENDING"
        run.trigger = trigger
        run.status = "RUNNING"
        run.started_at = timezone.now()
        run.save(update_fields=["status", "started_at", "trigger"])
        try:
            _audit_one_index(run, idx, session_date)
            run.status = "DONE"
            run.error_msg = ""  # a successful re-run must not keep showing the old failure
            run.finished_at = timezone.now()
        except Exception as exc:  # noqa: BLE001 — a failed index must not kill the batch
            logger.exception("cai: audit failed for %s %s", idx, session_date)
            run.status = "FAILED"
            run.error_msg = str(exc)[:500]
            run.finished_at = timezone.now()
        run.save()
        runs.append(run)
    return runs


def _trim(value, max_bytes=180_000):
    """Keep JSON-able evidence bounded for storage."""
    try:
        s = json.dumps(value, default=str)
        if len(s) > max_bytes:
            return json.loads(s[:max_bytes] + "]") if s.endswith("]") else value
        return value
    except Exception:
        return value


def _audit_one_index(run, idx, session_date):
    from cai.models import MissedOpportunity

    signal_bundle = evidence.build_signal_audit_bundle(idx, session_date)
    ctx = evidence.build_market_context(idx, session_date)
    day_chg = None
    if ctx.get("day_ohlc"):
        day_chg = ctx["day_ohlc"].get("chg_pct")
    signal_bundle["day_chg_pct"] = day_chg

    audit = audit_engine.analyze_signals(signal_bundle)
    missed = audit_engine.detect_missed_reversals(idx, session_date)

    recent = evidence.build_signal_history_bundle(idx, 30)

    # TradeMemory → TradeSignal → deterministic outcome → CAI evidence.
    # Phase 2A: ONE ledger read + ONE classification pass feed BOTH the
    # execution bundle and the TradeEpisode set, so episode construction adds
    # no second classification pass.
    trade_memories = evidence.load_session_trade_memories(session_date, idx)
    classifications = {tm.trade_id: evidence.classify_execution(tm) for tm in trade_memories}
    trade_memory_bundle = evidence.build_trade_memory_audit_bundle(
        session_date, idx, trade_memories=trade_memories, classifications=classifications
    )
    exec_audit = audit_engine.analyze_trade_executions(trade_memory_bundle)

    # Phase 2A: deterministic TradeEpisode self-correction evidence
    # (expected vs actual → earliest divergence → root-cause candidates).
    episode_bundle = episode.build_episode_bundle(
        session_date, idx, trade_memories=trade_memories, classifications=classifications
    )

    combined = {
        "index": idx,
        "session_date": str(session_date),
        "signal_audit": {
            "signals": audit["signals"],
            "counts": audit["counts"],
            "day_quality": audit["day_quality"],
            "day_chg_pct": day_chg,
        },
        "observations": audit["observations"] + exec_audit.get("observations", []),
        "market_context": {
            "day_ohlc": ctx.get("day_ohlc"),
            "fii_dii": ctx.get("fii_dii"),
            "vix": ctx.get("vix"),
            "pcr": ctx.get("pcr"),
            "news_count": len(ctx.get("news", [])),
            "news": (ctx.get("news") or [])[:6],
            "events": (ctx.get("events") or [])[:6],
            "tape_coverage": ctx.get("tape_coverage"),
            "trap_signals": ctx.get("trap_signals"),
            "orderflow_bars": ctx.get("orderflow_bars"),
            "oi_snapshots": ctx.get("oi_snapshots"),
        },
        "recent_history": {
            "window_days": 30,
            "counts": recent.get("counts"),
            "win_rate_pct": recent.get("win_rate_pct"),
            "by_trap_type": (recent.get("by_trap_type") or {}),
            "by_failure_reason": (recent.get("by_failure_reason") or {}),
            "by_strategy_source": (recent.get("by_strategy_source") or {}),
            "by_hour": (recent.get("by_hour") or {}),
        },
        "missed_opportunities": [
            {
                "id": m.get("id"),
                "direction": m.get("direction"),
                "window_start": (m.get("window") or "-").split("-")[0] if m.get("window") else "",
                "window_end": (m.get("window") or "-").split("-")[1] if m.get("window") else "",
                "move_pct": m.get("move_pct"),
                "severity_score": m.get("severity_score"),
                "opposed_by_signal": m.get("opposed_by_signal"),
            }
            for m in missed
        ],
        "trade_executions": {
            "counts": exec_audit.get("counts", {}),
            "aggregates": exec_audit.get("aggregates", {}),
            "executions": exec_audit.get("executions", []),
        },
        "trade_episodes": {
            "counts": episode_bundle.get("counts", {}),
            "recurrence": episode_bundle.get("recurrence", {}),
            "episodes_truncated": episode_bundle.get("episodes_truncated", False),
            "episodes": episode_bundle.get("episodes", []),
        },
        # Phase 2C: deterministic failure patterns / lessons over the FULL
        # episode population.  The episodes above are a capped display sample;
        # the patterns are computed before that cap, so their counts describe
        # every closed episode in the session, not the sample.  They reach the
        # AI as evidence the AI may summarise and may never originate.
        "failure_patterns": episode_bundle.get("failure_patterns", {}),
    }

    outcome, findings = ai_service.audit_session_bundle(combined)
    findings = _episode_findings_research_only(findings)
    created = _persist_findings(run, idx, session_date, combined, outcome, findings[: _cap()])

    # promote deterministic missed-opportunity rows the AI cited
    linked_ids = [f["missed_opportunity_ids"] for f in findings]
    promoted_ids = [i for group in linked_ids for i in group][:10]
    for mo in MissedOpportunity.objects.filter(id__in=promoted_ids):
        mo.status = "PROMOTED"
        mo.save(update_fields=["status"])

    summary = "; ".join(f.title for f in created)
    run.signals_count = combined["signal_audit"]["counts"].get("total", 0)
    run.wins = combined["signal_audit"]["counts"].get("wins", 0)
    run.losses = combined["signal_audit"]["counts"].get("losses", 0)
    run.expired = combined["signal_audit"]["counts"].get("expired", 0)
    run.pending = combined["signal_audit"]["counts"].get("pending", 0)
    run.missed_opportunities_detected = len(missed)
    run.findings_created = len(created)
    run.engine_calls = run.engine_calls + 1
    run.summary = summary[:3000]
    run.provider = outcome.get("provider", "")
    run.model = outcome.get("model", "")


def _cap() -> int:
    return int(getattr(settings, "CAI_MAX_FINDINGS_PER_RUN", 10))


_EPISODE_REF_RE = re.compile(r"\bEP-[0-9a-f]{12}\b")
# Phase 2C pattern references are ``PAT-<sha256[:12]>``.  A finding that cites
# either an episode or a pattern is only ever allowed to ask for research.
_PATTERN_REF_RE = re.compile(r"\bPAT-[0-9a-f]{12}\b")


def _episode_findings_research_only(findings):
    """Phase-2A/2C safety policy: an episode- or pattern-cited finding can only
    ask for research.

    A TradeEpisode diagnoses one observed divergence against deterministic
    evidence; a Phase 2C pattern states that the same failure structure recurred.
    Neither authorises a strategy, parameter or deployment change.  Any finding
    citing an episode id or a pattern id therefore has its proposal stripped and
    its action forced to RESEARCH, leaving the existing CAI lifecycle (and its
    human gate for ENGINEERING_CHANGE) in full control of anything stronger.

    This rule can only *remove* authority, never add it, and it does not touch
    the pre-existing validation/approval lifecycle for other finding types.
    """
    for f in findings or []:
        cited = any(
            _EPISODE_REF_RE.search(str(chunk)) or _PATTERN_REF_RE.search(str(chunk))
            for chunk in (f.get("evidence_used") or [])
        )
        if not cited:
            continue
        f["proposed_parameter_change"] = None
        proposed = dict(f.get("proposed_action") or {})
        proposed["action_type"] = "RESEARCH"
        f["proposed_action"] = proposed
    return findings


def _persist_findings(run, idx, session_date, combined, outcome, findings) -> list:
    """Persist validated findings as AIFinding rows (+ action items)."""
    from cai.models import AIFinding, MissedOpportunity

    created = []
    for i, f in enumerate(findings):
        if len(created) >= _cap():
            break
        missed_ids = [mid for mid in f.get("missed_opportunity_ids", []) if mid]
        missed_first = None
        if missed_ids:
            missed_first = MissedOpportunity.objects.filter(id__in=missed_ids).first()

        related_signal = _signal_from_evidence(f.get("evidence_used", []), idx, session_date)
        proposal = f.get("proposed_parameter_change") or {}
        requires_change = bool(proposal) or (
            (f.get("proposed_action") or {}).get("action_type") == "ENGINEERING_CHANGE"
        )

        # A manual rerun or task retry must reuse the same finding identity
        # for this run instead of multiplying ledger rows/action items.
        existing = AIFinding.objects.filter(
            audit_run=run, finding_type=f["finding_type"]
        )
        if related_signal:
            existing = existing.filter(related_signal=related_signal)
        elif missed_first:
            existing = existing.filter(missed_opportunity=missed_first)
        else:
            existing = existing.filter(title=f["title"])
        prior = existing.first()
        if prior:
            created.append(prior)
            continue

        finding = AIFinding.objects.create(
            finding_type=f["finding_type"],
            severity=f["severity"],
            status="NEW",
            title=f["title"],
            summary=f["summary"],
            hypothesis=f["hypothesis"],
            index=idx,
            session_date=session_date,
            evidence=_trim({"bundle": combined, "evidence_used": f.get("evidence_used", []), "confidence_basis": f.get("confidence_basis", "")}),
            ai_report=(outcome.get("text") or "")[:4000],
            provider=outcome.get("provider", ""),
            model=outcome.get("model", ""),
            confidence=f.get("confidence", 50),
            is_recurring=bool(f.get("is_recurring", False)),
            proposal=proposal,
            related_signal=related_signal,
            audit_run=run,
            missed_opportunity=missed_first,
            requires_production_change=requires_change,
        )
        _create_action_items(finding, f)
        created.append(finding)
    return created


_SIGNAL_ID_RE = re.compile(r"signal_id[:\s#]*(\d+)")


def _signal_from_evidence(evidence_used, idx, session_date):
    from accounts.models import TradeSignal

    for chunk in evidence_used:
        m = _SIGNAL_ID_RE.search(str(chunk))
        if m:
            try:
                return TradeSignal.objects.filter(pk=int(m.group(1)), index=idx).first()
            except (ValueError, TypeError):
                pass
    return None


def _create_action_items(finding, f) -> None:
    from cai.models import ActionItem

    proposed = f.get("proposed_action") or {}
    atype = (proposed.get("action_type") or "").upper()
    if atype not in dict(ActionItem.ACTION_TYPES):
        return
    requires_human = atype == "ENGINEERING_CHANGE"
    ActionItem.objects.create(
        finding=finding,
        title=(proposed.get("title") or f"Action: {finding.title}")[:200],
        action_type=atype,
        status="OPEN",
        hypothesis=proposed.get("hypothesis") or finding.hypothesis,
        proposal=f.get("proposed_parameter_change") or {},
        requires_human=requires_human,
    )


# ── Live AI shadow: post-market evaluation ────────────────────────────────────
#
# Maps each live shadow observation of a session to a learning-loop grade.
# Deterministic ONLY — no LLM, no fabrication.  The outcome is attached AFTER
# the session (future-leakage-safe: observation.evidence holds facts at event
# time T; the actual resolution is read from the canonical ledger separately).

SESSION_EVALUATION_VALUES = {
    "USEFUL",
    "PARTIALLY_USEFUL",
    "FALSE_ALERT",
    "MISSED_EVENT",
    "INSUFFICIENT_EVIDENCE",
    "DATA_DEGRADED",
}

_WIN_OUTCOMES = {"WIN_T1", "WIN_T2"}
_WARN_ACTIONS = {"REVIEW_POSITION", "REVIEW_SIGNAL"}
_CONFLICT_STATES = {"CONTEXT_CONFLICT"}


def _obs_actual_outcome(obs):
    """Use only a linked, resolved signal as ground truth for an observation.

    Whole-session open-to-close direction is not a valid label for an
    intraday event because it includes movement from before and after the
    observation. Market-wide events have no defined event-horizon outcome,
    so they remain ungraded instead of receiving an invented label.
    """
    if obs.signal_id:
        sig = obs.signal
        if sig and sig.outcome:
            if sig.outcome in _WIN_OUTCOMES:
                return "WIN", sig.direction
            if sig.outcome == "LOSS":
                return "LOSS", sig.direction
            if sig.outcome == "EXPIRED":
                return "EXPIRED", sig.direction
    return None, None


def _obs_stance_dir(obs):
    """Directional stance encoded by the observation (CE=+1 / PE=-1 / 0)."""
    evidence = obs.evidence or {}
    signal = evidence.get("signal") or {}
    if signal.get("direction") in ("CE", "PE"):
        return 1 if signal["direction"] == "CE" else -1
    positions = evidence.get("positions") or {}
    sides = positions.get("by_side") or {}
    ce, pe = int(sides.get("CE") or 0), int(sides.get("PE") or 0)
    if ce or pe:
        return 1 if ce > pe else (-1 if pe > ce else 0)
    stance = (obs.market_state_ref or "").upper()
    if stance in ("STRONG_UPSIDE", "UPTREND"):
        return 1
    if stance in ("DOWNSIDE", "DOWNTURN"):
        return -1
    return 0


def _evaluate_one_observation(obs):
    """Deterministic grade for a single observation. Never fabricates."""
    ctx = (obs.context_status or "").upper()
    if ctx == "DATA_DEGRADED":
        return "DATA_DEGRADED", "live feed was degraded at event time"
    if ctx == "INSUFFICIENT_EVIDENCE":
        return "INSUFFICIENT_EVIDENCE", "evidence insufficient for context at event time"

    warned = ctx in _CONFLICT_STATES or (obs.reversal_risk or "").upper() in ("MEDIUM", "HIGH") \
        or (obs.review_action or "").upper() in _WARN_ACTIONS
    actual, _ = _obs_actual_outcome(obs)
    stance = _obs_stance_dir(obs)

    if actual is None:
        return "INSUFFICIENT_EVIDENCE", "no linked resolved signal or defined event-horizon outcome"

    if stance == 0 and not warned:
        return "PARTIALLY_USEFUL", "informational observation with no directional claim"

    if actual == "WIN":
        if warned:
            return "FALSE_ALERT", "warning fired but the market resolved in favour of the configured side"
        return "USEFUL", "context aligned and the market resolved in favour of the configured side"

    if actual == "LOSS":
        if warned:
            return "USEFUL", "conflict/reversal warning correctly flagged the adverse resolution"
        return "MISSED_EVENT", "no conflict warning but the market resolved adversely"

    # EXPIRED / flat
    if warned:
        return "PARTIALLY_USEFUL", "warning fired but the market resolved without a decisive move"
    return "PARTIALLY_USEFUL", "informational observation in an indecisive session"


def evaluate_live_observations(session_date=None, index="ALL", persist=True, limit=300) -> list:
    """Post-market CAI evaluation pass for one session's live shadow observations.

    ``persist=True`` writes the evaluation + links each observation to its
    CAI audit run (learning-loop ledger).  Returns the evaluated observation
    dicts.  When CAI is disabled or the flag is off this is a no-op unless
    explicitly invoked with persist=False by tests.
    """
    from marketdata.models import LiveAIObservation

    if settings.CAI_ENABLED is False and persist:
        logger.info("cai: disabled — skipping live observation evaluation")
        return []

    session_date = session_date or latest_signal_session()
    if isinstance(session_date, str):
        session_date = datetime.date.fromisoformat(session_date)

    indices = INDEXES if index == "ALL" else (index.upper(),)
    evaluated = []
    for idx in indices:
        qs = (
            LiveAIObservation.objects.filter(index=idx)
            .order_by("timestamp")
        )
        session_rows = [
            o for o in qs
            if o.timestamp and evidence._ist(o.timestamp).date() == session_date
        ][:limit]

        audit_run = None
        if persist:
            from cai.models import AIAuditRun

            audit_run, _ = AIAuditRun.objects.get_or_create(
                session_date=session_date, index=idx,
                defaults={"trigger": "LIVE_OBS", "status": "PENDING"},
            )

        for obs in session_rows:
            if obs.cai_evaluation and not persist:
                continue
            grade, note = _evaluate_one_observation(obs)
            if persist:
                obs.cai_evaluation = grade
                obs.audit_run_id = audit_run.id if audit_run else None
                obs.save(update_fields=["cai_evaluation", "audit_run_id"])
            evaluated.append(
                {
                    "observation_id": obs.observation_id,
                    "index": idx,
                    "time": evidence._ist(obs.timestamp).strftime("%H:%M") if obs.timestamp else "",
                    "event_type": obs.event_type_live or obs.event_type,
                    "cai_evaluation": grade,
                    "note": note,
                }
            )
    return evaluated


def discover_recurring_patterns(index="ALL", days=90, persist=True,
                                episode_history=False, end_date=None) -> list:
    """Weekly pattern-discovery pass over trailing signals.

    With *persist*, found patterns become AIFinding PATTERN_DISCOVERY rows.

    ``episode_history=True`` (opt-in) additionally runs the deterministic
    Phase 2C engine over closed TradeEpisodes in the ``days`` window ending at
    ``end_date`` (a date or ISO string; default: today's IST session).  That
    path involves no LLM.
    """
    from cai.models import AIFinding

    if settings.CAI_ENABLED is False:
        return []
    indices = INDEXES if index == "ALL" else (index.upper(),)
    created = []
    if episode_history:
        if isinstance(end_date, str):
            end_date = datetime.date.fromisoformat(end_date)
        window_end = end_date or evidence.session_day()
        for idx in indices:
            created.extend(_persist_historical_patterns(idx, window_end, days, persist))
    for idx in indices:
        bundle = audit_engine.build_pattern_bundle(idx, days)
        outcome, findings = ai_service.discover_pattern_bundle(bundle)
        for f in findings[:6]:
            if not persist:
                continue
            if AIFinding.objects.filter(
                finding_type="PATTERN_DISCOVERY",
                title=f["title"],
                index=idx,
            ).exists():
                continue
            finding = AIFinding.objects.create(
                finding_type="PATTERN_DISCOVERY",
                severity=f["severity"],
                status="NEW",
                title=f["title"],
                summary=f["summary"],
                hypothesis=f["hypothesis"],
                index=idx,
                evidence=_trim({"bundle": bundle, "evidence_used": f.get("evidence_used", []), "confidence_basis": f.get("confidence_basis", "")}),
                ai_report=(outcome.get("text") or "")[:4000],
                provider=outcome.get("provider", ""),
                model=outcome.get("model", ""),
                confidence=f.get("confidence", 50),
                is_recurring=bool(f.get("is_recurring", False)),
                proposal=f.get("proposed_parameter_change") or {},
                requires_production_change=bool(f.get("proposed_parameter_change")),
            )
            _create_action_items(finding, f)
            created.append(finding)
    return created


def _persist_historical_patterns(idx, end_date, days, persist) -> list:
    """Route cross-session Phase 2C patterns into the existing finding ledger.

    Findings come from the same deterministic router the session audit uses
    (``ai_rules._failure_pattern_findings``) and are research-only.  Title and
    summary are stamped as historical/post-session so they are never read as
    an episode-level result.
    """
    from cai.ai_rules import _failure_pattern_findings
    from cai.models import AIFinding
    from cai.patterns import HISTORICAL_SCOPE

    bundle = episode.build_historical_pattern_bundle(idx, end_date, days)
    findings = _episode_findings_research_only(
        _failure_pattern_findings({"failure_patterns": bundle, "index": idx})
    )
    window = bundle["window"]
    label = f" [history {window['start']}..{window['end']}, {window['session_count']} session(s)]"
    created = []
    for f in findings[: _cap()]:
        if not persist:
            continue
        title = (f["title"] + label)[:200]
        if AIFinding.objects.filter(finding_type="PATTERN_DISCOVERY", title=title, index=idx).exists():
            continue
        finding = AIFinding.objects.create(
            finding_type="PATTERN_DISCOVERY",
            severity=f["severity"],
            status="NEW",
            title=title,
            summary=(
                f"Historical/post-session recurrence across {window['session_count']} closed "
                f"session(s) {window['start']}..{window['end']}. " + f["summary"]
            ),
            hypothesis=f["hypothesis"],
            index=idx,
            evidence=_trim({
                "scope": HISTORICAL_SCOPE,
                "historical_failure_patterns": bundle,
                "evidence_used": f.get("evidence_used", []),
                "confidence_basis": f.get("confidence_basis", ""),
            }),
            ai_report="",
            provider="rules",
            model="phase2c-history",
            confidence=f.get("confidence", 0),
            is_recurring=bool(f.get("is_recurring", False)),
            proposal={},
            requires_production_change=False,
        )
        _create_action_items(finding, f)
        created.append(finding)
    return created
