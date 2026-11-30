"""
MBIE Trap Intelligence - Phase 4 Trap Episode Model

Deterministic representation of what actually happened with a trap signal,
connecting point-in-time TrapSignal detection with temporal market events
before and after the detection.

Read-only with respect to trading systems - does not modify TrapSignal,
MarketState, or any trading strategy rules.
"""
from __future__ import annotations

from django.db import models
from django.utils import timezone
from datetime import datetime
from typing import Optional, List, Dict, Any
import hashlib
import json

from mbie.models import HistoricalMarketState
from traps.models import TrapSignal


class TrapEpisode(models.Model):
    """
    Deterministic representation of a trap episode built from:
    - Point-in-time TrapSignal detection
    - Historical market state before/after detection
    - Temporal context and events

    Does NOT predict or invent what happened - only represents what can be
    deterministically proven from existing data.
    """

    # Core identifiers
    trap_signal = models.OneToOneField(
        TrapSignal,
        on_delete=models.CASCADE,
        help_text="Source TrapSignal this episode is built from"
    )
    episode_id = models.CharField(
        max_length=64,
        unique=True,
        help_text="Deterministic ID based on trap_signal index + trap_type + created_at"
    )

    # Index isolation (denormalized for efficient querying)
    index = models.CharField(
        max_length=20,
        db_index=True,
        help_text="Market index (NIFTY/SENSEX/BANKNIFTY) - denormalized from trap_signal"
    )

    # Trap information (preserved from source)
    trap_type = models.CharField(
        max_length=30,
        help_text="Type of trap detected (BUYER_TRAP, SELLER_TRAP, etc.)"
    )
    action = models.CharField(
        max_length=10,
        help_text="Suggested action (BUY_CE, BUY_PE, WAIT, etc.)"
    )
    confidence = models.IntegerField(
        help_text="Original trap signal confidence (0-100)"
    )

    # Timestamps
    detection_timestamp = models.DateTimeField(
        help_text="When the trap was first detected (trap_signal.created_at)"
    )
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the trap signal expires (from trap_signal.expires_at)"
    )

    # Entry/exit levels (preserved from source when available)
    spot = models.FloatField(
        help_text="Spot price at detection time"
    )
    strike = models.IntegerField(
        help_text="Strike price of the trap signal"
    )
    entry_lo = models.FloatField(
        help_text="Lower entry bound from trap signal"
    )
    entry_hi = models.FloatField(
        help_text="Upper entry bound from trap signal"
    )
    target1 = models.FloatField(
        help_text="First target level from trap signal"
    )
    target2 = models.FloatField(
        help_text="Second target level from trap signal (may be 0 for grade D traps)"
    )
    stop_loss = models.FloatField(
        help_text="Stop loss level from trap signal"
    )

    # Lifecycle/status fields - only what we can prove from data
    lifecycle_status = models.CharField(
        max_length=20,
        help_text="Deterministic lifecycle status: DETECTED, ACTIVE, TRIGGERED, INVALIDATED, EXPIRED"
    )
    trigger_reasons = models.JSONField(
        default=list,
        help_text="Original trigger reasons from trap signal"
    )
    missed_reasons = models.JSONField(
        default=list,
        help_text="Original missed reasons from trap signal"
    )

    # Outcome information (only if deterministically known)
    outcome = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        help_text="Deterministic outcome if proven: TRIGGERED_TARGET1, TRIGGERED_TARGET2, STOP_LOSS_HIT, EXPIRED_NO_TRIGGER, INVALIDATED"
    )
    outcome_timestamp = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When outcome was deterministically known (if applicable)"
    )

    # Provenance and data quality
    provenance = models.CharField(
        max_length=50,
        default="mbie.traps.phase4",
        help_text="Source of this episode determination"
    )
    data_quality = models.CharField(
        max_length=20,
        help_text="Worst data freshness across associated historical states"
    )
    is_synthetic = models.BooleanField(
        default=False,
        help_text="True if episode relies on synthetic/fallback data"
    )

    # Timestamps for record keeping
    created_at = models.DateTimeField(
        auto_now_add=True,
        help_text="When this episode record was persisted"
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        help_text="When this episode record was last updated"
    )

    class Meta:
        indexes = [
            models.Index(fields=['index', 'detection_timestamp']),
            models.Index(fields=['index', 'lifecycle_status']),
            models.Index(fields=['episode_id']),
        ]
        ordering = ['-detection_timestamp']

    def __str__(self):
        return f"TrapEpisode[{self.episode_id}]: {self.trap_type} {self.index} -> {self.action} ({self.confidence}%) [{self.lifecycle_status}]"

    @classmethod
    def generate_episode_id(cls, trap_signal: TrapSignal) -> str:
        """
        Generate deterministic episode ID from trap signal attributes.
        Same input always produces same ID - ensures idempotency.

        The ID must be unique *per trap signal*, not per (index, trap_type,
        second).  A one-second bucket is far too coarse: a single second can
        legitimately contain several distinct signals of the same type, and the
        old second-resolution key collided them, so later signals were silently
        returned as the first signal's episode and never got their own row.
        ``TrapEpisode.trap_signal`` is a OneToOne field, so collapsing signals
        into one episode silently discarded the others.

        The trap signal's own primary key is the discriminator, so the ID stays
        deterministic for a given signal (idempotency is preserved) while being
        distinct for every signal.
        """
        timestamp_str = trap_signal.created_at.strftime("%Y%m%d_%H%M%S")
        base = f"TRAP_{trap_signal.index}_{trap_signal.trap_type}_{timestamp_str}"
        if trap_signal.pk is not None:
            return f"{base}_S{trap_signal.pk}"
        # Unsaved signal (no pk yet): fall back to a stable digest of the
        # distinguishing payload so the value is still deterministic.
        digest = hashlib.sha1(
            json.dumps(
                {
                    "index": trap_signal.index,
                    "trap_type": trap_signal.trap_type,
                    "created_at": timestamp_str,
                    "spot": trap_signal.spot,
                    "strike": trap_signal.strike,
                    "action": trap_signal.action,
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:12]
        return f"{base}_U{digest}"

    @property
    def is_active(self) -> bool:
        """Check if trap is still within its validity window."""
        now = timezone.now()
        if self.expires_at and now > self.expires_at:
            return False
        return self.lifecycle_status in ['DETECTED', 'ACTIVE']

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary for API/JSON consumption."""
        return {
            'episode_id': self.episode_id,
            'trap_signal_id': self.trap_signal.id,
            'index': self.index,
            'trap_type': self.trap_type,
            'action': self.action,
            'confidence': self.confidence,
            'detection_timestamp': self.detection_timestamp.isoformat() if self.detection_timestamp else None,
            'expires_at': self.expires_at.isoformat() if self.expires_at else None,
            'spot': self.spot,
            'strike': self.strike,
            'entry_lo': self.entry_lo,
            'entry_hi': self.entry_hi,
            'target1': self.target1,
            'target2': self.target2,
            'stop_loss': self.stop_loss,
            'lifecycle_status': self.lifecycle_status,
            'trigger_reasons': self.trigger_reasons,
            'missed_reasons': self.missed_reasons,
            'outcome': self.outcome,
            'outcome_timestamp': self.outcome_timestamp.isoformat() if self.outcome_timestamp else None,
            'provenance': self.provenance,
            'data_quality': self.data_quality,
            'is_synthetic': self.is_synthetic,
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat(),
        }