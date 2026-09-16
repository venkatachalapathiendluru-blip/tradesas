"""
mbie.services — Historical Market State service layer for Phase 3 Historical Market Memory.

Provides high-level service functions for persisting and retrieving MarketState snapshots
with idempotent semantics, efficient querying, and integration with temporal context building.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional, Tuple
import json

from django.utils import timezone
from django.db import transaction

from mbie.models import HistoricalMarketState
from mbie.schemas import MarketState


def persist_market_state(
    market_state: MarketState,
    *,
    skip_if_exists: bool = True
) -> Tuple[HistoricalMarketState, bool]:
    """
    Persist a MarketState snapshot to historical memory with idempotent semantics.

    This is the primary interface for storing market state snapshots. It ensures
    that genuine historical records are not overwritten while allowing updates
    to synthetic or placeholder data if needed.

    Args:
        market_state: MarketState snapshot to persist
        skip_if_exists: If True (default), skip creation if genuine record exists.
                       If False, always create a new record (overwrites existing).

    Returns:
        Tuple of (HistoricalMarketState object, bool created)
        where created is True if a new record was created, False if skipped/existed

    Example:
        >>> state = create_market_state_from_live_data()
        >>> obj, created = persist_market_state(state)
        >>> if created:
        ...     print(f"New state persisted at {obj.timestamp}")
        ... else:
        ...     print(f"State already existed at {obj.timestamp}")
    """
    # Extract the key fields for lookup
    index = market_state.identity.index
    # Convert timestamp string to datetime object for database storage
    timestamp_str = market_state.identity.timestamp
    try:
        # Handle various timestamp formats that might be in the identity
        if isinstance(timestamp_str, str):
            # Try to parse ISO format timestamp
            timestamp = datetime.fromisoformat(timestamp_str.replace('Z', '+00:00'))
        else:
            timestamp = timestamp_str
    except ValueError:
        # Fallback to current time if parsing fails
        timestamp = timezone.now()

    # Make sure timestamp is timezone-aware
    if timezone.is_naive(timestamp):
        timestamp = timezone.make_aware(timestamp, timezone.get_current_timezone())

    # Serialize the complete MarketState to JSON
    state_json = market_state.to_dict()

    if skip_if_exists:
        # Use idempotent creation - skip if genuine record exists
        return HistoricalMarketState.create_or_skip_if_exists(
            index=index,
            timestamp=timestamp,
            state_json=state_json
        )
    else:
        # Always create a new record (use with caution)
        with transaction.atomic():
            obj = HistoricalMarketState.objects.create(
                index=index,
                timestamp=timestamp,
                state_json=state_json,
                persisted_at=timezone.now()
            )
            return obj, True


def get_latest_market_states(index: str, limit: int = 10) -> List[HistoricalMarketState]:
    """
    Retrieve the latest N market states for an index.

    Args:
        index: Market index (NIFTY, SENSEX, BANKNIFTY)
        limit: Maximum number of states to retrieve (default: 10)

    Returns:
        List of HistoricalMarketState objects ordered by timestamp descending
    """
    return list(HistoricalMarketState.get_latest_n(index, limit))


def get_market_states_in_range(
    index: str,
    start_time: datetime,
    end_time: datetime
) -> List[HistoricalMarketState]:
    """
    Retrieve market states within a specific time range for an index.

    Args:
        index: Market index (NIFTY, SENSEX, BANKNIFTY)
        start_time: Start of time range (inclusive)
        end_time: End of time range (inclusive)

    Returns:
        List of HistoricalMarketState objects ordered by timestamp ascending
    """
    return list(
        HistoricalMarketState.get_in_time_range(index, start_time, end_time)
    )


def get_market_state_around_time(
    index: str,
    target_time: datetime,
    window_minutes: int = 5
) -> List[HistoricalMarketState]:
    """
    Retrieve market states around a specific target time.

    Args:
        index: Market index (NIFTY, SENSEX, BANKNIFTY)
        target_time: Target time to search around
        window_minutes: Search window in minutes before and after target (default: 5)

    Returns:
        List of HistoricalMarketState objects ordered by timestamp ascending
    """
    return list(
        HistoricalMarketState.get_around_timestamp(
            index, target_time, window_minutes
        )
    )


def get_latest_before_time(
    index: str,
    target_time: datetime
) -> Optional[HistoricalMarketState]:
    """
    Retrieve the latest market state before a target time.

    Args:
        index: Market index (NIFTY, SENSEX, BANKNIFTY)
        target_time: Target time to search before

    Returns:
        HistoricalMarketState object or None if not found
    """
    return HistoricalMarketState.get_latest_before(index, target_time)


def get_earliest_after_time(
    index: str,
    target_time: datetime
) -> Optional[HistoricalMarketState]:
    """
    Retrieve the earliest market state after a target time.

    Args:
        index: Market index (NIFTY, SENSEX, BANKNIFTY)
        target_time: Target time to search after

    Returns:
        HistoricalMarketState object or None if not found
    """
    return HistoricalMarketState.get_earliest_after(index, target_time)


def build_temporal_context_from_history(
    index: str,
    max_snapshots: int = 10,
    end_time: Optional[datetime] = None
) -> List[dict]:
    """
    Build temporal context data from historical market states for an index.

    This function retrieves historical market states and prepares them for
    consumption by the temporal context building functions in mbie.temporal.context.

    Args:
        index: Market index (NIFTY, SENSEX, BANKNIFTY)
        max_snapshots: Maximum number of snapshots to include (default: 10)
        end_time: End time for historical retrieval (default: now)

    Returns:
        List of MarketState-compatible dictionaries ready for temporal context building
    """
    if end_time is None:
        end_time = timezone.now()

    # Get the latest N states up to end_time
    start_time = end_time - timedelta(hours=24)  # Look back up to 24 hours
    states = get_market_states_in_range(index, start_time, end_time)

    # Limit to most recent snapshots
    states = states[-max_snapshots:] if len(states) > max_snapshots else states

    # Convert to MarketState objects for temporal context building
    market_states = []
    for hist_state in states:
        try:
            market_state = hist_state.get_market_state()
            market_states.append(market_state)
        except Exception:
            # If reconstruction fails, skip this state
            # In a production system, we might want to log this
            continue

    # Return in chronological order (oldest first) for temporal context building
    return market_states


def cleanup_old_states(
    index: Optional[str] = None,
    days_to_keep: int = 30
) -> int:
    """
        Clean up old historical market states beyond the retention period.

    This function implements a retention policy for historical market states.
    By default, it keeps states for 30 days, but this can be adjusted.

    Args:
        index: Specific index to clean up (None for all indexes)
        days_to_keep: Number of days of history to retain (default: 30)

    Returns:
        Number of records deleted
    """
    from datetime import timedelta

    cutoff_time = timezone.now() - timedelta(days=days_to_keep)

    queryset = HistoricalMarketState.objects.filter(
        timestamp__lt=cutoff_time
    )

    if index is not None:
        queryset = queryset.filter(index=index)

    count = queryset.count()
    queryset.delete()

    return count


def get_storage_statistics() -> dict:
    """
    Get statistics about the historical market state storage.

    Returns:
        Dictionary with storage statistics including counts per index,
        oldest/newest timestamps, and total storage size
    """
    from django.db.models import Count, Min, Max

    stats = {}

    # Overall statistics
    overall = HistoricalMarketState.objects.aggregate(
        total_count=Count('id'),
        oldest_timestamp=Min('timestamp'),
        newest_timestamp=Max('timestamp')
    )
    stats['overall'] = overall

    # Per-index statistics
    per_index = HistoricalMarketState.objects.values('index').annotate(
        count=Count('id'),
        oldest=Min('timestamp'),
        newest=Max('timestamp')
    ).order_by('index')

    stats['per_index'] = list(per_index)

    return stats