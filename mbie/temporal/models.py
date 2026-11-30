"""
mbie.temporal.models — Temporal data structures for MarketState comparison

Defines compact representations for temporal context that reference
existing MarketState snapshots without unnecessary duplication.
All structures are read-only and deterministic.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, List, Dict, Any
import json

from mbie.schemas import MarketState, FieldMeta, _serialize


@dataclass(frozen=True)
class TemporalReference:
    """Reference to a MarketState snapshot without duplicating data."""
    index: str
    timestamp: str  # ISO format timestamp
    trading_date: str

    # Optional reference to actual MarketState (may be None for historical lookups)
    # When None, the snapshot must be reconstructed from storage
    _state_ref: Optional[MarketState] = field(default=None, compare=False)

    def get_state(self) -> Optional[MarketState]:
        """Get the referenced MarketState if available."""
        return self._state_ref

    def to_dict(self) -> dict:
        """Serialize to dict (does not include actual state data)."""
        return {
            "index": self.index,
            "timestamp": self.timestamp,
            "trading_date": self.trading_date,
            "has_state": self._state_ref is not None
        }


@dataclass(frozen=True)
class StateDelta:
    """Represents a change in a specific field between two snapshots."""
    domain: str  # e.g., "price", "market_structure", "orderflow"
    field: str   # e.g., "ltp", "cvd_net", "structure_type"
    previous: Any
    current: Any
    delta: Optional[float] = None  # For numeric fields
    direction: Optional[str] = None  # "UP", "DOWN", "SAME" for numeric fields
    change_type: str = "VALUE_CHANGE"  # VALUE_CHANGE, MISSING_TO_PRESENT, etc.

    def to_dict(self) -> dict:
        result = {
            "domain": self.domain,
            "field": self.field,
            "previous": _serialize(self.previous),
            "current": _serialize(self.current),
            "change_type": self.change_type
        }
        if self.delta is not None:
            result["delta"] = self.delta
        if self.direction is not None:
            result["direction"] = self.direction
        return result


@dataclass(frozen=True)
class TemporalContext:
    """
    Compact temporal context representation.
    References snapshots and contains computed deltas/events.
    Does not duplicate large MarketState data unnecessarily.
    """
    current: TemporalReference
    previous: Optional[TemporalReference] = None
    snapshots: List[TemporalReference] = field(default_factory=list)

    # Computed temporal aspects
    state_deltas: List[StateDelta] = field(default_factory=list)
    temporal_events: List[str] = field(default_factory=list)  # Reuses existing event types
    active_episodes: List[str] = field(default_factory=list)  # Episode identifiers
    material_changes: List[StateDelta] = field(default_factory=list)  # Subset of state_deltas

    def to_dict(self) -> dict:
        """Serialize to dict for API/JSON consumption."""
        return {
            "current": self.current.to_dict(),
            "previous": self.previous.to_dict() if self.previous else None,
            "snapshots": [s.to_dict() for s in self.snapshots],
            "state_deltas": [d.to_dict() for d in self.state_deltas],
            "temporal_events": self.temporal_events,
            "active_episodes": self.active_episodes,
            "material_changes": [d.to_dict() for d in self.material_changes]
        }

    def to_json(self, indent: int = 2) -> str:
        """Serialize to JSON string."""
        return json.dumps(self.to_dict(), indent=indent, default=str)


@dataclass(frozen=True)
class MaterialChangeAssessment:
    """Result of material change detection - does NOT suggest trading action."""
    is_material: bool
    change_type: str  # "MATERIAL", "INFORMATIONAL", "NO_CHANGE", "INSUFFICIENT_DATA"
    triggering_deltas: List[StateDelta] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "is_material": self.is_material,
            "change_type": self.change_type,
            "triggering_deltas": [d.to_dict() for d in self.triggering_deltas],
            "reason": self.reason
        }


@dataclass(frozen=True)
class TemporalEvent:
    """Represents a detected temporal event reusing existing terminology."""
    event_type: str  # Reuses: HH, HL, LH, LL, BOS, CHOCH, liquidity_sweep, displacement, etc.
    timestamp: str
    index: str
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "index": self.index,
            "details": _serialize(self.details)
        }


@dataclass(frozen=True)
class Episode:
    """Represents a sequence of market states/events as an episode."""
    episode_id: str
    index: str
    start_time: str  # ISO timestamp
    end_time: Optional[str] = None  # ISO timestamp if known
    events: List[TemporalEvent] = field(default_factory=list)
    snapshots: List[TemporalReference] = field(default_factory=list)
    outcome: Optional[str] = None  # Only if deterministically known from existing data
    source_provenance: str = ""  # Which service/domain identified this episode

    def to_dict(self) -> dict:
        return {
            "episode_id": self.episode_id,
            "index": self.index,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "events": [e.to_dict() for e in self.events],
            "snapshots": [s.to_dict() for s in self.snapshots],
            "outcome": self.outcome,
            "source_provenance": self.source_provenance
        }
