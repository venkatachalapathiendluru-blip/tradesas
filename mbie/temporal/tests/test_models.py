"""
Tests for mbie.temporal.models
"""
from __future__ import annotations

from datetime import datetime
from mbie.temporal.models import (
    TemporalReference,
    StateDelta,
    TemporalContext,
    MaterialChangeAssessment,
    TemporalEvent,
    Episode
)


def test_temporal_reference_creation():
    """Test creating a TemporalReference."""
    ref = TemporalReference(
        index="NIFTY",
        timestamp="2026-09-10T10:30:00Z",
        trading_date="2026-09-10"
    )

    assert ref.index == "NIFTY"
    assert ref.timestamp == "2026-09-10T10:30:00Z"
    assert ref.trading_date == "2026-09-10"
    assert ref.get_state() is None  # No state reference provided


def test_state_delta_creation():
    """Test creating a StateDelta."""
    delta = StateDelta(
        domain="price",
        field="ltp",
        previous=19500.0,
        current=19600.0,
        delta=100.0,
        direction="UP",
        change_type="VALUE_CHANGE"
    )

    assert delta.domain == "price"
    assert delta.field == "ltp"
    assert delta.previous == 19500.0
    assert delta.current == 19600.0
    assert delta.delta == 100.0
    assert delta.direction == "UP"
    assert delta.change_type == "VALUE_CHANGE"


def test_temporal_context_serialization():
    """Test TemporalContext serialization to dict and JSON."""
    current_ref = TemporalReference(
        index="NIFTY",
        timestamp="2026-09-10T10:30:00Z",
        trading_date="2026-09-10"
    )

    context = TemporalContext(current=current_ref)

    # Test to_dict
    context_dict = context.to_dict()
    assert "current" in context_dict
    assert context_dict["current"]["index"] == "NIFTY"
    assert context_dict["current"]["timestamp"] == "2026-09-10T10:30:00Z"

    # Test to_json
    json_str = context.to_json()
    assert '"index": "NIFTY"' in json_str
    assert '"timestamp": "2026-09-10T10:30:00Z"' in json_str


def test_material_change_assessment():
    """Test MaterialChangeAssessment creation."""
    assessment = MaterialChangeAssessment(
        is_material=True,
        change_type="MATERIAL",
        triggering_deltas=[],
        reason="Significant structure change detected"
    )

    assert assessment.is_material is True
    assert assessment.change_type == "MATERIAL"
    assert assessment.reason == "Significant structure change detected"

    # Test serialization
    assessment_dict = assessment.to_dict()
    assert assessment_dict["is_material"] is True
    assert assessment_dict["change_type"] == "MATERIAL"


def test_temporal_event_and_episode():
    """Test TemporalEvent and Episode creation."""
    event = TemporalEvent(
        event_type="HH",
        timestamp="2026-09-10T10:30:00Z",
        index="NIFTY",
        details={"kind": "HH", "price": 19600.0, "idx": 5}
    )

    assert event.event_type == "HH"
    assert event.timestamp == "2026-09-10T10:30:00Z"
    assert event.index == "NIFTY"
    assert event.details["price"] == 19600.0

    episode = Episode(
        episode_id="episode_001",
        index="NIFTY",
        start_time="2026-09-10T09:30:00Z",
        end_time="2026-09-10T10:30:00Z",
        events=[event],
        outcome="CONFIRMED"
    )

    assert episode.episode_id == "episode_001"
    assert episode.index == "NIFTY"
    assert len(episode.events) == 1
    assert episode.outcome == "CONFIRMED"

    # Test serialization
    episode_dict = episode.to_dict()
    assert episode_dict["episode_id"] == "episode_001"
    assert len(episode_dict["events"]) == 1