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
        ("BANKNIFTY", "Bank Nifty")
    ]
class MarketRecord(models.Model):
    INDEX_CHOICES = [
        ("NIFTY", "Nifty 50"),
        ("SENSEX", "Sensex 30"),
        ("BANKNIFTY", "Bank Nifty")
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
        choices=[("Bullish", "Bullish"), ("Bearish", "Bearish"), ("Neutral", "Neutral")],
        default="Neutral"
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
            interval=interval
        ).order_by("hour")

        prev_close = None
        for r in qs:
            r.points = 0 if prev_close is None else round(float(r.close) - float(prev_close), 2)
            
            prev_close = r.close
        return qs

# models.py
import datetime
from django.db import models

def get_next_expiry(index="NIFTY"):
    """NIFTY/BANKNIFTY expire Thursday (weekday=3), SENSEX expires Friday (weekday=4)."""
    today = datetime.date.today()
    expiry_weekday = 4 if str(index).upper() == "SENSEX" else 3
    days_ahead = (expiry_weekday - today.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return today + datetime.timedelta(days=days_ahead)

class TradePlan(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    level = models.FloatField()
    direction = models.CharField(max_length=10, choices=[("Long", "Long"), ("Short", "Short")])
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

class OptionTrade(models.Model):
    trade_plan = models.ForeignKey(TradePlan, on_delete=models.CASCADE, related_name="options")
    strike = models.IntegerField()
    type = models.CharField(max_length=4, choices=[("CALL","CALL"),("PUT","PUT")])
    ltp = models.FloatField()
    stop_loss = models.FloatField()
    target = models.FloatField()
    status = models.CharField(max_length=20, default="Pending")
    created_at = models.DateTimeField(auto_now_add=True)


class Prediction(models.Model):
    timestamp = models.DateTimeField(auto_now_add=True)
    interval = models.CharField(
        max_length=10,
        choices=[("30m", "30 Minutes"), ("1h", "Hourly"), ("1d", "Daily")]
    )
    strike = models.IntegerField(default=0)
    price_at_prediction = models.DecimalField(max_digits=10, decimal_places=2)

    predicted_trend = models.CharField(
        max_length=10,
        choices=[("Bullish", "Bullish"), ("Bearish", "Bearish"), ("Neutral", "Neutral")]
    )

    entry = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    stoploss = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    target = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    lots = models.CharField(max_length=20, default="Min 1 / Max 5")

    result = models.CharField(
        max_length=10,
        choices=[("Pending", "Pending"), ("Profit", "Profit"), ("Loss", "Loss"), ("Neutral", "Neutral")],
        default="Pending"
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
        choices=[('Positive', 'Positive'), ('Negative', 'Negative'), ('Neutral', 'Neutral')],
        default='Neutral'
    )
    impact_score = models.FloatField(default=0.0)  # -1 strong negative, +1 strong positive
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
    total_z = models.FloatField(default=0.0, help_text="Normalized score of fii+dii net")
    matched = models.BooleanField(default=False, help_text="MarketRecord decision matches impact or not")
    suggestion_text = models.TextField(blank=True, null=True, help_text="Trading suggestion")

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
    stop_loss_support = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    stop_loss_resistance = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    related_news = models.TextField(blank=True, null=True) 
    
    def __str__(self):
        return f"{self.date} | Trap: {self.trap_detected} | Type: {self.trap_type} | Decision: {self.future_decision}"
class OptionChain(models.Model):
    index = models.CharField(max_length=20, default="NIFTY", choices=[("NIFTY", "NIFTY"), ("BANKNIFTY", "BANKNIFTY"), ("SENSEX", "SENSEX")])
    expiry_date = models.DateField(null=True, blank=True)
    strike_price = models.DecimalField(max_digits=10, decimal_places=2)
    call_ltp = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    call_oi = models.IntegerField(null=True, blank=True)
    call_iv = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    put_ltp = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    put_oi = models.IntegerField(null=True, blank=True)
    put_iv = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('index', 'expiry_date', 'strike_price')
        ordering = ['-expiry_date', 'strike_price']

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

    symbol = models.CharField(max_length=50)          # e.g. NIFTY23SEP18500CE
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
        default="neutral"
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
    sniper = models.ForeignKey(SniperLevel, related_name="trades", on_delete=models.CASCADE)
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
    

    index = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")  # ✅ NEW FIELD

    timestamp = models.DateTimeField()            # when snapshot was taken (timezone-aware)
    date = models.DateField()                     # trading date (date component)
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
        unique_together = ("index", "timestamp")  # ✅ prevent duplicates per index per time

    def __str__(self):
        return f"{self.index} Snapshot {self.timestamp:%Y-%m-%d %H:%M} ({self.recommendation})"

class MarketSignal(models.Model):
    snapshot = models.ForeignKey(MarketSnapshot, related_name="signals", on_delete=models.CASCADE)
    side = models.CharField(max_length=2)  # "CE" / "PE"
    strike = models.IntegerField()
    ltp = models.FloatField()
    oi = models.BigIntegerField(null=True, blank=True)
    volume = models.BigIntegerField(null=True, blank=True)
    est_profit = models.FloatField(null=True, blank=True)   # estimated profit if taken now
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
        ('Doji', 'Doji'),
        ('Hammer', 'Hammer'),
        ('Shooting Star', 'Shooting Star'),
        ('Bullish Engulfing', 'Bullish Engulfing'),
        ('Bearish Engulfing', 'Bearish Engulfing'),
        ('Morning Star', 'Morning Star'),
        ('Evening Star', 'Evening Star'),
        ('Three White Soldiers', 'Three White Soldiers'),
        ('Three Black Crows', 'Three Black Crows'),
        ('Harami', 'Harami'),
        ('Piercing Line', 'Piercing Line'),
        ('Dark Cloud Cover', 'Dark Cloud Cover'),
        ('Hanging Man', 'Hanging Man'),
        ('Inverted Hammer', 'Inverted Hammer'),
    ]

    DIRECTION_CHOICES = [
        ('rise', 'Rise'),
        ('fall', 'Fall'),
        ('sideways', 'Sideways'),
    ]

    RECOMMENDATION_CHOICES = [
        ('TAKE', 'Take Trade'),
        ('AVOID', 'Avoid Trade'),
        ('WAIT', 'Wait & Watch'),
    ]

    # Core Fields
    record = models.ForeignKey(MarketRecord, on_delete=models.CASCADE, related_name='patterns')
    pattern_type = models.CharField(max_length=50, choices=PATTERN_CHOICES)
    timeframe = models.CharField(max_length=10)  # 5m, 30m, 1h, 1d
    detected_at = models.DateTimeField(auto_now_add=True)
    confidence = models.FloatField(default=50.0, help_text="Pattern confidence (0-100)")

    # Reaction Tracking
    reaction_direction = models.CharField(max_length=10, choices=DIRECTION_CHOICES, null=True, blank=True)
    reaction_magnitude = models.FloatField(null=True, blank=True, help_text="% change after pattern")
    reaction_duration = models.IntegerField(null=True, blank=True, help_text="Candles until reversal")
    max_gain = models.FloatField(null=True, blank=True)
    max_loss = models.FloatField(null=True, blank=True)

    # Success Tracking
    success = models.BooleanField(null=True, blank=True, help_text="Did pattern prediction work?")
    success_rate_historical = models.FloatField(default=50.0, help_text="Historical success % for this pattern")

    # Warning System
    is_current = models.BooleanField(default=False, help_text="Same pattern detected in current market")
    trade_recommendation = models.CharField(
        max_length=20,
        choices=RECOMMENDATION_CHOICES,
        default='WAIT'
    )

    # Metadata
    notes = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-detected_at']
        indexes = [
            models.Index(fields=['pattern_type', 'timeframe']),
            models.Index(fields=['detected_at']),
            models.Index(fields=['is_current']),
            models.Index(fields=['record', 'pattern_type']),
        ]

    def __str__(self):
        return f"{self.pattern_type} @ {self.record.index} {self.record.date} ({self.timeframe})"

    @property
    def visual_badge(self):
        """Badge color for UI"""
        if self.trade_recommendation == 'TAKE':
            return 'green'
        elif self.trade_recommendation == 'AVOID':
            return 'red'
        else:
            return 'yellow'

    @property
    def pattern_emoji(self):
        """Visual representation"""
        emoji_map = {
            'Doji': '⚖️',
            'Hammer': '🔨',
            'Shooting Star': '⭐',
            'Bullish Engulfing': '🚀',
            'Bearish Engulfing': '🔻',
            'Morning Star': '🌅',
            'Evening Star': '🌆',
            'Three White Soldiers': '⬆️⬆️⬆️',
            'Three Black Crows': '⬇️⬇️⬇️',
            'Harami': '🔄',
            'Piercing Line': '⬆️',
            'Dark Cloud Cover': '⬇️',
            'Hanging Man': '⚠️',
            'Inverted Hammer': '🔼',
        }
        return emoji_map.get(self.pattern_type, '📊')


# ─────────────────────────────────────────────
# Trade Alert System
# ─────────────────────────────────────────────

class TradeAlert(models.Model):
    INDEX_CHOICES = [("NIFTY","NIFTY"),("BANKNIFTY","BANKNIFTY"),("SENSEX","SENSEX")]
    DIRECTION_CHOICES = [("CE","CE - Buy Call"),("PE","PE - Buy Put"),("WAIT","Wait")]
    TIMEFRAME_CHOICES = [("INTRADAY","Intraday"),("SWING","Swing (2-5d)"),("POSITIONAL","Positional (1-3w)")]
    STATUS_CHOICES = [
        ("OPEN","Open - Waiting for entry"),
        ("TRIGGERED","Triggered - In trade"),
        ("TARGET1_HIT","Target 1 Hit"),
        ("TARGET2_HIT","Target 2 Hit - Full win"),
        ("SL_HIT","Stop Loss Hit"),
        ("EXPIRED","Expired"),
    ]

    index        = models.CharField(max_length=10, choices=INDEX_CHOICES)
    created_at   = models.DateTimeField(auto_now_add=True)
    signal_date  = models.DateField()
    direction    = models.CharField(max_length=6, choices=DIRECTION_CHOICES)
    timeframe    = models.CharField(max_length=12, choices=TIMEFRAME_CHOICES, default="INTRADAY")
    atm          = models.IntegerField()
    strike       = models.IntegerField()
    entry_lo     = models.DecimalField(max_digits=10, decimal_places=2)
    entry_hi     = models.DecimalField(max_digits=10, decimal_places=2)
    target1      = models.DecimalField(max_digits=10, decimal_places=2)
    target2      = models.DecimalField(max_digits=10, decimal_places=2)
    stop_loss    = models.DecimalField(max_digits=10, decimal_places=2)
    rr_ratio     = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    confidence   = models.IntegerField(default=0, help_text="0-100")
    vix_at_signal= models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    pcr_at_signal= models.DecimalField(max_digits=5, decimal_places=2, default=0)
    fii_net      = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    bias         = models.CharField(max_length=10, default="Neutral")
    status       = models.CharField(max_length=15, choices=STATUS_CHOICES, default="OPEN")
    signals_json = models.JSONField(default=dict, help_text="All contributing signals and scores")
    trigger_price= models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    trigger_time = models.DateTimeField(null=True, blank=True)
    reason       = models.TextField(blank=True)
    trigger_rule = models.TextField(blank=True)
    avoid_rule   = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.index} {self.direction} {self.strike} [{self.status}] {self.signal_date}"

    @property
    def is_active(self):
        return self.status in ("OPEN", "TRIGGERED")

    @property
    def confidence_label(self):
        if self.confidence >= 75: return "HIGH"
        if self.confidence >= 55: return "MEDIUM"
        return "LOW"


class TradeResult(models.Model):
    OUTCOME_CHOICES = [
        ("WIN","Win - Target hit"),
        ("PARTIAL","Partial - T1 hit, T2 missed"),
        ("LOSS","Loss - SL hit"),
        ("EXPIRED","Expired without entry"),
    ]

    alert         = models.OneToOneField(TradeAlert, on_delete=models.CASCADE, related_name="result")
    closed_at     = models.DateTimeField(auto_now_add=True)
    outcome       = models.CharField(max_length=10, choices=OUTCOME_CHOICES)
    exit_price    = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    pnl_pct       = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    hit_level     = models.CharField(max_length=10, blank=True, help_text="T1/T2/SL/EXPIRED")
    hold_duration = models.DurationField(null=True, blank=True)
    # Failure diagnosis
    failed_signals = models.JSONField(default=list, help_text="Which signals were wrong at failure")
    diagnosis_text = models.TextField(blank=True, help_text="Human-readable diagnosis of why trade failed")
    missed_points  = models.JSONField(default=list, help_text="List of missed signals/conditions")

    class Meta:
        ordering = ["-closed_at"]

    def __str__(self):
        return f"{self.alert} → {self.outcome} ({self.pnl_pct}%)"


# ── Backtest System ──────────────────────────────────────────────────────────

class HistoricalOptionSnapshot(models.Model):
    """
    Daily option chain snapshot downloaded from NSE BHAV copies.
    Stores per-strike OI and closing premium so backtest can use real data.
    """
    date         = models.DateField(db_index=True)
    index        = models.CharField(max_length=12)      # NIFTY / BANKNIFTY
    expiry       = models.DateField()
    strike       = models.IntegerField()
    option_type  = models.CharField(max_length=2)       # CE / PE
    close_price  = models.DecimalField(max_digits=10, decimal_places=2)
    open_int     = models.BigIntegerField(default=0)
    chg_in_oi    = models.BigIntegerField(default=0)

    class Meta:
        unique_together = ("date", "index", "expiry", "strike", "option_type")
        indexes = [
            models.Index(fields=["date", "index"]),
        ]

    def __str__(self):
        return f"{self.index} {self.date} {self.strike}{self.option_type}"


class BacktestRun(models.Model):
    STATUS_CHOICES = [
        ("PENDING",  "Pending"),
        ("RUNNING",  "Running"),
        ("DONE",     "Done"),
        ("FAILED",   "Failed"),
    ]
    index        = models.CharField(max_length=12)
    period_days  = models.IntegerField(default=90)
    run_date     = models.DateTimeField(auto_now_add=True)
    status       = models.CharField(max_length=10, choices=STATUS_CHOICES, default="PENDING")
    total_trades = models.IntegerField(default=0)
    wins         = models.IntegerField(default=0)
    losses       = models.IntegerField(default=0)
    accuracy_pct = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    avg_rr       = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    total_pnl_pct= models.DecimalField(max_digits=8, decimal_places=2, default=0)
    data_quality = models.CharField(max_length=20, default="yfinance+BS")  # yfinance+BS / bhav+BS
    error_msg    = models.TextField(blank=True)
    celery_task_id = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-run_date"]

    def __str__(self):
        return f"{self.index} {self.period_days}d [{self.status}] acc={self.accuracy_pct}%"


class BacktestTrade(models.Model):
    OUTCOME_CHOICES = [
        ("WIN",  "Win"),
        ("LOSS", "Loss"),
        ("SKIP", "No entry — signal too weak"),
    ]
    run          = models.ForeignKey(BacktestRun, on_delete=models.CASCADE, related_name="trades")
    trade_date   = models.DateField()
    signal_dir   = models.CharField(max_length=4)    # CE / PE / WAIT
    confidence   = models.IntegerField(default=0)
    spot_entry   = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    spot_exit    = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    spot_chg_pct = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    option_entry = models.DecimalField(max_digits=8, decimal_places=2, default=0)  # B-S estimated
    option_exit  = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    pnl_pct      = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    outcome      = models.CharField(max_length=6, choices=OUTCOME_CHOICES, default="SKIP")
    signals_used = models.JSONField(default=list)  # which signals fired
    vix          = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    pcr          = models.DecimalField(max_digits=5, decimal_places=2, default=0)  # 0 if estimated
    data_source  = models.CharField(max_length=20, default="yfinance")  # yfinance / bhav

    class Meta:
        ordering = ["trade_date"]

    def __str__(self):
        return f"{self.run.index} {self.trade_date} {self.signal_dir} → {self.outcome} ({self.pnl_pct}%)"
