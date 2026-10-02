"""
marketdata.live_ai_shadow — Live AI Shadow Intelligence (NVIDIA → Ollama → rules).

SHADOW / ADVISORY ONLY.  This module is a *parallel contextual intelligence
layer* over the canonical deterministic trading system.  Nothing here ever:

  - places / cancels / modifies / exits orders
  - selects accounts, quantities or lots
  - alters SL / target / TradeDecision / RiskBoundary
  - activates / mutates AutoTrade
  - reads broker tokens / secrets (they never reach evidence or prompts)
  - blocks the market-data, signal, or execution hot paths

Flow (per meaningful market event):

    EVENT DETECTED (deterministic, no LLM)
        ↓
    CANONICAL EVIDENCE BUNDLE BUILD (provenance-wrapped, data ≤ now only)
        ↓
    AI ANALYSIS  NVIDIA NIM  →  fallback Ollama (local)  →  fallback rules
        ↓
    OBSERVATION VALIDATED (strict JSON contract) + PERSISTED (LiveAIObservation)
        ↓
    POST-MARKET CAI EVALUATION (USEFUL / PARTIALLY_USEFUL / FALSE_ALERT / …)
        ↓
    LEARNING LOOP → BACKTEST → HUMAN VALIDATION → possible engineering change

Performance & isolation guarantees:

  - no LLM per tick: analysis fires only on a meaningful deterministic event
  - event idempotency: the same event_id is persisted at most once (DB-backed
    dedup + in-memory cooldown in ``marketdata.events``)
  - bounded blast radius: max observations per index per hour
  - never leaks future data: evidence is built only from data available at
    ``now``; the actual outcome is attached later for CAI evaluation
  - compact evidence only (never the raw option chain)
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any, Dict, Optional

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# ── Feature flag ──────────────────────────────────────────────────────────────

def is_enabled() -> bool:
    """Safe feature flag — default OFF. Trading never depends on this."""
    return bool(getattr(settings, "LIVE_AI_SHADOW_ENABLED", False))


# ── Contract enums (project-supported vocabulary only) ───────────────────────

MARKET_STATE_VALUES = {
    "STRONG_UPSIDE", "UPTREND", "DOWNSIDE", "DOWNTURN", "RANGING",
    "VOLATILE", "UNKNOWN", "FLAT",
}
CONTEXT_STATUS_VALUES = {
    "CONTEXT_ALIGNED", "CONTEXT_CONFLICT", "INSUFFICIENT_EVIDENCE", "DATA_DEGRADED",
}
POSITION_CONTEXT_VALUES = {
    "POSITION_CONTEXT_ALIGNED", "POSITION_CONTEXT_CONFLICT", "RAPID_MARKET_CHANGE",
    "REVERSAL_RISK", "INSUFFICIENT_EVIDENCE", "NO_POSITION",
}
REVERSAL_RISK_VALUES = {"NONE", "LOW", "MEDIUM", "HIGH", "UNKNOWN"}
UNCERTAINTY_VALUES = {"VERY_HIGH", "HIGH", "MEDIUM", "LOW"}
REVIEW_ACTION_VALUES = {"NO_ACTION", "REVIEW_SIGNAL", "REVIEW_POSITION", "MONITOR_CLOSELY"}
CONFIDENCE_VALUES = {"VERY_LOW", "LOW", "MEDIUM", "HIGH", "VERY_HIGH"}

# Market-wide observation → no tenant identity; public canonical data only.
TENANT_MARKET_WIDE = "MARKET_WIDE"

PROVENANCE_CHOICES = {
    "REAL_LIVE", "FRESH_CACHE", "STALE_CACHE", "HISTORICAL", "THEORETICAL",
    "ESTIMATED", "SYNTHETIC", "PLACEHOLDER", "UNKNOWN",
}

#: Health of the live data cache for evidence building
FRESHNESS_OK_SECONDS = 300  # infra freshness window, not a trading threshold


# ── Market-hours helper (9:15–15:30 IST, Mon–Fri) ────────────────────────────

def in_market_hours(now=None) -> bool:
    """IST market-hours check. Used ONLY to gate the scheduled scan task.

    ``process_event`` itself is hours-agnostic so manual/test triggers work
    and the shadow remains decoupled from any one scheduling policy.
    """
    import pytz

    now = now or timezone.now()
    now_ist = now.astimezone(pytz.timezone("Asia/Kolkata"))
    mins = now_ist.hour * 60 + now_ist.minute
    return now_ist.weekday() < 5 and 555 <= mins <= 930  # 09:15–15:30


# ── Evidence bundle (canonical facts at time T, provenance-wrapped) ───────────

def _age_seconds(data: dict, age_hint=None) -> Optional[float]:
    try:
        if age_hint is not None:
            age = float(age_hint)
            return age if age >= 0 else float("inf")
        from optionchain.quote_provenance import payload_age

        # The legacy HH:MM:SS `ts` has no date; without the cache's refresh age
        # it cannot prove freshness across a day boundary.
        if not data.get("observed_at"):
            return None
        age = payload_age(data)
        if age is None:
            return None
        age = float(age)
        return max(0.0, age) if math.isfinite(age) else float("inf")
    except Exception:
        return None


def _provenance_for_cache(data: dict, age_hint=None) -> str:
    """Classify cache age and provider independently; fresh math is not a quote."""
    source = str(data.get("source") or "").lower()
    data_source = str(data.get("data_source") or "").lower()
    if source and data_source and source != data_source:
        return "UNKNOWN"
    source = source or data_source
    if source == "synthetic":
        return "SYNTHETIC"
    if source not in {"upstox", "angelone"}:
        return "UNKNOWN"
    age = _age_seconds(data, age_hint)
    if age is None:
        return "UNKNOWN"
    if math.isfinite(age) and age <= FRESHNESS_OK_SECONDS:
        return "FRESH_CACHE"
    return "STALE_CACHE"


def build_live_evidence(index: str, *, now=None, include_position: bool = True) -> Dict[str, Any]:
    """Build a compact, provenance-wrapped canonical evidence bundle at ``now``.

    Future-leakage guarantee: this function reads ONLY data that existed at
    ``now`` (live cache snapshots and already-persisted canonical rows).  The
    price outcome for the session is intentionally NOT queried here — it is
    attached later by the CAI evaluation passes.

    Never includes secrets, tokens, user identities, or other tenants' data.
    """
    from marketdata.models import LiveAIObservation  # noqa: F401  (schema anchor)

    idx = (index or "NIFTY").upper()
    evidence: Dict[str, Any] = {"index": idx}
    provenance: Dict[str, str] = {"index": "UNKNOWN"}

    # 1. Live feed: optionchain.data_cache (spot, chg%, VIX, PCR, ATM)
    try:
        from optionchain import data_cache
        dc = data_cache.get(idx) or {}
    except Exception:
        dc = {}
    if isinstance(dc, dict) and dc.get("spot"):
        try:
            age = data_cache.get_age(idx)
        except Exception:
            age = _age_seconds(dc)
        prov = _provenance_for_cache(dc, age)
        _source = str(dc.get("source") or "").lower()
        _data_source = str(dc.get("data_source") or "").lower()
        provenance["source"] = (
            "MISMATCH" if _source and _data_source and _source != _data_source
            else (_source or _data_source or "UNKNOWN").upper()
        )
        evidence["spot"] = float(dc["spot"])
        evidence["change_pct"] = round(float(dc.get("change_pct") or 0), 2)
        if dc.get("vix"):
            evidence["vix"] = round(float(dc["vix"]), 1)
        if dc.get("pcr"):
            evidence["pcr"] = round(float(dc["pcr"]), 2)
        if dc.get("atm"):
            evidence["atm"] = int(dc["atm"])
        evidence["quote_age_seconds"] = round(age, 1) if age is not None and math.isfinite(float(age)) else None
        for key in ("spot", "change_pct"):
            provenance[key] = prov
        for key in ("vix", "pcr", "atm"):
            if key in evidence:
                provenance[key] = prov
    else:
        provenance["spot"] = "UNKNOWN"
        provenance["change_pct"] = "UNKNOWN"

    # 2. Deterministic order-flow / OI context (traps)
    try:
        from traps.cvd_engine import get_cvd
        cvd = get_cvd(idx, minutes=30)
        if isinstance(cvd, dict) and cvd.get("has_data"):
            evidence["cvd"] = {
                "net": round(float(cvd.get("cvd_net") or 0), 0),
                "ce": round(float(cvd.get("cvd_ce") or 0), 0),
                "pe": round(float(cvd.get("cvd_pe") or 0), 0),
                "trend": cvd.get("trend", "FLAT"),
                "signal": cvd.get("signal", "NEUTRAL"),
            }
            provenance["cvd"] = "FRESH_CACHE"
    except Exception:
        pass

    # 3. Canonical signal context (latest active signal for the index)
    try:
        from accounts.models import TradeSignal
        sig = (
            TradeSignal.objects.filter(index=idx, outcome="PENDING")
            .order_by("-generated_at")
            .first()
        )
        if sig is not None:
            evidence["signal"] = {
                "direction": sig.direction,
                "confidence": sig.confidence,
                "spot": sig.spot,
                "strike": sig.strike,
                "entry_lo": sig.entry_lo,
                "entry_hi": sig.entry_hi,
                "target1": sig.target1,
                "target2": sig.target2,
                "stop_loss": sig.stop_loss,
                "pcr": sig.pcr,
                "vix": sig.vix,
            }
            provenance["signal"] = "HISTORICAL"
    except Exception:
        pass

    # 4. Aggregate position context — canonical AutoTrade state, no user identity
    if include_position:
        try:
            from autotrade.models import AutoTrade
            open_pos = list(
                AutoTrade.objects.filter(index=idx, status="OPEN")
                .values("option_type", "strike", "entry_price", "sl_price", "target_price")
            )
            if open_pos:
                by_side: Dict[str, int] = {}
                strikes: Dict[str, list] = {"CE": [], "PE": []}
                for pos in open_pos:
                    side = (pos.get("option_type") or "CE").upper()
                    by_side[side] = by_side.get(side, 0) + 1
                    strikes.setdefault(side, []).append(int(pos.get("strike") or 0))
                evidence["positions"] = {
                    "open_count": len(open_pos),
                    "by_side": by_side,
                    "strikes": {k: sorted(v)[:6] for k, v in strikes.items()},
                }
                provenance["positions"] = "REAL_LIVE"
        except Exception:
            pass

    return {"evidence": evidence, "provenance": provenance}


# ── Prompt building (strict JSON contract, compact evidence only) ─────────────

SYSTEM_PROMPT = """You are the LIVE AI SHADOW ANALYST of a deterministic Indian index
F&O option-buying platform. You are ADVISORY ONLY: you never issue orders, never
touch stop-loss/targets, and never change any TradeDecision or RiskBoundary.

You interpret canonical deterministic evidence and produce a SINGLE strict JSON
object (no markdown, no prose outside the JSON) with ONLY these keys:

{
  "event_type": "RAPID_MOVE|RAPID_MOVE_DOWN|SIGNAL_VALIDITY|POSITION_CONTEXT|MARKET_STRUCTURE|VOLATILITY_EVENT|OI_FLOW_EVENT|CVD_EVENT|TRAP_EVENT|GEX_EVENT|REVERSAL_RISK|CONTEXT_ALIGNED|CONTEXT_CONFLICT|INSUFFICIENT_EVIDENCE|DATA_DEGRADED|NO_EVENT",
  "market_state": "STRONG_UPSIDE|UPTREND|DOWNSIDE|DOWNTURN|RANGING|VOLATILE|FLAT|UNKNOWN",
  "context_status": "CONTEXT_ALIGNED|CONTEXT_CONFLICT|INSUFFICIENT_EVIDENCE|DATA_DEGRADED",
  "position_context": "POSITION_CONTEXT_ALIGNED|POSITION_CONTEXT_CONFLICT|RAPID_MARKET_CHANGE|REVERSAL_RISK|INSUFFICIENT_EVIDENCE|NO_POSITION",
  "reversal_risk": "NONE|LOW|MEDIUM|HIGH|UNKNOWN",
  "evidence_summary": "short human sentence naming which evidence domains were considered",
  "reasoning": "2-4 sentence explanation, present tense, no executable instructions",
  "uncertainty": "VERY_HIGH|HIGH|MEDIUM|LOW",
  "review_action": "NO_ACTION|REVIEW_SIGNAL|REVIEW_POSITION|MONITOR_CLOSELY",
  "confidence": "VERY_LOW|LOW|MEDIUM|HIGH|VERY_HIGH",
  "requires_post_market_review": true|false
}

RULES:
- Never invent facts. Only use the evidence provided. Never mention numbers you were not given.
- Never output an executable instruction, order, or 'EXIT CALL' style command. The most
  assertive advisory you may emit is "REVIEW_POSITION" as review_action, with a human
  explanation in reasoning.
- Evidence includes a separate provenance map (REAL_LIVE / FRESH_CACHE /
  STALE_CACHE / HISTORICAL / THEORETICAL / ESTIMATED / SYNTHETIC / PLACEHOLDER /
  UNKNOWN). It is authoritative for whether a value is usable. If spot or its
  change is not REAL_LIVE or FRESH_CACHE, set context_status to DATA_DEGRADED;
  never treat synthetic/theoretical values as live facts. If another required
  domain is missing or stale, use INSUFFICIENT_EVIDENCE or DATA_DEGRADED.
- Use the existing deterministic event vocabulary. Do not invent new thresholds.
"""


def build_user_prompt(event: Dict[str, Any], evidence_bundle: Dict[str, Any], max_bytes: int = 14000) -> str:
    """Serialize the compact evidence bundle for the LLM (never the raw chain)."""
    import json

    payload = {
        "trigger_event": event,
        "evidence": evidence_bundle.get("evidence", {}),
        "evidence_provenance": evidence_bundle.get("provenance", {}),
    }
    text = json.dumps(payload, default=str)
    if len(text) > max_bytes:
        # keep the trigger + first part of evidence; truncate deterministically
        trimmed = json.dumps({
            "trigger_event": event,
            "evidence": "TRUNCATED",
            "evidence_provenance": "TRUNCATED",
        }, default=str)
        logger.warning("live_ai_shadow: evidence bundle exceeded %d bytes (truncated)", max_bytes)
        return trimmed
    return text


# ── Strict contract validation ────────────────────────────────────────────────

def validate_observation(raw: Any) -> Optional[Dict[str, Any]]:
    """Validate a raw AI response against the live-observation contract.

    Returns a normalized dict of the supported keys, or ``None`` when the
    output is not a usable dict (malformed / wrong vocabulary).  Validated
    output only is ever persisted — malformed AI fails safely.
    """
    if not isinstance(raw, dict):
        return None
    normalized: Dict[str, Any] = {}

    event_type = str(raw.get("event_type", "")).strip().upper()
    if not event_type:
        return None
    normalized["event_type"] = event_type

    market_state = str(raw.get("market_state", "")).strip().upper()
    normalized["market_state"] = market_state if market_state in MARKET_STATE_VALUES and market_state else "UNKNOWN"

    context_status = str(raw.get("context_status", "")).strip().upper()
    if context_status not in CONTEXT_STATUS_VALUES:
        return None
    normalized["context_status"] = context_status

    position_context = str(raw.get("position_context", "")).strip().upper()
    if position_context and position_context not in POSITION_CONTEXT_VALUES:
        position_context = "INSUFFICIENT_EVIDENCE"
    normalized["position_context"] = position_context or "NO_POSITION"

    reversal_risk = str(raw.get("reversal_risk", "")).strip().upper()
    normalized["reversal_risk"] = reversal_risk if reversal_risk in REVERSAL_RISK_VALUES else "UNKNOWN"

    normalized["evidence_summary"] = str(raw.get("evidence_summary", ""))[:500]
    normalized["reasoning"] = str(raw.get("reasoning", ""))[:1200]
    normalized["uncertainty"] = str(raw.get("uncertainty", "VERY_HIGH")).strip().upper()
    if normalized["uncertainty"] not in UNCERTAINTY_VALUES:
        normalized["uncertainty"] = "VERY_HIGH"

    review_action = str(raw.get("review_action", "NO_ACTION")).strip().upper()
    normalized["review_action"] = review_action if review_action in REVIEW_ACTION_VALUES else "NO_ACTION"

    confidence = str(raw.get("confidence", "VERY_LOW")).strip().upper()
    normalized["confidence"] = confidence if confidence in CONFIDENCE_VALUES else "VERY_LOW"

    normalized["requires_post_market_review"] = bool(raw.get("requires_post_market_review", True))
    return normalized


# ── Deterministic rules fallback (always available) ───────────────────────────

def _evidence_quality(evidence: Dict[str, Any], provenance: Dict[str, str] | None = None) -> str:
    """Deterministic sufficiency check on the evidence bundle.

    Returns "DEGRADED" when the live feed is missing, "PARTIAL" when only the
    feed is present (no signal/position/CVD), "RICHLY" when multiple domains.
    """
    base = ["spot", "change_pct"]
    provenance = provenance or {}
    if any(provenance.get(key) not in {"REAL_LIVE", "FRESH_CACHE"} for key in base):
        return "DEGRADED"
    if all(evidence.get(k) is not None for k in base):
        ext = [k for k in ("vix", "pcr", "cvd", "signal", "positions") if evidence.get(k)]
        if len(ext) >= 3:
            return "RICHLY"
        if len(ext) >= 1:
            return "PARTIAL"
        return "DEGRADED"
    return "DEGRADED"


def rules_analyze(event: Dict[str, Any], evidence_bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministic rule-based analysis — the final fallback in the chain.

    Uses ONLY the canonical evidence values; it never invents thresholds.
    Directional alignment is binary (sign of change vs signal side), which is
    the same qualitative comparison the existing UI already makes — no new
    numeric thresholds are introduced.
    """
    evidence = evidence_bundle.get("evidence", {})
    event_type = (event.get("event_type") or "NO_EVENT").upper()
    q = _evidence_quality(evidence, evidence_bundle.get("provenance"))

    change_pct = evidence.get("change_pct")
    signal = evidence.get("signal") or {}
    positions = evidence.get("positions") or {}

    def _sign(x):
        if x is None:
            return 0
        return 1 if x > 0.05 else (-1 if x < -0.05 else 0)

    move_dir = _sign(change_pct)
    sig_dir = 1 if (signal.get("direction") or "").upper() == "CE" else (-1 if (signal.get("direction") or "").upper() == "PE" else 0)

    cvd = evidence.get("cvd") or {}
    cvd_bull = (cvd.get("signal") == "BUY_CE")
    cvd_bear = (cvd.get("signal") == "BUY_PE")

    side = positions.get("by_side", {})
    pos_dir = (1 if side.get("CE") else 0) - (1 if side.get("PE") else 0)
    pos_count = int(positions.get("open_count") or 0)

    if q == "DEGRADED":
        return {
            "event_type": "DATA_DEGRADED",
            "market_state": "UNKNOWN",
            "context_status": "DATA_DEGRADED",
            "position_context": "INSUFFICIENT_EVIDENCE",
            "reversal_risk": "UNKNOWN",
            "evidence_summary": "Core live feed unavailable — evidence insufficient for context assessment.",
            "reasoning": "The canonical live feed could not supply spot/change data, so context cannot be judged.",
            "uncertainty": "VERY_HIGH",
            "review_action": "NO_ACTION",
            "confidence": "VERY_LOW",
            "requires_post_market_review": True,
        }

    evidence_domains = [k for k in evidence if evidence.get(k)]
    summary = "Evidence: " + ", ".join(evidence_domains[:6])

    # Net evidence lean (price + CVD), used for direction context
    lean = move_dir
    if cvd_bull:
        lean += 1
    elif cvd_bear:
        lean -= 1

    market_state = "FLAT"
    if move_dir > 0:
        market_state = "STRONG_UPSIDE" if (cvd.get("trend") == "RISING" and cvd_bull) else "UPTREND"
    elif move_dir < 0:
        market_state = "DOWNTURN" if (cvd.get("trend") == "FALLING" and cvd_bear) else "DOWNSIDE"

    if event_type in ("RAPID_MOVE", "RAPID_MOVE_DOWN", "SIGNAL_VALIDITY"):
        if signal:
            aligned = (sig_dir != 0) and (move_dir == sig_dir) and (lean == 0 or (lean > 0) == (sig_dir > 0))
            if aligned:
                return {
                    "event_type": "CONTEXT_ALIGNED",
                    "market_state": market_state,
                    "context_status": "CONTEXT_ALIGNED",
                    "position_context": "NO_POSITION" if not pos_count else ("POSITION_CONTEXT_ALIGNED" if (pos_dir == sig_dir or pos_dir * sig_dir >= 0) else "POSITION_CONTEXT_CONFLICT"),
                    "reversal_risk": "LOW",
                    "evidence_summary": summary,
                    "reasoning": "Current price and order-flow evidence remains aligned with the active signal direction.",
                    "uncertainty": "LOW" if len(evidence_domains) >= 4 else "MEDIUM",
                    "review_action": "NO_ACTION",
                    "confidence": "HIGH" if len(evidence_domains) >= 4 else "MEDIUM",
                    "requires_post_market_review": False,
                }
            return {
                "event_type": "CONTEXT_CONFLICT",
                "market_state": market_state,
                "context_status": "CONTEXT_CONFLICT",
                "position_context": "POSITION_CONTEXT_CONFLICT" if pos_count and pos_dir not in (0,) and (pos_dir > 0) != (move_dir > 0) else ("INSUFFICIENT_EVIDENCE" if not pos_count else "POSITION_CONTEXT_ALIGNED"),
                "reversal_risk": "HIGH" if (sig_dir != 0 and move_dir == -sig_dir) else "MEDIUM",
                "evidence_summary": summary,
                "reasoning": "Current market evidence no longer supports the active signal side; the original decision context has materially diverged.",
                "uncertainty": "MEDIUM",
                "review_action": "REVIEW_SIGNAL",
                "confidence": "MEDIUM",
                "requires_post_market_review": True,
            }
        # No canonical signal → market-only context (advisory, no conflict claim)
        return {
            "event_type": event_type if event_type in ("RAPID_MOVE", "RAPID_MOVE_DOWN") else "MARKET_STRUCTURE",
            "market_state": market_state,
            "context_status": "CONTEXT_ALIGNED" if lean else "INSUFFICIENT_EVIDENCE",
            "position_context": "POSITION_CONTEXT_ALIGNED" if pos_count and (pos_dir > 0) == (lean >= 0) else ("POSITION_CONTEXT_CONFLICT" if pos_count else "NO_POSITION"),
            "reversal_risk": "LOW",
            "evidence_summary": summary,
            "reasoning": "No active canonical signal is being compared; the observation reports market motion with current evidence.",
            "uncertainty": "MEDIUM" if q == "PARTIAL" else "LOW",
            "review_action": "NO_ACTION",
            "confidence": "MEDIUM" if q == "PARTIAL" else "HIGH",
            "requires_post_market_review": False,
        }

    if event_type in ("POSITION_CONTEXT",):
        if not pos_count:
            return {
                "event_type": event_type,
                "market_state": market_state,
                "context_status": "CONTEXT_ALIGNED",
                "position_context": "NO_POSITION",
                "reversal_risk": "NONE",
                "evidence_summary": summary,
                "reasoning": "No open position in the index; nothing to compare against current context.",
                "uncertainty": "LOW",
                "review_action": "NO_ACTION",
                "confidence": "HIGH",
                "requires_post_market_review": False,
            }
        if pos_dir != 0 and move_dir == -pos_dir:
            return {
                "event_type": "REVERSAL_RISK",
                "market_state": market_state,
                "context_status": "CONTEXT_CONFLICT",
                "position_context": "REVERSAL_RISK",
                "reversal_risk": "HIGH" if abs(change_pct or 0) > 0.0 else "MEDIUM",
                "evidence_summary": summary,
                "reasoning": "Open position side conflicts with current price/flow; the position context is under stress. Advisory: REVIEW POSITION (no automatic exit).",
                "uncertainty": "MEDIUM",
                "review_action": "REVIEW_POSITION",
                "confidence": "MEDIUM",
                "requires_post_market_review": True,
            }
        return {
            "event_type": event_type,
            "market_state": market_state,
            "context_status": "CONTEXT_ALIGNED",
            "position_context": "POSITION_CONTEXT_ALIGNED",
            "reversal_risk": "LOW",
            "evidence_summary": summary,
            "reasoning": "Open position side agrees with current price/flow context.",
            "uncertainty": "LOW",
            "review_action": "NO_ACTION",
            "confidence": "HIGH",
            "requires_post_market_review": False,
        }

    # Volatility / OI / CVD / other events → market-context observation
    return {
        "event_type": event_type or "NO_EVENT",
        "market_state": market_state,
        "context_status": "CONTEXT_ALIGNED",
        "position_context": "POSITION_CONTEXT_ALIGNED" if pos_count and (pos_dir > 0) == (move_dir >= 0) else ("POSITION_CONTEXT_CONFLICT" if pos_count else "NO_POSITION"),
        "reversal_risk": "LOW",
        "evidence_summary": summary,
        "reasoning": "Market-context observation for the detected event; advisory only.",
        "uncertainty": "MEDIUM" if q == "PARTIAL" else "LOW",
        "review_action": "NO_ACTION",
        "confidence": "MEDIUM" if q == "PARTIAL" else "HIGH",
        "requires_post_market_review": False,
    }


# ── Provider chain (NVIDIA → Ollama → rules) ─────────────────────────────────

def _shadow_call(provider: str, system: str, user: str, call_type: str = "LIVE_OBSERVATION") -> Dict[str, Any]:
    """One gateway call through the existing CAI abstraction + EngineCallLog.

    Reuses: ``cai.ai_service._call_provider`` (which wraps the ``mbie.ai``
    gateway: timeouts, circuit breaking, redacted errors, non-secret logging)
    and the CAI configuration.
    """
    from cai.ai_service import _call_provider

    timeout = int(getattr(settings, "LIVE_AI_SHADOW_TIMEOUT", 30))
    return _call_provider(provider, system, user, call_type=call_type, timeout=timeout)


def _provider_name() -> str:
    return str(getattr(settings, "CAI_PRIMARY_PROVIDER", "nvidia"))


def analyze_with_chain(event: Dict[str, Any], evidence_bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Run the LIVE provider chain: NVIDIA → Ollama(local) → deterministic rules.

    Returns a fully-validated observation dict (never ``None``).  Any failure,
    timeout, or malformed AI output fails safely to the next link; if every
    provider fails, the deterministic rules produce the observation.
    """
    from cai.ai_service import parse_ai_json

    system = SYSTEM_PROMPT
    user = build_user_prompt(
        event, evidence_bundle,
        max_bytes=int(getattr(settings, "LIVE_AI_SHADOW_EVIDENCE_MAX_BYTES", 14000)),
    )

    parsed: Optional[Dict[str, Any]] = None
    outcome: Dict[str, Any] = {"provider": "rules", "model": "rules-v1", "success": True}
    tried = []
    provenance = evidence_bundle.get("provenance") or {}
    quality_degraded = bool(provenance) and _evidence_quality(
        evidence_bundle.get("evidence", {}), provenance
    ) == "DEGRADED"

    # Do not spend an AI call on synthetic, stale, or unproven core market
    # data. The rules path deterministically returns DATA_DEGRADED.
    if not quality_degraded:
        primary_name = _provider_name()
        tried.append(primary_name)
        primary = _shadow_call(primary_name, system, user, call_type="LIVE_OBSERVATION")
        if primary.get("success"):
            parsed = validate_observation(parse_ai_json(primary.get("text") or ""))
            if parsed is not None:
                outcome = primary
            else:
                logger.warning("live_ai_shadow: primary %s returned unusable observation", primary_name)
        else:
            logger.warning("live_ai_shadow: primary %s failed — %s", primary_name, primary.get("error_category", primary.get("error_detail", "?")))

        # Malformed/contract-invalid output is a provider failure too: try the
        # configured local fallback before deterministic rules.
        if parsed is None and getattr(settings, "CAI_ALLOW_LOCAL_FALLBACK", True):
            tried.append("local")
            local = _shadow_call("local", system, user, call_type="LIVE_OBSERVATION")
            if local.get("success"):
                parsed = validate_observation(parse_ai_json(local.get("text") or ""))
                if parsed is not None:
                    outcome = local
                else:
                    logger.warning("live_ai_shadow: local fallback returned unusable observation")
            else:
                logger.warning("live_ai_shadow: local fallback failed — %s", local.get("error_category", local.get("error_detail", "?")))

    # Enforce core feed quality outside the model contract: even a valid but
    # overconfident provider response may not label synthetic/stale spot as live.
    if parsed is None or quality_degraded:
        tried.append("rules")
        parsed = rules_analyze(event, evidence_bundle)
        outcome = {"provider": "rules", "model": "rules-v1", "success": True}

    parsed["provider"] = outcome.get("provider", "rules")
    parsed["model"] = outcome.get("model", "rules-v1")
    parsed["tried_providers"] = tried
    return parsed


# ── Dedup + persistence ───────────────────────────────────────────────────────

def event_already_observed(event_id: str) -> bool:
    """DB-backed idempotency — the same market event persists at most once."""
    from marketdata.models import LiveAIObservation

    return LiveAIObservation.objects.filter(event_id=event_id).exists()


def _hourly_cap_reached(index: str) -> bool:
    """Bounded blast-radius: max observations per index per rolling hour."""
    from marketdata.models import LiveAIObservation

    cap = int(getattr(settings, "LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR", 12))
    since = timezone.now() - timezone.timedelta(hours=1)
    return LiveAIObservation.objects.filter(index=index, timestamp__gte=since).count() >= cap


def process_event(event: Dict[str, Any], *, force: bool = False,
                  link_signal=None, link_position=None) -> Optional[Dict[str, Any]]:
    """Full live shadow pass for one detected event.

    Never raises. Returns the persisted observation dict (or None when the
    feature is off, the event is a duplicate, or the hourly cap is reached).

    *force* bypasses the hourly cap and dedup (used by tests / manual dry-run).
    ``link_signal`` / ``link_position`` attach canonical FK references only.
    """
    if not is_enabled() and not force:
        return None

    index = (event.get("index") or "NIFTY").upper()
    event_id = event.get("event_id") or ""
    if not force and event_id:
        from marketdata.events import is_event_deduplicated

        if is_event_deduplicated(event_id) or event_already_observed(event_id):
            logger.info("live_ai_shadow: event %s deduplicated (skipped)", event_id)
            return None
        if _hourly_cap_reached(index):
            logger.warning("live_ai_shadow: hourly cap reached for %s", index)
            return None

    t_start = time.monotonic()
    evidence_bundle = build_live_evidence(index)
    t_evidence = (time.monotonic() - t_start) * 1000.0

    event["index"] = index
    analysis = analyze_with_chain(event, evidence_bundle)
    t_ai = (time.monotonic() - t_start) * 1000.0

    from marketdata.models import LiveAIObservation

    obs = LiveAIObservation.objects.create(
        index=index,
        event_id=event_id,
        event_type=(event.get("event_type") or "NO_EVENT"),
        signal=link_signal,
        position=link_position,
        market_state_ref=analysis.get("market_state", ""),
        evidence=evidence_bundle.get("evidence", {}),
        evidence_provenance=evidence_bundle.get("provenance", {}),
        provider=analysis.get("provider", "rules"),
        model=analysis.get("model", ""),
        prompt_version="shadow-v1",
        context_status=analysis.get("context_status", ""),
        position_context=analysis.get("position_context", ""),
        event_type_live=analysis.get("event_type", ""),
        reversal_risk=analysis.get("reversal_risk", ""),
        evidence_summary=analysis.get("evidence_summary", ""),
        ai_analysis=analysis.get("reasoning", ""),
        uncertainty=analysis.get("uncertainty", "VERY_HIGH"),
        review_action=analysis.get("review_action", "NO_ACTION"),
        confidence=analysis.get("confidence", "VERY_LOW"),
        status="LIVE",
        event_detection_latency_ms=0,
        evidence_build_latency_ms=round(t_evidence, 1),
        ai_request_latency_ms=round(t_ai, 1),
        persistence_latency_ms=0,
        tenant=TENANT_MARKET_WIDE,
    )
    t_persist = (time.monotonic() - t_start) * 1000.0
    LiveAIObservation.objects.filter(pk=obs.pk).update(
        persistence_latency_ms=round(t_persist, 1)
    )
    logger.info(
        "live_ai_shadow: persisted %s %s provider=%s event=%s (%dms)",
        index, obs.observation_id, obs.provider, obs.event_type_live, round(t_persist),
    )
    return _observation_dict(obs)


def _observation_dict(obs) -> Dict[str, Any]:
    """JSON-serialisable observation payload for the UI / API feeds."""
    return {
        "observation_id": obs.observation_id,
        "timestamp": obs.timestamp.strftime("%H:%M:%S") if obs.timestamp else "",
        "timestamp_ist": timezone.localtime(obs.timestamp).strftime("%d %b %H:%M IST") if obs.timestamp else "",
        "index": obs.index,
        "event_type": obs.event_type_live or obs.event_type,
        "trigger": obs.event_type,
        "context_status": obs.context_status,
        "position_context": obs.position_context,
        "reversal_risk": obs.reversal_risk,
        "market_state": obs.market_state_ref,
        "evidence_summary": obs.evidence_summary,
        "reasoning": obs.ai_analysis,
        "review_action": obs.review_action,
        "provider": obs.provider,
        "model": obs.model,
        "confidence": obs.confidence,
        "uncertainty": obs.uncertainty,
        "status": obs.status,
        "cai_evaluation": obs.cai_evaluation,
        "latency_ms": obs.ai_request_latency_ms,
    }


def latest_observations(index: str | None = None, limit: int = 8) -> list:
    """Latest live-shadow observations for the UI panel (read-only)."""
    from marketdata.models import LiveAIObservation

    qs = LiveAIObservation.objects.all().order_by("-timestamp")
    if index:
        qs = qs.filter(index=index.upper())
    return [_observation_dict(o) for o in qs[: int(limit)]]


# ── Scheduled scan: deterministic event detection → observation ──────────────

_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")


def _rapid_move_events() -> list:
    """Reuse the canonical big-move watchdog history + threshold to detect
    rapid-move events between the 5-minute signal beats.  No new thresholds."""
    from django.core.cache import cache

    try:
        from marketdata.big_move_watchdog import _MOVE_THRESHOLD_PCT, _MIN_BASE_AGE, _WINDOW_SEC
    except Exception:
        _MOVE_THRESHOLD_PCT, _MIN_BASE_AGE, _WINDOW_SEC = 0.35, 480, 900

    events = []
    now = time.time()
    for index in _INDICES:
        try:
            from optionchain import data_cache

            dc = data_cache.get(index) or {}
            spot = float(dc.get("spot") or 0)
            if not spot:
                continue
            hist = [
                (t, s) for (t, s) in (cache.get(f"bmw:hist:{index}") or list())
                if now - t <= _WINDOW_SEC
            ]
            base = next(((t, s) for (t, s) in hist if now - t >= _MIN_BASE_AGE), None)
            if not base:
                continue
            move_pct = (spot - base[1]) / base[1] * 100
            if abs(move_pct) >= _MOVE_THRESHOLD_PCT:
                from marketdata.events import detect_rapid_move

                ev = detect_rapid_move(index, move_pct)
                if ev:
                    events.append(ev)
        except Exception as exc:
            logger.debug("live_ai_shadow: rapid-move scan %s failed: %s", index, exc)
    return events


def _signal_events() -> list:
    """Signal-validity events for each index's latest PENDING signal."""
    from accounts.models import TradeSignal

    events = []
    for index in _INDICES:
        try:
            sig = (
                TradeSignal.objects.filter(index=index, outcome="PENDING")
                .order_by("-generated_at")
                .first()
            )
            if sig is None:
                continue
            from marketdata.events import detect_signal_event

            ev = detect_signal_event(sig)
            events.append((ev, sig))
        except Exception as exc:
            logger.debug("live_ai_shadow: signal scan %s failed: %s", index, exc)
    return events


def _position_events() -> list:
    """Position-context events for each index with open positions."""
    from autotrade.models import AutoTrade

    events = []
    for index in _INDICES:
        try:
            if AutoTrade.objects.filter(index=index, status="OPEN").exists():
                from marketdata.events import make_event_id

                ev = {
                    "event_id": make_event_id(index, "POSITION_CONTEXT", timezone.now()),
                    "event_type": "POSITION_CONTEXT",
                    "index": index,
                    "trigger": "position_change",
                }
                events.append((ev, None))
        except Exception as exc:
            logger.debug("live_ai_shadow: position scan %s failed: %s", index, exc)
    return events


from celery import shared_task


@shared_task(name="marketdata.live_ai_shadow_scan", bind=True, max_retries=0)
def live_ai_shadow_scan(self):
    """Beat body: detect meaningful events, analyse ONE shadow observation each.

    Runs every minute during market hours.  No-ops when the feature is OFF or
    outside market hours.  Never raises; every failure is contained.
    """
    if not is_enabled():
        return "disabled"
    if not in_market_hours():
        return "closed"

    processed = []
    for ev in _rapid_move_events():
        obs = process_event(ev)
        if obs:
            processed.append(obs["event_type"])

    signal_side = 0
    for ev, sig in _signal_events():
        obs = process_event(ev, link_signal=sig)
        if obs:
            processed.append(obs["event_type"])
            signal_side += 1
        if signal_side >= 3:  # at most one pass per index per beat
            break

    for ev, position in _position_events():
        obs = process_event(ev, link_position=position)
        if obs:
            processed.append(obs["event_type"])
    return f"shadow: {' | '.join(processed) or 'no new events'}"


@shared_task(name="marketdata.live_ai_shadow_observe", bind=True, max_retries=0)
def live_ai_shadow_observe(self, event_type, index="NIFTY", event_id=None, **ctx):
    """Manual / integration entry point — analyse one event asynchronously."""
    if not is_enabled():
        return "disabled"
    from marketdata.events import make_event_id

    ev = {
        "event_type": str(event_type).upper(),
        "index": str(index).upper(),
        "event_id": event_id or make_event_id(str(index).upper(), str(event_type).upper(), timezone.now()),
        "trigger": "manual",
    }
    signal = linked = None
    if ctx.get("signal_id"):
        from accounts.models import TradeSignal

        signal = TradeSignal.objects.filter(pk=ctx["signal_id"]).first()
    if ctx.get("position_id"):
        from autotrade.models import AutoTrade

        linked = AutoTrade.objects.filter(pk=ctx["position_id"]).first()
    obs = process_event(ev, link_signal=signal, link_position=linked)
    return obs if obs else None
