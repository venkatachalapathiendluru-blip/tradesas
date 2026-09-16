"""
mbie.trade_memory.models — Trade Memory model for Phase 8 Trade Intelligence.

Deterministic, idempotent persistence of broker-confirmed trade execution
facts, tenant-scoped by owner ``user``. Trade Memory is USER-OWNED data:
deleting the owning account deletes these rows (see the account-deletion
policy). AI trade reviews are computed on-demand from a TradeMemory row, so
no separate review table exists.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone

from django.conf import settings
from django.db import models
from django.db.models.signals import post_save

logger = logging.getLogger("mbie.trade_memory")


def _utc_now() -> datetime:
    """Timezone-aware UTC now (anchor for deterministic IDs)."""
    return datetime.now(timezone.utc)


class TradeMemory(models.Model):
    """
    A deterministic, idempotent record of a single broker-confirmed trade.

    Primary key is the surrogate auto field; ``trade_id`` is the deterministic
    unique business key used for idempotency and cross-system provenance.
    """

    T1_EXIT_STATE_CHOICES = [
        ("", "No T1 exit order submitted"),
        ("SUBMITTING", "Submitting"),
        ("ACCEPTED", "Order accepted by broker"),
        ("PARTIALLY_FILLED", "Partially filled"),
        ("FILLED", "Filled"),
        ("REJECTED", "Rejected"),
        ("UNKNOWN", "Unknown — broker outcome unclear, reconcile"),
    ]

    # ── Identity ────────────────────────────────────────────────────────────
    id = models.BigAutoField(primary_key=True, serialize=False)
    trade_id = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Deterministic ID for idempotency",
    )
    broker_order_id = models.CharField(max_length=64, help_text="Upstox order ID")
    broker_execution_id = models.CharField(
        max_length=64, blank=True, null=True, help_text="Upstox fill ID"
    )
    instrument_token = models.CharField(
        max_length=32, help_text="Upstox instrument key"
    )
    symbol = models.CharField(max_length=20, help_text="e.g., NIFTY26SEP24000CE")

    # ── Market / trade facts ────────────────────────────────────────────────
    index = models.CharField(
        max_length=20, db_index=True, help_text="NIFTY/SENSEX/BANKNIFTY"
    )
    trade_type = models.CharField(max_length=4, help_text="CE/PE")
    action = models.CharField(max_length=8, help_text="BUY/SELL")
    quantity = models.PositiveIntegerField(help_text="Number of contracts")
    lot_size = models.PositiveIntegerField(help_text="Lot size from IndexConfig")
    entry_price_requested = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="What was requested"
    )
    entry_price_actual = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="What was actually filled",
    )
    entry_qty_requested = models.PositiveIntegerField(help_text="Requested quantity")
    entry_qty_actual = models.PositiveIntegerField(help_text="Actually filled quantity")
    is_partial_fill = models.BooleanField(
        default=False, help_text="Whether the fill was partial"
    )
    sl_price_requested = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Stop loss price requested",
    )
    sl_price_actual = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Stop loss price actually filled",
    )
    target1_price_requested = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Target 1 price requested",
    )
    target1_price_actual = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Target 1 price actually filled",
    )
    target2_price_requested = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Target 2 price requested",
    )
    target2_price_actual = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Target 2 price actually filled",
    )

    # ── Timestamps ──────────────────────────────────────────────────────────
    timestamp_requested = models.DateTimeField(db_index=True, help_text="When order was placed")
    timestamp_executed = models.DateTimeField(db_index=True, help_text="When order was filled")
    timestamp_sl_triggered = models.DateTimeField(
        null=True, blank=True, help_text="When stop loss was triggered"
    )
    timestamp_target1_triggered = models.DateTimeField(
        null=True, blank=True, help_text="When target 1 was triggered"
    )
    timestamp_target2_triggered = models.DateTimeField(
        null=True, blank=True, help_text="When target 2 was triggered"
    )
    timestamp_closed = models.DateTimeField(
        db_index=True, help_text="When trade was fully closed"
    )

    # ── P&L ─────────────────────────────────────────────────────────────────
    entry_cost = models.DecimalField(
        max_digits=15, decimal_places=2,
        help_text="entry_price_actual * quantity * lot_size",
    )
    exit_value = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="Final exit calculation",
    )
    gross_pnl = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="Gross profit and loss",
    )
    net_pnl = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text="Net profit and loss (after charges)",
    )
    pnl_pct = models.DecimalField(
        max_digits=8, decimal_places=4, null=True, blank=True,
        help_text="Percentage return",
    )

    # ── Order attributes ────────────────────────────────────────────────────
    order_type = models.CharField(max_length=10, help_text="MARKET/LIMIT/SL-M/SL-L")
    product_type = models.CharField(max_length=4, help_text="NRML/MIS/CNC")
    validity = models.CharField(max_length=10, help_text="DAY/IOC")
    exchange = models.CharField(max_length=10, help_text="NFO/BFO")
    exchange_timestamp = models.DateTimeField(help_text="Exchange timestamp of execution")

    # ── Cross-system links ──────────────────────────────────────────────────
    signal_id = models.CharField(
        max_length=64, db_index=True, null=True, blank=True, help_text="Link to TradeSignal"
    )
    trap_episode_ids = models.JSONField(
        default=list, blank=True, help_text="List of related TrapEpisode IDs"
    )
    source_system = models.CharField(
        max_length=32, default="autotrade",
        help_text="Which execution system produced this trade: autotrade | copytrade",
    )
    source_trade_pk = models.PositiveIntegerField(
        db_index=True, null=True, blank=True,
        help_text="PK of the originating AutoTrade/CopiedTrade row (provenance only)",
    )

    # ── T1 partial exit lifecycle (broker-confirmed) ────────────────────────
    t1_exit_state = models.CharField(
        max_length=20, default="", blank=True, choices=T1_EXIT_STATE_CHOICES,
        help_text="Broker lifecycle of the T1 partial-exit order",
    )
    t1_exit_order_id = models.CharField(
        max_length=100, blank=True, help_text="Broker order ID of the T1 exit leg"
    )
    t1_exit_fill_qty_actual = models.IntegerField(
        null=True, blank=True, help_text="Broker-confirmed filled quantity for the T1 exit leg"
    )
    t1_exit_fill_price_actual = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Broker-confirmed average fill price for the T1 exit leg",
    )
    t1_exit_verified = models.BooleanField(
        default=False,
        help_text="True once the T1 exit leg fill was confirmed via the broker API",
    )
    t1_exit_is_partial = models.BooleanField(
        default=False, help_text="True if the T1 exit leg only partially filled"
    )

    # ── Final exit lifecycle (broker-confirmed) ─────────────────────────────
    exit_execution_state = models.CharField(
        max_length=20, default="", blank=True,
        help_text="Broker lifecycle of the final exit order (FILLED/PARTIALLY_FILLED/UNKNOWN/...)",
    )
    exit_fill_verified = models.BooleanField(
        default=False,
        help_text="True once the final exit was confirmed via the broker API",
    )
    exit_price_actual = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Broker-confirmed final exit price (None → exit price UNKNOWN)",
    )
    exit_reason = models.CharField(
        max_length=32, default="", blank=True,
        help_text="Deterministic exit reason (TARGET/SL/TRAIL_SL/TIMESTOP/MANUAL/EOD/DRAWDOWN/SL_FAIL/ERROR/...) from the originating system",
    )
    residual_reconciled = models.BooleanField(
        default=False,
        help_text="True once the residual open position was reconciled against broker holdings",
    )
    residual_open_qty = models.IntegerField(
        null=True, blank=True,
        help_text="Open quantity still held (0 when fully flat); broker-confirmed value when recorded",
    )
    last_reconciled_at = models.DateTimeField(
        null=True, blank=True, help_text="When the residual position was last reconciled"
    )

    # ── Data quality / provenance ───────────────────────────────────────────
    data_source = models.CharField(max_length=20, help_text="UPSTOX/API/SIMULATED")
    is_synthetic = models.BooleanField(
        default=False, help_text="If any data is simulated"
    )
    data_quality = models.CharField(
        max_length=10, help_text="FRESH/STALE/MISSING/SYNTHETIC/HISTORICAL"
    )
    provenance = models.CharField(
        max_length=50, default="mbie.trade_memory", help_text="Source of this record"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # ── Ownership (tenant isolation) ────────────────────────────────────────
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        help_text="User who owns this trade (tenant isolation)",
    )

    class Meta:
        verbose_name = "Trade Memory"
        verbose_name_plural = "Trade Memories"
        ordering = ["-timestamp_executed"]
        indexes = [
            models.Index(fields=["user", "timestamp_executed"], name="mbie_tradem_user_id_3ea6bf_idx"),
            models.Index(fields=["index", "timestamp_executed"], name="mbie_tradem_index_17d55e_idx"),
            models.Index(fields=["trade_type", "action"], name="mbie_tradem_trade_t_9de292_idx"),
        ]

    def __str__(self):
        return f"TradeMemory[{self.trade_id}] {self.index} {self.trade_type}"

    @staticmethod
    def generate_trade_id(
        user_id: int,
        index: str,
        symbol: str,
        timestamp_requested,
    ) -> str:
        """
        Deterministic business key for an execution before it is persisted.

        Stable across retries for the same (user, index, symbol, timestamp), so
        idempotent re-delivery produces the same ``trade_id``.
        """
        if not isinstance(timestamp_requested, datetime):
            timestamp_requested = timestamp_requested.replace(tzinfo=timezone.utc)
        ts = timestamp_requested.astimezone(timezone.utc).isoformat(timespec="microseconds")
        raw = f"{user_id}:{index}:{symbol}:{ts}"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        return f"TM-{digest}"

    @staticmethod
    def generate_source_trade_id(user_id: int, source_system: str, source_trade_pk: int) -> str:
        """
        Deterministic source-linked trade ID for an originating system row
        (AutoTrade or CopiedTrade PK), used for cross-system provenance.
        """
        raw = f"SRC:{user_id}:{source_system}:{source_trade_pk}"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        return f"SRC-{digest}"


# ── Signal wiring ───────────────────────────────────────────────────────────
def _emit_trade_memory_postsave(sender, instance, **kwargs):
    """Placeholder post-save hook (kept minimal; no side effects)."""
    logger.debug("TradeMemory %s saved for user %s", instance.trade_id, instance.user_id)


post_save.connect(_emit_trade_memory_postsave, sender=TradeMemory)