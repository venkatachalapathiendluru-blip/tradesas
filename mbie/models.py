"""
mbie.models — Historical Market State persistence for Phase 3 Historical Market Memory.

Defines the HistoricalMarketState model for storing canonical MarketState snapshots
with provenance information, enabling efficient historical retrieval while preserving
timestamps, index isolation, provenance/freshness/synthetic status, and deterministic
events/outcomes.
"""
from __future__ import annotations

from django.db import models
from django.contrib.postgres.fields import JSONField
from django.utils import timezone


class HistoricalMarketState(models.Model):
    """
    Canonical historical market state snapshot preserving all MarketState information
    including provenance, freshness, and synthetic data flags.

    This model implements the Historical Market Memory layer (Phase 3) that persists
    MarketState snapshots for efficient retrieval while remaining completely outside
    broker execution and trading strategy rules.

    Key design principles:
    - Idempotent persistence: does not overwrite genuine historical records
    - Index isolation: efficient queries by index + timestamp
    - Provenance preservation: maintains source, observed_at, freshness, synthetic status
    - Deterministic retrieval: supports latest N states, time range queries, timestamp-neighbor queries
    - No strategy contamination: stores data only, does not modify trading rules
    """

    # Index isolation for efficient querying by market instrument
    index = models.CharField(
        max_length=20,
        db_index=True,
        help_text="Market index (NIFTY, SENSEX, BANKNIFTY, etc.)"
    )

    # Timestamp for temporal ordering and efficient time-based queries
    timestamp = models.DateTimeField(
        db_index=True,
        help_text="Timestamp of the market state snapshot (timezone-aware)"
    )

    # Complete MarketState snapshot serialized as JSON to preserve all provenance information
    state_json = models.JSONField(
        help_text="Complete MarketState snapshot with all FieldMeta provenance information"
    )

    # Metadata for tracking when the record was persisted
    persisted_at = models.DateTimeField(
        default=timezone.now,
        help_text="When this record was persisted to the database"
    )

    class Meta:
        # Prevent duplicate snapshots for the same index at the same timestamp
        unique_together = ('index', 'timestamp')

        # Composite index for efficient historical retrieval by index + timestamp range
        indexes = [
            models.Index(fields=['index', 'timestamp']),
        ]

        # Order by timestamp descending for latest-first retrieval by default
        ordering = ['-timestamp']

        verbose_name = "Historical Market State"
        verbose_name_plural = "Historical Market States"

    def __str__(self):
        return f"{self.index} @ {self.timestamp.isoformat()}"

    @classmethod
    def get_latest_n(cls, index: str, n: int = 10):
        """
        Retrieve the latest N historical market states for an index.

        Args:
            index: Market index (NIFTY, SENSEX, BANKNIFTY)
            n: Number of latest states to retrieve (default: 10)

        Returns:
            QuerySet of HistoricalMarketState objects ordered by timestamp descending
        """
        return cls.objects.filter(index=index).order_by('-timestamp')[:n]

    @classmethod
    def get_in_time_range(cls, index: str, start_timestamp, end_timestamp):
        """
        Retrieve historical market states within a time range for an index.

        Args:
            index: Market index (NIFTY, SENSEX, BANKNIFTY)
            start_timestamp: Start of time range (inclusive)
            end_timestamp: End of time range (inclusive)

        Returns:
            QuerySet of HistoricalMarketState objects ordered by timestamp ascending
        """
        return cls.objects.filter(
            index=index,
            timestamp__gte=start_timestamp,
            timestamp__lte=end_timestamp
        ).order_by('timestamp')

    @classmethod
    def get_around_timestamp(cls, index: str, target_timestamp, window_minutes: int = 5):
        """
        Retrieve historical market states around a specific timestamp.

        Args:
            index: Market index (NIFTY, SENSEX, BANKNIFTY)
            target_timestamp: Target timestamp to search around
            window_minutes: Search window in minutes before and after target (default: 5)

        Returns:
            QuerySet of HistoricalMarketState objects ordered by timestamp ascending
        """
        from datetime import timedelta
        start_window = target_timestamp - timedelta(minutes=window_minutes)
        end_window = target_timestamp + timedelta(minutes=window_minutes)

        return cls.objects.filter(
            index=index,
            timestamp__gte=start_window,
            timestamp__lte=end_window
        ).order_by('timestamp')

    @classmethod
    def get_latest_before(cls, index: str, target_timestamp):
        """
        Retrieve the latest historical market state before a target timestamp.

        Args:
            index: Market index (NIFTY, SENSEX, BANKNIFTY)
            target_timestamp: Target timestamp to search before

        Returns:
            HistoricalMarketState object or None if not found
        """
        return cls.objects.filter(
            index=index,
            timestamp__lt=target_timestamp
        ).order_by('-timestamp').first()

    @classmethod
    def get_earliest_after(cls, index: str, target_timestamp):
        """
        Retrieve the earliest historical market state after a target timestamp.

        Args:
            index: Market index (NIFTY, SENSEX, BANKNIFTY)
            target_timestamp: Target timestamp to search after

        Returns:
            HistoricalMarketState object or None if not found
        """
        return cls.objects.filter(
            index=index,
            timestamp__gt=target_timestamp
        ).order_by('timestamp').first()

    def get_market_state(self):
        """
        Deserialize the JSON field back to a MarketState object.

        Returns:
            MarketState object reconstructed from the stored JSON
        """
        from mbie.schemas import MarketState
        # The JSON contains all the FieldMeta objects with their provenance
        # We need to reconstruct the full MarketState from the serialized dict
        return MarketState.from_dict(self.state_json)

    @classmethod
    def create_or_skip_if_exists(cls, index: str, timestamp, state_json):
        """
        Idempotently create a HistoricalMarketState record, skipping if genuine record exists.

        This method implements the idempotent persistence semantics: if a record with
        the same index and timestamp already exists, we skip creation to avoid
        overwriting genuine historical records.

        Args:
            index: Market index (NIFTY, SENSEX, BANKNIFTY)
            timestamp: Timestamp of the market state snapshot
            state_json: Complete MarketState snapshot as JSON-serializable dict

        Returns:
            Tuple of (HistoricalMarketState object, bool created)
            where created is True if a new record was created, False if skipped
        """
        obj, created = cls.objects.get_or_create(
            index=index,
            timestamp=timestamp,
            defaults={
                'state_json': state_json,
                'persisted_at': timezone.now()
            }
        )
        return obj, created


# The from_dict method is now properly implemented in mbie.schemas.py
# No need for the temporary solution in models.py

# Ensure TrapEpisode (defined in mbie.traps.models) is always registered with
# the "mbie" app config. Imported at the bottom so mbie.traps.models can safely
# import HistoricalMarketState from this module without a circular import.
from mbie.traps.models import TrapEpisode  # noqa: E402,F401