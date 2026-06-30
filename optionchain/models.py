import json
from django.db import models


class PredictionSnapshot(models.Model):
    """
    Every signal decision logged as a structured behavioural record.
    This is the core dataset for the learning engine.
    """

    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    index_name = models.CharField(max_length=20, db_index=True)

    # ── Signal decision ──────────────────────────────────────────────────
    signal = models.CharField(max_length=20, db_index=True)  # BUY_CE / BUY_PE / WAIT
    signal_bias = models.CharField(
        max_length=20, default="NEUTRAL"
    )  # BULLISH / BEARISH / NEUTRAL
    confidence = models.FloatField()  # 0-100
    confidence_label = models.CharField(max_length=10, default="MEDIUM")
    signal_strength = models.IntegerField(default=0)  # bull_score or bear_score (abs)
    signal_version = models.CharField(max_length=30, default="v1")

    # ── Market context ───────────────────────────────────────────────────
    market_state = models.CharField(max_length=40, blank=True)
    market_regime = models.CharField(max_length=40, blank=True)

    # ── Prices ───────────────────────────────────────────────────────────
    spot_price = models.FloatField()
    atm_strike = models.FloatField()
    ce_ltp = models.FloatField(null=True, blank=True)
    pe_ltp = models.FloatField(null=True, blank=True)
    straddle = models.FloatField(null=True, blank=True)

    # ── Indicators ───────────────────────────────────────────────────────
    vix = models.FloatField(null=True, blank=True)
    pcr = models.FloatField(null=True, blank=True)
    max_pain = models.FloatField(null=True, blank=True)
    fii_flow = models.CharField(max_length=20, blank=True)

    # ── OI walls ─────────────────────────────────────────────────────────
    oi_call_wall = models.FloatField(null=True, blank=True)
    oi_put_wall = models.FloatField(null=True, blank=True)
    total_call_oi = models.BigIntegerField(null=True, blank=True)
    total_put_oi = models.BigIntegerField(null=True, blank=True)
    atm_iv = models.FloatField(null=True, blank=True)

    # ── Trade levels ─────────────────────────────────────────────────────
    entry_low = models.FloatField(null=True, blank=True)
    entry_high = models.FloatField(null=True, blank=True)
    sl = models.FloatField(null=True, blank=True)
    t1 = models.FloatField(null=True, blank=True)
    t2 = models.FloatField(null=True, blank=True)

    # ── v2 signal engine fields ──────────────────────────────────────────
    trend_strength = models.FloatField(null=True, blank=True)  # 0-100
    trade_permission = models.CharField(
        max_length=30, blank=True
    )  # BUY_CE / WAIT_SIDEWAYS / etc
    wait_reason = models.CharField(max_length=80, blank=True)  # why no trade
    closing_pattern = models.CharField(
        max_length=40, blank=True
    )  # close_near_high / late_selloff / etc

    # ── Scenario probabilities (sum to 100) ─────────────────────────────
    scenario_bullish = models.FloatField(null=True, blank=True)
    scenario_bearish = models.FloatField(null=True, blank=True)
    scenario_sideways = models.FloatField(null=True, blank=True)

    # ── Regime transitions (state machine) ──────────────────────────────
    regime_transitions = models.JSONField(default=list)

    # ── Structured reason (the gold asset for AI training) ──────────────
    reason_json = models.JSONField(default=dict)  # {"pcr":"bearish","vix":"stable",...}
    reason_text = models.TextField(blank=True)  # human-readable summary

    class Meta:
        db_table = "prediction_snapshots"
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["index_name", "timestamp"]),
            models.Index(fields=["signal", "timestamp"]),
            models.Index(fields=["confidence"]),
        ]

    def __str__(self):
        return f"[{self.timestamp:%H:%M}] {self.index_name} {self.signal} ({self.confidence:.0f}%)"


class SignalOutcome(models.Model):
    """
    Tracks what happened AFTER a prediction was made.
    Filled asynchronously by the outcome checker background task.
    """

    prediction = models.OneToOneField(
        PredictionSnapshot,
        on_delete=models.CASCADE,
        related_name="outcome",
    )

    # ── Future spot prices ───────────────────────────────────────────────
    future_spot_5m = models.FloatField(null=True, blank=True)
    future_spot_15m = models.FloatField(null=True, blank=True)
    future_spot_30m = models.FloatField(null=True, blank=True)
    future_spot_60m = models.FloatField(null=True, blank=True)

    # ── Premium extremes ─────────────────────────────────────────────────
    premium_peak = models.FloatField(null=True, blank=True)  # max premium during life
    premium_low = models.FloatField(null=True, blank=True)  # min premium during life
    premium_final = models.FloatField(
        null=True, blank=True
    )  # premium at evaluation time

    # ── Move tracking ────────────────────────────────────────────────────
    max_favorable_move = models.FloatField(
        null=True, blank=True
    )  # max move IN our direction
    max_adverse_move = models.FloatField(null=True, blank=True)  # max move AGAINST us

    # ── Result ───────────────────────────────────────────────────────────
    result = models.CharField(
        max_length=30,
        null=True,
        blank=True,
        help_text="HIT_T1 / HIT_T2 / HIT_SL / EXPIRED / INVALID / OPEN",
    )
    accuracy_score = models.FloatField(null=True, blank=True)  # 0.0 – 1.0

    # ── Direction accuracy components ────────────────────────────────────
    direction_accuracy = models.FloatField(
        null=True, blank=True, help_text="Was direction correct? 0-1"
    )
    entry_quality = models.FloatField(
        null=True, blank=True, help_text="0-1: did premium offer good entry?"
    )
    max_drawdown = models.FloatField(
        null=True, blank=True, help_text="Worst adverse move in points"
    )
    rr_quality = models.FloatField(
        null=True, blank=True, help_text="0-1: did reward/risk pan out?"
    )
    timing_quality = models.FloatField(
        null=True, blank=True, help_text="0-1: was entry timing optimal?"
    )

    # ── Failure analysis ─────────────────────────────────────────────────
    failure_reasons = models.JSONField(
        default=list
    )  # ["vwap_rejection","fii_selloff",...]
    failure_detail = models.TextField(blank=True)

    updated_at = models.DateTimeField(auto_now=True)
    evaluated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "signal_outcomes"

    def __str__(self):
        return f"Outcome({self.result}) for #{self.prediction_id}"


class MarketSessionAnalysis(models.Model):
    """
    Daily summary — one row per (date, index).
    Built by the nightly learning engine.
    """

    date = models.DateField(db_index=True)
    index_name = models.CharField(max_length=20)

    # ── Regime transitions ───────────────────────────────────────────────
    opening_regime = models.CharField(max_length=40, blank=True)
    closing_regime = models.CharField(max_length=40, blank=True)
    regime_transitions = models.JSONField(default=list)  # sequence of regime changes

    # ── Signal quality ───────────────────────────────────────────────────
    best_signal = models.CharField(max_length=20, blank=True)
    worst_signal = models.CharField(max_length=20, blank=True)
    largest_reversal = models.FloatField(null=True, blank=True)
    transition_count = models.IntegerField(default=0)

    # ── Behaviour ────────────────────────────────────────────────────────
    expiry_behavior = models.CharField(max_length=50, blank=True)
    vix_behavior = models.CharField(max_length=50, blank=True)
    signal_accuracy = models.FloatField(null=True, blank=True)  # 0-100%

    total_signals = models.IntegerField(default=0)
    accurate_signals = models.IntegerField(default=0)
    session_notes = models.TextField(blank=True)

    class Meta:
        db_table = "market_session_analysis"
        unique_together = ("date", "index_name")
        ordering = ["-date"]

    def __str__(self):
        return f"{self.date} {self.index_name} acc={self.signal_accuracy}%"


class SignalStateLog(models.Model):
    """
    Tracks signal lifecycle transitions.
    e.g. WAIT → FORMING → BUY_CE → WEAKENING → INVALIDATED → BUY_PE
    """

    timestamp = models.DateTimeField(auto_now_add=True)
    index_name = models.CharField(max_length=20)
    prev_state = models.CharField(max_length=30, blank=True)
    curr_state = models.CharField(max_length=30)
    confidence = models.FloatField(default=0)
    spot = models.FloatField(null=True, blank=True)
    trigger = models.CharField(max_length=60, blank=True)  # why the transition happened
    prediction = models.ForeignKey(
        PredictionSnapshot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="state_transitions",
    )

    class Meta:
        db_table = "signal_state_log"
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["index_name", "timestamp"]),
            models.Index(fields=["curr_state"]),
        ]

    def __str__(self):
        return f"{self.index_name}: {self.prev_state} → {self.curr_state}"
