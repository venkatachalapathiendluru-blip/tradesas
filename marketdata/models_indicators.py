# marketdata/models_indicators.py
"""
Models for Option Buyer Safety System - Technical Indicators
"""

from django.db import models
from decimal import Decimal
import datetime

INDEX_CHOICES = [
    ("NIFTY", "Nifty 50"),
    ("SENSEX", "Sensex 30"),
]


class ATRIndicator(models.Model):
    """
    Average True Range - Volatility Indicator
    Measures market volatility by decomposing the entire range of price movement
    """

    index = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")
    date = models.DateField()
    interval = models.CharField(
        max_length=10,
        choices=[
            ("1d", "Daily"),
            ("5m", "5 Minute"),
            ("1h", "Hourly"),
            ("30m", "30 Minute"),
        ],
        default="1d",
    )

    # ATR Values
    atr_value = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="Current ATR value"
    )
    atr_14 = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="14-period ATR"
    )
    atr_average = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="30-day average ATR"
    )

    # Comparative Metrics
    atr_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, help_text="ATR as % of current price"
    )
    vs_average = models.DecimalField(
        max_digits=5, decimal_places=2, help_text="Current ATR vs 30-day average (%)"
    )

    # Movement Analysis
    current_day_movement = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="Points moved today"
    )
    movement_vs_atr = models.DecimalField(
        max_digits=5, decimal_places=2, help_text="Today's movement as % of ATR"
    )

    # Classification
    volatility_state = models.CharField(
        max_length=20,
        choices=[
            ("LOW", "Low Volatility"),
            ("NORMAL", "Normal Volatility"),
            ("HIGH", "High Volatility"),
            ("EXTREME", "Extreme Volatility"),
        ],
        default="NORMAL",
    )

    # Option Buyer Signal
    safe_for_buying = models.BooleanField(
        default=False, help_text="Is ATR good for option buying?"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("index", "date", "interval")
        ordering = ["-date", "index"]
        indexes = [
            models.Index(fields=["index", "date"]),
            models.Index(fields=["volatility_state"]),
        ]

    def __str__(self):
        return f"{self.index} ATR {self.date} ({self.interval}): {self.atr_14}"


class VIXIndicator(models.Model):
    """
    India VIX - Volatility Index
    Measures market's expectation of volatility over next 30 days
    """

    date = models.DateField(unique=True)

    # VIX Values
    vix_value = models.DecimalField(
        max_digits=6, decimal_places=2, help_text="Current VIX value"
    )
    vix_change = models.DecimalField(
        max_digits=6, decimal_places=2, help_text="Change from previous day"
    )
    vix_change_percent = models.DecimalField(
        max_digits=5, decimal_places=2, help_text="% change"
    )

    # Historical Context
    vix_5day_avg = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    vix_20day_avg = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    vix_52week_high = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    vix_52week_low = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )

    # Percentile Ranking
    vix_percentile = models.DecimalField(
        max_digits=5, decimal_places=2, help_text="VIX percentile rank (0-100)"
    )

    # Trend Analysis
    trend = models.CharField(
        max_length=20,
        choices=[("RISING", "Rising"), ("FALLING", "Falling"), ("STABLE", "Stable")],
        default="STABLE",
    )

    trend_strength = models.IntegerField(
        default=0, help_text="Positive = rising, Negative = falling"
    )

    # Classification
    vix_state = models.CharField(
        max_length=20,
        choices=[
            ("LOW", "Low VIX (<15)"),
            ("MEDIUM", "Medium VIX (15-20)"),
            ("HIGH", "High VIX (20-30)"),
            ("EXTREME", "Extreme VIX (>30)"),
        ],
        default="MEDIUM",
    )

    # Option Buyer Signal
    safe_for_buying = models.BooleanField(
        default=False, help_text="Is VIX condition good for option buying?"
    )

    alert_message = models.TextField(
        blank=True, null=True, help_text="Warning message for traders"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date"]
        indexes = [
            models.Index(fields=["date"]),
            models.Index(fields=["vix_state"]),
        ]

    def __str__(self):
        return f"India VIX {self.date}: {self.vix_value} ({self.vix_state})"


class OpenInterestData(models.Model):
    """
    Open Interest & PCR Data for Option Chain Analysis
    """

    index = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")
    date = models.DateField()
    timestamp = models.DateTimeField()
    expiry_date = models.DateField(help_text="Option expiry being tracked")

    # Spot Price
    spot_price = models.DecimalField(max_digits=10, decimal_places=2)
    atm_strike = models.IntegerField()

    # Call OI Data
    call_oi_total = models.BigIntegerField(help_text="Total Call Open Interest")
    call_oi_change = models.BigIntegerField(help_text="Change in Call OI")
    call_oi_change_percent = models.DecimalField(max_digits=6, decimal_places=2)

    # Put OI Data
    put_oi_total = models.BigIntegerField(help_text="Total Put Open Interest")
    put_oi_change = models.BigIntegerField(help_text="Change in Put OI")
    put_oi_change_percent = models.DecimalField(max_digits=6, decimal_places=2)

    # PCR (Put-Call Ratio)
    pcr_oi = models.DecimalField(
        max_digits=5, decimal_places=3, help_text="Put OI / Call OI"
    )
    pcr_volume = models.DecimalField(
        max_digits=5,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Put Volume / Call Volume",
    )

    # Call Volume
    call_volume_total = models.BigIntegerField(null=True, blank=True)
    call_volume_change = models.BigIntegerField(null=True, blank=True)

    # Put Volume
    put_volume_total = models.BigIntegerField(null=True, blank=True)
    put_volume_change = models.BigIntegerField(null=True, blank=True)

    # Max Pain
    max_pain_strike = models.IntegerField(null=True, blank=True)

    # OI Analysis
    oi_interpretation = models.CharField(
        max_length=50,
        choices=[
            ("CALL_BUILDUP", "Call Long Buildup"),
            ("CALL_UNWINDING", "Call Long Unwinding"),
            ("CALL_SHORT_BUILDUP", "Call Short Buildup"),
            ("CALL_SHORT_COVERING", "Call Short Covering"),
            ("PUT_BUILDUP", "Put Long Buildup"),
            ("PUT_UNWINDING", "Put Long Unwinding"),
            ("PUT_SHORT_BUILDUP", "Put Short Buildup"),
            ("PUT_SHORT_COVERING", "Put Short Covering"),
            ("NEUTRAL", "Neutral"),
        ],
        default="NEUTRAL",
    )

    # Market Sentiment
    sentiment = models.CharField(
        max_length=20,
        choices=[
            ("BULLISH", "Bullish"),
            ("BEARISH", "Bearish"),
            ("NEUTRAL", "Neutral"),
        ],
        default="NEUTRAL",
    )

    # Option Buyer Signal
    safe_for_call_buying = models.BooleanField(default=False)
    safe_for_put_buying = models.BooleanField(default=False)

    notes = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("index", "timestamp", "expiry_date")
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["index", "date"]),
            models.Index(fields=["timestamp"]),
        ]

    def __str__(self):
        return f"{self.index} OI {self.timestamp:%Y-%m-%d %H:%M} PCR: {self.pcr_oi}"


class ImpliedVolatilityData(models.Model):
    """
    Implied Volatility Data for ATM Options
    """

    index = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")
    date = models.DateField()
    timestamp = models.DateTimeField()
    expiry_date = models.DateField()

    # ATM Strike Info
    spot_price = models.DecimalField(max_digits=10, decimal_places=2)
    atm_strike = models.IntegerField()

    # Call IV
    call_iv = models.DecimalField(
        max_digits=6, decimal_places=2, help_text="ATM Call IV"
    )
    call_iv_change = models.DecimalField(
        max_digits=6, decimal_places=2, help_text="IV change"
    )
    call_iv_percentile = models.DecimalField(
        max_digits=5, decimal_places=2, help_text="IV percentile (0-100)"
    )

    # Put IV
    put_iv = models.DecimalField(max_digits=6, decimal_places=2, help_text="ATM Put IV")
    put_iv_change = models.DecimalField(
        max_digits=6, decimal_places=2, help_text="IV change"
    )
    put_iv_percentile = models.DecimalField(
        max_digits=5, decimal_places=2, help_text="IV percentile (0-100)"
    )

    # Average ATM IV
    avg_atm_iv = models.DecimalField(max_digits=6, decimal_places=2)
    avg_atm_iv_change = models.DecimalField(max_digits=6, decimal_places=2)

    # IV Rank (based on 52-week high/low)
    iv_rank = models.DecimalField(
        max_digits=5, decimal_places=2, help_text="IV Rank (0-100)"
    )

    iv_52week_high = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    iv_52week_low = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )

    # IV State
    iv_state = models.CharField(
        max_length=20,
        choices=[
            ("EXTREMELY_LOW", "Extremely Low IV"),
            ("LOW", "Low IV"),
            ("NORMAL", "Normal IV"),
            ("HIGH", "High IV"),
            ("EXTREMELY_HIGH", "Extremely High IV"),
        ],
        default="NORMAL",
    )

    # IV Trend
    iv_trend = models.CharField(
        max_length=20,
        choices=[("RISING", "Rising"), ("FALLING", "Falling"), ("STABLE", "Stable")],
        default="STABLE",
    )

    # IV Crush Detection
    iv_crush_detected = models.BooleanField(
        default=False, help_text="Has IV crush occurred?"
    )

    iv_crush_severity = models.CharField(
        max_length=20,
        choices=[
            ("NONE", "No Crush"),
            ("MILD", "Mild Crush"),
            ("MODERATE", "Moderate Crush"),
            ("SEVERE", "Severe Crush"),
        ],
        default="NONE",
    )

    # Option Buyer Signal
    safe_for_buying = models.BooleanField(
        default=False, help_text="Is IV favorable for option buying?"
    )

    alert_message = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("index", "timestamp", "expiry_date")
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["index", "date"]),
            models.Index(fields=["timestamp"]),
            models.Index(fields=["iv_state"]),
        ]

    def __str__(self):
        return f"{self.index} IV {self.timestamp:%Y-%m-%d %H:%M} ATM: {self.avg_atm_iv}"


class MarketStructure(models.Model):
    """
    Automated Market Structure Detection
    Identifies trend patterns, breakouts, consolidations
    """

    index = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")
    date = models.DateField()
    interval = models.CharField(
        max_length=10,
        choices=[
            ("5m", "5 Minute"),
            ("15m", "15 Minute"),
            ("30m", "30 Minute"),
            ("1h", "Hourly"),
            ("1d", "Daily"),
        ],
        default="5m",
    )

    # Current Price Info
    current_price = models.DecimalField(max_digits=10, decimal_places=2)

    # Swing Points
    last_higher_high = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    last_higher_low = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    last_lower_high = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    last_lower_low = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )

    # Structure Type
    structure_type = models.CharField(
        max_length=30,
        choices=[
            ("UPTREND", "Uptrend (HH + HL)"),
            ("DOWNTREND", "Downtrend (LH + LL)"),
            ("CONSOLIDATION", "Consolidation"),
            ("RANGE_BOUND", "Range Bound"),
            ("BREAKOUT_UP", "Breakout (Upside)"),
            ("BREAKDOWN", "Breakdown (Downside)"),
            ("REVERSAL_UP", "Reversal (Bullish)"),
            ("REVERSAL_DOWN", "Reversal (Bearish)"),
            ("NEUTRAL", "Neutral"),
        ],
        default="NEUTRAL",
    )

    # Trend Strength
    trend_strength = models.IntegerField(
        default=0, help_text="0-100, higher = stronger trend"
    )

    # Support & Resistance
    nearest_support = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    nearest_resistance = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )

    # Breakout Detection
    breakout_level = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    breakout_confirmed = models.BooleanField(default=False)
    breakout_direction = models.CharField(
        max_length=10,
        choices=[("UP", "Upside"), ("DOWN", "Downside"), ("NONE", "No Breakout")],
        default="NONE",
    )

    # Consolidation Zone
    consolidation_upper = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    consolidation_lower = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    consolidation_duration = models.IntegerField(
        default=0, help_text="Number of candles in consolidation"
    )

    # Volume Analysis
    volume_spike = models.BooleanField(default=False)
    volume_vs_average = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Current volume vs 20-period average",
    )

    # Option Buyer Signals
    safe_for_call_buying = models.BooleanField(default=False)
    safe_for_put_buying = models.BooleanField(default=False)
    avoid_trading = models.BooleanField(
        default=False, help_text="Range-bound, avoid options"
    )

    # Reasoning
    structure_notes = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("index", "date", "interval")
        ordering = ["-date", "index"]
        indexes = [
            models.Index(fields=["index", "date"]),
            models.Index(fields=["structure_type"]),
        ]

    def __str__(self):
        return f"{self.index} Structure {self.date} ({self.interval}): {self.structure_type}"


class OptionBuyerSafetyScore(models.Model):
    """
    Main Safety Engine Score - Aggregates all indicators
    Provides final verdict on option buying safety
    """

    index = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")
    timestamp = models.DateTimeField()
    date = models.DateField()

    # Individual Scores (0-100)
    atr_score = models.IntegerField(default=0)
    vix_score = models.IntegerField(default=0)
    oi_score = models.IntegerField(default=0)
    iv_score = models.IntegerField(default=0)
    structure_score = models.IntegerField(default=0)

    # Overall Safety Score (0-100)
    overall_score = models.IntegerField(default=0, help_text="Final safety score")

    # Verdict
    verdict = models.CharField(
        max_length=50,
        choices=[
            ("SAFE_CALL", "SAFE TO BUY CALLS"),
            ("SAFE_PUT", "SAFE TO BUY PUTS"),
            ("UNSAFE_RANGEBOUND", "UNSAFE - RANGE-BOUND DAY"),
            ("UNSAFE_LOW_VOL", "UNSAFE - LOW VOLATILITY"),
            ("UNSAFE_LOW_ATR", "UNSAFE - LOW ATR"),
            ("UNSAFE_OI_CONFLICT", "UNSAFE - CONTRADICTING OI SIGNALS"),
            ("UNSAFE_IV_CRUSH", "UNSAFE - IV CRUSH DETECTED"),
            ("UNSAFE_VIX_FALLING", "UNSAFE - VIX COLLAPSING"),
            ("NEUTRAL", "NEUTRAL - WAIT & WATCH"),
        ],
        default="NEUTRAL",
    )

    # Risk Level
    risk_level = models.CharField(
        max_length=20,
        choices=[
            ("LOW", "Low Risk"),
            ("MEDIUM", "Medium Risk"),
            ("HIGH", "High Risk"),
            ("EXTREME", "Extreme Risk"),
        ],
        default="MEDIUM",
    )

    # Suggested Action
    suggested_side = models.CharField(
        max_length=20,
        choices=[
            ("CALL", "Buy Call Options"),
            ("PUT", "Buy Put Options"),
            ("BOTH", "Both Sides Risky"),
            ("NONE", "Stay Out"),
        ],
        default="NONE",
    )

    # Reasoning (AI-like explanation)
    reasoning = models.TextField(help_text="Detailed explanation of the score")

    # Key Factors
    positive_factors = models.JSONField(
        default=list, help_text="List of positive signals"
    )
    negative_factors = models.JSONField(
        default=list, help_text="List of negative signals"
    )

    # Confidence
    confidence_level = models.IntegerField(default=50, help_text="0-100")

    # Related Data (Foreign Keys)
    atr_data = models.ForeignKey(
        ATRIndicator, on_delete=models.SET_NULL, null=True, blank=True
    )
    vix_data = models.ForeignKey(
        VIXIndicator, on_delete=models.SET_NULL, null=True, blank=True
    )
    oi_data = models.ForeignKey(
        OpenInterestData, on_delete=models.SET_NULL, null=True, blank=True
    )
    iv_data = models.ForeignKey(
        ImpliedVolatilityData, on_delete=models.SET_NULL, null=True, blank=True
    )
    structure_data = models.ForeignKey(
        MarketStructure, on_delete=models.SET_NULL, null=True, blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("index", "timestamp")
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["index", "date"]),
            models.Index(fields=["timestamp"]),
            models.Index(fields=["verdict"]),
            models.Index(fields=["overall_score"]),
        ]

    def __str__(self):
        return f"{self.index} Safety {self.timestamp:%Y-%m-%d %H:%M}: {self.overall_score}/100 ({self.verdict})"
