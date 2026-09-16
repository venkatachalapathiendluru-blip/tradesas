"""
mbie.realtime_ai.contracts — Humanized Realtime AI insight contracts (Phase 7).

Defines the typed, JSON-serializable output of the realtime intelligence
plane: a human-readable market insight built from deterministic facts plus
AI interpretation, every line tagged as FACT / EVIDENCE / INTERPRETATION /
UNKNOWN so that machine facts are never conflated with model reasoning.

Safety contract (matches Phases 1-6):
  - Pure data structures — no imports of broker/execution/trading modules.
  - ``MarketState`` snapshot timestamps are carried verbatim (never invented).
  - ``NO_HIGH_QUALITY_SETUP`` is a *valid successful* output produced without
    any AI call when data quality is insufficient.
  - No BUY/SELL/HOLD guidance, no strikes/SL/targets/quantity anywhere here;
    ``setup_status`` is an evidence-readiness label, not a trading signal.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

# Canonical MarketState schema version this contract was built against. Pure
# metadata for consumers; it is not a trading rule.
MARKET_STATE_SCHEMA_VERSION = "1.0"

# Deterministic freshness values reused from mbie.schemas (plain string).
FRESHNESS_FRESH = "FRESH"
FRESHNESS_MISSING = "MISSING"

# Payload bounds — infra hygiene, not trading thresholds.
SECTION_MAX_ITEMS = 8
TEXT_MAX_LEN = 260


# ── Enums ────────────────────────────────────────────────────────────────────

class EvidenceKind(str, Enum):
    """Grounding tag carried by every insight line.

    FACT            — deterministic value from a named source.
    EVIDENCE        — a change/event proven from compared snapshots or DB rows.
    INTERPRETATION  — model/analyst reading, always derived from supplied evidence.
    UNKNOWN         — an explicit gap (missing/stale/invalid), never bluffed.
    """

    FACT = "FACT"
    EVIDENCE = "EVIDENCE"
    INTERPRETATION = "INTERPRETATION"
    UNKNOWN = "UNKNOWN"


class InsightStatus(str, Enum):
    """Machine-readable life-cycle of an insight payload."""

    READY = "READY"                      # full grounded insight (AI + facts)
    DEGRADED = "DEGRADED"                # deterministic facts retained, AI unavailable
    UNAVAILABLE = "UNAVAILABLE"          # cycle could not produce a payload
    NO_HIGH_QUALITY_SETUP = "NO_HIGH_QUALITY_SETUP"  # valid, no-LLM result
    WARMING = "WARMING"                  # no baseline snapshot yet
    UNCHANGED = "UNCHANGED"              # no material change → prior cache stays valid
    IN_PROGRESS = "IN_PROGRESS"          # concurrent generation already running


_VALID_SETUP = ("READY", "CAUTION", "NOT_READY", "INSUFFICIENT_DATA")
_VALID_CONFIDENCE = ("HIGH", "MEDIUM", "LOW", "VERY_LOW")


# ── Contracts ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class InsightItem:
    """A single humanized line with an explicit grounding kind."""

    text: str
    kind: str  # one of EvidenceKind values (str so JSON stays simple)

    def __post_init__(self) -> None:
        try:
            EvidenceKind(self.kind)
        except ValueError:
            raise ValueError(f"Unknown EvidenceKind: {self.kind!r}")
        object.__setattr__(self, "text", str(self.text)[:TEXT_MAX_LEN])


@dataclass(frozen=True)
class InsightMetadata:
    """Provenance/metadata for one insight generation."""

    index: str
    generated_at: str
    market_state_timestamp: str
    market_state_version: str = MARKET_STATE_SCHEMA_VERSION
    request_id: str = ""
    provider: str = ""
    model: str = ""
    evidence_provenance: List[str] = field(default_factory=list)
    trigger: Optional[Dict[str, Any]] = None


@dataclass
class HumanizedInsight:
    """Normalized humanized realtime insight (Phase 7 output contract)."""

    status: str                       # InsightStatus value
    index: str
    market_state_timestamp: str
    live: List[InsightItem] = field(default_factory=list)
    why: List[InsightItem] = field(default_factory=list)
    what_changed: List[InsightItem] = field(default_factory=list)
    historical: List[InsightItem] = field(default_factory=list)
    trap_context: List[InsightItem] = field(default_factory=list)
    contradictions: List[InsightItem] = field(default_factory=list)
    risk: List[InsightItem] = field(default_factory=list)
    setup_status: str = "INSUFFICIENT_DATA"
    confidence: str = "VERY_LOW"
    limitations: List[InsightItem] = field(default_factory=list)
    no_high_quality_setup: bool = False
    metadata: Optional[InsightMetadata] = None

    def __post_init__(self) -> None:
        self.status = InsightStatus(self.status).value
        self.setup_status = (
            self.setup_status
            if self.setup_status in _VALID_SETUP
            else "INSUFFICIENT_DATA"
        )
        self.confidence = (
            self.confidence
            if self.confidence in _VALID_CONFIDENCE
            else "VERY_LOW"
        )
        for attr in (
            "live", "why", "what_changed", "historical",
            "trap_context", "contradictions", "risk", "limitations",
        ):
            _bounded = getattr(self, attr)[:SECTION_MAX_ITEMS]
            setattr(self, attr, _bounded)

    # ── Serialization ────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "index": self.index,
            "market_state_timestamp": self.market_state_timestamp,
            "live": [_item_dict(i) for i in self.live],
            "why": [_item_dict(i) for i in self.why],
            "what_changed": [_item_dict(i) for i in self.what_changed],
            "historical": [_item_dict(i) for i in self.historical],
            "trap_context": [_item_dict(i) for i in self.trap_context],
            "contradictions": [_item_dict(i) for i in self.contradictions],
            "risk": [_item_dict(i) for i in self.risk],
            "setup_status": self.setup_status,
            "confidence": self.confidence,
            "limitations": [_item_dict(i) for i in self.limitations],
            "no_high_quality_setup": self.no_high_quality_setup,
            "metadata": asdict(self.metadata) if self.metadata else None,
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, default=str)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "HumanizedInsight":
        """Reconstruct from a dict, dropping anything that fails validation."""
        md = data.get("metadata") or {}
        meta = InsightMetadata(
            index=md.get("index", data.get("index", "")),
            generated_at=md.get("generated_at", ""),
            market_state_timestamp=md.get(
                "market_state_timestamp", data.get("market_state_timestamp", "")
            ),
            market_state_version=md.get("market_state_version", MARKET_STATE_SCHEMA_VERSION),
            request_id=md.get("request_id", ""),
            provider=md.get("provider", ""),
            model=md.get("model", ""),
            evidence_provenance=list(md.get("evidence_provenance") or []),
            trigger=md.get("trigger"),
        )
        return cls(
            status=data.get("status", InsightStatus.UNAVAILABLE.value),
            index=data.get("index", md.get("index", "")),
            market_state_timestamp=data.get(
                "market_state_timestamp", meta.market_state_timestamp
            ),
            live=_item_list(data.get("live")),
            why=_item_list(data.get("why")),
            what_changed=_item_list(data.get("what_changed")),
            historical=_item_list(data.get("historical")),
            trap_context=_item_list(data.get("trap_context")),
            contradictions=_item_list(data.get("contradictions")),
            risk=_item_list(data.get("risk")),
            setup_status=data.get("setup_status", "INSUFFICIENT_DATA"),
            confidence=data.get("confidence", "VERY_LOW"),
            limitations=_item_list(data.get("limitations")),
            no_high_quality_setup=bool(data.get("no_high_quality_setup", False)),
            metadata=meta,
        )


def _item_dict(item: InsightItem) -> Dict[str, str]:
    if isinstance(item, dict):
        return {"text": str(item.get("text", "")), "kind": str(item.get("kind", EvidenceKind.UNKNOWN.value))}
    return {"text": item.text, "kind": item.kind}


def _item_list(raw: Any) -> List[InsightItem]:
    out = []
    for entry in (raw or [])[:SECTION_MAX_ITEMS]:
        try:
            if isinstance(entry, InsightItem):
                out.append(entry)
            elif isinstance(entry, dict):
                out.append(InsightItem(text=str(entry.get("text", "")), kind=str(entry.get("kind", EvidenceKind.UNKNOWN.value))))
            else:
                out.append(InsightItem(text=str(entry), kind=EvidenceKind.UNKNOWN.value))
        except ValueError:
            continue
    return out


def item(text: str, kind: str = EvidenceKind.INTERPRETATION.value) -> InsightItem:
    """Safe factory that never raises on an invalid kind."""
    try:
        return InsightItem(text=text, kind=kind)
    except ValueError:
        return InsightItem(text=text, kind=EvidenceKind.UNKNOWN.value)