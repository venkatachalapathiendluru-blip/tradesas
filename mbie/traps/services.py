"""
MBIE Trap Intelligence - Phase 4 Services

Service functions for building TrapEpisode instances from TrapSignal
and historical market state data.

READ-ONLY: Does not modify TrapSignal, MarketState, or trading systems.
Only creates/reads TrapEpisode records.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any, Tuple
from django.utils import timezone
from django.db import transaction

from mbie.models import HistoricalMarketState
from mbie.services import get_latest_market_states, get_market_states_in_range, get_latest_before_time
from mbie.temporal.context import build_temporal_context
from mbie.temporal.models import StateDelta, TemporalEvent
from traps.models import TrapSignal
from .models import TrapEpisode

logger = logging.getLogger("mbie.traps.phase4")


class TrapEpisodeServiceError(Exception):
    """Exception raised by TrapEpisode services when operations fail."""
    pass


def build_trap_episode_from_signal(trap_signal: TrapSignal) -> TrapEpisode:
    """
    Build a deterministic TrapEpisode from a TrapSignal by associating
    it with relevant historical market state and temporal context.

    This function is idempotent - calling it multiple times with the same
    TrapSignal will return the same TrapEpisode (or update existing one).

    Args:
        trap_signal: The source TrapSignal to build episode from

    Returns:
        TrapEpisode instance (either created or retrieved)
    """
    # Generate deterministic ID
    episode_id = TrapEpisode.generate_episode_id(trap_signal)

    # Check if episode already exists (idempotency)
    try:
        existing_episode = TrapEpisode.objects.get(episode_id=episode_id)
        logger.debug(f"TrapEpisode already exists for {episode_id}")
        return existing_episode
    except TrapEpisode.DoesNotExist:
        pass  # Continue to create new episode

    # Build episode in transaction to ensure consistency
    with transaction.atomic():
        # Get historical market states around the detection time
        detection_time = trap_signal.created_at
        lookback_minutes = 30  # Look 30 minutes before detection
        lookahead_minutes = 30  # Look 30 minutes after detection (or until now)

        start_time = detection_time - timedelta(minutes=lookback_minutes)
        end_time = min(detection_time + timedelta(minutes=lookahead_minutes), timezone.now())

        # Retrieve historical market states
        historical_states = get_market_states_in_range(
            index=trap_signal.index,
            start_time=start_time,
            end_time=end_time
        )

        # Also get the latest state before detection for baseline
        latest_before = get_latest_before_time(
            index=trap_signal.index,
            target_time=detection_time
        )
        if latest_before and latest_before not in historical_states:
            historical_states = [latest_before] + historical_states

        # Sort by timestamp (oldest first)
        historical_states.sort(key=lambda s: s.timestamp)

        # Build temporal context if we have sufficient states
        temporal_context = None
        state_deltas = []
        temporal_events = []
        if len(historical_states) >= 2:
            # Convert HistoricalMarketState objects to MarketState objects
            market_states = [state.get_market_state() for state in historical_states]
            temporal_context = build_temporal_context(market_states)
            state_deltas = temporal_context.state_deltas
            temporal_events = temporal_context.temporal_events

        # Determine lifecycle status based on available evidence
        lifecycle_status = _determine_lifecycle_status(
            trap_signal=trap_signal,
            historical_states=historical_states,
            temporal_events=temporal_events,
            state_deltas=state_deltas
        )

        # Determine outcome if deterministically known
        outcome, outcome_timestamp = _determine_outcome(
            trap_signal=trap_signal,
            historical_states=historical_states,
            lifecycle_status=lifecycle_status
        )

        # Assess data quality (worst freshness across associated states)
        data_quality, is_synthetic = _assess_data_quality(historical_states)

        # Create the TrapEpisode record
        episode = TrapEpisode.objects.create(
            trap_signal=trap_signal,
            episode_id=episode_id,
            index=trap_signal.index,
            trap_type=trap_signal.trap_type,
            action=trap_signal.action,
            confidence=trap_signal.confidence,
            detection_timestamp=trap_signal.created_at,
            expires_at=trap_signal.expires_at,
            spot=trap_signal.spot,
            strike=trap_signal.strike,
            entry_lo=trap_signal.entry_lo,
            entry_hi=trap_signal.entry_hi,
            target1=trap_signal.target1,
            target2=trap_signal.target2,
            stop_loss=trap_signal.stop_loss,
            lifecycle_status=lifecycle_status,
            trigger_reasons=list(trap_signal.trigger_reasons),
            missed_reasons=list(trap_signal.missed_reasons),
            outcome=outcome,
            outcome_timestamp=outcome_timestamp,
            data_quality=data_quality,
            is_synthetic=is_synthetic,
            provenance="mbie.traps.phase4"
        )

        logger.info(f"Created TrapEpisode {episode.episode_id} for {trap_signal}")
        return episode


def _determine_lifecycle_status(
    trap_signal: TrapSignal,
    historical_states: List[HistoricalMarketState],
    temporal_events: List[TemporalEvent],
    state_deltas: List[StateDelta]
) -> str:
    """
    Determine the deterministic lifecycle status of a trap episode.

    Only uses evidence that can be proven from existing data:
    - TrapSignal status transitions (ACTIVE -> TRIGGERED/EXPIRED/INVALID)
    - Temporal events showing price movement through entry/target/SL levels
    - Market state changes that confirm or invalidate the trap

    Does NOT invent or predict - only what can be deterministically proven.
    """
    now = timezone.now()
    detection_time = trap_signal.created_at

    # Start with DETECTED - we know the signal was created at this time
    lifecycle_status = "DETECTED"

    # Check if we have evidence of trigger (price reached entry zone)
    trigger_evidence = _check_trigger_evidence(
        trap_signal=trap_signal,
        historical_states=historical_states,
        temporal_events=temporal_events
    )

    # Check if we have evidence of invalidation (trap conditions violated)
    invalidation_evidence = _check_invalidation_evidence(
        trap_signal=trap_signal,
        historical_states=historical_states,
        temporal_events=temporal_events
    )

    # Check if signal has expired based on time
    is_expired = (
        trap_signal.expires_at and
        now > trap_signal.expires_at
    )

    # Check TrapSignal status if it has been updated externally
    # Note: We don't modify TrapSignal, but we can read its current status
    signal_status = trap_signal.status  # This is the current status in DB

    # Determine lifecycle based on evidence hierarchy
    # Note: We only advance lifecycle when we have deterministic evidence

    if signal_status == "TRIGGERED" or trigger_evidence:
        lifecycle_status = "TRIGGERED"
    elif signal_status == "INVALID" or invalidation_evidence:
        lifecycle_status = "INVALIDATED"
    elif signal_status == "EXPIRED" or is_expired:
        lifecycle_status = "EXPIRED"
    # Otherwise remains DETECTED or ACTIVE (if within validity window)

    return lifecycle_status


def _check_trigger_evidence(
    trap_signal: TrapSignal,
    historical_states: List[HistoricalMarketState],
    temporal_events: List[TemporalEvent]
) -> bool:
    """
    Check if there is deterministic evidence that the trap was triggered
    (price moved through entry zone in the direction of the trap action).

    Only returns True if we can prove it from market data.
    """
    # For now, we'll rely on the TrapSignal status field being updated
    # by the existing system (if it is). The existing system may update
    # TrapSignal status based on price checks.
    #
    # In a full implementation, we would analyze historical price data
    # to see if LTP crossed the entry zone.
    #
    # For Phase 4, we conservatively only use what's already proven:
    return trap_signal.status == "TRIGGERED"


def _check_invalidation_evidence(
    trap_signal: TrapSignal,
    historical_states: List[HistoricalMarketState],
    temporal_events: List[TemporalEvent]
) -> bool:
    """
    Check if there is deterministic evidence that the trap was invalidated
    (conditions that would prevent the trap from working).

    Only returns True if we can prove it from market data.
    """
    # Similarly, rely on existing TrapSignal status updates
    return trap_signal.status == "INVALID"


def _determine_outcome(
    trap_signal: TrapSignal,
    historical_states: List[HistoricalMarketState],
    lifecycle_status: str
) -> Tuple[Optional[str], Optional[datetime]]:
    """
    Determine the deterministic outcome of a trap episode if it can be proven.

    Only returns an outcome if we have deterministic evidence from market data.
    Otherwise returns (None, None).

    Reuses existing TrapSignal outcome semantics rather than inventing new ones.
    """
    # If the trap signal already has an outcome-like status, use it
    # Note: TrapSignal doesn't store outcome directly, but we can infer
    # from status and potentially from historical price data

    # For now, we conservatively only set outcome when we have definitive proof
    # This would require analyzing historical price data against target/SL levels

    # Placeholder logic - in reality we'd check:
    # - If lifecycle_status == TRIGGERED: check if price hit target1/target2/SL
    # - If lifecycle_status == EXPIRED: check if price never reached entry zone
    # - If lifecycle_status == INVALIDATED: check what invalidated it

    # For Phase 4 implementation, we start with no outcome unless proven
    outcome = None
    outcome_timestamp = None

    # TODO: Implement actual outcome determination by analyzing
    # historical price data against trap signal levels

    return outcome, outcome_timestamp


def _assess_data_quality(
    historical_states: List[HistoricalMarketState]
) -> Tuple[str, bool]:
    """
    Assess the worst data quality across the associated historical states.

    Returns:
        Tuple of (data_quality_string, is_synthetic_boolean)
    """
    if not historical_states:
        return "MISSING", True

    # Define freshness hierarchy (worst to best)
    freshness_rank = {
        "MISSING": 0,
        "SYNTHETIC": 1,
        "STALE": 2,
        "FRESH": 3,
        "HISTORICAL": 4  # Historical data is actually good for our purposes
    }

    worst_freshness = "FRESH"
    is_synthetic = False

    for state in historical_states:
        # Extract freshness from the state's data_quality domain
        # This is simplified - in reality we'd need to deserialize the state_json
        # and check the data_quality domain
        try:
            state_dict = state.state_json
            if isinstance(state_dict, str):
                import json
                state_dict = json.loads(state_dict)

            data_quality = state_dict.get('data_quality', {})
            overall_freshness = data_quality.get('overall_freshness', 'MISSING')

            if freshness_rank.get(overall_freshness, 0) < freshness_rank.get(worst_freshness, 0):
                worst_freshness = overall_freshness

            if data_quality.get('domains', {}):
                # Check if any domain has synthetic data
                for domain, freshness in data_quality.get('domains', {}).items():
                    if freshness == "SYNTHETIC":
                        is_synthetic = True

        except Exception as e:
            logger.warning(f"Could not assess data quality for state {state.id}: {e}")
            worst_freshness = "MISSING"
            is_synthetic = True

    return worst_freshness, is_synthetic


def get_or_create_trap_episode(trap_signal: TrapSignal) -> TrapEpisode:
    """
    Public API function to get or create a TrapEpisode for a TrapSignal.
    Ensures idempotency and handles any necessary updates.

    Args:
        trap_signal: The TrapSignal to build episode from

    Returns:
        TrapEpisode instance
    """
    return build_trap_episode_from_signal(trap_signal)


def get_trap_episodes_for_index(
    index: str,
    limit: int = 50,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None
) -> List[TrapEpisode]:
    """
    Retrieve TrapEpisode records for a given index with optional time filtering.

    Args:
        index: Market index (NIFTY/SENSEX/BANKNIFTY)
        limit: Maximum number of records to return
        start_time: Optional start time filter
        end_time: Optional end time filter

    Returns:
        List of TrapEpisode instances ordered by detection_time descending
    """
    queryset = TrapEpisode.objects.filter(index=index.upper())

    if start_time:
        queryset = queryset.filter(detection_timestamp__gte=start_time)
    if end_time:
        queryset = queryset.filter(detection_timestamp__lte=end_time)

    return queryset.order_by('-detection_timestamp')[:limit]


def get_trap_episode_by_id(episode_id: str) -> Optional[TrapEpisode]:
    """
    Retrieve a specific TrapEpisode by its deterministic ID.

    Args:
        episode_id: The episode ID to lookup

    Returns:
        TrapEpisode instance or None if not found
    """
    try:
        return TrapEpisode.objects.get(episode_id=episode_id)
    except TrapEpisode.DoesNotExist:
        return None