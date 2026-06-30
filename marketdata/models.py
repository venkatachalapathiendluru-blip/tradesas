# marketdata/models.py
from django.db import models

# Import daily pattern model
from .models_daily_patterns import DailyMarketPattern

# -------------------------------
# Market Record Model
# -------------------------------
INDEX_CHOICES = [
    ("NIFTY", "Nifty 50"),
    ("SENSEX", "Sensex 30"),
]


class MarketRecord(models.Model):
    INDEX_CHOICES = [
        ("NIFTY", "Nifty 50"),
        ("SENSEX", "Sensex 30"),
    ]
    index = models.CharField(max_length=10, choices=INDEX_CHOICES, default="NIFTY")
    date = models.DateField()
    hour = models.TimeField(blank=True, null=True)
    interval = models.CharField(max_length=10)

    # ✅ Generic OHLC fields
    open = models.DecimalField(max_digits=10, decimal_places=2)
    high = models.DecimalField(max_digits=10, decimal_places=2)
    low = models.DecimalField(max_digits=10, decimal_places=2)
    close = models.DecimalField(max_digits=10, decimal_places=2)
    points = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    fii_buy = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    fii_sell = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    fii_net = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    dii_buy = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    dii_sell = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    dii_net = models.DecimalField(max_digits=15, decimal_places=2, default=0)

    pcr = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    volume = models.BigIntegerField(null=True, blank=True)
    vix = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    global_markets = models.TextField(default="", blank=True)
    important_news = models.TextField(default="", blank=True)

    summary_en = models.TextField(blank=True, null=True)
    summary_hi = models.TextField(blank=True, null=True)
    summary_te = models.TextField(blank=True, null=True)
    summary_ta = models.TextField(blank=True, null=True)
    summary_kn = models.TextField(blank=True, null=True)

    decision = models.CharField(
        max_length=10,
        choices=[
            ("Bullish", "Bullish"),
            ("Bearish", "Bearish"),
            ("Neutral", "Neutral"),
        ],
        default="Neutral",
    )

    class Meta:
        unique_together = ("index", "date", "hour", "interval")  # ✅ FIXED
        ordering = ["-date", "hour"]

    def __str__(self):
        return f"{self.index} {self.date} {self.hour or ''} ({self.interval})"

    @property
    def calculated_decision(self):
        if self.points > 0:
            return "Bullish"
        elif self.points < 0:
            return "Bearish"
        return "Neutral"

    # ---- Properties ----
    @property
    def hourly_set_calculated(self):
        return self._get_interval_records("1h")

    @property
    def m30_set_calculated(self):
        return self._get_interval_records("30m")

    @property
    def m5_set_calculated(self):
        return self._get_interval_records("5m")

    @property
    def m2_set_calculated(self):
        return self._get_interval_records("2m")

    # ---- Internal helper ----
    def _get_interval_records(self, interval):
        qs = MarketRecord.objects.filter(
            index=self.index,  # ✅ make sure only same index
            date=self.date,
            interval=interval,
        ).order_by("hour")

        prev_close = None
        for r in qs:
            r.points = (
                0
                if prev_close is None
                else round(float(r.close) - float(prev_close), 2)
            )

            prev_close = r.close
        return qs


# models.py
import datetime
from django.db import models


def get_next_expiry(index="NIFTY"):
    """NIFTY expires Thursday (weekday=3), SENSEX expires Friday (weekday=4)."""
    today = datetime.date.today()
    expiry_weekday = 4 if str(index).upper() == "SENSEX" else 3
    days_ahead = (expiry_weekday - today.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return today + datetime.timedelta(days=days_ahead)


class NightPlanLog(models.Model):
    """One row per night plan generated. Outcome auto-resolved the next trading day."""

    OUTCOME_CHOICES = [
        ("PENDING", "Pending"),
        ("HIT_TARGET", "Hit Target"),
        ("HIT_SL", "Hit Stop Loss"),
        ("EXPIRED", "Expired (no fill)"),
        ("WAIT", "Wait — no trade"),
        ("GAP_INVALIDATED", "Gap Opening Invalidated"),
        ("STOP_HUNT", "Stop Hunt — direction correct"),
    ]

    FAILURE_REASON_CHOICES = [
        ("", "None"),
        ("GAP_UP_OPEN", "Gap Up Opening"),
        ("GAP_DOWN_OPEN", "Gap Down Opening"),
        ("NEWS_EVENT", "Macro/News Event"),
        ("IV_CRUSH", "IV Crush"),
        ("STOP_HUNT", "Stop Hunt — SL swept then reversed"),
        ("TREND_REVERSAL", "Trend Reversal"),
        ("WEAK_SIGNAL", "Weak confidence signal"),
    ]

    date = models.DateField()  # date plan was generated (for next-day trade)
    index = models.CharField(max_length=12)
    bias = models.CharField(max_length=30)  # BULLISH / BEARISH / SIDEWAYS
    permission = models.CharField(max_length=20)  # BUY_CE / BUY_PE / WAIT
    confidence = models.IntegerField(default=0)
    strike = models.IntegerField(null=True, blank=True)
    side = models.CharField(max_length=4, null=True, blank=True)  # CE / PE
    entry_lo = models.FloatField(null=True, blank=True)
    entry_hi = models.FloatField(null=True, blank=True)
    stop_loss = models.FloatField(null=True, blank=True)
    target1 = models.FloatField(null=True, blank=True)
    spot = models.FloatField(null=True, blank=True)  # spot at generation time
    outcome = models.CharField(
        max_length=20, choices=OUTCOME_CHOICES, default="PENDING"
    )
    outcome_spot = models.FloatField(null=True, blank=True)  # next-day closing spot
    open_spot = models.FloatField(
        null=True, blank=True
    )  # next-day opening spot (gap detection)
    gap_pct = models.FloatField(
        null=True, blank=True
    )  # gap % at open vs prev close (+ve=gap up)
    exit_premium = models.FloatField(
        null=True, blank=True
    )  # BS-estimated premium at next-day close
    failure_reason = models.CharField(
        max_length=20, choices=FAILURE_REASON_CHOICES, blank=True, default=""
    )
    failure_note = models.CharField(max_length=300, blank=True, default="")
    notes = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "index"]
        unique_together = [["date", "index"]]

    def __str__(self):
        return f"{self.date} {self.index} {self.permission} → {self.outcome}"


class TradePlan(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    level = models.FloatField()
    direction = models.CharField(
        max_length=10, choices=[("Long", "Long"), ("Short", "Short")]
    )
    entry_price = models.FloatField()
    stop_loss = models.FloatField()
    target = models.FloatField()
    confidence = models.FloatField()
    status = models.CharField(max_length=20, default="Pending")
    pcr = models.FloatField(null=True, blank=True)
    fii_signal = models.CharField(max_length=20, null=True, blank=True)
    dii_signal = models.CharField(max_length=20, null=True, blank=True)
    option_sentiment = models.CharField(max_length=20, null=True, blank=True)
    signals = models.JSONField(default=dict)

    # ✅ New field
    expiry = models.DateField(default=get_next_expiry)


class TradePlanOption(models.Model):
    """
    Individual option leg within a TradePlan.
    Renamed from OptionTrade (2026-06-30) to avoid name collision with
    option_reversal.OptionTrade (trade journal for reversal signals).
    """
    trade_plan = models.ForeignKey(
        TradePlan, on_delete=models.CASCADE, related_name="options"
    )
    strike = models.IntegerField()
    type = models.CharField(max_length=4, choices=[("CALL", "CALL"), ("PUT", "PUT")])
    ltp = models.FloatField()
    stop_loss = models.FloatField()
    target = models.FloatField()
    status = models.CharField(max_length=20, default="Pending")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "marketdata_optiontrade"  # keep existing table name — no data migration needed


# Backward-compat alias — remove after all callsites updated
OptionTrade = TradePlanOption


class Prediction(models.Model):
    timestamp = models.DateTimeField(auto_now_add=True)
    interval = models.CharField(
        max_length=10,
        choices=[("30m", "30 Minutes"), ("1h", "Hourly"), ("1d", "Daily")],
    )
    strike = models.IntegerField(default=0)
    price_at_prediction = models.DecimalField(max_digits=10, decimal_places=2)

    predicted_trend = models.CharField(
        max_length=10,
        choices=[
            ("Bullish", "Bullish"),
            ("Bearish", "Bearish"),
            ("Neutral", "Neutral"),
        ],
    )

    entry = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    stoploss = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    target = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    lots = models.CharField(max_length=20, default="Min 1 / Max 5")

    result = models.CharField(
        max_length=10,
        choices=[
            ("Pending", "Pending"),
            ("Profit", "Profit"),
            ("Loss", "Loss"),
            ("Neutral", "Neutral"),
        ],
        default="Pending",
    )

    def __str__(self):
        return f"{self.timestamp} - {self.interval} - {self.predicted_trend} ({self.result})"


from django.db import models


class MarketNews(models.Model):
    # --- Basic fields ---
    title = models.CharField(max_length=500)
    content = models.TextField(blank=True, null=True)
    source = models.CharField(max_length=200, blank=True, null=True)
    published_dt = models.DateTimeField(null=True, blank=True)
    link = models.URLField(max_length=500, blank=True, null=True)

    # --- Sentiment / Impact ---
    sentiment = models.CharField(
        max_length=10,
        choices=[
            ("Positive", "Positive"),
            ("Negative", "Negative"),
            ("Neutral", "Neutral"),
        ],
        default="Neutral",
    )
    impact_score = models.FloatField(
        default=0.0
    )  # -1 strong negative, +1 strong positive
    summary = models.TextField(blank=True, null=True)  # short actionable summary

    # --- Sector tagging (Auto, IT, Banking etc.) ---
    sectors = models.JSONField(default=list, blank=True)
    # ✅ Stores detected sectors as a list ["Banking", "IT"]

    # --- Pre-translated fields ---
    title_te = models.TextField(blank=True, null=True)
    title_hi = models.TextField(blank=True, null=True)
    title_ta = models.TextField(blank=True, null=True)
    title_kn = models.TextField(blank=True, null=True)
    title_ml = models.TextField(blank=True, null=True)

    content_te = models.TextField(blank=True, null=True)
    content_hi = models.TextField(blank=True, null=True)
    content_ta = models.TextField(blank=True, null=True)
    content_kn = models.TextField(blank=True, null=True)
    content_ml = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ["-published_dt"]
        indexes = [
            models.Index(fields=["published_dt"]),
            models.Index(fields=["sentiment"]),
            models.Index(fields=["impact_score"]),
        ]

    def __str__(self):
        return f"{self.title} ({self.sentiment}, {self.published_dt.date() if self.published_dt else ''})"


# marketdata/models.py


class FiiDiiRecord(models.Model):
    date = models.DateField(unique=True)
    fii_buy = models.FloatField()
    fii_sell = models.FloatField()
    fii_net = models.FloatField()
    dii_buy = models.FloatField()
    dii_sell = models.FloatField()
    dii_net = models.FloatField()

    # --- new fields ---
    total_z = models.FloatField(
        default=0.0, help_text="Normalized score of fii+dii net"
    )
    matched = models.BooleanField(
        default=False, help_text="MarketRecord decision matches impact or not"
    )
    suggestion_text = models.TextField(
        blank=True, null=True, help_text="Trading suggestion"
    )

    @property
    def market_impact(self):
        total_net = self.fii_net + self.dii_net
        if total_net > 0:
            return "Bullish 📈"
        elif total_net < 0:
            return "Bearish 📉"
        return "Neutral ➖"

    def __str__(self):
        return f"{self.date} | FII Net: {self.fii_net} | DII Net: {self.dii_net}"


class MarketTrap(models.Model):
    date = models.DateField()
    trap_detected = models.BooleanField(default=False)
    trap_type = models.CharField(max_length=50, blank=True)
    confidence = models.FloatField(default=0.0)
    fii_dii_signal = models.CharField(max_length=50, blank=True)
    future_decision = models.CharField(max_length=50, blank=True)
    stop_loss_support = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    stop_loss_resistance = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    related_news = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"{self.date} | Trap: {self.trap_detected} | Type: {self.trap_type} | Decision: {self.future_decision}"


class OptionChain(models.Model):
    index = models.CharField(
        max_length=20,
        default="NIFTY",
        choices=[("NIFTY", "NIFTY"), ("SENSEX", "SENSEX")],
    )
    expiry_date = models.DateField(null=True, blank=True)
    strike_price = models.DecimalField(max_digits=10, decimal_places=2)
    call_ltp = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    call_oi = models.IntegerField(null=True, blank=True)
    call_iv = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    put_ltp = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    put_oi = models.IntegerField(null=True, blank=True)
    put_iv = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("index", "expiry_date", "strike_price")
        ordering = ["-expiry_date", "strike_price"]

    def __str__(self):
        return f"{self.index} {self.expiry_date} {self.strike_price}"


class Order(models.Model):
    ORDER_TYPES = (
        ("BUY", "Buy"),
        ("SELL", "Sell"),
    )
    INSTRUMENT_TYPES = (
        ("OPTION", "Option"),
        ("EQUITY", "Equity"),
    )
    STATUS_CHOICES = (
        ("OPEN", "Open"),
        ("EXECUTED", "Executed"),
        ("CANCELLED", "Cancelled"),
    )

    symbol = models.CharField(max_length=50)  # e.g. NIFTY23SEP18500CE
    order_type = models.CharField(max_length=4, choices=ORDER_TYPES)
    instrument_type = models.CharField(max_length=10, choices=INSTRUMENT_TYPES)
    quantity = models.IntegerField()
    price = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="OPEN")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.order_type} {self.symbol} x{self.quantity} @ {self.price}"


class StrategyStats(models.Model):
    strategy_name = models.CharField(max_length=50, unique=True)
    lookback_days = models.IntegerField(default=30)
    win_rate = models.FloatField(default=0.0)
    avg_pnl = models.FloatField(default=0.0)
    last_updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.strategy_name} ({self.win_rate}%)"


class IntradaySlotStats(models.Model):
    slot_time = models.TimeField()  # e.g. 09:30, 10:00
    lookback_days = models.IntegerField(default=30)
    win_rate = models.FloatField(default=0.0)
    avg_pts = models.FloatField(default=0.0)
    direction = models.CharField(
        max_length=10,
        choices=[("up", "Up"), ("down", "Down"), ("neutral", "Neutral")],
        default="neutral",
    )
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("slot_time", "lookback_days")

    def __str__(self):
        return f"{self.slot_time} ({self.win_rate}%)"


# marketdata/models.py
from django.db import models


class SniperLevel(models.Model):
    date = models.DateField()
    index = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")
    close_price = models.FloatField()
    atm = models.IntegerField()
    sniper = models.FloatField()
    upper = models.FloatField()
    lower = models.FloatField()
    upper_double = models.FloatField()
    lower_double = models.FloatField()
    bias = models.CharField(max_length=20, default="Neutral")
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)

    class Meta:
        ordering = ["-date"]
        unique_together = ("date", "index")

    def __str__(self):
        return f"{self.index} | {self.date} ATM:{self.atm} Sniper:{self.sniper}"


class SniperTrade(models.Model):
    sniper = models.ForeignKey(
        SniperLevel, related_name="trades", on_delete=models.CASCADE
    )
    side = models.CharField(max_length=4)  # CE / PE
    strike = models.IntegerField()
    entry = models.FloatField()
    stoploss = models.FloatField()
    target1 = models.FloatField()
    target2 = models.FloatField(null=True, blank=True)
    risk_reward = models.CharField(max_length=32, null=True, blank=True)
    confidence = models.IntegerField(default=50)
    note = models.TextField(null=True, blank=True)
    action = models.CharField(max_length=64, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)

    class Meta:
        ordering = ["-sniper__date", "strike", "side"]

    def __str__(self):
        return f"{self.sniper.index} | {self.side}@{self.strike} ({self.confidence}%)"


class MarketSnapshot(models.Model):
    """
    Snapshot captured every N minutes (20m) containing summary metrics and JSON option snapshot.
    """

    index = models.CharField(
        max_length=20, choices=INDEX_CHOICES, default="NIFTY"
    )  # ✅ NEW FIELD

    timestamp = models.DateTimeField()  # when snapshot was taken (timezone-aware)
    date = models.DateField()  # trading date (date component)
    interval_minutes = models.IntegerField(default=20)

    # quick numeric fields
    close = models.FloatField(null=True, blank=True)
    atm = models.IntegerField(null=True, blank=True)
    sniper = models.FloatField(null=True, blank=True)

    # summary CE/PE PnL numbers (estimates)
    total_call_profit = models.FloatField(null=True, blank=True)
    total_put_profit = models.FloatField(null=True, blank=True)

    call_volume = models.BigIntegerField(null=True, blank=True)
    put_volume = models.BigIntegerField(null=True, blank=True)
    call_oi = models.BigIntegerField(null=True, blank=True)
    put_oi = models.BigIntegerField(null=True, blank=True)

    # flags / heuristics
    trap_flag = models.BooleanField(default=False)
    trap_note = models.TextField(blank=True, null=True)

    # recommendation: Take / Avoid / Monitor
    recommendation = models.CharField(max_length=20, default="Monitor")

    # full option chain JSON for debugging
    raw_chain = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-timestamp"]
        unique_together = (
            "index",
            "timestamp",
        )  # ✅ prevent duplicates per index per time

    def __str__(self):
        return f"{self.index} Snapshot {self.timestamp:%Y-%m-%d %H:%M} ({self.recommendation})"


class MarketSignal(models.Model):
    snapshot = models.ForeignKey(
        MarketSnapshot, related_name="signals", on_delete=models.CASCADE
    )
    side = models.CharField(max_length=2)  # "CE" / "PE"
    strike = models.IntegerField()
    ltp = models.FloatField()
    oi = models.BigIntegerField(null=True, blank=True)
    volume = models.BigIntegerField(null=True, blank=True)
    est_profit = models.FloatField(
        null=True, blank=True
    )  # estimated profit if taken now
    trap = models.BooleanField(default=False)
    note = models.CharField(max_length=255, blank=True, null=True)

    class Meta:
        ordering = ["-snapshot__timestamp", "side", "strike"]

    def __str__(self):
        return f"{self.side}@{self.strike} ({self.snapshot.timestamp:%H:%M})"


class CandlestickPattern(models.Model):
    """
    Stores detected candlestick patterns and their outcomes
    """

    PATTERN_CHOICES = [
        ("Doji", "Doji"),
        ("Hammer", "Hammer"),
        ("Shooting Star", "Shooting Star"),
        ("Bullish Engulfing", "Bullish Engulfing"),
        ("Bearish Engulfing", "Bearish Engulfing"),
        ("Morning Star", "Morning Star"),
        ("Evening Star", "Evening Star"),
        ("Three White Soldiers", "Three White Soldiers"),
        ("Three Black Crows", "Three Black Crows"),
        ("Harami", "Harami"),
        ("Piercing Line", "Piercing Line"),
        ("Dark Cloud Cover", "Dark Cloud Cover"),
        ("Hanging Man", "Hanging Man"),
        ("Inverted Hammer", "Inverted Hammer"),
    ]

    DIRECTION_CHOICES = [
        ("rise", "Rise"),
        ("fall", "Fall"),
        ("sideways", "Sideways"),
    ]

    RECOMMENDATION_CHOICES = [
        ("TAKE", "Take Trade"),
        ("AVOID", "Avoid Trade"),
        ("WAIT", "Wait & Watch"),
    ]

    # Core Fields
    record = models.ForeignKey(
        MarketRecord, on_delete=models.CASCADE, related_name="patterns"
    )
    pattern_type = models.CharField(max_length=50, choices=PATTERN_CHOICES)
    timeframe = models.CharField(max_length=10)  # 5m, 30m, 1h, 1d
    detected_at = models.DateTimeField(auto_now_add=True)
    confidence = models.FloatField(default=50.0, help_text="Pattern confidence (0-100)")

    # Reaction Tracking
    reaction_direction = models.CharField(
        max_length=10, choices=DIRECTION_CHOICES, null=True, blank=True
    )
    reaction_magnitude = models.FloatField(
        null=True, blank=True, help_text="% change after pattern"
    )
    reaction_duration = models.IntegerField(
        null=True, blank=True, help_text="Candles until reversal"
    )
    max_gain = models.FloatField(null=True, blank=True)
    max_loss = models.FloatField(null=True, blank=True)

    # Success Tracking
    success = models.BooleanField(
        null=True, blank=True, help_text="Did pattern prediction work?"
    )
    success_rate_historical = models.FloatField(
        default=50.0, help_text="Historical success % for this pattern"
    )

    # Warning System
    is_current = models.BooleanField(
        default=False, help_text="Same pattern detected in current market"
    )
    trade_recommendation = models.CharField(
        max_length=20, choices=RECOMMENDATION_CHOICES, default="WAIT"
    )

    # Metadata
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-detected_at"]
        indexes = [
            models.Index(fields=["pattern_type", "timeframe"]),
            models.Index(fields=["detected_at"]),
            models.Index(fields=["is_current"]),
            models.Index(fields=["record", "pattern_type"]),
        ]

    def __str__(self):
        return f"{self.pattern_type} @ {self.record.index} {self.record.date} ({self.timeframe})"

    @property
    def visual_badge(self):
        """Badge color for UI"""
        if self.trade_recommendation == "TAKE":
            return "green"
        elif self.trade_recommendation == "AVOID":
            return "red"
        else:
            return "yellow"

    @property
    def pattern_emoji(self):
        """Visual representation"""
        emoji_map = {
            "Doji": "⚖️",
            "Hammer": "🔨",
            "Shooting Star": "⭐",
            "Bullish Engulfing": "🚀",
            "Bearish Engulfing": "🔻",
            "Morning Star": "🌅",
            "Evening Star": "🌆",
            "Three White Soldiers": "⬆️⬆️⬆️",
            "Three Black Crows": "⬇️⬇️⬇️",
            "Harami": "🔄",
            "Piercing Line": "⬆️",
            "Dark Cloud Cover": "⬇️",
            "Hanging Man": "⚠️",
            "Inverted Hammer": "🔼",
        }
        return emoji_map.get(self.pattern_type, "📊")


# ─────────────────────────────────────────────
# Trade Alert System
# ─────────────────────────────────────────────


class TradeAlert(models.Model):
    INDEX_CHOICES = [("NIFTY", "NIFTY"), ("SENSEX", "SENSEX")]
    DIRECTION_CHOICES = [
        ("CE", "CE - Buy Call"),
        ("PE", "PE - Buy Put"),
        ("WAIT", "Wait"),
    ]
    TIMEFRAME_CHOICES = [
        ("INTRADAY", "Intraday"),
        ("SWING", "Swing (2-5d)"),
        ("POSITIONAL", "Positional (1-3w)"),
    ]
    STATUS_CHOICES = [
        ("WATCHING", "Watching - Bias detected"),
        ("FORMING", "Setup forming"),
        ("READY", "Ready - Waiting for trigger"),
        ("TRIGGERED", "Entry triggered"),
        ("ACTIVE", "Active trade"),
        ("TARGET1_HIT", "Target 1 Hit"),
        ("TARGET2_HIT", "Target 2 Hit - Full win"),
        ("SL_HIT", "Stop Loss Hit"),
        ("CANCELLED", "Cancelled"),
        ("EXPIRED", "Expired"),
        ("OPEN", "Open - Legacy waiting state"),
    ]

    index = models.CharField(max_length=10, choices=INDEX_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)
    signal_date = models.DateField()
    direction = models.CharField(max_length=6, choices=DIRECTION_CHOICES)
    timeframe = models.CharField(
        max_length=12, choices=TIMEFRAME_CHOICES, default="INTRADAY"
    )
    atm = models.IntegerField()
    strike = models.IntegerField()
    entry_lo = models.DecimalField(max_digits=10, decimal_places=2)
    entry_hi = models.DecimalField(max_digits=10, decimal_places=2)
    target1 = models.DecimalField(max_digits=10, decimal_places=2)
    target2 = models.DecimalField(max_digits=10, decimal_places=2)
    stop_loss = models.DecimalField(max_digits=10, decimal_places=2)
    rr_ratio = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    confidence = models.IntegerField(default=0, help_text="0-100")
    vix_at_signal = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True
    )
    pcr_at_signal = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    fii_net = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    bias = models.CharField(max_length=10, default="Neutral")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="OPEN")
    signals_json = models.JSONField(
        default=dict, help_text="All contributing signals and scores"
    )
    trigger_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    trigger_time = models.DateTimeField(null=True, blank=True)
    reason = models.TextField(blank=True)
    trigger_rule = models.TextField(blank=True)
    avoid_rule = models.TextField(blank=True)
    lifecycle_state = models.CharField(max_length=20, default="WATCHING")
    trigger_level = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    trigger_context = models.JSONField(default=dict, blank=True)
    execution_plan = models.JSONField(default=dict, blank=True)
    live_metrics = models.JSONField(default=dict, blank=True)

    # Trailing stop fields
    initial_stop_loss = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Original SL before any trailing",
    )
    trailing_stop_active = models.BooleanField(
        default=False, help_text="Whether the SL has been trailed from original"
    )
    trail_count = models.IntegerField(
        default=0, help_text="Number of times stop loss has been trailed"
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.index} {self.direction} {self.strike} [{self.status}] {self.signal_date}"

    @property
    def is_active(self):
        return self.status in (
            "WATCHING",
            "FORMING",
            "READY",
            "TRIGGERED",
            "ACTIVE",
            "OPEN",
        )

    @property
    def confidence_label(self):
        if self.confidence >= 75:
            return "HIGH"
        if self.confidence >= 55:
            return "MEDIUM"
        return "LOW"


class TradeResult(models.Model):
    OUTCOME_CHOICES = [
        ("WIN", "Win - Target hit"),
        ("PARTIAL", "Partial - T1 hit, T2 missed"),
        ("LOSS", "Loss - SL hit"),
        ("EXPIRED", "Expired without entry"),
    ]

    alert = models.OneToOneField(
        TradeAlert, on_delete=models.CASCADE, related_name="result"
    )
    closed_at = models.DateTimeField(auto_now_add=True)
    outcome = models.CharField(max_length=10, choices=OUTCOME_CHOICES)
    exit_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    pnl_pct = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    hit_level = models.CharField(
        max_length=10, blank=True, help_text="T1/T2/SL/EXPIRED"
    )
    hold_duration = models.DurationField(null=True, blank=True)
    # Failure diagnosis
    failed_signals = models.JSONField(
        default=list, help_text="Which signals were wrong at failure"
    )
    diagnosis_text = models.TextField(
        blank=True, help_text="Human-readable diagnosis of why trade failed"
    )
    missed_points = models.JSONField(
        default=list, help_text="List of missed signals/conditions"
    )

    class Meta:
        ordering = ["-closed_at"]

    def __str__(self):
        return f"{self.alert} → {self.outcome} ({self.pnl_pct}%)"


class TradeHealth(models.Model):
    VERDICT_CHOICES = [
        ("HEALTHY", "Healthy"),
        ("WATCH", "Watch"),
        ("RISKY", "Risky"),
        ("EXIT", "Exit Immediately"),
    ]

    alert = models.OneToOneField(
        TradeAlert, on_delete=models.CASCADE, related_name="health"
    )
    score = models.IntegerField(default=0, help_text="Health score 0-100")
    distance_from_sl_pct = models.FloatField(default=0)
    distance_from_target_pct = models.FloatField(default=0)
    time_in_trade_minutes = models.IntegerField(default=0)
    theta_decay_risk = models.CharField(max_length=10, default="LOW")
    verdict = models.CharField(
        max_length=20, choices=VERDICT_CHOICES, default="HEALTHY"
    )
    details = models.JSONField(default=list, help_text="List of {icon, text, ok} dicts")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.alert} → {self.verdict} ({self.score}/100)"


class SignalLifecycleEvent(models.Model):
    STATE_CHOICES = [
        ("WATCHING", "Watching"),
        ("FORMING", "Forming"),
        ("READY", "Ready"),
        ("TRIGGERED", "Triggered"),
        ("ACTIVE", "Active"),
        ("TARGET_HIT", "Target Hit"),
        ("SL_HIT", "Stop Loss Hit"),
        ("CANCELLED", "Cancelled"),
        ("EXPIRED", "Expired"),
    ]
    index = models.CharField(max_length=10, db_index=True)
    alert = models.ForeignKey(
        TradeAlert,
        on_delete=models.CASCADE,
        related_name="lifecycle_events",
        null=True,
        blank=True,
    )
    state = models.CharField(max_length=20, choices=STATE_CHOICES)
    previous_state = models.CharField(max_length=20, blank=True)
    reason = models.TextField(blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["index", "-created_at"])]


class TradeExecutionQuality(models.Model):
    alert = models.OneToOneField(
        TradeAlert, on_delete=models.CASCADE, related_name="execution_quality"
    )
    entry_timing_quality = models.FloatField(default=0)
    exit_timing_quality = models.FloatField(default=0)
    rr_quality = models.FloatField(default=0)
    drawdown_quality = models.FloatField(default=0)
    continuation_capture_pct = models.FloatField(default=0)
    max_favorable_excursion = models.FloatField(default=0)
    max_adverse_excursion = models.FloatField(default=0)
    final_score = models.FloatField(default=0)
    notes = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class SmartMoneySnapshot(models.Model):
    DIRECTION_CHOICES = [
        ("BULLISH", "Bullish"),
        ("BEARISH", "Bearish"),
        ("HEDGED", "Hedged"),
        ("TRAP", "Trap"),
        ("EXITING_POSITIONS", "Exiting Positions"),
        ("NEUTRAL", "Neutral"),
    ]
    index = models.CharField(max_length=10, db_index=True)
    direction = models.CharField(
        max_length=20, choices=DIRECTION_CHOICES, default="NEUTRAL"
    )
    score = models.FloatField(default=0)
    ce_oi_change = models.BigIntegerField(default=0)
    pe_oi_change = models.BigIntegerField(default=0)
    ce_premium_change_pct = models.FloatField(default=0)
    pe_premium_change_pct = models.FloatField(default=0)
    atm_strike = models.IntegerField(default=0)
    spot = models.FloatField(default=0)
    reasons = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["index", "-created_at"])]


class VolatilityEvent(models.Model):
    index = models.CharField(max_length=10, db_index=True)
    event_type = models.CharField(max_length=40)
    vix = models.FloatField(default=0)
    previous_vix = models.FloatField(default=0)
    severity = models.CharField(max_length=15, default="LOW")
    action = models.CharField(max_length=80, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class NewsMarketImpact(models.Model):
    index = models.CharField(max_length=10, db_index=True)
    headline = models.CharField(max_length=500, blank=True)
    source = models.CharField(max_length=120, blank=True)
    sentiment = models.CharField(max_length=20, default="NEUTRAL")
    impact_score = models.FloatField(default=0)
    is_news_driven = models.BooleanField(default=False)
    confidence_penalty = models.FloatField(default=0)
    action = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["index", "-created_at"])]


class PatternMemory(models.Model):
    index = models.CharField(max_length=10, db_index=True)
    setup_key = models.CharField(max_length=120, db_index=True)
    regime = models.CharField(max_length=40, blank=True)
    session_phase = models.CharField(max_length=40, blank=True)
    expiry_bucket = models.CharField(max_length=30, blank=True)
    sample_size = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    win_rate = models.FloatField(default=0)
    failure_rate = models.FloatField(default=0)
    best_after_time = models.TimeField(null=True, blank=True)
    notes = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = (
            "index",
            "setup_key",
            "regime",
            "session_phase",
            "expiry_bucket",
        )
        ordering = ["-updated_at"]


class SignalFailureDiagnosis(models.Model):
    alert = models.OneToOneField(
        TradeAlert, on_delete=models.CASCADE, related_name="failure_diagnosis"
    )
    primary_reason = models.CharField(max_length=80)
    reasons = models.JSONField(default=list, blank=True)
    missed_confirmations = models.JSONField(default=list, blank=True)
    market_context = models.JSONField(default=dict, blank=True)
    explanation = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


# ── Backtest System ──────────────────────────────────────────────────────────


class HistoricalOptionSnapshot(models.Model):
    """
    Daily option chain snapshot downloaded from NSE BHAV copies.
    Stores per-strike OI and closing premium so backtest can use real data.
    """

    date = models.DateField(db_index=True)
    index = models.CharField(max_length=12)  # NIFTY / SENSEX
    expiry = models.DateField()
    strike = models.IntegerField()
    option_type = models.CharField(max_length=2)  # CE / PE
    close_price = models.DecimalField(max_digits=10, decimal_places=2)
    open_int = models.BigIntegerField(default=0)
    chg_in_oi = models.BigIntegerField(default=0)

    class Meta:
        unique_together = ("date", "index", "expiry", "strike", "option_type")
        indexes = [
            models.Index(fields=["date", "index"]),
        ]

    def __str__(self):
        return f"{self.index} {self.date} {self.strike}{self.option_type}"


class BacktestRun(models.Model):
    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("RUNNING", "Running"),
        ("DONE", "Done"),
        ("FAILED", "Failed"),
    ]
    index = models.CharField(max_length=12)
    period_days = models.IntegerField(default=90)
    run_date = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="PENDING")
    total_trades = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    accuracy_pct = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    avg_rr = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    total_pnl_pct = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    data_quality = models.CharField(
        max_length=20, default="yfinance+BS"
    )  # yfinance+BS / bhav+BS
    error_msg = models.TextField(blank=True)
    celery_task_id = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-run_date"]
        indexes = [
            # backtest_status_api polls by celery_task_id
            models.Index(fields=["celery_task_id"], name="br_task_id_idx"),
            # dashboard queries latest DONE run per index
            models.Index(fields=["index", "status", "-run_date"], name="br_index_status_date_idx"),
        ]

    def __str__(self):
        return (
            f"{self.index} {self.period_days}d [{self.status}] acc={self.accuracy_pct}%"
        )


class BacktestTrade(models.Model):
    OUTCOME_CHOICES = [
        ("WIN", "Win"),
        ("LOSS", "Loss"),
        ("SKIP", "No entry — signal too weak"),
    ]
    run = models.ForeignKey(
        BacktestRun, on_delete=models.CASCADE, related_name="trades"
    )
    trade_date = models.DateField()
    signal_dir = models.CharField(max_length=4)  # CE / PE / WAIT
    confidence = models.IntegerField(default=0)
    spot_entry = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    spot_exit = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    spot_chg_pct = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    option_entry = models.DecimalField(
        max_digits=8, decimal_places=2, default=0
    )  # B-S estimated
    option_exit = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    pnl_pct = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    outcome = models.CharField(max_length=6, choices=OUTCOME_CHOICES, default="SKIP")
    signals_used = models.JSONField(default=list)  # which signals fired
    vix = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    pcr = models.DecimalField(
        max_digits=5, decimal_places=2, default=0
    )  # 0 if estimated
    data_source = models.CharField(max_length=20, default="yfinance")  # yfinance / bhav

    class Meta:
        ordering = ["trade_date"]

    def __str__(self):
        return f"{self.run.index} {self.trade_date} {self.signal_dir} → {self.outcome} ({self.pnl_pct}%)"


# ── Live Event Log ────────────────────────────────────────────────────────────


class TradeEventLog(models.Model):
    """
    Immutable log of every significant lifecycle event.
    Written by the signal orchestrator and alert engine.
    Enables signal replay, debugging, and user-facing timeline.
    """

    EVENT_TYPES = [
        ("SIGNAL_READY", "Signal Ready"),
        ("SIGNAL_INVALIDATED", "Signal Invalidated"),
        ("ENTRY_VALID", "Entry Valid"),
        ("ENTRY_INVALID", "Entry Invalid"),
        ("TRADE_OPEN", "Trade Opened"),
        ("T1_HIT", "Target 1 Hit"),
        ("T2_HIT", "Target 2 Hit"),
        ("SL_HIT", "Stop Loss Hit"),
        ("TRAIL_UPDATED", "Trailing Stop Updated"),
        ("CONFIDENCE_UP", "Confidence Increased"),
        ("CONFIDENCE_DOWN", "Confidence Decreased"),
        ("HEALTH_CHANGE", "Trade Health Changed"),
        ("GUIDANCE_ISSUED", "AI Guidance Issued"),
        ("RISK_TRIGGERED", "Risk Switch Triggered"),
        ("EXIT_RECOMMENDED", "Exit Recommended"),
        ("TRADE_CLOSED", "Trade Closed"),
        ("SESSION_PHASE", "Session Phase Changed"),
        ("BROADCAST", "WebSocket Broadcast"),
    ]

    index = models.CharField(max_length=10, db_index=True)
    alert = models.ForeignKey(
        TradeAlert, on_delete=models.SET_NULL, null=True, blank=True
    )
    event_type = models.CharField(max_length=25, choices=EVENT_TYPES)
    summary = models.CharField(max_length=200, help_text="Human-readable one-liner")
    details = models.JSONField(default=dict, blank=True, help_text="Arbitrary payload")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["index", "-created_at"]),
            models.Index(fields=["alert", "-created_at"]),
        ]

    def __str__(self):
        return f"[{self.created_at:%H:%M:%S}] {self.index} {self.event_type} — {self.summary}"


class GlobalRiskState(models.Model):
    """
    Singleton per index — global risk switch that auto-disables new entries.
    Set by the orchestrator when dangerous conditions are detected.
    """

    index = models.CharField(max_length=10, unique=True)
    risk_on = models.BooleanField(default=False, help_text="True = entries disabled")
    reason = models.TextField(blank=True)
    triggered_by = models.CharField(
        max_length=50, blank=True, help_text="Which condition triggered"
    )
    triggered_at = models.DateTimeField(auto_now=True)
    auto_reset_at = models.DateTimeField(
        null=True, blank=True, help_text="When risk will auto-clear"
    )

    class Meta:
        verbose_name = "Global Risk State"
        verbose_name_plural = "Global Risk States"

    def __str__(self):
        status = "⚠ RISK ON" if self.risk_on else "✅ CLEAR"
        return f"{self.index} {status} — {self.reason or 'No risk'}"


# ── Phase 2.3: Regime Persistence + Historical Learning ─────────────

REGIME_CHOICES = [
    ("panic", "Panic"),
    ("high_volatility", "High Volatility"),
    ("elevated_volatility", "Elevated Volatility"),
    ("bullish", "Bullish"),
    ("bearish", "Bearish"),
    ("put_supported", "Put Supported"),
    ("call_dominated", "Call Dominated"),
    ("range_bound", "Range Bound"),
    ("neutral", "Neutral"),
]


class RegimeRecord(models.Model):
    """
    Time-series snapshot of market regime observations.
    Captures input components (VIX, PCR, change_pct) alongside the
    classified regime for historical analysis and learning.
    """

    index = models.CharField(max_length=10, db_index=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    date = models.DateField()

    # Input components
    vix = models.FloatField()
    pcr = models.FloatField()
    change_pct = models.FloatField()

    # Classified regime
    regime = models.CharField(max_length=40, choices=REGIME_CHOICES, db_index=True)
    regime_score = models.IntegerField(
        default=0, help_text="Classification confidence 0-100"
    )

    # Market stability
    stability_label = models.CharField(max_length=20)
    stability_score = models.IntegerField(default=0)

    # Session context
    dte = models.IntegerField(default=7, help_text="Days to expiry")

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["index", "regime", "-timestamp"]),
            models.Index(fields=["index", "date"]),
        ]
        verbose_name = "Regime Record"
        verbose_name_plural = "Regime Records"

    def __str__(self):
        return f"[{self.timestamp:%H:%M}] {self.index} {self.regime} | VIX:{self.vix} PCR:{self.pcr}"


class RegimeAccuracy(models.Model):
    """
    Accumulated win/loss statistics per regime per index.
    Updated after each trade outcome to measure which regimes produce
    the most reliable signals.
    """

    index = models.CharField(max_length=10)
    regime = models.CharField(max_length=40, choices=REGIME_CHOICES)

    sample_size = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    win_rate = models.FloatField(default=0.0)
    avg_pnl_pct = models.FloatField(default=0.0)
    avg_rr = models.FloatField(default=0.0)
    last_updated = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ["index", "regime"]
        verbose_name = "Regime Accuracy"
        verbose_name_plural = "Regime Accuracies"

    def __str__(self):
        return f"{self.index} {self.regime}: {self.win_rate:.0%} ({self.sample_size} trades)"


# ── Stock F&O Signals ────────────────────────────────────────────────────────


class StockSignal(models.Model):
    """Signal for a specific NSE F&O stock (option CE/PE or futures LONG/SHORT)."""

    SIGNAL_CHOICES = [
        ("OPTION_CE", "Buy Call Option"),
        ("OPTION_PE", "Buy Put Option"),
        ("FUTURES_LONG", "Buy Futures"),
        ("FUTURES_SHORT", "Sell Futures"),
        ("EQUITY_BUY", "Equity Buy"),
        ("EQUITY_SELL", "Equity Short"),
    ]
    OUTCOME_CHOICES = [
        ("PENDING", "Pending"),
        ("WIN_T1", "T1 Hit"),
        ("WIN_T2", "T2 Hit"),
        ("LOSS", "Loss"),
        ("EXPIRED", "Expired"),
    ]
    GRADE_CHOICES = [("A+", "A+"), ("A", "A"), ("B", "B"), ("C", "C"), ("D", "D")]

    symbol = models.CharField(max_length=20)
    sector = models.CharField(max_length=30, blank=True)
    signal_type = models.CharField(max_length=15, choices=SIGNAL_CHOICES)
    direction = models.CharField(max_length=10)  # BULLISH / BEARISH
    grade = models.CharField(max_length=3, choices=GRADE_CHOICES, default="C")
    score = models.IntegerField(default=0)  # 0-100

    # Price data at signal time
    spot = models.DecimalField(max_digits=12, decimal_places=2)
    strike = models.IntegerField(null=True, blank=True)
    expiry = models.CharField(max_length=15, blank=True)  # "26 Jun"
    dte = models.IntegerField(default=7)
    lot = models.IntegerField(default=100)

    # Entry / SL / Targets (option premium or spot price depending on type)
    entry_lo = models.DecimalField(max_digits=10, decimal_places=2)
    entry_hi = models.DecimalField(max_digits=10, decimal_places=2)
    stop_loss = models.DecimalField(max_digits=10, decimal_places=2)
    target1 = models.DecimalField(max_digits=10, decimal_places=2)
    target2 = models.DecimalField(max_digits=10, decimal_places=2)

    # Technicals at signal time
    rsi = models.FloatField(null=True)
    ema20 = models.FloatField(null=True)
    ema50 = models.FloatField(null=True)
    atr_pct = models.FloatField(null=True)
    vol_ratio = models.FloatField(null=True)
    chg_pct = models.FloatField(null=True)

    # Outcome (resolved next day)
    outcome = models.CharField(
        max_length=10, choices=OUTCOME_CHOICES, default="PENDING"
    )
    exit_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    pnl_pct = models.FloatField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    generated_at = models.DateTimeField(auto_now_add=True)
    scan_date = models.DateField(auto_now_add=True)

    class Meta:
        ordering = ["-generated_at"]
        indexes = [
            models.Index(fields=["symbol", "scan_date"]),
            models.Index(fields=["direction", "scan_date"]),
        ]

    def __str__(self):
        return f"{self.symbol} {self.signal_type} {self.grade} @ {self.spot}"


# ── Institutional Data Engine ─────────────────────────────────────────────────


class InstitutionalOISnapshot(models.Model):
    """
    NSE participant-wise OI snapshot (downloaded daily at 5:30 PM from NSE archives).

    Source: https://archives.nseindia.com/content/nsccl/fao_participant_oi_DDMMYYYY.csv
    Participants: FII, DII, CLIENT, PRO
    """

    PARTICIPANT_CHOICES = [
        ("FII", "Foreign Institutional Investors"),
        ("DII", "Domestic Institutional Investors"),
        ("CLIENT", "Retail Clients"),
        ("PRO", "Proprietary / Dealer Desks"),
    ]

    date = models.DateField(db_index=True)
    participant = models.CharField(max_length=10, choices=PARTICIPANT_CHOICES)

    # Index Futures
    fut_index_long = models.BigIntegerField(default=0)
    fut_index_short = models.BigIntegerField(default=0)

    # Stock Futures
    fut_stock_long = models.BigIntegerField(default=0)
    fut_stock_short = models.BigIntegerField(default=0)

    # Index Options
    opt_idx_call_long = models.BigIntegerField(default=0)
    opt_idx_call_short = models.BigIntegerField(default=0)
    opt_idx_put_long = models.BigIntegerField(default=0)
    opt_idx_put_short = models.BigIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("date", "participant")]
        ordering = ["-date", "participant"]
        indexes = [models.Index(fields=["date"])]

    def __str__(self):
        net = self.fut_index_long - self.fut_index_short
        return f"{self.participant} {self.date} idx_fut_net={net:+,}"


# ── Index Configuration (single source of truth for lot size, step, expiry) ──

class IndexConfig(models.Model):
    """
    Central store for per-index constants.
    When NSE changes lot sizes (as it does ~annually), update here once —
    every engine reads from get_index_config() instead of hardcoded dicts.

    Admin-editable at /admin/marketdata/indexconfig/
    """
    EXPIRY_DAY_CHOICES = [
        (0, "Monday"), (1, "Tuesday"), (2, "Wednesday"),
        (3, "Thursday"), (4, "Friday"),
    ]
    EXPIRY_FREQ_CHOICES = [
        ("weekly", "Weekly"),
        ("monthly", "Monthly (last expiry-day of month)"),
    ]

    index = models.CharField(max_length=20, unique=True)
    lot_size = models.IntegerField(help_text="Current NSE lot size per contract")
    strike_step = models.IntegerField(help_text="Strike interval (e.g. 50 for NIFTY)")
    expiry_weekday = models.IntegerField(
        choices=EXPIRY_DAY_CHOICES,
        help_text="Day of week for expiry (0=Mon, 1=Tue, 3=Thu)",
    )
    expiry_frequency = models.CharField(
        max_length=10, choices=EXPIRY_FREQ_CHOICES, default="weekly",
        help_text="weekly = every week; monthly = last expiry-day of month",
    )
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "Index Configuration"
        verbose_name_plural = "Index Configurations"
        ordering = ["index"]

    def __str__(self):
        return f"{self.index}: lot={self.lot_size} step={self.strike_step}"


# ── Module-level cache + accessor ─────────────────────────────────────────────

_INDEX_CONFIG_CACHE: dict = {}

def get_index_config(index: str) -> dict:
    """
    Return config dict for the given index.  Falls back to hardcoded defaults
    if the DB table isn't populated yet (e.g. fresh deploy before migration).

    Returns:
        {"lot_size": int, "strike_step": int, "expiry_weekday": int,
         "expiry_frequency": str}
    """
    global _INDEX_CONFIG_CACHE
    key = index.upper()

    if key not in _INDEX_CONFIG_CACHE:
        try:
            obj = IndexConfig.objects.get(index=key, is_active=True)
            _INDEX_CONFIG_CACHE[key] = {
                "lot_size": obj.lot_size,
                "strike_step": obj.strike_step,
                "expiry_weekday": obj.expiry_weekday,
                "expiry_frequency": obj.expiry_frequency,
            }
        except Exception:
            # Hardcoded fallback — keeps the system running if DB row missing
            _defaults = {
                "NIFTY":     {"lot_size": 65,  "strike_step": 50,  "expiry_weekday": 1, "expiry_frequency": "weekly"},
                "SENSEX":    {"lot_size": 20,  "strike_step": 100, "expiry_weekday": 3, "expiry_frequency": "weekly"},
                "BANKNIFTY": {"lot_size": 30,  "strike_step": 100, "expiry_weekday": 1, "expiry_frequency": "monthly"},
                "FINNIFTY":  {"lot_size": 40,  "strike_step": 50,  "expiry_weekday": 1, "expiry_frequency": "monthly"},
                "MIDCPNIFTY":{"lot_size": 75,  "strike_step": 25,  "expiry_weekday": 1, "expiry_frequency": "monthly"},
            }
            _INDEX_CONFIG_CACHE[key] = _defaults.get(key, {
                "lot_size": 65, "strike_step": 50, "expiry_weekday": 1, "expiry_frequency": "weekly"
            })

    return _INDEX_CONFIG_CACHE[key]


def clear_index_config_cache():
    """Call after admin saves IndexConfig so next request re-reads from DB."""
    global _INDEX_CONFIG_CACHE
    _INDEX_CONFIG_CACHE.clear()
