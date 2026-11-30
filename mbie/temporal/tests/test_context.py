"""
Tests for mbie.temporal.context
"""
from __future__ import annotations

import json

from mbie.schemas import MarketState, Identity, Price, MarketStructure, VwapProfile, Options, Orderflow, Traps, Institutional, SignalContext, DataQuality, FieldMeta, Provenance
from mbie.temporal.context import (
    create_temporal_reference,
    compute_state_deltas,
    build_temporal_context,
    detect_temporal_events,
    _compare_field_meta
)
from mbie.schemas import _missing, _present
from mbie.temporal.models import StateDelta


def create_test_marketstate(index="NIFTY", timestamp="2026-09-10T10:30:00Z", ltp_value=None):
    """Helper to create a test MarketState."""
    # Create minimal MarketState with just enough fields for testing
    identity = Identity(
        index=index,
        timestamp=timestamp,
        trading_date="2026-09-10"
    )

    price = Price(
        ltp=_present(ltp_value, source="test") if ltp_value is not None else _missing(source="test")
    )

    # Minimal other domains
    market_structure = MarketStructure()
    vwap_profile = VwapProfile()
    options = Options()
    orderflow = Orderflow()
    traps = Traps()
    institutional = Institutional()
    signal_context = SignalContext()
    data_quality = DataQuality()

    return MarketState(
        identity=identity,
        price=price,
        market_structure=market_structure,
        vwap_profile=vwap_profile,
        options=options,
        orderflow=orderflow,
        traps=traps,
        institutional=institutional,
        signal_context=signal_context,
        data_quality=data_quality
    )


def test_create_temporal_reference():
    """Test creating a TemporalReference from MarketState."""
    state = create_test_marketstate(ltp_value=19500.0)
    ref = create_temporal_reference(state)

    assert ref.index == "NIFTY"
    assert ref.timestamp == "2026-09-10T10:30:00Z"
    assert ref.trading_date == "2026-09-10"
    assert ref.get_state() == state


def test_compare_field_meta_present_to_present():
    """Test comparing two present FieldMeta values."""
    prev = _present(100.0, source="test")
    curr = _present(110.0, source="test")

    delta = _compare_field_meta("price", "ltp", prev, curr)

    assert delta is not None
    assert delta.domain == "price"
    assert delta.field == "ltp"
    assert delta.previous == 100.0
    assert delta.current == 110.0
    assert delta.delta == 10.0
    assert delta.direction == "UP"
    assert delta.change_type == "VALUE_CHANGE"


def test_compare_field_meta_missing_to_present():
    """Test comparing missing to present FieldMeta."""
    prev = _missing(source="test")
    curr = _present(100.0, source="test")

    delta = _compare_field_meta("price", "ltp", prev, curr)

    assert delta is not None
    assert delta.domain == "price"
    assert delta.field == "ltp"
    assert delta.previous is None
    assert delta.current == 100.0
    assert delta.change_type == "MISSING_TO_PRESENT"


def test_compare_field_meta_present_to_missing():
    """Test comparing present to missing FieldMeta."""
    prev = _present(100.0, source="test")
    curr = _missing(source="test")

    delta = _compare_field_meta("price", "ltp", prev, curr)

    assert delta is not None
    assert delta.domain == "price"
    assert delta.field == "ltp"
    assert delta.previous == 100.0
    assert delta.current is None
    assert delta.change_type == "PRESENT_TO_MISSING"


def test_compare_field_meta_equal_values():
    """Test comparing equal FieldMeta values (should return None)."""
    prev = _present(100.0, source="test")
    curr = _present(100.0, source="test")

    delta = _compare_field_meta("price", "ltp", prev, curr)

    assert delta is None  # No change when values are equal


def test_compute_state_deltas_no_change():
    """Test computing deltas when states have only timestamp changes."""
    state1 = create_test_marketstate(ltp_value=19500.0, timestamp="2026-09-10T10:00:00Z")
    state2 = create_test_marketstate(ltp_value=19500.0, timestamp="2026-09-10T10:05:00Z")

    deltas = compute_state_deltas(state1, state2)

    # Should have one delta for the timestamp change (identity.timestamp)
    assert len(deltas) == 1
    delta = deltas[0]
    assert delta.domain == "identity"
    assert delta.field == "timestamp"
    assert delta.previous == "2026-09-10T10:00:00Z"
    assert delta.current == "2026-09-10T10:05:00Z"
    assert delta.change_type == "VALUE_CHANGE"


def test_compute_state_deltas_with_change():
    """Test computing deltas when states have LTP and timestamp changes."""
    state1 = create_test_marketstate(ltp_value=19500.0, timestamp="2026-09-10T10:00:00Z")
    state2 = create_test_marketstate(ltp_value=19600.0, timestamp="2026-09-10T10:05:00Z")

    deltas = compute_state_deltas(state1, state2)

    # Should have two deltas: one for timestamp, one for LTP
    assert len(deltas) == 2

    # Find the LTP delta
    ltp_delta = None
    timestamp_delta = None
    for delta in deltas:
        if delta.field == "ltp":
            ltp_delta = delta
        elif delta.field == "timestamp":
            timestamp_delta = delta

    # Verify LTP delta
    assert ltp_delta is not None
    assert ltp_delta.domain == "price"
    assert ltp_delta.field == "ltp"
    assert ltp_delta.previous == 19500.0
    assert ltp_delta.current == 19600.0
    assert ltp_delta.delta == 100.0
    assert ltp_delta.direction == "UP"
    assert ltp_delta.change_type == "VALUE_CHANGE"

    # Verify timestamp delta
    assert timestamp_delta is not None
    assert timestamp_delta.domain == "identity"
    assert timestamp_delta.field == "timestamp"
    assert timestamp_delta.previous == "2026-09-10T10:00:00Z"
    assert timestamp_delta.current == "2026-09-10T10:05:00Z"
    assert timestamp_delta.change_type == "VALUE_CHANGE"


def test_build_temporal_context():
    """Test building temporal context from multiple snapshots."""
    state1 = create_test_marketstate(ltp_value=19500.0, timestamp="2026-09-10T10:00:00Z")
    state2 = create_test_marketstate(ltp_value=19550.0, timestamp="2026-09-10T10:05:00Z")
    state3 = create_test_marketstate(ltp_value=19600.0, timestamp="2026-09-10T10:10:00Z")

    states = [state1, state2, state3]
    context = build_temporal_context(states, max_snapshots=5)

    assert context.current is not None
    assert context.current.index == "NIFTY"
    assert context.current.timestamp == "2026-09-10T10:10:00Z"  # Most recent

    assert context.previous is not None
    assert context.previous.timestamp == "2026-09-10T10:05:00Z"  # Second most recent

    assert len(context.snapshots) == 3  # All three snapshots

    # Should have deltas between current and previous (timestamp and LTP)
    assert len(context.state_deltas) == 2

    # Find the LTP delta
    ltp_delta = None
    timestamp_delta = None
    for delta in context.state_deltas:
        if delta.field == "ltp":
            ltp_delta = delta
        elif delta.field == "timestamp":
            timestamp_delta = delta

    # Verify LTP delta
    assert ltp_delta is not None
    assert ltp_delta.domain == "price"
    assert ltp_delta.field == "ltp"
    assert ltp_delta.previous == 19550.0
    assert ltp_delta.current == 19600.0
    assert ltp_delta.delta == 50.0
    assert ltp_delta.direction == "UP"
    assert ltp_delta.change_type == "VALUE_CHANGE"

    # Verify timestamp delta
    assert timestamp_delta is not None
    assert timestamp_delta.domain == "identity"
    assert timestamp_delta.field == "timestamp"
    assert timestamp_delta.previous == "2026-09-10T10:05:00Z"
    assert timestamp_delta.current == "2026-09-10T10:10:00Z"
    assert timestamp_delta.change_type == "VALUE_CHANGE"


def test_temporal_structural_event_serializes_provenance_and_nested_values():
    previous = create_test_marketstate(timestamp="2026-09-10T10:00:00Z")
    current = create_test_marketstate(timestamp="2026-09-10T10:05:00Z")
    current.market_structure.bos = _present(
        {"level": _present(19550.0, source="test.level")},
        source="test.bos",
    )

    events = detect_temporal_events(previous, current)
    bos = next(event for event in events if event.event_type == "BOS")
    encoded = json.dumps(bos.to_dict())

    assert '"source": "test.bos"' in encoded
    assert '"value": 19550.0' in encoded


def test_build_temporal_context_empty():
    """Test building temporal context with empty state list."""
    context = build_temporal_context([])

    assert context.current is None
    assert context.previous is None
    assert len(context.snapshots) == 0
    assert len(context.state_deltas) == 0
