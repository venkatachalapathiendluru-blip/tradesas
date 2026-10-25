"""
cai.ai_service — AI reasoning layer over deterministic evidence.

Provider policy:
1. Primary engine = NVIDIA NIM (``settings.CAI_PRIMARY_PROVIDER``, default
   "nvidia") through the single ``mbie.ai`` gateway (circuit-breaked,
   redacted-error, non-secret-logging).
2. If the primary fails and ``CAI_ALLOW_LOCAL_FALLBACK`` is on, try Ollama
   ("local").
3. If both fail, fall back to deterministic rule-based findings built from
   the analyzers' output — the pipeline still produces value with no AI.

Every call attempt is persisted to ``EngineCallLog`` (metadata only — never
prompt/response content).  The AI only *proposes*; nothing here touches
signals, orders, or production parameters.
"""
from __future__ import annotations

import json
import logging
import re

from django.conf import settings
from django.utils import timezone

from mbie.ai import AIRequest, get_gateway

logger = logging.getLogger(__name__)

VALID_FINDING_TYPES = {
    "SIGNAL_AUDIT", "MISSED_OPPORTUNITY", "PATTERN_DISCOVERY", "DATA_QUALITY",
    "EXECUTION_OBSERVATION", "STRATEGY_BEHAVIOR", "MARKET_REGIME",
}
VALID_SEVERITIES = {"CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"}

MAX_FINDINGS = 6
MAX_MISSED_LINKS = 5


# ── robust JSON parsing ──────────────────────────────────────────────────────

def parse_ai_json(text: str):
    """Extract the first JSON value (array preferred) from a model response.

    Tolerates markdown fences, leading prose, trailing commentary, and
    per-finding comments.  Returns None when nothing parseable exists.
    """
    if not text:
        return None
    text = text.strip()
    # strip fenced code blocks
    text = re.sub(r"```(?:json)?", "", text)
    text = re.sub(r"```", "", text)
    # find the outermost balanced JSON starting at the first [ or {
    for opener, closer in (("]", "["), ("}", "{")):
        start = text.find(closer)
        if start < 0:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in "{[(":
                depth += 1
            elif ch in "}])":
                depth -= 1
                if depth == 0:
                    candidate = text[start : i + 1]
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        break
        # unbalanced -> try the raw segment anyway
        try:
            return json.loads(text[start:])
        except json.JSONDecodeError:
            pass
    return None


def _normalise_finding(f: dict) -> dict | None:
    """Coerce a raw AI finding dict into the persisted schema; drop junk."""
    if not isinstance(f, dict):
        return None
    ftype = str(f.get("finding_type", "")).strip().upper()
    if ftype not in VALID_FINDING_TYPES:
        return None
    sev = str(f.get("severity", "MEDIUM")).strip().upper()
    if sev not in VALID_SEVERITIES:
        sev = "MEDIUM"
    title = str(f.get("title", "")).strip()[:200]
    if not title:
        return None
    return {
        "finding_type": ftype,
        "severity": sev,
        "title": title,
        "summary": str(f.get("summary", ""))[:4000],
        "hypothesis": str(f.get("hypothesis", ""))[:4000],
        "confidence": float(_clamp(f.get("confidence", 50), 0, 100)),
        "evidence_used": _as_list(f.get("evidence_used", []))[:12],
        "missed_opportunity_ids": [
            int(i) for i in _as_list(f.get("missed_opportunity_ids", []))[:MAX_MISSED_LINKS]
            if str(i).isdigit()
        ],
        "proposed_parameter_change": f.get("proposed_parameter_change")
        if isinstance(f.get("proposed_parameter_change"), dict)
        else None,
        "proposed_action": f.get("proposed_action")
        if isinstance(f.get("proposed_action"), dict)
        else None,
        "is_recurring": bool(f.get("is_recurring", False)),
    }


def _as_list(v):
    if isinstance(v, list):
        return v
    if isinstance(v, str):
        return [v]
    return []


def _clamp(v, lo, hi):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return lo
    return max(lo, min(hi, v))


# ── gateway call + call log ──────────────────────────────────────────────────

def _call_provider(provider_name, system, user, call_type, timeout=None) -> dict:
    """One gateway call; returns a serialised outcome + persists EngineCallLog."""
    from cai.models import EngineCallLog

    timeout = timeout or getattr(settings, "CAI_AI_TIMEOUT", 90)
    outcome = {
        "success": False,
        "provider": provider_name or "?",
        "model": "",
        "text": "",
        "error_category": "",
        "error_detail": "",
        "request_id": "",
        "latency_ms": 0.0,
    }
    try:
        gw = get_gateway(provider_name, default_timeout=timeout)
        req = AIRequest(
            system_instruction=system,
            user_input=user,
            timeout=timeout,
            temperature=0.2,
            # 3000 truncated the audit JSON mid-array on a ~31k-token evidence
            # prompt (finish_reason=length → only the first finding parsed).
            max_tokens=int(getattr(settings, "CAI_AI_MAX_TOKENS", 6000)),
        )
        resp = gw.generate(req)
        outcome.update(
            success=resp.success,
            provider=resp.provider,
            model=resp.model,
            text=resp.text,
            error_category=resp.error_category.value if resp.error_category else "",
            error_detail=resp.error_detail[:200],
            request_id=resp.request_id,
            latency_ms=resp.latency_ms,
        )
    except Exception as exc:  # noqa: BLE001 — gateway raised at boundary level
        outcome["error_category"] = "gateway"
        outcome["error_detail"] = str(exc)[:200]
        logger.warning("cai: provider %s call failed: %s", provider_name, exc)
    finally:
        try:
            EngineCallLog.objects.create(
                call_type=call_type,
                provider=outcome["provider"],
                model=outcome["model"][:128],
                request_id=outcome["request_id"][:32],
                success=outcome["success"],
                latency_ms=outcome["latency_ms"],
                error_category=outcome["error_category"][:32],
                error_detail=outcome["error_detail"][:256],
            )
        except Exception:  # noqa: BLE001 — logging must never break analysis
            logger.exception("cai: EngineCallLog write failed")
    return outcome


# ── main reasoning entry points ──────────────────────────────────────────────

def _reason(system, user, call_type, structured=None):
    """Primary → (optional) local → deterministic rules. Returns (outcome, findings)."""
    from cai import ai_rules

    primary = getattr(settings, "CAI_PRIMARY_PROVIDER", "nvidia")
    outcome = _call_provider(primary, system, user, call_type)
    # "provider_unavailable" fails in <1s (12 of 38 NVIDIA failures, 2026-10) and
    # is usually transient, so one quick retry is cheap. Timeouts take minutes
    # and are not retried.
    if not outcome["success"] and outcome["error_category"] == "provider_unavailable":
        import time

        time.sleep(5)
        outcome = _call_provider(primary, system, user, call_type)
    if outcome["success"]:
        parsed = parse_ai_json(outcome["text"])
        findings = (
            [f for f in (_normalise_finding(x) for x in parsed) if f]
            if isinstance(parsed, list) else []
        )
        if findings:
            return outcome, findings
        # A "successful" response with empty/unnparseable output (e.g. mbie's
        # RuleBasedProvider auto-fallback) still must yield value: promote the
        # deterministic structured findings.
        if structured:
            rules = ai_rules.rule_findings_for_call(call_type, structured)
            if rules:
                rules_outcome = dict(outcome)
                rules_outcome["provider"] = "rules"
                rules_outcome["model"] = "rules-v1"
                return rules_outcome, rules
        return outcome, []

    if getattr(settings, "CAI_ALLOW_LOCAL_FALLBACK", True):
        local = _call_provider("local", system, user, call_type)
        if local["success"]:
            parsed = parse_ai_json(local["text"])
            findings = (
                [f for f in (_normalise_finding(x) for x in parsed) if f]
                if isinstance(parsed, list) else []
            )
            if findings:
                return local, findings
            if structured:
                rules = ai_rules.rule_findings_for_call(call_type, structured)
                if rules:
                    rules_outcome = dict(local)
                    rules_outcome["provider"] = "rules"
                    rules_outcome["model"] = "rules-v1"
                    return rules_outcome, rules
            return local, []
        outcome["error_detail"] = (outcome["error_detail"] + " | local: " + local["error_detail"])[:256]

    # deterministic rule-based fallback — always available
    rules = ai_rules.rule_findings_for_call(call_type, structured or {})
    outcome["provider"] = "rules"
    outcome["model"] = "rules-v1"
    outcome["success"] = True
    outcome["text"] = json.dumps(rules, default=str)
    return outcome, rules


def audit_session_bundle(bundle: dict):
    """Reason over a session-audit evidence bundle. Returns (outcome, findings)."""
    from cai import prompts

    return _reason(
        prompts.AUDIT_SYSTEM_PROMPT,
        prompts.build_audit_user_prompt(bundle),
        call_type="SESSION_AUDIT",
        structured=bundle,
    )


def discover_pattern_bundle(bundle: dict):
    """Reason over a pattern-discovery bundle. Returns (outcome, findings)."""
    from cai import prompts

    return _reason(
        prompts.PATTERN_SYSTEM_PROMPT,
        prompts.build_pattern_user_prompt(bundle),
        call_type="PATTERN_DISCOVERY",
        structured=bundle,
    )


def engine_health() -> dict:
    """Provider reachability for the engine-status page (probe = real call)."""
    from mbie.ai import NVIDIAProvider, LocalProvider

    nvidia = NVIDIAProvider()
    local = LocalProvider()
    nv = nvidia.health()
    # Probe NVIDIA only when it is the configured engine (a page load used to
    # make a live call to a model that no longer exists — 21 Oct 2026).
    nv_probe = (_safe_probe(lambda: nvidia.probe())
                if str(getattr(settings, "CAI_PRIMARY_PROVIDER", "")).lower() == "nvidia" else None)
    local_health = local.health()
    local_probe = _safe_probe(lambda: local.probe()) if local_health.available else local_health
    return {
        "primary": str(getattr(settings, "CAI_PRIMARY_PROVIDER", "")).lower() or "rules",
        "nvidia": {
            "configured": nv.available,
            "available": nv_probe.available if nv_probe else nv.available,
            "model": nv.model,
            "detail": (nv_probe or nv).last_error_detail,
        },
        "ollama": {
            "configured": local_health.available,
            "available": local_probe.available if local_probe else local_health.available,
            "model": local_health.model,
            "detail": (local_probe or local_health).last_error_detail,
        },
    }


def _safe_probe(fn):
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return None