from django.db import models
from django.contrib.auth.models import User


class TraderProfile(models.Model):
    """Public trading profile — leaders whose signals others can copy."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="trader_profile")
    display_name = models.CharField(max_length=60)
    bio = models.TextField(blank=True)
    is_public = models.BooleanField(default=False)
    is_verified = models.BooleanField(default=False)
    # Computed from closed AutoTrades, refreshed daily
    total_trades = models.IntegerField(default=0)
    win_rate = models.FloatField(default=0)
    avg_return_pct = models.FloatField(default=0)
    max_drawdown_pct = models.FloatField(default=0)
    sharpe_ratio = models.FloatField(null=True, blank=True)
    follower_count = models.IntegerField(default=0)
    live_since = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-follower_count", "-win_rate"]

    def __str__(self):
        return f"{self.display_name} ({self.user.username})"

    def risk_grade(self):
        if self.max_drawdown_pct < 10: return "A"
        if self.max_drawdown_pct < 20: return "B"
        if self.max_drawdown_pct < 35: return "C"
        return "D"


class CopySubscription(models.Model):
    """Follower subscribes to copy a leader's trades."""
    STATUS_CHOICES = [
        ("active", "Active"), ("paused", "Paused"), ("cancelled", "Cancelled")
    ]
    follower = models.ForeignKey(User, on_delete=models.CASCADE, related_name="copy_subscriptions")
    leader = models.ForeignKey(TraderProfile, on_delete=models.CASCADE, related_name="subscribers")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="active")
    risk_multiplier = models.FloatField(default=1.0, help_text="1.0 = same lots as leader")
    max_capital = models.FloatField(default=50000, help_text="Max capital to allocate in INR")
    paper_mode = models.BooleanField(default=True)
    # P&L tracking
    total_trades_copied = models.IntegerField(default=0)
    realised_pnl = models.FloatField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("follower", "leader")]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.follower.username} → {self.leader.display_name}"


class CopiedTrade(models.Model):
    """A trade executed on behalf of a follower by copying a leader's signal."""
    # Broker execution states for the LIVE EXIT order lifecycle.
    # Mirrors autotrade.AutoTrade.EXECUTION_STATES semantics:
    #   ACCEPTED (broker ACKed, not filled) != FILLED (broker-confirmed full fill).
    #   PARTIALLY_FILLED stays partial. UNKNOWN = submission ambiguous /
    #   confirmation unavailable — never fabricate fill facts for it.
    EXIT_EXECUTION_STATES = [
        ("VALIDATING", "Validating"),
        ("SUBMITTING", "Submitting"),
        ("ACCEPTED", "Accepted"),
        ("PARTIALLY_FILLED", "Partially filled"),
        ("FILLED", "Filled"),
        ("REJECTED", "Rejected"),
        ("CANCELLED", "Cancelled"),
        ("FAILED", "Failed"),
        ("UNKNOWN", "Unknown"),
    ]
    subscription = models.ForeignKey(CopySubscription, on_delete=models.CASCADE, related_name="copied_trades")
    original_signal_id = models.IntegerField(null=True, blank=True)
    index = models.CharField(max_length=20)
    direction = models.CharField(max_length=4)
    strike = models.IntegerField()
    lots = models.IntegerField(default=1)
    entry_price = models.FloatField(null=True, blank=True)
    sl_price = models.FloatField(null=True, blank=True, help_text="Stop-loss price")
    target_price = models.FloatField(null=True, blank=True, help_text="Target price (T1)")
    exit_price = models.FloatField(null=True, blank=True)
    pnl = models.FloatField(null=True, blank=True)
    pnl_pct = models.FloatField(null=True, blank=True)
    status = models.CharField(max_length=20, default="PENDING")
    paper_trade = models.BooleanField(default=True)
    order_id = models.CharField(max_length=100, blank=True, help_text="Market buy order ID")
    sl_order_id = models.CharField(max_length=100, blank=True, help_text="SL sell order ID")

    # ── Exit execution safety (added Phase 4A — closes P1-b) ─────────────
    exit_execution_state = models.CharField(
        max_length=20,
        choices=EXIT_EXECUTION_STATES,
        default="VALIDATING",
        db_index=True,
        help_text="Broker lifecycle of the LIVE SELL exit. ACCEPTED != FILLED.",
    )
    exit_order_id = models.CharField(
        max_length=100, blank=True, help_text="Broker sell/exit order ID"
    )
    exit_fill_verified = models.BooleanField(
        default=False, help_text="True once broker confirmed actual exit fill"
    )
    exit_fill_price_actual = models.FloatField(
        null=True, blank=True, help_text="Actual average fill price of the exit order"
    )
    exit_fill_qty_actual = models.IntegerField(
        null=True, blank=True, help_text="Actual filled quantity of the exit order"
    )
    exit_is_partial = models.BooleanField(
        default=False, help_text="True if broker only partially filled the exit"
    )
    resolution_note = models.CharField(
        max_length=400, blank=True, help_text="Observable note for failed/unknown live exits"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    def remaining_open_qty(self, lot_size: int) -> int:
        """Open quantity still held, given the index lot size.

        Single source of truth for the passive SL quantity (P0-3): a stop must
        never protect more than the current open quantity. The open quantity is
        ``lots * lot_size`` minus any broker-confirmed partial/full exit fill
        (``exit_fill_qty_actual`` — only ever written on a confirmed broker
        fill). If exit fill facts are absent/unknown, nothing is subtracted.
        """
        opened = self.lots * max(int(lot_size), 1)
        exited = int(self.exit_fill_qty_actual or 0)
        return max(opened - exited, 0)

    class Meta:
        ordering = ["-created_at"]
