from django.db import models
from decimal import Decimal


class OptionReversal(models.Model):
    INDEX_CHOICES = [
        ("NIFTY", "Nifty 50"),
        ("SENSEX", "Sensex 30"),
    ]

    index = models.CharField(max_length=10, choices=INDEX_CHOICES)
    interval = models.CharField(max_length=10, default="1d")

    reversal_date = models.DateField()
    from_trend = models.CharField(
        max_length=10, choices=[("Bullish", "Bullish"), ("Bearish", "Bearish")]
    )
    to_trend = models.CharField(
        max_length=10, choices=[("Bullish", "Bullish"), ("Bearish", "Bearish")]
    )

    prev_streak_days = models.IntegerField(default=0)
    new_streak_days = models.IntegerField(default=0)
    prev_change = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    new_change = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    momentum_bias = models.CharField(
        max_length=20,
        choices=[
            ("BUY_CE", "Call Bias (Buy CE)"),
            ("BUY_PE", "Put Bias (Buy PE)"),
            ("NEUTRAL", "Neutral / Avoid"),
        ],
        default="NEUTRAL",
    )

    # === NEW: Strike Price Recommendations ===
    spot_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Current spot price",
    )
    atm_strike = models.IntegerField(
        null=True, blank=True, help_text="At The Money strike"
    )
    itm_strike = models.IntegerField(
        null=True, blank=True, help_text="In The Money strike"
    )
    otm_strike = models.IntegerField(
        null=True, blank=True, help_text="Out of The Money strike"
    )
    deep_otm_strike = models.IntegerField(
        null=True, blank=True, help_text="Deep OTM strike for aggressive traders"
    )

    # === NEW: Entry & Exit Levels ===
    entry_price_min = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Minimum entry premium",
    )
    entry_price_max = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Maximum entry premium",
    )
    target_1 = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="First target (50% gain)",
    )
    target_2 = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Second target (100% gain)",
    )
    target_3 = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Third target (200% gain)",
    )
    stop_loss = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Stop loss level",
    )

    # === NEW: Risk/Reward Metrics ===
    risk_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True, help_text="Risk per lot"
    )
    reward_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Potential reward",
    )
    risk_reward_ratio = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True, help_text="R:R ratio"
    )

    # === NEW: Confidence & Success Metrics ===
    confidence_score = models.IntegerField(
        null=True, blank=True, default=50, help_text="Confidence % (0-100)"
    )
    win_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Historical win rate %",
    )

    # === NEW: Expiry Recommendation ===
    recommended_expiry = models.DateField(
        null=True, blank=True, help_text="Recommended expiry date"
    )
    days_to_expiry = models.IntegerField(
        null=True, blank=True, help_text="Days until expiry"
    )

    # === NEW: Greeks (Simplified estimates) ===
    delta = models.DecimalField(
        max_digits=4, decimal_places=3, null=True, blank=True, help_text="Delta (0-1)"
    )
    theta = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Theta (daily decay)",
    )
    vega = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Vega (IV sensitivity)",
    )
    gamma = models.DecimalField(
        max_digits=6,
        decimal_places=4,
        null=True,
        blank=True,
        help_text="Gamma (acceleration)",
    )

    # === NEW: Market Structure ===
    pcr_ratio = models.DecimalField(
        max_digits=5,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Put-Call Ratio",
    )
    max_pain_strike = models.IntegerField(
        null=True, blank=True, help_text="Max pain level"
    )
    iv_percentile = models.IntegerField(
        null=True, blank=True, help_text="IV percentile (0-100)"
    )

    # === NEW: Pivot Levels ===
    pivot = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    resistance_1 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    resistance_2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    support_1 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    support_2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )

    # === BACKTEST TRACKING FIELDS ===
    backtest_status = models.CharField(
        max_length=20,
        choices=[
            ("PENDING", "Pending Backtest"),
            ("COMPLETED", "Backtest Completed"),
            ("NO_DATA", "Insufficient Data"),
        ],
        default="PENDING",
        help_text="Backtest processing status",
    )
    result = models.CharField(
        max_length=10,
        choices=[
            ("PASS", "Target Hit"),
            ("FAIL", "Stop Loss Hit"),
            ("HOLD", "No Clear Outcome"),
            ("EXPIRED", "Expired Without Hit"),
        ],
        default="HOLD",
        help_text="Backtest outcome",
    )
    hit_target = models.CharField(
        max_length=10,
        choices=[
            ("T1", "Target 1 Hit"),
            ("T2", "Target 2 Hit"),
            ("T3", "Target 3 Hit"),
            ("SL", "Stop Loss Hit"),
            ("NONE", "None Hit"),
        ],
        null=True,
        blank=True,
        help_text="Which level was hit first",
    )
    time_to_hit = models.DurationField(
        null=True, blank=True, help_text="Time taken to hit target/SL"
    )
    max_premium = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Highest premium achieved during backtest period",
    )
    min_premium = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Lowest premium achieved during backtest period",
    )
    profit_pct = models.DecimalField(
        max_digits=6, decimal_places=2, default=0, help_text="Maximum profit % reached"
    )
    drawdown_pct = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=0,
        help_text="Maximum drawdown % from entry",
    )
    backtest_date = models.DateField(
        null=True, blank=True, help_text="When backtest was last run"
    )
    predicted_success_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Predicted success rate based on historical similar signals",
    )
    prediction_reliability = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Composite reliability score (0-100) based on confidence, historical success, and risk",
    )

    remarks = models.TextField(blank=True, null=True)
    updated_at = models.DateTimeField(auto_now=True)

    # ── Outcome tracking (auto-filled by track_signal_outcomes command) ──
    actual_next_close = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Actual market close on outcome date",
    )
    actual_change_pct = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="% change on outcome date",
    )
    direction_correct = models.BooleanField(
        null=True,
        blank=True,
        help_text="True if predicted direction matched actual market move",
    )
    outcome_date = models.DateField(
        null=True, blank=True, help_text="Date on which the outcome was evaluated"
    )

    class Meta:
        ordering = ["-reversal_date"]
        unique_together = (
            "index",
            "interval",
            "reversal_date",
            "from_trend",
            "to_trend",
        )

    def __str__(self):
        return f"{self.index} {self.interval} {self.reversal_date} ({self.from_trend} → {self.to_trend})"

    @property
    def option_signal(self):
        if self.to_trend == "Bullish":
            return "BUY_CE"
        elif self.to_trend == "Bearish":
            return "BUY_PE"
        return "NEUTRAL"

    @property
    def trade_confidence(self):
        if self.momentum_bias == "BUY_CE" and self.to_trend == "Bullish":
            return "Strong Bullish"
        elif self.momentum_bias == "BUY_PE" and self.to_trend == "Bearish":
            return "Strong Bearish"
        elif self.momentum_bias == "BUY_CE" and self.to_trend == "Bearish":
            return "Weak / Conflict"
        elif self.momentum_bias == "BUY_PE" and self.to_trend == "Bullish":
            return "Weak / Conflict"
        else:
            return "Neutral"

    @property
    def recommended_strike(self):
        """Return the recommended strike (OTM for better R:R)"""
        return self.otm_strike or self.atm_strike

    @property
    def signal_color(self):
        """Color code for UI"""
        if self.confidence_score and self.confidence_score >= 80:
            return "green" if self.momentum_bias == "BUY_CE" else "red"
        elif self.confidence_score and self.confidence_score >= 50:
            return "yellow"
        return "gray"

    @property
    def signal_emoji(self):
        """Emoji for quick visual reference"""
        if self.momentum_bias == "BUY_CE":
            return (
                "🚀" if self.confidence_score and self.confidence_score >= 80 else "📈"
            )
        elif self.momentum_bias == "BUY_PE":
            return (
                "🔻" if self.confidence_score and self.confidence_score >= 80 else "📉"
            )
        return "⚪"

    @property
    def theta_warning(self):
        """Check if theta decay is too high"""
        if self.theta and abs(float(self.theta)) > 20:
            return True
        return False


class OptionTrade(models.Model):
    """Track actual trades taken based on reversal signals"""

    STATUS_CHOICES = [
        ("PLANNED", "Planned"),
        ("OPEN", "Open"),
        ("TARGET_1_HIT", "Target 1 Hit"),
        ("TARGET_2_HIT", "Target 2 Hit"),
        ("TARGET_3_HIT", "Target 3 Hit"),
        ("STOPPED_OUT", "Stopped Out"),
        ("CLOSED", "Closed"),
        ("CANCELLED", "Cancelled"),
    ]

    OPTION_TYPE_CHOICES = [
        ("CE", "Call Option"),
        ("PE", "Put Option"),
    ]

    reversal = models.ForeignKey(
        OptionReversal, on_delete=models.CASCADE, related_name="trades"
    )

    # Trade Details
    option_type = models.CharField(max_length=2, choices=OPTION_TYPE_CHOICES)
    strike_price = models.IntegerField(help_text="Strike price traded")
    expiry_date = models.DateField()

    # Entry
    entry_date = models.DateField()
    entry_time = models.TimeField(null=True, blank=True)
    entry_premium = models.DecimalField(max_digits=10, decimal_places=2)
    quantity = models.IntegerField(default=1, help_text="Number of lots")

    # Exit
    exit_date = models.DateField(null=True, blank=True)
    exit_time = models.TimeField(null=True, blank=True)
    exit_premium = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )

    # P&L
    profit_loss = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    profit_loss_percent = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )

    # Status
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="PLANNED")

    # Notes
    entry_notes = models.TextField(
        blank=True, null=True, help_text="Why you entered this trade"
    )
    exit_notes = models.TextField(blank=True, null=True, help_text="Why you exited")
    lessons_learned = models.TextField(blank=True, null=True)

    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-entry_date", "-entry_time"]

    def __str__(self):
        return f"{self.reversal.index} {self.strike_price} {self.option_type} - {self.status}"

    def save(self, *args, **kwargs):
        # Auto-calculate P&L if exit premium is set
        if self.exit_premium and self.entry_premium:
            pl_per_unit = float(self.exit_premium - self.entry_premium)
            self.profit_loss = Decimal(str(pl_per_unit * self.quantity))
            if self.entry_premium > 0:
                self.profit_loss_percent = Decimal(
                    str((pl_per_unit / float(self.entry_premium)) * 100)
                )
        super().save(*args, **kwargs)


class ReliabilityHistory(models.Model):
    """
    Track Prediction Reliability Index (PRI) evolution over time

    Stores snapshots of PRI calculations as market conditions change,
    enabling:
    - Real-time PRI tracking
    - Historical trend analysis
    - Correlation with market movements
    - Adaptive learning feedback
    """

    signal = models.ForeignKey(
        OptionReversal,
        on_delete=models.CASCADE,
        related_name="reliability_history",
        help_text="The signal being tracked",
    )

    # PRI and Components
    pri = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        help_text="Prediction Reliability Index at this timestamp",
    )
    confidence_score = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Adjusted confidence score at this time",
    )
    historical_success = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Historical success rate component",
    )

    # Market Data
    ltp = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="Last Traded Price at snapshot time"
    )
    iv = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Implied Volatility percentage",
    )
    spot_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Underlying spot price",
    )

    # Risk Metrics
    drawdown = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        help_text="Current drawdown percentage from entry",
    )
    distance_from_entry = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Percentage distance from entry price",
    )

    # Change Indicators
    pri_change = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Change in PRI since last snapshot",
    )
    ltp_change_pct = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="LTP percentage change since last snapshot",
    )

    # Timestamp
    timestamp = models.DateTimeField(
        auto_now_add=True, db_index=True, help_text="When this snapshot was taken"
    )

    # Metadata
    snapshot_type = models.CharField(
        max_length=20,
        default="AUTO",
        choices=[
            ("AUTO", "Automatic Update"),
            ("MANUAL", "Manual Trigger"),
            ("EVENT", "Market Event Triggered"),
            ("BACKFILL", "Historical Backfill"),
        ],
        help_text="How this snapshot was created",
    )

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["signal", "-timestamp"]),
            models.Index(fields=["timestamp"]),
        ]
        verbose_name = "Reliability History"
        verbose_name_plural = "Reliability Histories"

    def __str__(self):
        return f"{self.signal.index} {self.signal.momentum_bias} @ {self.timestamp.strftime('%H:%M')} - PRI: {self.pri}"

    @property
    def pri_trend(self):
        """Get trend indicator for PRI"""
        if self.pri_change is None:
            return "STABLE"
        change = float(self.pri_change)
        if change > 2:
            return "RISING"
        elif change < -2:
            return "DECLINING"
        return "STABLE"

    @property
    def trend_emoji(self):
        """Emoji representation of trend"""
        trend = self.pri_trend
        if trend == "RISING":
            return "📈"
        elif trend == "DECLINING":
            return "📉"
        return "➡️"

    @property
    def days_held(self):
        if self.exit_date:
            return (self.exit_date - self.entry_date).days
        from datetime import date

        return (date.today() - self.entry_date).days

    @property
    def trade_label(self):
        """Visual label for the trade"""
        if self.status == "TARGET_3_HIT":
            return "🎯🎯🎯 Triple Target!"
        elif self.status == "TARGET_2_HIT":
            return "🎯🎯 Double Target!"
        elif self.status == "TARGET_1_HIT":
            return "🎯 Target Hit"
        elif self.status == "STOPPED_OUT":
            return "🛑 Stopped Out"
        elif self.status == "OPEN":
            return "🔄 Active"
        return "📝 Planned"
