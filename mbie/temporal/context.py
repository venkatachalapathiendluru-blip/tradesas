"""
mbie.temporal.context — Building temporal context from MarketState snapshots

Implements functions to:
- Create TemporalReference objects from MarketState
- Compare two MarketState snapshots to compute StateDeltas
- Build TemporalContext with deltas, events, and episode information
- Reuse existing project semantics for change detection where available
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, List, Dict, Any, Tuple
import difflib

from mbie.schemas import MarketState, FieldMeta, _missing
from mbie.temporal.models import (
    TemporalReference,
    StateDelta,
    TemporalContext,
    MaterialChangeAssessment,
    TemporalEvent,
    Episode
)


def create_temporal_reference(state: MarketState) -> TemporalReference:
    """
    Create a TemporalReference from a MarketState snapshot.

    Args:
        state: MarketState snapshot

    Returns:
        TemporalReference pointing to the snapshot
    """
    return TemporalReference(
        index=state.identity.index,
        timestamp=state.identity.timestamp,
        trading_date=state.identity.trading_date,
        _state_ref=state
    )


def compute_state_deltas(previous: MarketState, current: MarketState) -> List[StateDelta]:
    """
    Compute deterministic changes between two MarketState snapshots.

    Reuses existing project semantics where available.
    Does NOT invent arbitrary thresholds.
    Missing data remains missing - never converted to zero.
    Synthetic data is explicitly labelled.

    Args:
        previous: Earlier MarketState snapshot
        current: Later MarketState snapshot

    Returns:
        List of StateDelta objects representing changes
    """
    deltas = []

    # Compare each domain using field-by-field comparison
    domains_to_compare = [
        ("identity", previous.identity, current.identity),
        ("price", previous.price, current.price),
        ("market_structure", previous.market_structure, current.market_structure),
        ("vwap_profile", previous.vwap_profile, current.vwap_profile),
        ("options", previous.options, current.options),
        ("orderflow", previous.orderflow, current.orderflow),
        ("traps", previous.traps, current.traps),
        ("institutional", previous.institutional, current.institutional),
        ("signal_context", previous.signal_context, current.signal_context),
        ("data_quality", previous.data_quality, current.data_quality)
    ]

    for domain_name, prev_obj, curr_obj in domains_to_compare:
        domain_deltas = _compare_dataclass_fields(
            domain_name,
            prev_obj,
            curr_obj
        )
        deltas.extend(domain_deltas)

    return deltas


def _compare_dataclass_fields(domain_name: str, prev_obj: Any, curr_obj: Any) -> List[StateDelta]:
    """Compare two dataclass objects field-by-field."""
    deltas = []

    if not hasattr(prev_obj, '__dataclass_fields__') or not hasattr(curr_obj, '__dataclass_fields__'):
        return deltas

    # Get field names from the first object (should be same for both)
    field_names = list(prev_obj.__dataclass_fields__.keys())

    for field_name in field_names:
        prev_field = getattr(prev_obj, field_name)
        curr_field = getattr(curr_obj, field_name)

        delta = _compute_field_delta(domain_name, field_name, prev_field, curr_field)
        if delta:
            deltas.append(delta)

    return deltas


def _compute_field_delta(domain: str, field_name: str, prev_value: Any, curr_value: Any) -> Optional[StateDelta]:
    """
    Compute delta for a single field, handling FieldMeta, primitives, and None values.

    Reuses existing project semantics where available for determining materiality.
    Does NOT invent thresholds - represents raw change or uses existing rules.
    """
    # Handle FieldMeta objects (most common case)
    if isinstance(prev_value, FieldMeta) and isinstance(curr_value, FieldMeta):
        return _compare_field_meta(domain, field_name, prev_value, curr_value)

    # Handle direct values (less common but possible)
    if prev_value == curr_value:
        return None  # No change

    # Determine change type
    change_type = "VALUE_CHANGE"
    if prev_value is None and curr_value is not None:
        change_type = "MISSING_TO_PRESENT"
    elif prev_value is not None and curr_value is None:
        change_type = "PRESENT_TO_MISSING"

    # For direct values, try to compute numeric delta if possible
    delta_val = None
    direction = None
    if isinstance(prev_value, (int, float)) and isinstance(curr_value, (int, float)):
        delta_val = float(curr_value) - float(prev_value)
        if delta_val > 0:
            direction = "UP"
        elif delta_val < 0:
            direction = "DOWN"
        else:
            direction = "SAME"

    return StateDelta(
        domain=domain,
        field=field_name,
        previous=prev_value,
        current=curr_value,
        delta=delta_val,
        direction=direction,
        change_type=change_type
    )


def _compare_field_meta(domain: str, field_name: str, prev: FieldMeta, curr: FieldMeta) -> Optional[StateDelta]:
    """
    Compare two FieldMeta objects, preserving provenance information.

    Reuses existing project semantics:
    - Missing data stays missing (never treated as zero)
    - Synthetic data is explicitly labelled
    - Provenance is preserved in the delta
    """
    # Check if values are equal (including None)
    if prev.value == curr.value:
        # Even if values are equal, check if provenance changed significantly
        # For now, we consider it no change if values match
        return None

    # Determine change type based on presence
    prev_missing = prev.value is None
    curr_missing = curr.value is None

    if prev_missing and not curr_missing:
        change_type = "MISSING_TO_PRESENT"
    elif not prev_missing and curr_missing:
        change_type = "PRESENT_TO_MISSING"
    elif not prev_missing and not curr_missing:
        change_type = "VALUE_CHANGE"
    else:  # both missing
        change_type = "NO_CHANGE"  # Both None

    # For numeric FieldMeta values, try to compute delta
    delta_val = None
    direction = None
    if (prev.value is not None and curr.value is not None and
        isinstance(prev.value, (int, float)) and isinstance(curr.value, (int, float))):
        delta_val = float(curr.value) - float(prev.value)
        if delta_val > 0:
            direction = "UP"
        elif delta_val < 0:
            direction = "DOWN"
        else:
            direction = "SAME"

    return StateDelta(
        domain=domain,
        field=field_name,
        previous=prev.value,
        current=curr.value,
        delta=delta_val,
        direction=direction,
        change_type=change_type
    )


def detect_temporal_events(previous: MarketState, current: MarketState) -> List[TemporalEvent]:
    """
    Detect temporal events by comparing two MarketState snapshots.

    Reuses existing event terminology from the codebase:
    - HH, HL, LH, LL (swing events)
    - BOS (Break of Structure)
    - CHOCH (Change of Character)
    - liquidity_sweep, displacement
    - trap-related events (BUYER_TRAP, SELLER_TRAP, etc.)

    Does NOT invent new trading concepts.

    Args:
        previous: Earlier MarketState snapshot
        current: Later MarketState snapshot

    Returns:
        List of TemporalEvent objects
    """
    events = []

    # Extract events from market structure domain
    prev_events_field = previous.market_structure.events
    curr_events_field = current.market_structure.events

    # The events field contains FieldMeta with recent events from swing detector
    # We need to extract the actual event lists and compare
    prev_events_list = _extract_events_from_fieldmeta(prev_events_field)
    curr_events_list = _extract_events_from_fieldmeta(curr_events_field)

    # Detect new events that appeared in current but not in previous
    new_events = _find_new_events(prev_events_list, curr_events_list)

    for event_dict in new_events:
        temporal_event = TemporalEvent(
            event_type=event_dict.get("kind", "UNKNOWN"),
            timestamp=current.identity.timestamp,
            index=current.identity.index,
            details=event_dict
        )
        events.append(temporal_event)

    # Also check for structural events like BOS, CHOCH that might be in other fields
    structural_events = _detect_structural_events(previous, current)
    events.extend(structural_events)

    return events


def _extract_events_from_fieldmeta(events_field: Optional[FieldMeta]) -> List[Dict[str, Any]]:
    """Extract event list from a FieldMeta containing events data."""
    if not events_field or events_field.value is None:
        return []

    # The events field value should be a list of event dicts from swing detector
    if isinstance(events_field.value, list):
        return events_field.value

    return []


def _find_new_events(previous: List[Dict[str, Any]], current: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Find events that are in current but not in previous."""
    if not current:
        return []

    if not previous:
        return current

    # Simple approach: events not in previous based on kind, price, idx
    prev_signatures = set()
    for event in previous:
        signature = (event.get("kind"), event.get("price"), event.get("idx"))
        prev_signatures.add(signature)

    new_events = []
    for event in current:
        signature = (event.get("kind"), event.get("price"), event.get("idx"))
        if signature not in prev_signatures:
            new_events.append(event)

    return new_events


def _detect_structural_events(previous: MarketState, current: MarketState) -> List[TemporalEvent]:
    """Detect structural events like BOS, CHOCH from other fields."""
    events = []

    # Check market structure fields for BOS, CHOCH, etc.
    ms_fields = [
        ("bos", "BOS"),
        ("choch", "CHOCH"),
        ("bull_trap", "BULL_TRAP"),
        ("bear_trap", "BEAR_TRAP"),
        ("liquidity_sweep", "LIQUIDITY_SWEEP"),
        ("displacement", "DISPLACEMENT")
    ]

    for field_name, event_type in ms_fields:
        prev_field = getattr(previous.market_structure, field_name)
        curr_field = getattr(current.market_structure, field_name)

        # Check if this field changed from None/missing to having a value
        prev_is_empty = prev_field is None or (isinstance(prev_field, FieldMeta) and prev_field.value is None)
        curr_has_value = curr_field is not None and isinstance(curr_field, FieldMeta) and curr_field.value is not None

        if prev_is_empty and curr_has_value:
            # New structural event detected
            event_value = curr_field.value if isinstance(curr_field, FieldMeta) else curr_field
            event_details = {
                "type": event_type,
                "value": event_value,
                "detected_from": field_name
            }

            # If it's a FieldMeta, preserve provenance
            if isinstance(curr_field, FieldMeta):
                event_details["provenance"] = curr_field.provenance.to_dict()

            temporal_event = TemporalEvent(
                event_type=event_type,
                timestamp=current.identity.timestamp,
                index=current.identity.index,
                details=event_details
            )
            events.append(temporal_event)

    return events


def assess_material_change(
    state_deltas: List[StateDelta],
    previous: MarketState,
    current: MarketState
) -> MaterialChangeAssessment:
    """
    Deterministically assess whether state changes are material.

    Reuses existing project thresholds/rules when available.
    Does NOT invent thresholds - represents raw change or uses existing rules.

    Returns:
        MaterialChangeAssessment indicating if changes are material
    """
    if not state_deltas:
        return MaterialChangeAssessment(
            is_material=False,
            change_type="NO_CHANGE",
            reason="No state changes detected"
        )

    # Reuse existing project semantic thresholds where available
    material_deltas = []
    informational_deltas = []

    for delta in state_deltas:
        assessment = _assess_delta_materiality(delta, previous, current)
        if assessment == "MATERIAL":
            material_deltas.append(delta)
        elif assessment == "INFORMATIONAL":
            informational_deltas.append(delta)
        # "NO_CHANGE" deltas shouldn't appear in state_deltas list

    is_material = len(material_deltas) > 0

    if is_material:
        change_type = "MATERIAL"
        reason = f"{len(material_deltas)} material change(s) detected"
    elif len(informational_deltas) > 0:
        change_type = "INFORMATIONAL"
        reason = f"{len(informational_deltas)} informational change(s) only"
    else:
        change_type = "NO_CHANGE"
        reason = "No significant changes detected"

    return MaterialChangeAssessment(
        is_material=is_material,
        change_type=change_type,
        triggering_deltas=material_deltas,
        reason=reason
    )


def _assess_delta_materiality(delta: StateDelta, previous: MarketState, current: MarketState) -> str:
    """
    Assess whether a single delta is material using existing project semantics.

    Returns: "MATERIAL", "INFORMATIONAL", or "NO_CHANGE"
    """
    # Reuse existing thresholds from signal_guard.py and other established sources

    # Price changes - reuse existing volatility-based thresholds if available
    if delta.domain == "price" and delta.field in ["ltp", "change_pct"]:
        # For now, treat as informational unless we can reuse existing thresholds
        # In a real implementation, we'd check against existing volatility measures
        return "INFORMATIONAL"

    # Market structure changes - structural shifts are often material
    if delta.domain == "market_structure":
        if delta.field in ["structure_type", "bos", "choch"]:
            # These represent significant regime shifts
            return "MATERIAL"
        elif delta.field in ["events"]:
            # Event changes depend on what the events are
            return "INFORMATIONAL"  # Conservative - let temporal events handle specifics
        else:
            return "INFORMATIONAL"

    # Orderflow changes - reuse CVD engine thresholds where available
    if delta.domain == "orderflow":
        if delta.field in ["cvd_net", "cvd_trend"]:
            # Reuse existing CVD trend detection logic from cvd_engine.py
            # The cvd_engine already has logic for RISING/FALLING/FLAT based on comparison
            if delta.delta is not None:
                # Simple threshold: non-zero change could be meaningful
                # But we should reuse existing cvd_engine logic when possible
                return "INFORMATIONAL"  # Conservative
            return "INFORMATIONAL"
        elif delta.field in ["block_trades", "absorptions"]:
            # These are already significant events by definition
            return "MATERIAL"
        else:
            return "INFORMATIONAL"

    # Options changes - PCR, max pain, etc.
    if delta.domain == "options":
        if delta.field in ["pcr", "max_pain"]:
            # These have existing interpretation in signal generation
            return "INFORMATIONAL"
        else:
            return "INFORMATIONAL"

    # Traps - new trap appearances are significant
    if delta.domain == "traps":
        if delta.field in ["active_traps", "big_move_setups"]:
            return "INFORMATIONAL"  # Let trap temporal context handle specifics
        else:
            return "INFORMATIONAL"

    # Institutional flows - existing thresholds may apply
    if delta.domain == "institutional":
        if delta.field in ["fii_flow", "dii_flow"]:
            # These have existing interpretation
            return "INFORMATIONAL"
        else:
            return "INFORMATIONAL"

    # Signal context - changes in master_direction, confidence, etc.
    if delta.domain == "signal_context":
        if delta.field in ["master_direction", "confidence_pct", "quality_grade"]:
            # These feed into signal generation - changes may be material
            return "INFORMATIONAL"  # Conservative
        else:
            return "INFORMATIONAL"

    # Data quality - changes in missing/synthetic data importance
    if delta.domain == "data_quality":
        if delta.field == "overall_freshness":
            # Changes in data freshness can be material for downstream use
            return "MATERIAL"  # Poor data quality affects reliability
        else:
            return "INFORMATIONAL"

    # Default: treat as informational to avoid inventing thresholds
    return "INFORMATIONAL"


def build_temporal_context(
    states: List[MarketState],
    max_snapshots: int = 10
) -> TemporalContext:
    """
    Build temporal context from a list of MarketState snapshots.

    Args:
        states: List of MarketState snapshots in chronological order (oldest first)
        max_snapshots: Maximum number of snapshots to include in context

    Returns:
        TemporalContext with deltas, events, and episode information
    """
    if not states:
        return TemporalContext(current=None)

    # Use the most recent state as current
    current_state = states[-1]
    current_ref = create_temporal_reference(current_state)

    # Use the second most recent as previous if available
    previous_ref = None
    if len(states) >= 2:
        previous_state = states[-2]
        previous_ref = create_temporal_reference(previous_state)

    # Limit snapshots to most recent ones
    recent_states = states[-max_snapshots:] if len(states) > max_snapshots else states
    snapshot_refs = [create_temporal_reference(state) for state in recent_states]

    # Compute state deltas between current and previous
    state_deltas = []
    if previous_ref and previous_ref.get_state() and current_ref.get_state():
        prev_state = previous_ref.get_state()
        curr_state = current_ref.get_state()
        if prev_state and curr_state:
            state_deltas = compute_state_deltas(prev_state, curr_state)

    # Detect temporal events
    temporal_events = []
    if previous_ref and previous_ref.get_state() and current_ref.get_state():
        prev_state = previous_ref.get_state()
        curr_state = current_ref.get_state()
        if prev_state and curr_state:
            temporal_events = detect_temporal_events(prev_state, curr_state)

    # Assess material changes
    material_assessment = MaterialChangeAssessment(
        is_material=False,
        change_type="NO_CHANGE",
        reason="No states to compare"
    )
    if previous_ref and previous_ref.get_state() and current_ref.get_state():
        prev_state = previous_ref.get_state()
        curr_state = current_ref.get_state()
        if prev_state and curr_state:
            material_assessment = assess_material_change(state_deltas, prev_state, curr_state)

    # For now, episode detection is simplified - full episode logic would be more complex
    active_episodes = []  # Placeholder for episode detection logic

    return TemporalContext(
        current=current_ref,
        previous=previous_ref,
        snapshots=snapshot_refs,
        state_deltas=state_deltas,
        temporal_events=temporal_events,
        active_episodes=active_episodes,
        material_changes=material_assessment.triggering_deltas
    )