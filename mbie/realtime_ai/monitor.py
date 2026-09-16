"""
mbie.realtime_ai.monitor — realtime intelligence sweep (Phase 7).

One decision per cycle, driven ONLY by the canonical Phase 2 material-change
assessment. The cycle:

  1. builds / snapshots the canonical MarketState (AI-free),
  2. persists it to historical memory (existing Phase 3 model),
  3. compares with the previous persisted state,
  4. if no material change           → UNCHANGED (previous insight stays valid),
  5. if data quality is MISSING      → valid NO_HIGH_QUALITY_SETUP (no LLM),
  6. if duplicate/coalesced trigger  → skip,
  7. otherwise                       → generate via the ONLY AI path
     (mbie.langgraph_orchestration.request_market_intelligence) and normalize
     to the HumanizedInsight contract for storage.

Guarantees:
  - ``run_insight_cycle`` NEVER raises; every failure path returns a
    well-formed, machine-readable status.
  - AI is never called more than once per material change signature per
    cooldown window, and never at all for INFORMATIONAL/NO_CHANGE transitions.
  - A failed/unavailable AI never touches the fast market-data plane.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from mbie.models import HistoricalMarketState
from mbie.schemas import MarketState
from mbie.services import persist_market_state
from mbie.state import snapshot as build_snapshot

from mbie.realtime_ai import storage
from mbie.realtime_ai.contracts import (
    EvidenceKind,
    HumanizedInsight,
    InsightItem,
    InsightMetadata,
    InsightStatus,
    item as pit_item,
)
from mbie.realtime_ai.trigger import (
    evaluate_transition,
    is_no_high_quality_state,
    should_trigger,
    trigger_metadata,
    trigger_signature,
)

# Supported indices (same source of truth as mbie.state).
SUPPORTED_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")

# Generation lock / dedup timing — infra hygiene, not trading thresholds.
GENERATION_LOCK_TTL_SECONDS = 60
DEDUP_COOLDOWN_SECONDS = 300

# Immutable degraded note surfaced by the UI (requirement wording).
AI_UNAVAILABLE_MSG = "AI analysis temporarily unavailable. Live market data remains active."

_MISSING = "MISSING"
_STALE = "STALE"
_FRESH = "FRESH"


# ── Cycle entry point ────────────────────────────────────────────────────────

def run_insight_cycle(index: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Run one full realtime-insight cycle for ``index``; never raises.

    Returns a JSON-serializable dict — either a stored HumanizedInsight or a
    short status payload (UNCHANGED / IN_PROGRESS / WARMING / UNAVAILABLE).
    """
    idx = index.strip().upper() if isinstance(index, str) else index
    try:
        if idx not in SUPPORTED_INDICES:
            return {"status": InsightStatus.UNAVAILABLE.value, "index": idx, "errors": ["unsupported index"]}

        current = build_snapshot(idx, now=now)
        _safe_persist(idx, current)

        previous = _previous_state(idx, current)
        if previous is None:
            return _store_warm(idx, current, now=now)

        deltas, events, assessment = evaluate_transition(previous, current)

        if not assessment.is_material:
            return {"status": InsightStatus.UNCHANGED.value, "index": idx}

        if is_no_high_quality_state(current):
            return _store_no_quality(idx, current, assessment, now=now)

        record_start = time.time()
        if not should_trigger(assessment, storage.read_last_trigger(idx), record_start):
            existing = storage.read_insight(idx)
            if existing:
                return {"status": InsightStatus.UNCHANGED.value, "index": idx}
            return {"status": InsightStatus.UNCHANGED.value, "index": idx, "reason": "deduped"}

        token = uuid.uuid4().hex
        if not storage.acquire_lock(idx, token):
            existing = storage.read_insight(idx)
            if existing:
                return existing
            return {"status": InsightStatus.IN_PROGRESS.value, "index": idx}

        try:
            result = _generate_and_store(idx, current, assessment, deltas, events, now=now, token=token)
        finally:
            storage.release_lock(idx, token)
        return result
    except Exception as exc:  # never propagate into the beat loop
        return {
            "status": InsightStatus.UNAVAILABLE.value,
            "index": idx,
            "errors": [f"{type(exc).__name__}: {exc}"],
        }


# ── Steps ────────────────────────────────────────────────────────────────────

def _safe_persist(idx: str, current: MarketState) -> None:
    try:
        persist_market_state(current, skip_if_exists=True)
    except Exception:
        # Persistence is best-effort; a durable baseline failure must not stop
        # snapshotting/assessing this cycle.
        pass


def _previous_state(idx: str, current: MarketState) -> Optional[MarketState]:
    """Second-latest persisted snapshot (latest == the one just stored)."""
    try:
        rows = list(HistoricalMarketState.get_latest_n(idx, n=2))
    except Exception:
        return None
    if len(rows) < 2:
        return None
    try:
        return rows[1].get_market_state()
    except Exception:
        return None


def _store_warm(idx: str, current: MarketState, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """No baseline yet → WARMING insight (deterministic facts, no AI)."""
    ts = _ts(current)
    payload = _empty_payload(idx, ts, InsightStatus.WARMING.value, now=now)
    payload["live"] = _live_facts(current)
    payload["limitations"].append(
        pit_item("No previous baseline snapshot yet; insight will generate on the next material change.", EvidenceKind.UNKNOWN.value)
    )
    result = HumanizedInsight.from_dict(payload)
    _write_via_humanized(idx, result)
    return result.to_dict()


def _store_no_quality(idx: str, current: MarketState, assessment, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Data quality MISSING → valid NO_HIGH_QUALITY_SETUP (no LLM call)."""
    ts = _ts(current)
    payload = _empty_payload(idx, ts, InsightStatus.NO_HIGH_QUALITY_SETUP.value, now=now)
    payload["no_high_quality_setup"] = True
    payload["limitations"].append(
        pit_item("Data quality insufficient — no high-quality setup can be read from the snapshot.", EvidenceKind.UNKNOWN.value)
    )
    payload["setup_status"] = "INSUFFICIENT_DATA"
    payload["metadata"]["trigger"] = trigger_metadata(assessment)
    result = HumanizedInsight.from_dict(payload)
    _write_via_humanized(idx, result)
    return result.to_dict()


def _generate_and_store(
    idx: str,
    current: MarketState,
    assessment,
    deltas,
    events,
    *,
    now: Optional[datetime],
    token: str,
) -> Dict[str, Any]:
    request_id = uuid.uuid4().hex
    ts = _ts(current)

    graph_out: Dict[str, Any] = {}
    try:
        from mbie.langgraph_orchestration.consumer import request_market_intelligence
        graph_out = request_market_intelligence(
            idx,
            request_id,
            timestamp=ts,
            market_state=current,
            build_state_if_missing=False,
            now=now,
        )
    except Exception as exc:
        graph_out = {"errors": [f"{type(exc).__name__}: {exc}"], "ai_response": None}

    storage.write_last_trigger(
        idx,
        {"signature": trigger_signature(assessment), "at": time.time(), "request_id": request_id},
    )

    # Older insight must never clobber a newer one after a race.
    existing = storage.read_insight(idx)
    if existing and existing.get("market_state_timestamp", "") > ts:
        return existing

    normalized = build_insight(
        idx, current, graph_out, assessment, deltas, events, request_id, now=now
    )
    _write_via_humanized(idx, normalized)
    return normalized.to_dict()


def _write_via_humanized(idx: str, insight: HumanizedInsight) -> None:
    storage.write_insight(idx, insight.to_dict())


# ── Normalization ────────────────────────────────────────────────────────────

def build_insight(
    idx: str,
    current: MarketState,
    graph_out: Dict[str, Any],
    assessment,
    deltas: List[Any],
    events: List[Any],
    request_id: str,
    *,
    now: Optional[datetime] = None,
) -> HumanizedInsight:
    """Normalize a LangGraph output (or its absence) to the contract."""
    ts = _ts(current)
    ai = graph_out.get("ai_response") or {}
    provider = str(ai.get("provider", "")) if isinstance(ai, dict) else ""
    model = str(ai.get("model", "")) if isinstance(ai, dict) else ""

    structured = (
        graph_out.get("structured_response")
        if graph_out.get("response_validation_passed")
        else None
    )
    if not isinstance(structured, dict):
        return _degraded_insight(idx, current, graph_out, request_id, ts, provider, model, assessment)

    provenance = _evidence_provenance(current, graph_out, bool(events) or bool(deltas))

    payload = _empty_payload(idx, ts, InsightStatus.READY.value)
    payload["metadata"].update(
        {
            "request_id": request_id,
            "provider": provider,
            "model": model,
            "evidence_provenance": provenance,
            "trigger": trigger_metadata(assessment),
        }
    )
    payload["live"] = _live_facts(current)
    payload["setup_status"] = str(structured.get("setup_status", "INSUFFICIENT_DATA"))
    payload["confidence"] = str(structured.get("confidence", "VERY_LOW"))

    headline = _s(structured.get("headline"))
    state_desc = _s(structured.get("state"))
    if headline:
        payload["why"].append(pit_item(headline, EvidenceKind.INTERPRETATION.value))
    if state_desc:
        payload["why"].append(pit_item(state_desc, EvidenceKind.INTERPRETATION.value))
    for line in _strings(structured.get("why_it_matters")):
        payload["why"].append(pit_item(line, EvidenceKind.INTERPRETATION.value))

    for d in deltas:
        payload["what_changed"].append(
            pit_item(f"{d.domain}.{d.field}: {d.previous} → {d.current}", EvidenceKind.EVIDENCE.value)
        )
    for e in events:
        payload["what_changed"].append(pit_item(str(e), EvidenceKind.EVIDENCE.value))
    for line in _strings(structured.get("what_changed")):
        payload["what_changed"].append(pit_item(line, EvidenceKind.INTERPRETATION.value))

    hist = graph_out.get("historical_evidence") or []
    if isinstance(hist, list) and hist:
        payload["historical"].append(
            pit_item(f"{len(hist)} historical snapshot(s) assessed from memory.", EvidenceKind.FACT.value)
        )
    for line in _strings(structured.get("historical_context")):
        payload["historical"].append(pit_item(line, EvidenceKind.INTERPRETATION.value))

    traps = graph_out.get("trap_evidence") or []
    if isinstance(traps, list) and traps:
        payload["trap_context"].append(
            pit_item(f"{len(traps)} active trap / smart-money episode(s).", EvidenceKind.FACT.value)
        )
    for line in _strings(structured.get("trap_context")):
        payload["trap_context"].append(pit_item(line, EvidenceKind.INTERPRETATION.value))

    for c in graph_out.get("contradictions") or []:
        payload["contradictions"].append(pit_item(str(c), EvidenceKind.FACT.value))
    for line in _strings(structured.get("contradictions")):
        payload["contradictions"].append(pit_item(line, EvidenceKind.INTERPRETATION.value))

    payload["risk"] = _risk_facts(current)
    for line in _strings(structured.get("risk_context")):
        payload["risk"].append(pit_item(line, EvidenceKind.INTERPRETATION.value))

    payload["limitations"] = _limitation_facts(current)
    for line in _strings(structured.get("limitations")):
        payload["limitations"].append(pit_item(line, EvidenceKind.INTERPRETATION.value))

    return HumanizedInsight.from_dict(payload)


def _degraded_insight(
    idx: str,
    current: MarketState,
    graph_out: Dict[str, Any],
    request_id: str,
    ts: str,
    provider: str,
    model: str,
    assessment,
) -> HumanizedInsight:
    payload = _empty_payload(idx, ts, InsightStatus.DEGRADED.value)
    payload["metadata"].update(
        {
            "request_id": request_id,
            "provider": provider,
            "model": model,
            "evidence_provenance": _evidence_provenance(current, graph_out, True),
            "trigger": trigger_metadata(assessment),
        }
    )
    payload["live"] = _live_facts(current)
    payload["risk"] = _risk_facts(current)
    payload["limitations"].append(pit_item(AI_UNAVAILABLE_MSG, EvidenceKind.UNKNOWN.value))
    for err in graph_out.get("errors") or []:
        payload["limitations"].append(pit_item(f"reason: {err}", EvidenceKind.UNKNOWN.value))
    payload["setup_status"] = "INSUFFICIENT_DATA"
    return HumanizedInsight.from_dict(payload)


# ── Deterministic facts (never invented) ─────────────────────────────────────

def _live_facts(current: MarketState) -> List[InsightItem]:
    facts: List[InsightItem] = []
    price = _safe_domain(current, "price")
    if price is not None:
        ltp = _fm(price, "ltp")
        chg = _fm(price, "change_pct")
        if ltp is not None:
            facts.append(pit_item(f"{current.identity.index} spot {ltp.value}", EvidenceKind.FACT.value))
        if chg is not None:
            facts.append(pit_item(f"Change {chg.value}%", EvidenceKind.FACT.value))
        else:
            facts.append(pit_item("Spot change unavailable.", EvidenceKind.UNKNOWN.value))
    else:
        facts.append(pit_item("Price data unavailable.", EvidenceKind.UNKNOWN.value))

    options = _safe_domain(current, "options")
    if options is not None:
        pcr = _fm(options, "pcr")
        max_pain = _fm(options, "max_pain")
        if pcr is not None:
            facts.append(pit_item(f"PCR {pcr.value}", EvidenceKind.FACT.value))
        if max_pain is not None:
            facts.append(pit_item(f"Max Pain {max_pain.value}", EvidenceKind.FACT.value))
    else:
        facts.append(pit_item("Options data unavailable.", EvidenceKind.UNKNOWN.value))

    struct = _safe_domain(current, "market_structure")
    if struct is not None:
        st = _fm(struct, "structure_type")
        if st is not None:
            facts.append(pit_item(f"Market structure {st.value}", EvidenceKind.FACT.value))
    return facts


def _risk_facts(current: MarketState) -> List[InsightItem]:
    risk: List[InsightItem] = []
    dq = getattr(current, "data_quality", None)
    if dq is not None:
        freshness = getattr(dq, "overall_freshness", None)
        grade = getattr(dq, "quality_grade", None)
        if freshness and freshness != _FRESH:
            risk.append(
                pit_item(f"Data quality {freshness} — reliability degraded.", EvidenceKind.UNKNOWN.value)
            )
        if grade is not None:
            risk.append(pit_item(f"Snapshot quality grade {grade}.", EvidenceKind.FACT.value))
    options = _safe_domain(current, "options")
    if options is not None and _fm(options, "pcr") is None:
        risk.append(pit_item("PCR missing — source unavailable.", EvidenceKind.UNKNOWN.value))
    return risk


def _limitation_facts(current: MarketState) -> List[InsightItem]:
    limit: List[InsightItem] = []
    dq = getattr(current, "data_quality", None)
    if dq is not None:
        freshness = getattr(dq, "overall_freshness", None)
        if freshness and freshness in (_STALE, _MISSING):
            limit.append(pit_item(f"Source freshness is {freshness}.", EvidenceKind.UNKNOWN.value))
    return limit


def _evidence_provenance(current: MarketState, graph_out: Dict[str, Any], temporal: bool) -> List[str]:
    sources: List[str] = []
    for domain in (
        "identity", "price", "market_structure", "vwap_profile", "options",
        "orderflow", "traps", "institutional", "signal_context",
    ):
        if _safe_domain(current, domain) is not None:
            sources.append(domain)
    if temporal:
        sources.append("temporal")
    if graph_out.get("historical_evidence"):
        sources.append("historical_memory")
    if graph_out.get("trap_evidence"):
        sources.append("trap_intelligence")
    if graph_out.get("knowledge_evidence"):
        sources.append("knowledge")
    return sources


# ── Tiny helpers ─────────────────────────────────────────────────────────────

def _ts(current: MarketState) -> str:
    return str(getattr(current.identity, "timestamp", ""))


def _fm(obj: Any, field: str) -> Any:
    """Return the FieldMeta for ``field`` when it carries a present value."""
    meta = getattr(obj, field, None)
    if meta is None:
        return None
    if getattr(meta, "value", None) is None:
        return None
    return meta


def _safe_domain(current: MarketState, name: str) -> Optional[Any]:
    return getattr(current, name, None)


def _s(value: Any) -> str:
    return str(value)[:260].strip() if value else ""


def _strings(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(v)[:260].strip() for v in value if str(v).strip()]


def _empty_payload(idx: str, ts: str, status: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    generated_at = (
        now.astimezone().isoformat(timespec="seconds")
        if now is not None
        else datetime.now().astimezone().isoformat(timespec="seconds")
    )
    return {
        "status": status,
        "index": idx,
        "market_state_timestamp": ts,
        "live": [],
        "why": [],
        "what_changed": [],
        "historical": [],
        "trap_context": [],
        "contradictions": [],
        "risk": [],
        "setup_status": "INSUFFICIENT_DATA",
        "confidence": "VERY_LOW",
        "limitations": [],
        "no_high_quality_setup": False,
        "metadata": {
            "index": idx,
            "generated_at": generated_at,
            "market_state_timestamp": ts,
            "market_state_version": "1.0",
            "request_id": "",
            "provider": "",
            "model": "",
            "evidence_provenance": [],
            "trigger": None,
        },
    }


def realtime_ai_sweep(*, now: Optional[datetime] = None) -> Dict[str, str]:
    """Run a cycle for every supported index (task body for Celery/beat).

    Market-hours gating is the caller's responsibility; this stays a pure,
    testable function.
    """
    results: Dict[str, str] = {}
    for idx in SUPPORTED_INDICES:
        out = run_insight_cycle(idx, now=now)
        results[idx] = str(out.get("status", InsightStatus.UNAVAILABLE.value))
    return results