"""
Signal Context Intelligence (SHADOW) — evidence-driven context evaluation for
candidate TradeSignals.

What this layer does
--------------------
For every candidate CE/PE TradeSignal produced by the deterministic signal
engine, it captures the market context that existed AT DECISION TIME and
classifies whether that context supports (ALIGNED) or detracts from
(CONFLICT) the signal side, or is MIXED / INSUFFICIENT_EVIDENCE /
DATA_DEGRADED.  It also records a policy_result (ALLOW/HOLD/REJECT/
NO_DECISION) and the deterministic checks that led there.

What this layer NEVER does
--------------------------
- It NEVER gates, blocks, accelerates, or delays a signal, a TradeDecision,
  RiskBoundary, AutoTrade profile, or an order.  policy_result is advisory
  data for future validation only.
- It NEVER places, cancels, or modifies orders, and never calls the broker
  gateway.
- It NEVER reads future data: the evidence bundle is captured at evaluation
  time T; outcomes and P&L attach later as training labels, never as
  features.
- AI output is advisory nuance only.  The persisted classification is
  deterministic-first (checks run first); the AI is not asked to invent or
  loop over deterministic checks.
Default mode: SHADOW (SIGNAL_CONTEXT_SHADOW_ENABLED=false → absolute no-op).
"""
from __future__ import annotations

import logging
import time as _time
from typing import Any, Dict, Optional

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# ── Feature flag ─────────────────────────────────────────────────────────────

def is_enabled() -> bool:
    """Safe feature flag — default OFF. Trading never depends on this."""
    return bool(getattr(settings, "SIGNAL_CONTEXT_SHADOW_ENABLED", False))


# ── Contract vocabulary ──────────────────────────────────────────────────────

#: Full 5-state context vocabulary (prompt-specified, derived analytics).
CONTEXT_STATE_VALUES = {
    "ALIGNED", "CONFLICT", "MIXED", "INSUFFICIENT_EVIDENCE", "DATA_DEGRADED",
}
#: Values persisted into LiveAIObservation.context_status.  MIXED is accepted
#: because the field is a free-form CharField and CAI grading already treats
#: mixed/conflict observations as warnings via their review_action.
PERSISTED_CONTEXT_STATUS_VALUES = {
    "CONTEXT_ALIGNED", "CONTEXT_CONFLICT", "MIXED",
    "INSUFFICIENT_EVIDENCE", "DATA_DEGRADED",
}
#: Advisory policy vocabulary — NEVER executed.  No canonical gating policy is
#: installed yet, so the effective value is ALWAYS NO_DECISION in SHADOW mode.
POLICY_RESULT_VALUES = {"ALLOW", "HOLD", "REJECT", "NO_DECISION"}
SHADOW_DEFAULT_POLICY = "NO_DECISION"

#: Bounded reason-code vocabulary (canonical, audit-friendly).
REASON_CODES = {
    "PRICE_ALIGNED", "PRICE_CONFLICT", "PRICE_NEUTRAL", "PRICE_UNAVAILABLE",
    "CVD_ALIGNED", "CVD_CONFLICT", "CVD_NEUTRAL", "CVD_UNAVAILABLE",
    "FEED_OK", "FEED_DEGRADED",
    "CONTEXT_ALIGNED", "CONTEXT_CONFLICT", "CONTEXT_MIXED",
    "INSUFFICIENT_EVIDENCE", "DATA_DEGRADED", "SIGNAL_CANDIDATE_PRESENT",
}

#: Keys that may NEVER appear in decision-time evidence (future leakage guard).
_FORBIDDEN_EVIDENCE_KEYS = {
    "outcome", "outcome_label", "exit_price", "pnl_pct", "resolved_at",
    "resolution_note", "close_price", "session_close",
}

TENANT_MARKET_WIDE = "MARKET_WIDE"


# ── Live AI Shadow reuse (canonical primitives only) ─────────────────────────

def _quality(evidence_bundle: Dict[str, Any]) -> str:
    """Reuse the canonical evidence-quality classifier (DEGRADED/PARTIAL/RICHLY)."""
    from marketdata.live_ai_shadow import _evidence_quality

    return _evidence_quality(evidence_bundle.get("evidence", {}))


def _hourly_cap_reached(index: str) -> bool:
    from marketdata.live_ai_shadow import _hourly_cap_reached as cap

    return cap(index)


def _event_already_observed(event_id: str) -> bool:
    from marketdata.live_ai_shadow import event_already_observed

    return event_already_observed(event_id)


def _call(provider: str, system: str, user: str) -> Dict[str, Any]:
    """Reuse the existing gateway abstraction + EngineCallLog (timeouts, CBs)."""
    from marketdata.live_ai_shadow import _shadow_call

    return _shadow_call(provider, system, user, call_type="SIGNAL_CONTEXT")


def _provider_name() -> str:
    return str(getattr(settings, "SIGNAL_CONTEXT_PROVIDER", None)
               or getattr(settings, "CAI_PRIMARY_PROVIDER", "nvidia"))


# ── Decision-time evidence builder ───────────────────────────────────────────

def build_decision_time_evidence(signal) -> Dict[str, Any]:
    """Canonical evidence bundle for ONE candidate signal at decision time T.

    Future-leakage guarantee: reads ONLY data that existed at the moment of
    evaluation (the same moment the signal was created).  The session outcome
    is never queried here — it attaches later as a training label.
    """
    from marketdata.live_ai_shadow import build_live_evidence

    bundle = build_live_evidence(signal.index)
    evidence = bundle.get("evidence", {})
    provenance = bundle.get("provenance", {})

    evidence["evaluation_time_ist"] = _ist_str(timezone.now())
    evidence["evaluated_at_epoch"] = round(_time.time(), 3)
    provenance["evaluation_time"] = "REAL_LIVE"

    # Anchor the evidence to the CANDIDATE signal actually being evaluated
    # (overrides the generic "latest PENDING" row that build_live_evidence
    # may have picked up), so post-market grading grades THIS signal.
    evidence["signal"] = {
        "index": signal.index,
        "direction": signal.direction,
        "confidence": signal.confidence,
        "confidence_score": signal.confidence_score,
        "spot": signal.spot,
        "atm": signal.atm,
        "strike": signal.strike,
        "entry_lo": signal.entry_lo,
        "entry_hi": signal.entry_hi,
        "target1": signal.target1,
        "target2": signal.target2,
        "stop_loss": signal.stop_loss,
        "pcr": signal.pcr,
        "vix": signal.vix,
        "signal_id": signal.pk,
    }
    provenance["signal"] = "HISTORICAL"

    return {"evidence": evidence, "provenance": provenance}


def _ist_str(dt) -> str:
    import pytz

    return dt.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S")


# ── Deterministic checks (canonical data + qualitative sign only) ────────────

def _side_of(direction: str) -> int:
    return 1 if (direction or "").upper() == "CE" else (-1 if (direction or "").upper() == "PE" else 0)


def _sign(x) -> int:
    """Qualitative ±/0 comparison reusing the canonical 0.05 dead-band used by
    the existing live-shadow rules (no new trading threshold is introduced)."""
    if x is None:
        return 0
    return 1 if x > 0.05 else (-1 if x < -0.05 else 0)


def deterministic_checks(evidence_bundle: Dict[str, Any], signal) -> list:
    """Deterministic, canonical-evidence-only checks.  Never invents thresholds.

    Each check is READ-ONLY: it answers ALIGNED / CONFLICT / NEUTRAL /
    NOT_AVAILABLE for one evidence domain.  When canonical data is absent the
    check is NOT_AVAILABLE (never a made-up lean).
    """
    evidence = evidence_bundle.get("evidence", {})
    provenance = evidence_bundle.get("provenance", {})
    side = _side_of(signal.direction)
    checks: list = []

    # P1 — price direction vs candidate side (qualitative sign, as the
    # existing UI / live-shadow rules already compare).
    change_pct = evidence.get("change_pct")
    if change_pct is None:
        status = "NOT_AVAILABLE"
        code = "PRICE_UNAVAILABLE"
        value = None
    else:
        sign = _sign(change_pct)
        value = round(float(change_pct), 2)
        if sign == 0 or side == 0:
            status = "NEUTRAL"
            code = "PRICE_NEUTRAL"
        elif sign == side:
            status = "ALIGNED"
            code = "PRICE_ALIGNED"
        else:
            status = "CONFLICT"
            code = "PRICE_CONFLICT"
    checks.append({
        "check_id": "P1",
        "label": "price-direction vs signal side",
        "domain": "spot/change_pct",
        "status": status,
        "value": value,
        "reason_code": code,
        "provenance": provenance.get("change_pct", "UNKNOWN"),
    })

    # P2 — canonical CVD signal vs candidate side (cvd_engine BUY_CE/BUY_PE).
    cvd = evidence.get("cvd")
    cvd_signal = (cvd.get("signal") or "NEUTRAL").upper() if isinstance(cvd, dict) else "NEUTRAL"
    if not isinstance(cvd, dict) or not cvd.get("signal"):
        status = "NOT_AVAILABLE"
        code = "CVD_UNAVAILABLE"
    elif cvd_signal == "BUY_CE":
        status = "ALIGNED" if side > 0 else ("CONFLICT" if side < 0 else "NEUTRAL")
        code = "CVD_ALIGNED" if status == "ALIGNED" else ("CVD_CONFLICT" if status == "CONFLICT" else "CVD_NEUTRAL")
    elif cvd_signal == "BUY_PE":
        status = "ALIGNED" if side < 0 else ("CONFLICT" if side > 0 else "NEUTRAL")
        code = "CVD_ALIGNED" if status == "ALIGNED" else ("CVD_CONFLICT" if status == "CONFLICT" else "CVD_NEUTRAL")
    else:
        status = "NEUTRAL"
        code = "CVD_NEUTRAL"
    checks.append({
        "check_id": "P2",
        "label": "CVD order-flow vs signal side",
        "domain": "cvd",
        "status": status,
        "value": cvd_signal,
        "reason_code": code,
        "provenance": provenance.get("cvd", "UNKNOWN"),
    })

    # P3 — primary live-feed health (feed absent → degraded context).
    feed_ok = bool(evidence.get("spot"))
    checks.append({
        "check_id": "P3",
        "label": "primary live-feed health",
        "domain": "spot/vix/pcr",
        "status": "OK" if feed_ok else "DEGRADED",
        "value": "OK" if feed_ok else "MISSING",
        "reason_code": "FEED_OK" if feed_ok else "FEED_DEGRADED",
        "provenance": provenance.get("spot", "UNKNOWN"),
    })

    return checks


def derive_context_state(checks: list) -> Dict[str, Any]:
    """Deterministic-authoritative 5-state classification from the checks.

    The AI never overrides this: the AI's ``context_state`` is retained under
    ``evidence["ai"]`` for future comparison, never as the persisted class.
    """
    feed = next((c for c in checks if c.get("check_id") == "P3"), None)
    if feed and feed.get("status") == "DEGRADED":
        return {
            "context_state": "DATA_DEGRADED",
            "context_status": "DATA_DEGRADED",
            "policy_result": SHADOW_DEFAULT_POLICY,
            "reason_codes": ["FEED_DEGRADED", "DATA_DEGRADED"],
        }

    directional = [c for c in checks if c.get("check_id") in ("P1", "P2")]
    available = [c for c in directional if c.get("status") in ("ALIGNED", "CONFLICT")]
    if not available:
        return {
            "context_state": "INSUFFICIENT_EVIDENCE",
            "context_status": "INSUFFICIENT_EVIDENCE",
            "policy_result": SHADOW_DEFAULT_POLICY,
            "reason_codes": [c["reason_code"] for c in directional if c.get("status") == "NOT_AVAILABLE"] + ["INSUFFICIENT_EVIDENCE"],
        }

    aligned = any(c.get("status") == "ALIGNED" for c in available)
    conflicted = any(c.get("status") == "CONFLICT" for c in available)

    if aligned and conflicted:
        return {
            "context_state": "MIXED",
            "context_status": "MIXED",
            "policy_result": SHADOW_DEFAULT_POLICY,
            "reason_codes": ["CONTEXT_MIXED", *[c["reason_code"] for c in available]],
        }
    if conflicted:
        return {
            "context_state": "CONFLICT",
            "context_status": "CONTEXT_CONFLICT",
            "policy_result": SHADOW_DEFAULT_POLICY,
            "reason_codes": ["CONTEXT_CONFLICT", *[c["reason_code"] for c in available if c.get("status") == "CONFLICT"]],
        }
    return {
        "context_state": "ALIGNED",
        "context_status": "CONTEXT_ALIGNED",
        "policy_result": SHADOW_DEFAULT_POLICY,
        "reason_codes": ["CONTEXT_ALIGNED", *[c["reason_code"] for c in available if c.get("status") == "ALIGNED"]],
    }


PARSE_GUARD_MAX_BYTES = 14000


# ── AI input contract (strict JSON; deterministic checks first) ──────────────

SIGNAL_CONTEXT_SYSTEM_PROMPT = """You are the SIGNAL CONTEXT ANALYST of a deterministic
Indian index F&O option-buying platform. You are ADVISORY ONLY: you never issue
orders, never touch stop-loss/targets, and never change any TradeDecision,
RiskBoundary, AutoTrade setting, or execution path.

You interpret canonical decision-time evidence for ONE candidate signal and
produce a SINGLE strict JSON object (no markdown, no prose outside the JSON)
with ONLY these keys:

{
  "context_state": "ALIGNED|CONFLICT|MIXED|INSUFFICIENT_EVIDENCE|DATA_DEGRADED",
  "observation_type": "SIGNAL_VALIDITY|CONTEXT_ALIGNED|CONTEXT_CONFLICT|MIXED|INSUFFICIENT_EVIDENCE|DATA_DEGRADED",
  "reason_codes": ["PRICE_ALIGNED|PRICE_CONFLICT|CVD_ALIGNED|CVD_CONFLICT|FEED_DEGRADED|..."],
  "evidence_refs": ["list of evidence keys you actually used"],
  "summary": "short human sentence naming which evidence domains were considered",
  "confidence": "VERY_LOW|LOW|MEDIUM|HIGH|VERY_HIGH",
  "policy_result": "NO_DECISION"
}

RULES:
- The deterministic checks are authoritative and already computed. Treat them as
  the ground truth of classification. You add nuance, never contradict a check.
- Never invent facts, thresholds, or numbers not present in the evidence.
- "MIXED" means at least one canonical check aligns AND at least one conflicts.
- If a required evidence domain is missing or stale, prefer
  INSUFFICIENT_EVIDENCE / DATA_DEGRADED and say what is missing.
- policy_result is ALWAYS "NO_DECISION" (no canonical policy is installed).
  Never invent ALLOW/HOLD/REJECT.
- Confidence is qualitative only. No numeric AI confidence.
"""


def _build_user_prompt(signal, evidence_bundle: Dict[str, Any]) -> str:
    import json

    payload = {
        "candidate_signal": {
            "index": signal.index,
            "direction": signal.direction,
            "confidence": signal.confidence,
            "strike": signal.strike,
            "entry_lo": signal.entry_lo,
            "entry_hi": signal.entry_hi,
            "target1": signal.target1,
            "target2": signal.target2,
            "stop_loss": signal.stop_loss,
        },
        "deterministic_checks": deterministic_checks(evidence_bundle, signal),
        "evidence": evidence_bundle.get("evidence", {}),
    }
    text = json.dumps(payload, default=str)
    if len(text) > PARSE_GUARD_MAX_BYTES:
        trimmed = json.dumps(
            {"candidate_signal": payload["candidate_signal"],
             "deterministic_checks": payload["deterministic_checks"],
             "evidence": "TRUNCATED"},
            default=str,
        )
        logger.warning("signal_context: evidence bundle exceeded %d bytes (truncated)", PARSE_GUARD_MAX_BYTES)
        return trimmed
    return text


# ── Strict AI contract validation ────────────────────────────────────────────

def validate_signal_context(raw: Any) -> Optional[Dict[str, Any]]:
    """Validate a raw AI response; returns a normalized dict or None."""
    if not isinstance(raw, dict):
        return None

    context_state = str(raw.get("context_state", "")).strip().upper()
    if context_state not in CONTEXT_STATE_VALUES:
        return None

    reason_codes = raw.get("reason_codes")
    codes = []
    if isinstance(reason_codes, list):
        codes = [str(c).strip().upper()[:40] for c in reason_codes if str(c).strip()]
        codes = [c for c in codes if c in REASON_CODES][:12]

    evidence_refs = raw.get("evidence_refs")
    refs = []
    if isinstance(evidence_refs, list):
        refs = [str(r).strip()[:40] for r in evidence_refs if str(r).strip()][:16]

    policy_result = str(raw.get("policy_result", SHADOW_DEFAULT_POLICY)).strip().upper()
    if policy_result not in POLICY_RESULT_VALUES or policy_result != SHADOW_DEFAULT_POLICY:
        policy_result = SHADOW_DEFAULT_POLICY

    confidence = str(raw.get("confidence", "VERY_LOW")).strip().upper()
    if confidence not in ("VERY_LOW", "LOW", "MEDIUM", "HIGH", "VERY_HIGH"):
        confidence = "VERY_LOW"

    return {
        "context_state": context_state,
        "observation_type": str(raw.get("observation_type", "SIGNAL_VALIDITY")).strip().upper()[:40] or "SIGNAL_VALIDITY",
        "reason_codes": codes,
        "evidence_refs": refs,
        "summary": str(raw.get("summary", ""))[:500],
        "confidence": confidence,
        "policy_result": policy_result,
    }


# ── Deterministic rules fallback (always available) ──────────────────────────

def signal_context_rules(signal, evidence_bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic rules fallback — uses derive_context_state(checks)."""
    checks = deterministic_checks(evidence_bundle, signal)
    derived = derive_context_state(checks)
    evidence = evidence_bundle.get("evidence", {})
    domains = [k for k in evidence if evidence.get(k) and k not in ("evaluation_time_ist", "evaluated_at_epoch")]

    _warn = derived["context_status"] in ("CONTEXT_CONFLICT", "MIXED")
    review_action = "REVIEW_SIGNAL" if _warn else "NO_ACTION"
    reasoning = (
        "Deterministic checks: " + ", ".join(f"{c['label']}={c['status']}" for c in checks)
    )
    return {
        "context_state": derived["context_state"],
        "context_status": derived["context_status"],
        "observation_type": derived["context_status"],
        "reason_codes": derived["reason_codes"],
        "evidence_refs": domains[:10],
        "summary": "Canonical evidence: " + ", ".join(domains[:8]),
        "confidence": "MEDIUM" if derived["context_state"] in ("ALIGNED", "CONFLICT") else "VERY_LOW",
        "policy_result": SHADOW_DEFAULT_POLICY,
        "review_action": review_action,
        "reversal_risk": "MEDIUM" if _warn else "LOW",
        "ai_analysis": reasoning,
        "provider": "rules",
        "model": "rules-v1",
    }


# ── Provider chain (NVIDIA → Ollama(local) → rules) ──────────────────────────

def _parse_model_json(text: str):
    """Robust parse for the advisory AI pass.

    Tries strict whole-text JSON first: the shared ``parse_ai_json`` prefers
    bare arrays, so a well-formed response object whose ``reason_codes`` array
    appears before the object closes would be truncated to that array.  Only
    when the whole text is not a JSON object do we defer to the canonical
    parser.
    """
    if not text or not str(text).strip():
        return None
    import json

    try:
        data = json.loads(str(text).strip())
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    from cai.ai_service import parse_ai_json

    return parse_ai_json(text)


def analyze_signal_context(signal, evidence_bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Run the provider chain for one candidate signal.

    Deterministic checks ALREADY ran upstream and are authoritative: the AI
    only adds advisory nuance.  A failed/malformed AI call fails safely to the
    deterministic rules.
    """
    system = SIGNAL_CONTEXT_SYSTEM_PROMPT
    user = _build_user_prompt(signal, evidence_bundle)

    parsed: Optional[Dict[str, Any]] = None
    outcome: Dict[str, Any] = {"provider": "rules", "model": "rules-v1"}
    tried = [_provider_name()]

    if _provider_name() == "rules":   # no AI call — straight to the deterministic rules
        primary = {"success": False, "error_category": "disabled"}
        tried = []
    else:
        primary = _call(_provider_name(), system, user)
    if primary.get("success"):
        parsed = validate_signal_context(_parse_model_json(primary.get("text") or ""))
        outcome = primary
    else:
        if tried:
            logger.warning("signal_context: primary %s failed — %s", _provider_name(), primary.get("error_category", primary.get("error_detail", "?")))
        if tried and getattr(settings, "CAI_ALLOW_LOCAL_FALLBACK", True):
            tried.append("local")
            local = _call("local", system, user)
            if local.get("success"):
                parsed = validate_signal_context(_parse_model_json(local.get("text") or ""))
                outcome = local
            else:
                logger.warning("signal_context: local fallback failed — %s", local.get("error_category", local.get("error_detail", "?")))
    tried.append("rules")

    if parsed is None:
        rules = signal_context_rules(signal, evidence_bundle)
        rules["tried_providers"] = tried
        return rules

    # Deterministic checks remain authoritative for the persisted class; the
    # AI context_state is kept as advisory nuance for the training dataset.
    checks = deterministic_checks(evidence_bundle, signal)
    derived = derive_context_state(checks)
    parsed["context_status"] = derived["context_status"]
    parsed["context_state"] = derived["context_state"]
    parsed["reason_codes"] = derived["reason_codes"]
    parsed["policy_result"] = SHADOW_DEFAULT_POLICY
    parsed["review_action"] = "REVIEW_SIGNAL" if derived["context_status"] in ("CONTEXT_CONFLICT", "MIXED") else "NO_ACTION"
    parsed["reversal_risk"] = "MEDIUM" if derived["context_status"] in ("CONTEXT_CONFLICT", "MIXED") else "LOW"
    parsed["ai_analysis"] = parsed["summary"]
    parsed["detected_deterministic"] = derived["context_state"]
    parsed["provider"] = outcome.get("provider", "rules")
    parsed["model"] = outcome.get("model", "rules-v1")
    parsed["tried_providers"] = tried
    return parsed


# ── Persistence (reuses LiveAIObservation — no new model, no migration) ──────

def _event_id_for(signal) -> str:
    return f"SIGNAL_CONTEXT:{signal.index.upper()}:{signal.pk}"


def evaluate_signal_context(signal_id) -> Optional[Dict[str, Any]]:
    """Shadow evaluation for one candidate signal. Never raises, never mutates."""
    if not is_enabled():
        return None
    t_start = _time.monotonic()
    try:
        from accounts.models import TradeSignal
        from marketdata.models import LiveAIObservation

        sig = TradeSignal.objects.filter(pk=signal_id).first()
        if sig is None:
            return None
        if (sig.direction or "").upper() not in ("CE", "PE"):
            return None

        event_id = _event_id_for(sig)
        if _event_already_observed(event_id):
            logger.info("signal_context: %s deduplicated (skipped)", event_id)
            return None
        if _hourly_cap_reached(sig.index):
            logger.warning("signal_context: hourly cap reached for %s", sig.index)
            return None

        bundle = build_decision_time_evidence(sig)
        checks = deterministic_checks(bundle, sig)
        derived = derive_context_state(checks)
        analysis = analyze_signal_context(sig, bundle)
        t_ai = (round((_time.monotonic() - t_start) * 1000.0, 1) or 0)

        review_action = analysis.get("review_action", "NO_ACTION")
        obs = LiveAIObservation.objects.create(
            index=sig.index,
            event_id=event_id,
            event_type="SIGNAL_VALIDITY",
            signal=sig,
            market_state_ref=analysis.get("observation_type", ""),
            evidence={
                **bundle.get("evidence", {}),
                "detected": {
                    "context_state": derived["context_state"],
                    "context_status": derived["context_status"],
                    "policy_result": SHADOW_DEFAULT_POLICY,
                    "reason_codes": derived["reason_codes"],
                    "checks": checks,
                },
                "ai": analysis,
            },
            evidence_provenance=bundle.get("provenance", {}),
            provider=analysis.get("provider", "rules"),
            model=analysis.get("model", ""),
            prompt_version="signal-context-v1",
            context_status=derived["context_status"],
            position_context="NO_POSITION",
            event_type_live="SIGNAL_CONTEXT",
            reversal_risk=analysis.get("reversal_risk", "LOW"),
            evidence_summary=analysis.get("summary", ""),
            ai_analysis=analysis.get("ai_analysis", ""),
            uncertainty=analysis.get("uncertainty", "VERY_HIGH") or "VERY_HIGH",
            review_action=review_action,
            confidence=analysis.get("confidence", "VERY_LOW"),
            status="LIVE",
            event_detection_latency_ms=0,
            evidence_build_latency_ms=0,
            ai_request_latency_ms=t_ai,
            persistence_latency_ms=0,
            tenant=TENANT_MARKET_WIDE,
        )
        logger.info(
            "signal_context: persisted %s %s #%s state=%s provider=%s",
            obs.index, obs.event_type_live, sig.pk, derived["context_status"], obs.provider,
        )
        return _observation_dict(obs)
    except Exception as exc:  # noqa: BLE001 — shadow must never break the signal path
        logger.exception("signal_context: evaluation failed for signal_id=%s: %s", signal_id, exc)
        return None


def _observation_dict(obs) -> Dict[str, Any]:
    evidence = obs.evidence or {}
    detected = (evidence.get("detected") or {}) if isinstance(evidence, dict) else {}
    return {
        "observation_id": obs.observation_id,
        "signal_id": obs.signal_id,
        "index": obs.index,
        "timestamp": obs.timestamp.strftime("%Y-%m-%d %H:%M:%S") if obs.timestamp else "",
        "event_id": obs.event_id,
        "context_status": obs.context_status,
        "context_state": detected.get("context_state", ""),
        "policy_result": detected.get("policy_result", SHADOW_DEFAULT_POLICY),
        "reason_codes": detected.get("reason_codes", []),
        "review_action": obs.review_action,
        "reversal_risk": obs.reversal_risk,
        "summary": obs.evidence_summary,
        "reasoning": obs.ai_analysis,
        "provider": obs.provider,
        "model": obs.model,
        "confidence": obs.confidence,
        "cai_evaluation": obs.cai_evaluation,
    }


# ── UI feed ──────────────────────────────────────────────────────────────────

def _is_signal_context(obs) -> bool:
    return (obs.event_type_live or "") == "SIGNAL_CONTEXT" or (obs.event_id or "").startswith("SIGNAL_CONTEXT:")


def latest_signal_context(index: str | None = None, limit: int = 6) -> list:
    """Latest signal-context observations for UI panels (read-only)."""
    from marketdata.models import LiveAIObservation

    qs = LiveAIObservation.objects.all().order_by("-timestamp")
    if index:
        qs = qs.filter(index=index.upper())
    rows = []
    for o in qs[: max(int(limit) * 4, int(limit))]:
        if _is_signal_context(o):
            rows.append(_observation_dict(o))
        if len(rows) >= int(limit):
            break
    return rows


def latest_context_indicator(index: str) -> Optional[Dict[str, Any]]:
    """Compact War-Room indicator for one index (or None when no data yet)."""
    row = latest_signal_context(index, limit=1)
    if not row:
        return None
    state = (row[0].get("context_state") or "INSUFFICIENT_EVIDENCE").upper()
    label_map = {
        "ALIGNED": "ALIGNED",
        "CONFLICT": "CONFLICT",
        "MIXED": "MIXED",
        "INSUFFICIENT_EVIDENCE": "INSUFFICIENT",
        "DATA_DEGRADED": "DATA DEGRADED",
    }
    css_map = {
        "ALIGNED": "ok",
        "CONFLICT": "conflict",
        "MIXED": "mixed",
        "INSUFFICIENT_EVIDENCE": "empty",
        "DATA_DEGRADED": "degraded",
    }
    hint_map = {
        "ALIGNED": "Market context supports the current candidate signal side",
        "CONFLICT": "Market context conflicts with the current candidate signal side",
        "MIXED": "Market context is mixed — one check aligns and one conflicts",
        "INSUFFICIENT_EVIDENCE": "Insufficient canonical evidence for a context read",
        "DATA_DEGRADED": "Live feed degraded — context cannot be judged",
    }
    return {
        "state": state,
        "label": label_map.get(state, "INSUFFICIENT"),
        "css": css_map.get(state, "empty"),
        "hint": hint_map.get(state, ""),
        "time": row[0].get("timestamp", ""),
        "provider": row[0].get("provider", ""),
        "signal_id": row[0].get("signal_id"),
        "policy_result": row[0].get("policy_result", SHADOW_DEFAULT_POLICY),
    }


# ── Leakage guard ────────────────────────────────────────────────────────────

def assert_decision_time_safe(evidence) -> None:
    """Raise ValueError if decision-time evidence carries outcome data."""
    def _walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                if str(k).strip().lower() in _FORBIDDEN_EVIDENCE_KEYS:
                    raise ValueError(f"future-leak: forbidden evidence key '{k}' at {'.'.join(path)}")
                _walk(v, path + [str(k)])
        elif isinstance(node, list):
            for i, item in enumerate(node):
                _walk(item, path + [str(i)])

    if isinstance(evidence, dict):
        _walk(evidence, [])


# ── Training-data foundation (derived, real observations only) ───────────────

def signal_outcome_label(sig) -> str:
    """Post-market label for a resolved signal (never a feature)."""
    if sig is None or not sig.outcome:
        return "PENDING"
    if sig.outcome in ("WIN_T1", "WIN_T2"):
        return "WIN"
    if sig.outcome == "LOSS":
        return "LOSS"
    if sig.outcome == "EXPIRED":
        return "EXPIRED"
    return str(sig.outcome)


def derived_state_of(obs) -> str:
    evidence = obs.evidence or {}
    detected = (evidence.get("detected") or {}) if isinstance(evidence, dict) else {}
    st = (detected.get("context_state") or (obs.context_status or "")).upper()
    if st == "CONTEXT_ALIGNED":
        return "ALIGNED"
    if st == "CONTEXT_CONFLICT":
        return "CONFLICT"
    if st in CONTEXT_STATE_VALUES:
        return st
    return "INSUFFICIENT_EVIDENCE"


def build_training_dataset(index="ALL", days=90) -> list:
    """Leakage-safe derived dataset: decision-time features + static claim +
    post-market label.  Real observations only; nothing is fabricated."""
    from django.utils import timezone as _tz
    from marketdata.models import LiveAIObservation
    from accounts.models import TradeSignal
    import datetime

    since = _tz.now() - datetime.timedelta(days=int(days))
    qs = (
        LiveAIObservation.objects.filter(timestamp__gte=since, signal__isnull=False)
        .select_related("signal")
        .order_by("timestamp")
    )
    if index != "ALL":
        qs = qs.filter(index=str(index).upper())

    rows = []
    for obs in qs:
        if not _is_signal_context(obs):
            continue
        evidence = obs.evidence or {}
        assert_decision_time_safe(evidence)
        sig = obs.signal
        detected = (evidence.get("detected") or {}) if isinstance(evidence, dict) else {}
        ai = (evidence.get("ai") or {}) if isinstance(evidence, dict) else {}
        rows.append({
            "observation_id": obs.observation_id,
            "signal_id": obs.signal_id,
            "index": obs.index,
            "decision_time_ist": evidence.get("evaluation_time_ist", ""),
            "features": evidence,
            "context_status": obs.context_status,
            "derived_context_state": derived_state_of(obs),
            "policy_result": (detected or {}).get("policy_result", SHADOW_DEFAULT_POLICY),
            "reason_codes": (detected or {}).get("reason_codes", []),
            "ai_context_state": (ai or {}).get("context_state", ""),
            "review_action": obs.review_action,
            "provider": obs.provider,
            "model": obs.model,
            "outcome": sig.outcome,
            "outcome_label": signal_outcome_label(sig),
            "cai_evaluation": obs.cai_evaluation,
        })
    return rows


def training_data_quality_report(index="ALL", days=90) -> dict:
    """Read-only dataset-quality metrics (RAIL counts; no synthetic rows)."""
    rows = build_training_dataset(index=index, days=days)
    total = len(rows)
    counts = {
        "total": total,
        "by_index": {},
        "by_context_state": {},
        "by_context_status": {},
        "by_provider": {},
        "by_evaluation": {},
        "by_outcome": {},
        "ai_agreement": {},
        "warning_on_loss": {},
    }
    agreement = {"agree": 0, "disagree": 0, "ai_absent": 0}
    for r in rows:
        idx = r["index"]
        counts["by_index"][idx] = counts["by_index"].get(idx, 0) + 1
        cs = r["derived_context_state"]
        counts["by_context_state"][cs] = counts["by_context_state"].get(cs, 0) + 1
        cst = r["context_status"]
        counts["by_context_status"][cst] = counts["by_context_status"].get(cst, 0) + 1
        counts["by_provider"][r["provider"]] = counts["by_provider"].get(r["provider"], 0) + 1
        ev = r["cai_evaluation"] or "PENDING"
        counts["by_evaluation"][ev] = counts["by_evaluation"].get(ev, 0) + 1
        out = r["outcome_label"]
        counts["by_outcome"][out] = counts["by_outcome"].get(out, 0) + 1

        ai_state = (r["ai_context_state"] or "").upper()
        if ai_state in CONTEXT_STATE_VALUES:
            key = "agree" if ai_state == cs else "disagree"
            agreement[key] = agreement.get(key, 0) + 1
        else:
            agreement["ai_absent"] += 1

        if out == "LOSS" and cs in ("CONFLICT", "MIXED"):
            counts["warning_on_loss"]["warned"] = counts["warning_on_loss"].get("warned", 0) + 1
            counts["warning_on_loss"]["total_losses"] = counts["warning_on_loss"].get("total_losses", 0) + 1
        elif out == "LOSS":
            counts["warning_on_loss"]["total_losses"] = counts["warning_on_loss"].get("total_losses", 0) + 1

    counts["ai_agreement"] = agreement
    counts["max_obs_per_index_hour_cap"] = int(getattr(settings, "LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR", 12))
    counts["policy_result"] = SHADOW_DEFAULT_POLICY
    counts["mode"] = "SHADOW"
    counts["synthetic_rows"] = 0
    counts["leakage_guard"] = "PASS"
    return counts


def discover_context_patterns(index="ALL", days=90, min_occurrences=3) -> list:
    """Read-only OBSERVED context cohorts.  Never states PROVEN cause.

    Returns observed correlations such as "context CONFLICT before a LOSS".
    These are research observations for the CAI training view, never policy.
    """
    rows = build_training_dataset(index=index, days=days)
    cohorts: Dict[str, list] = {}
    for r in rows:
        key = f"{r['index']}|{r['derived_context_state']}|{r['outcome_label']}"
        cohorts.setdefault(key, []).append(r)
    out = []
    for key, members in cohorts.items():
        if len(members) < int(min_occurrences):
            continue
        idx, state, outcome = key.split("|")
        share = round(len(members) / max(1, sum(1 for r in rows if r["index"] == idx and r["outcome_label"] == outcome)) * 100, 1)
        out.append({
            "index": idx,
            "context_state": state,
            "outcome": outcome,
            "occurrences": len(members),
            "share_pct": share,
            "note": "OBSERVED correlation — not proven cause; advisory only",
        })
    out.sort(key=lambda x: -x["occurrences"])
    return out


from celery import shared_task  # noqa: E402


@shared_task(name="marketdata.evaluate_signal_context", bind=True, max_retries=0)
def evaluate_signal_context_task(self, signal_id):
    """Beat/integration entry: shadow-evaluate one candidate signal.

    Absolutely non-blocking for the signal path: honours the feature flag, is
    DB-deduped per signal, and catches every failure internally.
    """
    if not is_enabled():
        return "disabled"
    try:
        obs = evaluate_signal_context(signal_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("signal_context: task failed for signal_id=%s: %s", signal_id, exc)
        return "error"
    return "no-op" if obs is None else obs["observation_id"]