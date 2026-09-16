"""
mbie.trade_memory.services — Trade Memory service layer for Phase 8 Trade Intelligence.

Provides high-level service functions for creating and retrieving TradeMemory
instances with idempotent semantics, efficient querying, and integration with
trade execution systems.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from django.utils import timezone
from django.db import transaction
from django.contrib.auth.models import User

from mbie.trade_memory.models import TradeMemory


logger = logging.getLogger("mbie.trade_memory")


def create_trade_memory_from_execution(
    execution_data: dict,
    user: User,
    skip_if_exists: bool = True,
    trade_id_override: Optional[str] = None,
) -> Tuple[TradeMemory, bool]:
    """
    Create a deterministic TradeMemory from broker execution data.

    This is the primary interface for storing trade execution facts. It ensures
    that genuine trade records are not overwritten while allowing updates
    to synthetic or placeholder data if needed.

    Args:
        execution_data: Dictionary containing broker execution facts
                       Must include: index, symbol, trade_type, action, quantity, lot_size,
                       entry_price_requested, entry_qty_requested, timestamp_requested,
                       order_type, product_type, validity, exchange, exchange_timestamp
                       Optional: broker_order_id, broker_execution_id, instrument_token,
                                entry_price_actual, entry_qty_actual, is_partial_fill,
                                sl_price_requested, sl_price_actual,
                                target1_price_requested, target1_price_actual,
                                target2_price_requested, target2_price_actual,
                                timestamp_sl_triggered, timestamp_target1_triggered,
                                timestamp_target2_triggered, timestamp_closed,
                                exit_value, gross_pnl, net_pnl, pnl_pct,
                                signal_id, trap_episode_ids, data_source, is_synthetic,
                                data_quality
        user: Django User instance (tenant isolation)
        skip_if_exists: If True (default), skip creation if genuine record exists.
                       If False, always create a new record (overwrites existing).
        trade_id_override: Optional deterministic trade ID. When provided it is
                       used verbatim (e.g. a source-linked ID from an AutoTrade
                       or CopiedTrade row) instead of the standard index/symbol/
                       timestamp-derived ID. Defaults to None (standard ID).

    Returns:
        Tuple of (TradeMemory object, bool created)
        where created is True if a new record was created, False if skipped/existed

    Example:
        >>> execution_data = {
        ...     'index': 'NIFTY',
        ...     'symbol': 'NIFTY26SEP24000CE',
        ...     'trade_type': 'CE',
        ...     'action': 'BUY',
        ...     'quantity': 65,
        ...     'lot_size': 65,
        ...     'entry_price_requested': 100.0,
        ...     'entry_qty_requested': 65,
        ...     'timestamp_requested': timezone.now(),
        ...     'order_type': 'LIMIT',
        ...     'product_type': 'MIS',
        ...     'validity': 'DAY',
        ...     'exchange': 'NFO',
        ...     'exchange_timestamp': timezone.now()
        ... }
        >>> user = User.objects.get(id=1)
        >>> trade_memory, created = create_trade_memory_from_execution(execution_data, user)
        >>> if created:
        ...     print(f"New trade memory persisted: {trade_memory.trade_id}")
        ... else:
        ...     print(f"Trade memory already existed: {trade_memory.trade_id}")
    """
    # Validate required fields
    required_fields = [
        'index', 'symbol', 'trade_type', 'action', 'quantity', 'lot_size',
        'entry_price_requested', 'entry_qty_requested', 'timestamp_requested',
        'order_type', 'product_type', 'validity', 'exchange', 'exchange_timestamp'
    ]

    for field in required_fields:
        if field not in execution_data:
            raise ValueError(f"Missing required field: {field}")

    # Generate deterministic ID
    if trade_id_override:
        trade_id = trade_id_override
    else:
        trade_id = TradeMemory.generate_trade_id(
            user_id=user.id,
            index=execution_data['index'],
            symbol=execution_data['symbol'],
            timestamp_requested=execution_data['timestamp_requested']
        )

    # Check for existing record (idempotency)
    if skip_if_exists:
        try:
            existing = TradeMemory.objects.get(trade_id=trade_id)
            logger.debug(f"TradeMemory already exists for {trade_id}")
            return existing, False
        except TradeMemory.DoesNotExist:
            pass  # Continue to create

    # Prepare the execution data with defaults for optional fields
    prepared_data = {
        # Deterministic identity
        'trade_id': trade_id,
        # Required fields
        'index': execution_data['index'],
        'symbol': execution_data['symbol'],
        'trade_type': execution_data['trade_type'],
        'action': execution_data['action'],
        'quantity': execution_data['quantity'],
        'lot_size': execution_data['lot_size'],
        'entry_price_requested': execution_data['entry_price_requested'],
        'entry_qty_requested': execution_data['entry_qty_requested'],
        'timestamp_requested': execution_data['timestamp_requested'],
        'timestamp_executed': execution_data.get('timestamp_executed', execution_data['timestamp_requested']),
        'order_type': execution_data['order_type'],
        'product_type': execution_data['product_type'],
        'validity': execution_data['validity'],
        'exchange': execution_data['exchange'],
        'exchange_timestamp': execution_data['exchange_timestamp'],

        # Optional execution facts with defaults
        'broker_order_id': execution_data.get('broker_order_id', ''),
        'broker_execution_id': execution_data.get('broker_execution_id'),
        'instrument_token': execution_data.get('instrument_token', ''),

        # Price execution facts
        'entry_price_actual': execution_data.get('entry_price_actual'),
        'entry_qty_actual': execution_data.get('entry_qty_actual', execution_data['entry_qty_requested']),
        'is_partial_fill': execution_data.get('is_partial_fill', False),
        'sl_price_requested': execution_data.get('sl_price_requested'),
        'sl_price_actual': execution_data.get('sl_price_actual'),
        'target1_price_requested': execution_data.get('target1_price_requested'),
        'target1_price_actual': execution_data.get('target1_price_actual'),
        'target2_price_requested': execution_data.get('target2_price_requested'),
        'target2_price_actual': execution_data.get('target2_price_actual'),

        # Timing facts
        'timestamp_sl_triggered': execution_data.get('timestamp_sl_triggered'),
        'timestamp_target1_triggered': execution_data.get('timestamp_target1_triggered'),
        'timestamp_target2_triggered': execution_data.get('timestamp_target2_triggered'),
        'timestamp_closed': execution_data.get('timestamp_closed'),

        # P&L facts
        'entry_cost': execution_data.get('entry_cost', 0),
        'exit_value': execution_data.get('exit_value'),
        'gross_pnl': execution_data.get('gross_pnl', 0),
        'net_pnl': execution_data.get('net_pnl', 0),
        'pnl_pct': execution_data.get('pnl_pct', 0),

        # Associated signals and traps
        'signal_id': execution_data.get('signal_id'),
        'trap_episode_ids': execution_data.get('trap_episode_ids', []),

        # Phase 8 exit / reconciliation facts
        'source_system': execution_data.get('source_system', 'autotrade'),
        'source_trade_pk': execution_data.get('source_trade_pk'),
        't1_exit_state': execution_data.get('t1_exit_state', ''),
        't1_exit_order_id': execution_data.get('t1_exit_order_id', ''),
        't1_exit_fill_qty_actual': execution_data.get('t1_exit_fill_qty_actual'),
        't1_exit_fill_price_actual': execution_data.get('t1_exit_fill_price_actual'),
        't1_exit_verified': execution_data.get('t1_exit_verified', False),
        't1_exit_is_partial': execution_data.get('t1_exit_is_partial', False),
        'exit_execution_state': execution_data.get('exit_execution_state', ''),
        'exit_fill_verified': execution_data.get('exit_fill_verified', False),
        'exit_price_actual': execution_data.get('exit_price_actual'),
        'exit_reason': execution_data.get('exit_reason', ''),
        'residual_reconciled': execution_data.get('residual_reconciled', False),
        'residual_open_qty': execution_data.get('residual_open_qty'),
        'last_reconciled_at': execution_data.get('last_reconciled_at'),

        # Data quality and provenance
        'data_source': execution_data.get('data_source', 'UPSTOX'),
        'is_synthetic': execution_data.get('is_synthetic', False),
        'data_quality': execution_data.get('data_quality', 'FRESH'),
        'provenance': execution_data.get('provenance', 'mbie.trade_memory'),

        # User association
        'user': user
    }

    # Calculate entry_cost if not provided
    if prepared_data['entry_cost'] == 0 and prepared_data['entry_price_actual'] is not None:
        prepared_data['entry_cost'] = (
            float(prepared_data['entry_price_actual']) *
            prepared_data['entry_qty_actual'] *
            prepared_data['lot_size']
        )

    # Create in transaction for consistency
    with transaction.atomic():
        trade_memory = TradeMemory.objects.create(**prepared_data)

        logger.info(f"Created TradeMemory {trade_memory.trade_id} for user {user.username}")
        return trade_memory, True


def get_trade_memories_for_user(
    user: User,
    limit: int = 50,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    index: Optional[str] = None
) -> List[TradeMemory]:
    """
    Retrieve the latest N trade memories for a user.

    Args:
        user: Django User instance
        limit: Maximum number of trade memories to retrieve (default: 50)
        start_time: Optional start time filter (inclusive)
        end_time: Optional end time filter (inclusive)
        index: Optional index filter (NIFTY/SENSEX/BANKNIFTY)

    Returns:
        List of TradeMemory objects ordered by timestamp_executed descending
    """
    queryset = TradeMemory.objects.filter(user=user)

    if index:
        queryset = queryset.filter(index=index.upper())
    if start_time:
        queryset = queryset.filter(timestamp_executed__gte=start_time)
    if end_time:
        queryset = queryset.filter(timestamp_executed__lte=end_time)

    return list(queryset.order_by('-timestamp_executed')[:limit])


def get_trade_memory_by_id(trade_id: str, user: User = None) -> Optional[TradeMemory]:
    """
    Retrieve a specific TradeMemory by its deterministic ID.

    Tenant isolation: when ``user`` is provided (required for all callers that
    can be reached from an API/request boundary), the lookup is restricted to
    records owned by that user — a cross-tenant trade ID must NEVER be
    retrievable by another user.

    Args:
        trade_id: The trade ID to lookup
        user: The owning user. When None, the lookup is unconditional (only
              for internal/celery consumers that already hold ownership).

    Returns:
        TradeMemory instance or None if not found / not owned
    """
    qs = TradeMemory.objects
    if user is not None:
        qs = qs.filter(user=user)
    try:
        return qs.get(trade_id=trade_id)
    except TradeMemory.DoesNotExist:
        return None


def apply_broker_confirmed_facts(
    trade_id: str,
    user: User,
    facts: dict,
) -> Optional[TradeMemory]:
    """
    Idempotently apply broker-confirmed facts to an existing TradeMemory.

    Only updates fields that are provable broker facts: T1 exit fill qty/price
    and confirmation, final exit price/fill verification/execution state,
    residual reconciliation state, and closing timestamps. It NEVER overwrites
    a genuine recorded fact with a ``None``/unconfirmed value, and it never
    touches P&L fields or execution/strategy data.

    Missing rows are created if ``create_if_missing`` facts are supplied via
    ``facts["_create"]`` (dict of execution_data) — used by the execution-side
    bridge so a T1/close hook that fires before the entry capture still
    produces a complete deterministic record.

    Args:
        trade_id: Deterministic trade ID (must be owned by ``user``).
        user: Owning user for tenant-scoped lookup.
        facts: Mapping of TradeMemory field name → value (broker-confirmed only).

    Returns:
        The updated TradeMemory, or None if not found.
    """
    trade_memory = get_trade_memory_by_id(trade_id, user)
    if trade_memory is None:
        create_data = facts.pop("_create", None)
        if create_data:
            trade_memory, _ = create_trade_memory_from_execution(
                create_data, user, trade_id_override=trade_id
            )
        else:
            return None

    _ALLOWED = {
        "t1_exit_state", "t1_exit_order_id", "t1_exit_fill_qty_actual",
        "t1_exit_fill_price_actual", "t1_exit_verified", "t1_exit_is_partial",
        "timestamp_target1_triggered", "exit_execution_state",
        "exit_fill_verified", "exit_price_actual", "exit_reason",
        "timestamp_sl_triggered", "timestamp_closed",
        "residual_reconciled", "residual_open_qty", "last_reconciled_at",
    }
    updates = {}
    for key, value in facts.items():
        if key not in _ALLOWED or value is None:
            continue
        current = getattr(trade_memory, key)
        if current in (None, "", False, 0) or key in (
            "residual_reconciled", "last_reconciled_at"
        ):
            updates[key] = value
            continue
        # Never downgrade a genuine, already-recorded broker fact: a later
        # False/unconfirmed signal must not overwrite an existing True.
        if isinstance(value, bool) and value is False and current is True:
            continue
        # No-op re-assertions are skipped (no churn).
        if isinstance(value, bool) is isinstance(current, bool) and value == current:
            continue
        updates[key] = value

    if updates:
        with transaction.atomic():
            for key, value in updates.items():
                setattr(trade_memory, key, value)
            trade_memory.save()
        logger.debug("Updated TradeMemory %s with facts=%s", trade_id, list(updates))

    return trade_memory


def get_trade_memories_in_timerange(
    user: User,
    start_time: datetime,
    end_time: datetime,
    limit: Optional[int] = None
) -> List[TradeMemory]:
    """
    Retrieve trade memories for a user within a specific time range.

    Args:
        user: Django User instance
        start_time: Start of time range (inclusive)
        end_time: End of time range (inclusive)
        limit: Optional maximum number of records to return

    Returns:
        List of TradeMemory objects ordered by timestamp_executed ascending
    """
    queryset = TradeMemory.objects.filter(
        user=user,
        timestamp_executed__gte=start_time,
        timestamp_executed__lte=end_time
    ).order_by('timestamp_executed')

    if limit:
        queryset = queryset[:limit]

    return list(queryset)


def cleanup_old_trade_memories(
    user: Optional[User] = None,
    days_to_keep: int = 365
) -> int:
    """
    Clean up old trade memories beyond the retention period.

    This function implements a retention policy for trade memories.
    By default, it keeps memories for 365 days (1 year), but this can be adjusted.

    Args:
        user: Specific user to clean up (None for all users)
        days_to_keep: Number of days of memories to retain (default: 365)

    Returns:
        Number of records deleted
    """
    cutoff_time = timezone.now() - timedelta(days=days_to_keep)

    queryset = TradeMemory.objects.filter(timestamp_executed__lt=cutoff_time)

    if user is not None:
        queryset = queryset.filter(user=user)

    count = queryset.count()
    queryset.delete()

    return count


def get_trade_memory_statistics() -> dict:
    """
    Get statistics about the trade memory storage.

    Returns:
        Dictionary with storage statistics including counts per user,
        oldest/newest timestamps, and total storage size
    """
    from django.db.models import Count, Min, Max

    stats = {}

    # Overall statistics
    overall = TradeMemory.objects.aggregate(
        total_count=Count('id'),
        oldest_timestamp=Min('timestamp_executed'),
        newest_timestamp=Max('timestamp_executed')
    )
    stats['overall'] = overall

    # Per-user statistics (limited to avoid excessive output)
    per_user = TradeMemory.objects.values('user__username').annotate(
        count=Count('id'),
        oldest=Min('timestamp_executed'),
        newest=Max('timestamp_executed')
    ).order_by('-count')[:10]  # Top 10 users by trade count

    stats['per_user'] = list(per_user)

    # Per-index statistics
    per_index = TradeMemory.objects.values('index').annotate(
        count=Count('id'),
        oldest=Min('timestamp_executed'),
        newest=Max('timestamp_executed')
    ).order_by('index')

    stats['per_index'] = list(per_index)

    return stats