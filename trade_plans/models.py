# trade_plans/models.py
"""
Near-Expiry Trade Prediction & Plan Generator Models
"""

from django.db import models
from django.utils import timezone
from datetime import date, datetime, timedelta
import json
from decimal import Decimal


def get_next_weekly_expiry():
    """Calculate next NIFTY weekly expiry (Thursday)"""
    today = date.today()
    days_ahead = (3 - today.weekday()) % 7  # Thursday = 3
    if days_ahead == 0 and datetime.now().hour >= 15:
        days_ahead = 7
    return today + timedelta(days=days_ahead)


def sanitize_json_field(data):
    """
    Recursively convert date/datetime/Decimal objects to JSON-serializable types
    """
    if isinstance(data, dict):
        return {key: sanitize_json_field(value) for key, value in data.items()}
    elif isinstance(data, list):
        return [sanitize_json_field(item) for item in data]
    elif isinstance(data, (date, datetime)):
        return data.isoformat()
    elif isinstance(data, Decimal):
        return float(data)
    else:
        return data


INDEX_CHOICES = [
    ("NIFTY", "Nifty 50"),
    ("BANKNIFTY", "Bank Nifty"),
    ("SENSEX", "Sensex 30"),
]

SIDE_CHOICES = [
    ("CE", "Call Option"),
    ("PE", "Put Option"),
]

STATUS_CHOICES = [
    ("PENDING", "Pending Entry"),
    ("READY", "Ready to Execute"),
    ("EXECUTED", "Executed"),
    ("EXPIRED", "Entry Window Expired"),
    ("CANCELLED", "Cancelled by User"),
    ("CLOSED", "Trade Closed"),
]

RESULT_CHOICES = [
    ("WIN", "Target Hit - Profit"),
    ("LOSS", "Stop Loss Hit - Loss"),
    ("BREAKEVEN", "Breakeven"),
    ("PARTIAL", "Partial Target Hit"),
    ("EXPIRED_WORTHLESS", "Expired Worthless"),
]

CONFIDENCE_BUCKET_CHOICES = [
    ("LOW", "Low Confidence (<45%)"),
    ("MEDIUM", "Medium Confidence (45-69%)"),
    ("HIGH", "High Confidence (>=70%)"),
]

PLAN_ORIGIN_CHOICES = [
    ("LIVE", "Live Trading Plan"),
    ("HISTORICAL", "Historical Backfill Plan"),
]


class TradePlan(models.Model):
    """
    Main trade plan model for near-expiry option predictions
    """
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    predicted_at = models.DateTimeField(default=timezone.now)
    
    # Instrument Details
    instrument = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")
    expiry_date = models.DateField(default=get_next_weekly_expiry)
    side = models.CharField(max_length=2, choices=SIDE_CHOICES)
    strike = models.IntegerField(help_text="Suggested strike price")
    
    # Spot Price at Prediction
    spot_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    
    # Entry Window
    entry_price_est = models.DecimalField(
        max_digits=10, decimal_places=2, 
        null=True, blank=True,
        help_text="Estimated premium at plan creation"
    )
    entry_window_from = models.DateTimeField(help_text="Entry window start")
    entry_window_to = models.DateTimeField(help_text="Entry window end")
    wait_time_est_seconds = models.IntegerField(
        default=600,
        help_text="Estimated seconds to wait for entry"
    )
    
    # Stop Loss & Target
    stop_loss_price = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True,
        help_text="Absolute SL price"
    )
    stop_loss_pct = models.DecimalField(
        max_digits=5, decimal_places=2,
        default=25.00,
        help_text="Stop loss percentage"
    )
    target_price = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True,
        help_text="Absolute target price"
    )
    target_pct = models.DecimalField(
        max_digits=5, decimal_places=2,
        default=40.00,
        help_text="Target percentage"
    )
    
    # Multi-tier targets
    target_1_pct = models.DecimalField(max_digits=5, decimal_places=2, default=30.00)
    target_2_pct = models.DecimalField(max_digits=5, decimal_places=2, default=50.00)
    target_3_pct = models.DecimalField(max_digits=5, decimal_places=2, default=100.00)
    
    # Lot Sizing
    suggested_lots = models.IntegerField(default=1)
    lot_size = models.IntegerField(default=75, help_text="Lot size for instrument")
    
    # Confidence & Scoring
    confidence_score = models.DecimalField(
        max_digits=5, decimal_places=2,
        default=50.00,
        help_text="0-100 confidence score"
    )
    confidence_bucket = models.CharField(
        max_length=10,
        choices=CONFIDENCE_BUCKET_CHOICES,
        default="MEDIUM"
    )
    
    # Reasoning
    reason_text = models.TextField(
        blank=True,
        help_text="Natural language explanation for the plan"
    )
    
    # Backtest Data
    backtest_matches = models.JSONField(
        default=dict,
        blank=True,
        help_text="Summary of pattern matches found"
    )
    backtest_result_stats = models.JSONField(
        default=dict,
        blank=True,
        help_text="Success rate, avg hold, avg pnl"
    )
    
    # Market Context at Creation
    market_context = models.JSONField(
        default=dict,
        blank=True,
        help_text="VIX, PCR, trend, signals at creation"
    )
    
    # Status Tracking
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PENDING"
    )
    
    # Plan Origin
    plan_origin = models.CharField(
        max_length=20,
        choices=PLAN_ORIGIN_CHOICES,
        default="LIVE",
        help_text="Whether this plan was generated live or from historical backfill"
    )
    
    # Execution Details
    executed_at = models.DateTimeField(null=True, blank=True)
    executed_price = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True
    )
    
    # Result Tracking
    result = models.CharField(
        max_length=20,
        choices=RESULT_CHOICES,
        null=True, blank=True
    )
    result_reason = models.TextField(
        null=True, blank=True,
        help_text="Why the plan succeeded/failed"
    )
    final_pnl = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True,
        help_text="Final P&L in points/rupees"
    )
    final_pnl_pct = models.DecimalField(
        max_digits=6, decimal_places=2,
        null=True, blank=True,
        help_text="Final P&L percentage"
    )
    
    # Auto-execution flags
    auto_execute = models.BooleanField(
        default=False,
        help_text="Auto-execute when conditions met"
    )
    force_auto_low = models.BooleanField(
        default=False,
        help_text="Force auto-execute even for LOW confidence"
    )
    
    # User Notes
    notes = models.TextField(null=True, blank=True)
    
    # Updated timestamp
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "expiry_date"]),
            models.Index(fields=["instrument", "created_at"]),
            models.Index(fields=["confidence_bucket"]),
        ]
    
    def __str__(self):
        return f"{self.instrument} {self.side}@{self.strike} ({self.expiry_date}) - {self.status}"
    
    @property
    def days_to_expiry(self):
        """Days remaining until expiry"""
        if self.expiry_date:
            return (self.expiry_date - date.today()).days
        return 0
    
    @property
    def is_near_expiry(self):
        """Is this within 7 days of expiry"""
        return self.days_to_expiry <= 7
    
    @property
    def wait_time_est_text(self):
        """Human-readable wait time"""
        secs = self.wait_time_est_seconds
        if secs < 60:
            return f"~{secs} seconds"
        elif secs < 600:
            return f"~{secs // 60}-{(secs // 60) + 2} minutes"
        elif secs < 900:
            return "5-12 minutes"
        else:
            return f"up to {secs // 60} minutes"
    
    @property
    def entry_window_remaining(self):
        """Seconds remaining in entry window"""
        now = timezone.now()
        if now < self.entry_window_from:
            return (self.entry_window_to - self.entry_window_from).total_seconds()
        elif now < self.entry_window_to:
            return (self.entry_window_to - now).total_seconds()
        return 0
    
    @property
    def is_entry_window_active(self):
        """Is within entry window"""
        now = timezone.now()
        return self.entry_window_from <= now <= self.entry_window_to
    
    @property
    def confidence_color(self):
        """CSS color class for confidence"""
        if self.confidence_bucket == "HIGH":
            return "green"
        elif self.confidence_bucket == "MEDIUM":
            return "yellow"
        return "red"
    
    @property
    def signal_emoji(self):
        """Visual emoji for the trade"""
        if self.side == "CE":
            return "🟢" if self.confidence_bucket == "HIGH" else "📈"
        else:
            return "🔴" if self.confidence_bucket == "HIGH" else "📉"
    
    def save(self, *args, **kwargs):
        """Override save to sanitize JSON fields before saving"""
        # Sanitize JSON fields to prevent date serialization errors
        if self.backtest_matches:
            self.backtest_matches = sanitize_json_field(self.backtest_matches)
        if self.backtest_result_stats:
            self.backtest_result_stats = sanitize_json_field(self.backtest_result_stats)
        if self.market_context:
            self.market_context = sanitize_json_field(self.market_context)
        
        super().save(*args, **kwargs)
    
    def calculate_sl_target_prices(self):
        """Calculate absolute SL and target prices from entry estimate"""
        if self.entry_price_est:
            entry = float(self.entry_price_est)
            self.stop_loss_price = round(entry * (1 - float(self.stop_loss_pct) / 100), 2)
            self.target_price = round(entry * (1 + float(self.target_pct) / 100), 2)
            self.save(update_fields=["stop_loss_price", "target_price"])


class TradeExecution(models.Model):
    """
    Tracks actual execution details for a trade plan
    """
    tradeplan = models.ForeignKey(
        TradePlan,
        on_delete=models.CASCADE,
        related_name="executions"
    )
    
    # Entry Details
    actual_entry_time = models.DateTimeField()
    actual_entry_price = models.DecimalField(max_digits=10, decimal_places=2)
    quantity = models.IntegerField(default=1, help_text="Number of lots")
    
    # Exit Details
    exit_time = models.DateTimeField(null=True, blank=True)
    exit_price = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True
    )
    
    # P&L
    pnl = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True,
        help_text="P&L in absolute terms"
    )
    pnl_pct = models.DecimalField(
        max_digits=6, decimal_places=2,
        null=True, blank=True
    )
    
    # Exit Reason Flags
    sl_hit = models.BooleanField(default=False)
    target_hit = models.BooleanField(default=False)
    target_level = models.IntegerField(
        null=True, blank=True,
        help_text="Which target was hit (1, 2, or 3)"
    )
    closed_by_user = models.BooleanField(default=False)
    auto_closed = models.BooleanField(default=False)
    expired = models.BooleanField(default=False)
    
    # Tracking
    max_profit_reached = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True
    )
    max_drawdown = models.DecimalField(
        max_digits=10, decimal_places=2,
        null=True, blank=True
    )
    
    # Notes
    reason_text = models.TextField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ["-actual_entry_time"]
    
    def __str__(self):
        return f"Execution for {self.tradeplan} @ {self.actual_entry_price}"
    
    def calculate_pnl(self):
        """Calculate P&L if exit price is set"""
        if self.exit_price and self.actual_entry_price:
            diff = float(self.exit_price) - float(self.actual_entry_price)
            lot_size = self.tradeplan.lot_size
            self.pnl = round(diff * self.quantity * lot_size, 2)
            if float(self.actual_entry_price) > 0:
                self.pnl_pct = round((diff / float(self.actual_entry_price)) * 100, 2)
            self.save(update_fields=["pnl", "pnl_pct"])


class TradePlanSettings(models.Model):
    """
    User/system settings for trade plan generation
    """
    # Risk Settings
    base_lot = models.IntegerField(default=1)
    max_lots = models.IntegerField(default=5)
    risk_per_trade_pct = models.DecimalField(
        max_digits=5, decimal_places=2,
        default=2.00,
        help_text="Max risk % per trade"
    )
    account_size = models.DecimalField(
        max_digits=12, decimal_places=2,
        default=100000.00,
        help_text="Account size for lot calculation"
    )
    
    # SL/Target Defaults
    default_sl_pct = models.DecimalField(max_digits=5, decimal_places=2, default=25.00)
    default_target_pct = models.DecimalField(max_digits=5, decimal_places=2, default=40.00)
    
    # Entry Window
    entry_window_minutes = models.IntegerField(default=15)
    
    # Filters
    min_confidence_for_plan = models.IntegerField(default=35)
    min_confidence_for_auto = models.IntegerField(default=70)
    max_vix_threshold = models.DecimalField(max_digits=5, decimal_places=2, default=25.00)
    skip_first_n_minutes = models.IntegerField(default=15)
    max_days_to_expiry = models.IntegerField(default=7)
    
    # Feature Flags
    enabled = models.BooleanField(default=True)
    auto_execute_enabled = models.BooleanField(default=False)
    
    # Backtest Settings
    backtest_lookback_days = models.IntegerField(default=730)
    min_backtest_samples = models.IntegerField(default=5)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        verbose_name = "Trade Plan Settings"
        verbose_name_plural = "Trade Plan Settings"
    
    def __str__(self):
        return f"TradePlan Settings (Lots: {self.base_lot}-{self.max_lots})"
    
    @classmethod
    def get_settings(cls):
        """Get or create singleton settings"""
        settings, _ = cls.objects.get_or_create(pk=1)
        return settings


class DailyPrediction(models.Model):
    """
    Simple daily prediction tracker — record before market open, mark outcome after close.
    Beginner-friendly: tracks win/loss history to build discipline.
    """
    DIRECTION_CHOICES = [
        ('BULLISH', 'Bullish (Buy CE)'),
        ('BEARISH', 'Bearish (Buy PE)'),
        ('SIDEWAYS', 'Sideways (Sell/Spread)'),
    ]
    OUTCOME_CHOICES = [
        ('PENDING', 'Pending'),
        ('SUCCESS', 'Success (Target Hit)'),
        ('PARTIAL', 'Partial (Between Entry & Target)'),
        ('FAILED', 'Failed (SL Hit)'),
        ('SKIPPED', 'Skipped (Did Not Trade)'),
    ]
    INDEX_CHOICES = [
        ('NIFTY', 'NIFTY 50'),
        ('BANKNIFTY', 'Bank NIFTY'),
        ('SENSEX', 'SENSEX'),
    ]

    # When & What
    date = models.DateField(default=date.today)
    index = models.CharField(max_length=15, choices=INDEX_CHOICES, default='NIFTY')
    direction = models.CharField(max_length=10, choices=DIRECTION_CHOICES)

    # Price levels at prediction time
    spot_at_prediction = models.DecimalField(max_digits=10, decimal_places=2)
    entry_level = models.DecimalField(max_digits=10, decimal_places=2, help_text="NIFTY level to enter")
    target_1 = models.DecimalField(max_digits=10, decimal_places=2)
    target_2 = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    stop_loss = models.DecimalField(max_digits=10, decimal_places=2)

    # Option details (optional)
    option_strike = models.IntegerField(null=True, blank=True)
    option_type = models.CharField(max_length=2, choices=[('CE','CE'),('PE','PE')], null=True, blank=True)
    option_entry_price = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)

    # Signals that led to prediction
    pcr_at_entry = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    vix_at_entry = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    gift_nifty_at_entry = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    notes = models.TextField(blank=True, help_text="Why did you take this trade?")

    # Outcome (fill after market close)
    outcome = models.CharField(max_length=10, choices=OUTCOME_CHOICES, default='PENDING')
    actual_close = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    option_exit_price = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    pnl_points = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    lesson_learnt = models.TextField(blank=True, help_text="What did you learn from this trade?")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date', '-created_at']
        verbose_name = "Daily Prediction"
        verbose_name_plural = "Daily Predictions"

    def __str__(self):
        return f"{self.date} {self.index} {self.direction} → {self.outcome}"

    @property
    def is_win(self):
        return self.outcome == 'SUCCESS'

    @property
    def is_loss(self):
        return self.outcome == 'FAILED'

    @classmethod
    def win_rate(cls):
        decided = cls.objects.filter(outcome__in=['SUCCESS', 'FAILED', 'PARTIAL'])
        if not decided.exists():
            return 0
        wins = decided.filter(outcome='SUCCESS').count()
        return round(wins / decided.count() * 100, 1)

    @classmethod
    def streak(cls):
        """Current win/loss streak"""
        recent = list(cls.objects.filter(
            outcome__in=['SUCCESS', 'FAILED']
        ).values_list('outcome', flat=True)[:10])
        if not recent:
            return 0, ''
        last = recent[0]
        count = 0
        for r in recent:
            if r == last:
                count += 1
            else:
                break
        return count, 'W' if last == 'SUCCESS' else 'L'
