from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone


class EncryptedTextField(models.TextField):
    """
    TextField that transparently encrypts/decrypts via Fernet (AES-128-CBC).
    Key derived from settings.SECRET_KEY — no extra env var needed.
    Already-encrypted values (prefix "gAAAA") pass through idempotently.
    Legacy plaintext values are returned as-is and re-encrypted on next save.
    DB schema is identical to TextField — no migration needed for the type change.
    """

    def from_db_value(self, value, expression, connection):
        if not value:
            return value
        from autotrade.encryption import decrypt_token
        return decrypt_token(value)

    def get_prep_value(self, value):
        if not value:
            return value
        from autotrade.encryption import encrypt_token
        return encrypt_token(value)

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        path = "autotrade.models.EncryptedTextField"
        return name, path, args, kwargs


class AutoTradeProfile(models.Model):
    """Per-user auto-trade configuration and Upstox token."""

    CONF_CHOICES = [
        ("HIGH", "HIGH signals only"),
        ("MEDIUM", "MEDIUM + HIGH signals"),
    ]
    INDEX_CHOICES = "NIFTY,BANKNIFTY,SENSEX"

    BROKER_UPSTOX = "upstox"
    BROKER_KITE = "kite"
    BROKER_DHAN = "dhan"
    BROKER_FYERS = "fyers"
    BROKER_ANGELONE = "angelone"
    BROKER_ICICI = "icici"
    BROKER_CHOICES = [
        ("upstox", "Upstox"),
        ("kite", "Zerodha Kite"),
        ("dhan", "Dhan"),
        ("fyers", "Fyers"),
        ("angelone", "Angel One"),
        ("icici", "ICICI Breeze"),
    ]

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="autotrade_profile"
    )

    # Active broker selection
    broker = models.CharField(
        max_length=10, choices=BROKER_CHOICES, default="upstox", blank=True
    )

    # Upstox per-user token (separate from the platform's data-feed token)
    # EncryptedTextField: AES-128 via Fernet, key derived from SECRET_KEY, transparent enc/dec
    upstox_access_token = EncryptedTextField(blank=True)
    upstox_connected_at = models.DateTimeField(null=True, blank=True)
    upstox_token_expiry = models.DateTimeField(null=True, blank=True)
    margin_available = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    margin_refreshed_at = models.DateTimeField(null=True, blank=True)

    # Kite (Zerodha) credentials
    kite_api_key = models.CharField(max_length=64, blank=True)
    kite_api_secret = EncryptedTextField(blank=True)
    kite_access_token = EncryptedTextField(blank=True)
    kite_connected_at = models.DateTimeField(null=True, blank=True)

    # Dhan credentials
    dhan_client_id = models.CharField(max_length=64, blank=True)
    dhan_access_token = EncryptedTextField(blank=True)
    dhan_connected_at = models.DateTimeField(null=True, blank=True)

    # Fyers credentials
    fyers_app_id = models.CharField(max_length=64, blank=True)
    fyers_app_secret = EncryptedTextField(blank=True)
    fyers_access_token = EncryptedTextField(blank=True)
    fyers_connected_at = models.DateTimeField(null=True, blank=True)

    # Angel One credentials
    angel_one_api_key = models.CharField(max_length=64, blank=True)
    angel_one_client_id = models.CharField(max_length=64, blank=True)
    angel_one_pin = EncryptedTextField(blank=True)
    angel_one_totp_secret = EncryptedTextField(blank=True)
    angel_one_access_token = EncryptedTextField(blank=True)
    angel_one_connected_at = models.DateTimeField(null=True, blank=True)

    # ICICI Breeze credentials
    icici_api_key = models.CharField(max_length=64, blank=True)
    icici_api_secret = EncryptedTextField(blank=True)
    icici_access_token = EncryptedTextField(blank=True)
    icici_connected_at = models.DateTimeField(null=True, blank=True)

    # Settings
    enabled = models.BooleanField(default=False)
    paper_mode = models.BooleanField(default=True)  # always start paper
    lots_per_trade = models.IntegerField(default=1)
    max_open_trades = models.IntegerField(default=2)
    daily_loss_limit = models.DecimalField(max_digits=8, decimal_places=2, default=3000)
    min_confidence = models.CharField(
        max_length=8, choices=CONF_CHOICES, default="HIGH"
    )
    indices = models.CharField(
        max_length=64,
        default="NIFTY,SENSEX",
        help_text="Comma-separated: NIFTY,SENSEX,BANKNIFTY",
    )

    # Virtual trading balance (paper mode)
    virtual_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=100000
    )
    virtual_balance_initial = models.DecimalField(
        max_digits=14, decimal_places=2, default=100000
    )

    # Daily P&L tracking (reset each day)
    daily_pnl = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    pnl_reset_date = models.DateField(null=True, blank=True)

    # Webhook token (unique per user, for TradingView integration)
    webhook_token = models.CharField(max_length=64, unique=True, null=True, blank=True)

    # Futures trading settings
    futures_enabled = models.BooleanField(default=False)
    futures_paper_mode = models.BooleanField(default=True)
    futures_lots = models.IntegerField(default=1)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} autotrade ({'LIVE' if not self.paper_mode else 'PAPER'})"

    @property
    def is_connected(self):
        if self.broker == self.BROKER_KITE:
            return bool(self.kite_access_token)
        if self.broker == self.BROKER_DHAN:
            return bool(self.dhan_access_token)
        if self.broker == self.BROKER_FYERS:
            return bool(self.fyers_access_token)
        if self.broker == self.BROKER_ANGELONE:
            return bool(self.angel_one_access_token)
        if self.broker == self.BROKER_ICICI:
            return bool(self.icici_access_token)
        return bool(self.upstox_access_token)

    @property
    def active_broker_label(self):
        return dict(self.BROKER_CHOICES).get(self.broker, "Upstox")

    # ── Enhanced Safety Controls ──────────────────────────────────────────────
    max_consecutive_losses = models.IntegerField(
        default=3, help_text="Auto-stop after N consecutive losses (default 3)"
    )
    consecutive_losses = models.IntegerField(
        default=0, help_text="Current streak of consecutive losses (reset on any win)"
    )
    max_trades_per_day = models.IntegerField(
        default=5, help_text="Maximum trades to place in a single day"
    )
    trades_today = models.IntegerField(
        default=0, help_text="Trades executed today (reset at EOD)"
    )
    trades_today_date = models.DateField(null=True, blank=True)
    kill_switch = models.BooleanField(
        default=False,
        help_text="Emergency kill switch — blocks all new trades immediately",
    )
    kill_switch_reason = models.CharField(
        max_length=200, blank=True, help_text="Reason for activating kill switch"
    )
    paused_reason = models.CharField(
        max_length=200,
        blank=True,
        help_text="Reason trading is paused (auto-set when limits hit)",
    )

    def reset_daily_pnl_if_needed(self):
        today = timezone.now().date()
        if self.pnl_reset_date != today:
            self.daily_pnl = 0
            self.trades_today = 0
            self.trades_today_date = today
            self.pnl_reset_date = today
            self.save(
                update_fields=[
                    "daily_pnl",
                    "trades_today",
                    "trades_today_date",
                    "pnl_reset_date",
                ]
            )

    def within_loss_limit(self):
        self.reset_daily_pnl_if_needed()
        return float(self.daily_pnl) > -float(self.daily_loss_limit)

    def within_consecutive_loss_limit(self):
        return self.consecutive_losses < self.max_consecutive_losses

    def within_daily_trade_limit(self):
        self.reset_daily_pnl_if_needed()
        return self.trades_today < self.max_trades_per_day

    def can_trade(self):
        """Master safety check — returns (allowed: bool, reason: str)."""
        if self.kill_switch:
            return (
                False,
                f"Kill switch active: {self.kill_switch_reason or 'Manual stop'}",
            )
        if not self.within_loss_limit():
            return False, f"Daily loss limit ₹{self.daily_loss_limit} reached"
        if not self.within_consecutive_loss_limit():
            return (
                False,
                f"{self.consecutive_losses} consecutive losses (limit {self.max_consecutive_losses})",
            )
        if not self.within_daily_trade_limit():
            return False, f"Max {self.max_trades_per_day} trades/day reached"
        return True, ""

    def record_trade_result(self, pnl: float):
        """Call after each trade closes to update loss streak and counters."""
        self.reset_daily_pnl_if_needed()
        self.trades_today += 1
        self.daily_pnl = float(self.daily_pnl) + pnl
        if pnl < 0:
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0
        self.save(update_fields=["trades_today", "daily_pnl", "consecutive_losses"])

    def index_list(self):
        return [i.strip().upper() for i in self.indices.split(",") if i.strip()]


class AutoTrade(models.Model):
    """Single auto-executed trade (paper or live)."""

    STATUS = [
        ("PENDING", "Pending"),
        ("OPEN", "Open"),
        ("CLOSED", "Closed"),
        ("FAILED", "Failed"),
        ("CANCELLED", "Cancelled"),
    ]
    EXIT_REASONS = [
        ("TARGET", "Target Hit"),
        ("SL", "Stop Loss"),
        ("MANUAL", "Manual Exit"),
        ("EOD", "End of Day"),
        ("ERROR", "Error"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="auto_trades")
    index = models.CharField(max_length=16)  # NIFTY / SENSEX / BANKNIFTY
    strike = models.IntegerField()
    option_type = models.CharField(max_length=4)  # CE / PE

    instrument_token = models.CharField(max_length=64, blank=True)
    lots = models.IntegerField(default=1)
    lot_size = models.IntegerField(default=65)
    quantity = models.IntegerField(default=65)  # lots × lot_size

    # Upstox order IDs
    buy_order_id = models.CharField(max_length=64, blank=True)
    sl_order_id = models.CharField(max_length=64, blank=True)

    entry_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sl_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    target_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    exit_price = models.DecimalField(max_digits=10, decimal_places=2, null=True)

    pnl = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    brokerage = models.DecimalField(max_digits=10, decimal_places=2, default=20)
    taxes = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    net_pnl = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    status = models.CharField(max_length=12, choices=STATUS, default="PENDING")
    exit_reason = models.CharField(max_length=8, choices=EXIT_REASONS, blank=True)
    paper_trade = models.BooleanField(default=True)
    deployment = models.ForeignKey(
        "StrategyDeployment",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="trades",
    )

    # Partial booking + trailing SL
    half_exited = models.BooleanField(default=False)  # True after 50% booked at T1
    trailing_sl_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    trail_high_water = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Highest premium seen since trailing SL was activated",
    )
    t1_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )

    # Execution safety fields (institutional-grade execution guard)
    fill_verified = models.BooleanField(
        default=False, help_text="True once broker confirmed actual fill"
    )
    fill_price_actual = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Actual average fill price from broker",
    )
    fill_qty_actual = models.IntegerField(
        null=True, blank=True, help_text="Actual filled quantity from broker"
    )
    is_partial_fill = models.BooleanField(
        default=False, help_text="True if broker only partially filled the order"
    )
    sl_verified = models.BooleanField(
        default=False, help_text="True once SL order confirmed active on broker"
    )
    sl_recreated_count = models.IntegerField(
        default=0, help_text="Number of times SL order was recreated (capped at 3)"
    )
    last_reconciled_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Last time broker position was reconciled against DB",
    )

    signal_ref = models.CharField(max_length=128, blank=True)  # e.g. "TradePlan:42"
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            # hot paths: monitor_positions runs every 60s on status=OPEN
            models.Index(fields=["status"], name="at_status_idx"),
            models.Index(fields=["status", "paper_trade"], name="at_status_paper_idx"),
            # per-user dashboard / portfolio views
            models.Index(fields=["user", "status"], name="at_user_status_idx"),
            models.Index(fields=["user", "-created_at"], name="at_user_created_idx"),
        ]

    def __str__(self):
        return (
            f"{self.user.username} | {self.index} {self.strike} {self.option_type} "
            f"| {self.status} | {'PAPER' if self.paper_trade else 'LIVE'}"
        )


class UpstoxInstrumentCache(models.Model):
    """Daily cache of NSE/BSE F&O instrument keys from Upstox master."""

    instrument_key = models.CharField(max_length=64, unique=True)
    exchange = models.CharField(max_length=16)
    name = models.CharField(max_length=32)  # NIFTY, BANKNIFTY, SENSEX
    tradingsymbol = models.CharField(max_length=64)
    expiry = models.DateField()
    strike = models.FloatField()
    lot_size = models.IntegerField()
    instrument_type = models.CharField(max_length=4)  # CE / PE
    refreshed_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["name", "strike", "instrument_type", "expiry"]),
        ]

    def __str__(self):
        return f"{self.tradingsymbol} [{self.instrument_key}]"


class FuturesPosition(models.Model):
    """Open or closed futures position (paper or live)."""

    DIRECTION = [("LONG", "Long"), ("SHORT", "Short")]
    STATUS = [("OPEN", "Open"), ("CLOSED", "Closed"), ("ROLLED", "Rolled")]
    EXIT_REASONS = [
        ("TARGET", "Target Hit"),
        ("SL", "Stop Loss"),
        ("MANUAL", "Manual"),
        ("EOD", "End of Day"),
        ("ROLLOVER", "Rollover"),
        ("KILL", "Kill Switch"),
    ]

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="futures_positions"
    )
    strategy_name = models.CharField(max_length=100, blank=True)
    instrument = models.CharField(max_length=32)  # NIFTY_FUT
    instrument_key = models.CharField(max_length=64, blank=True)
    expiry = models.DateField(null=True, blank=True)
    direction = models.CharField(max_length=8, choices=DIRECTION)
    lots = models.IntegerField(default=1)
    lot_size = models.IntegerField(default=65)
    quantity = models.IntegerField(default=65)
    entry_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    exit_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    sl_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    target_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    buy_order_id = models.CharField(max_length=64, blank=True)
    sl_order_id = models.CharField(max_length=64, blank=True)
    unrealized_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    realized_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    margin_used = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status = models.CharField(max_length=8, choices=STATUS, default="OPEN")
    exit_reason = models.CharField(max_length=16, choices=EXIT_REASONS, blank=True)
    paper_trade = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    opened_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]
        indexes = [
            # monitor_positions + portfolio cockpit filter by (user, status)
            models.Index(fields=["user", "status"], name="fp_user_status_idx"),
        ]

    def __str__(self):
        return f"{self.user.username}|{self.instrument}|{self.direction}|{self.status}"

    @property
    def pnl_per_lot(self):
        ep = float(self.exit_price or 0)
        ent = float(self.entry_price)
        if not ep:
            return 0
        diff = ep - ent
        return (
            diff * self.lot_size if self.direction == "LONG" else -diff * self.lot_size
        )

    @property
    def total_pnl(self):
        return round(self.pnl_per_lot * self.lots, 2)


class StrategyDeployment(models.Model):
    """A user's deployed algo strategy — tracks state and cumulative P&L."""

    STATE_CHOICES = [
        ("WAITING", "Waiting for Entry Signal"),
        ("RUNNING", "Live — Position Open"),
        ("PAUSED", "Paused for Today"),
        ("STOPPED", "Stopped"),
    ]
    STRATEGY_TYPES = [
        ("CE_BUY", "Option Buy CE"),
        ("PE_BUY", "Option Buy PE"),
        ("STRADDLE", "Short Straddle"),
        ("STRANGLE", "Short Strangle"),
        ("FUTURES_L", "Futures Long"),
        ("FUTURES_S", "Futures Short"),
        ("CUSTOM", "Custom"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="deployments")
    name = models.CharField(max_length=120)
    strategy_type = models.CharField(
        max_length=12, choices=STRATEGY_TYPES, default="CE_BUY"
    )
    index = models.CharField(max_length=20, default="NIFTY")
    multiplier = models.PositiveIntegerField(default=1)
    capital_per_lot = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    state = models.CharField(max_length=10, choices=STATE_CHOICES, default="WAITING")
    paper_mode = models.BooleanField(default=True)

    deployed_at = models.DateTimeField(auto_now_add=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    paused_until = models.DateField(
        null=True, blank=True
    )  # auto-resume next trading day
    stopped_at = models.DateTimeField(null=True, blank=True)

    # Link to marketplace algo (if deployed from Pre-Built Algos)
    algo = models.ForeignKey(
        "PreBuiltAlgo",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="user_deployments",
    )

    # Link to custom strategy (if deployed from user-built Strategy)
    strategy = models.ForeignKey(
        "strategy.Strategy",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="deployments",
    )

    # Cached cumulative stats (updated by daily snapshot task)
    total_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_trades = models.IntegerField(default=0)

    # Futures strategy plugin fields (added migration 0021)
    strategy_plugin = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="BaseStrategy plugin name (e.g. 'opening_range_breakout', 'vwap_cross')",
    )
    futures_instrument = models.CharField(
        max_length=32,
        blank=True,
        default="NIFTY_FUT",
        help_text="Futures instrument key (e.g. 'NIFTY_FUT', 'BANKNIFTY_FUT')",
    )
    futures_lots = models.IntegerField(
        default=1,
        help_text="Number of lots for futures strategy execution",
    )

    class Meta:
        ordering = ["-deployed_at"]

    def __str__(self):
        return f"{self.user.username} | {self.name} | {self.state}"

    @property
    def is_active(self):
        return self.state in ("WAITING", "RUNNING")

    @property
    def capital_deployed(self):
        return float(self.capital_per_lot) * self.multiplier

    def open_trades(self):
        return self.trades.filter(status="OPEN")

    def has_open_positions(self):
        return self.open_trades().exists()

    def today_pnl(self):
        from django.utils import timezone
        import pytz

        today = timezone.now().astimezone(pytz.timezone("Asia/Kolkata")).date()
        closed = self.trades.filter(status="CLOSED", closed_at__date=today)
        return float(sum(t.pnl for t in closed))

    def running_pnl(self):
        """Unrealized P&L from open positions."""
        return float(sum(t.pnl for t in self.open_trades()))


class DailyPnLSnapshot(models.Model):
    """One row per user per date — pre-computed P&L for calendar & charts."""

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="pnl_snapshots"
    )
    date = models.DateField()
    gross_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    brokerage = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    taxes = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    trades_count = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    paper_mode = models.BooleanField(default=False)

    class Meta:
        unique_together = [["user", "date", "paper_mode"]]
        ordering = ["-date"]

    def __str__(self):
        mode = "PAPER" if self.paper_mode else "LIVE"
        return f"{self.user.username} | {self.date} | {mode} | ₹{self.gross_pnl}"


class PreBuiltAlgo(models.Model):
    """Marketplace algo — shown in Pre-Built Algos section."""

    RISK_CHOICES = [
        ("LOW", "Low Risk"),
        ("MEDIUM", "Medium Risk"),
        ("HIGH", "High Risk"),
    ]
    CATEGORY_CHOICES = [
        ("INDEX_OPTIONS_BUY", "Index Options Buying"),
        ("INDEX_OPTIONS_SELL", "Index Options Selling"),
        ("STOCK_OPTIONS_BUY", "Stock Options Buying"),
        ("STOCK_OPTIONS_SELL", "Stock Options Selling"),
        ("INDEX_FUTURES", "Index Futures"),
        ("STOCK_FUTURES", "Stock Futures"),
        ("EQUITY", "Equity Futures"),
    ]
    TYPE_CHOICES = [
        ("INDIVIDUAL", "Individual Algo"),
        ("BUNDLED", "Bundled Algos"),
        ("ALGOFOLIO", "AlgoFolio"),
    ]

    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True)
    description = models.TextField()
    provider = models.CharField(max_length=100, default="TradeAssist Pro LLP")
    algo_type = models.CharField(
        max_length=12, choices=TYPE_CHOICES, default="INDIVIDUAL"
    )
    category = models.CharField(
        max_length=25, choices=CATEGORY_CHOICES, default="INDEX_OPTIONS_BUY"
    )
    risk_level = models.CharField(max_length=8, choices=RISK_CHOICES, default="HIGH")
    min_investment = models.DecimalField(
        max_digits=12, decimal_places=2, default=150000
    )

    # Direction tags
    is_multi_directional = models.BooleanField(default=False)
    is_bullish = models.BooleanField(default=False)
    is_bearish = models.BooleanField(default=False)
    is_neutral = models.BooleanField(default=False)

    # Market conditions
    market_type = models.CharField(max_length=50, blank=True)
    trade_frequency = models.CharField(max_length=20, blank=True)

    # Pre-computed backtest stats
    win_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    profit_factor = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    rr_ratio = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    max_drawdown = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    return_6m = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    return_1y = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    return_2y = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    return_3y = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    dm_return = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    deployed_users = models.IntegerField(default=0)

    # Beginner guidance fields
    beginner_score = models.IntegerField(
        default=3, help_text="1=Expert only, 5=Perfect for beginners"
    )
    key_trigger = models.CharField(
        max_length=200,
        blank=True,
        help_text="e.g. 'VIX < 14 + EMA20 uptrend + PCR < 0.85'",
    )
    best_for = models.CharField(
        max_length=200,
        blank=True,
        help_text="e.g. '₹30K capital · Low frequency · CE-bias traders'",
    )
    index = models.CharField(
        max_length=30,
        blank=True,
        help_text="Primary index e.g. NIFTY, BANKNIFTY, SENSEX",
    )

    # Featured flags
    is_featured = models.BooleanField(default=False)
    is_highest_win_rate = models.BooleanField(default=False)
    is_most_deployed = models.BooleanField(default=False)
    is_most_profitable = models.BooleanField(default=False)
    is_recommended = models.BooleanField(default=False)

    is_active = models.BooleanField(default=True)
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "-deployed_users"]

    def __str__(self):
        return f"{self.name} [{self.algo_type}]"

    def direction_tags(self):
        tags = []
        if self.is_multi_directional:
            tags.append(("Multi Directional", "blue"))
        if self.is_bullish:
            tags.append(("Bull", "green"))
        if self.is_bearish:
            tags.append(("Bear", "red"))
        if self.is_neutral:
            tags.append(("Neutral", "yellow"))
        return tags

    @property
    def net_profit_1y(self):
        return round(float(self.min_investment) * float(self.return_1y) / 100, 2)

    @property
    def net_profit_display(self):
        v = self.net_profit_1y
        sign = "+" if v >= 0 else "-"
        return f"{sign}₹{abs(v):,.0f}"


class AlgoComponent(models.Model):
    """Sub-algo inside a bundled algo / algofolio with its weight."""

    algo = models.ForeignKey(
        PreBuiltAlgo, on_delete=models.CASCADE, related_name="components"
    )
    sub_algo = models.ForeignKey(
        PreBuiltAlgo,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="parent_bundles",
    )
    name = models.CharField(max_length=120)
    weight = models.IntegerField(default=33)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ["sort_order"]

    def __str__(self):
        return f"{self.algo.name} → {self.name} ({self.weight}%)"


class KillSwitchLog(models.Model):
    """Audit log for every kill switch activation."""

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    reason = models.CharField(max_length=255)
    options_closed = models.IntegerField(default=0)
    futures_closed = models.IntegerField(default=0)
    triggered_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"KillSwitch {self.user.username} {self.triggered_at:%Y-%m-%d %H:%M}"


class MultiLegStrategy(models.Model):
    """A user-defined multi-leg options strategy (Straddle, Iron Condor, etc.)."""

    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("deployed", "Deployed"),
        ("closed", "Closed"),
    ]
    TEMPLATE_CHOICES = [
        ("custom", "Custom"),
        ("long_straddle", "Long Straddle"),
        ("short_straddle", "Short Straddle"),
        ("long_strangle", "Long Strangle"),
        ("short_strangle", "Short Strangle"),
        ("bull_call_spread", "Bull Call Spread"),
        ("bear_put_spread", "Bear Put Spread"),
        ("iron_condor", "Iron Condor"),
        ("iron_butterfly", "Iron Butterfly"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="multi_leg_strategies")
    name = models.CharField(max_length=100)
    index = models.CharField(max_length=20, default="NIFTY")
    template = models.CharField(max_length=30, choices=TEMPLATE_CHOICES, default="custom")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="draft")
    paper_mode = models.BooleanField(default=True)

    net_premium = models.FloatField(default=0)      # positive = debit, negative = credit
    max_loss = models.FloatField(null=True, blank=True)
    max_profit = models.FloatField(null=True, blank=True)
    net_delta = models.FloatField(default=0)
    net_theta = models.FloatField(default=0)

    deployed_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    realised_pnl = models.FloatField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.index}) [{self.status}]"

    def get_legs_string(self):
        """Returns legs in payoff API format: PE:23500:105:1:BUY,CE:23500:90:1:BUY"""
        parts = []
        for leg in self.legs.all():
            parts.append(f"{leg.option_type}:{leg.strike}:{leg.premium or 0}:{leg.lots}:{leg.action}")
        return ",".join(parts)


class MultiLegPosition(models.Model):
    """One leg of a MultiLegStrategy."""

    strategy = models.ForeignKey(MultiLegStrategy, related_name="legs", on_delete=models.CASCADE)
    leg_number = models.IntegerField(default=1)
    option_type = models.CharField(max_length=2, choices=[("CE", "Call"), ("PE", "Put")])
    action = models.CharField(max_length=4, choices=[("BUY", "Buy"), ("SELL", "Sell")])
    strike = models.IntegerField()
    expiry = models.DateField(null=True, blank=True)
    lots = models.IntegerField(default=1)

    premium = models.FloatField(null=True, blank=True)      # filled at deploy
    order_id = models.CharField(max_length=100, blank=True)
    fill_price = models.FloatField(null=True, blank=True)   # actual execution price

    # Greeks at entry
    delta = models.FloatField(null=True, blank=True)
    gamma = models.FloatField(null=True, blank=True)
    theta = models.FloatField(null=True, blank=True)
    vega = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["leg_number"]

    def __str__(self):
        return f"Leg {self.leg_number}: {self.action} {self.lots}L {self.option_type} {self.strike}"


class AlgoLeaderboardEntry(models.Model):
    """Verified algo performance — sourced from closed AutoTrades."""
    INDEX_CHOICES = [("NIFTY", "NIFTY"), ("SENSEX", "SENSEX"), ("BANKNIFTY", "BANKNIFTY"), ("ALL", "All")]
    name = models.CharField(max_length=100)
    index = models.CharField(max_length=20, choices=INDEX_CHOICES, default="NIFTY")
    strategy_type = models.CharField(max_length=50, default="Directional")
    period_days = models.IntegerField(default=30)
    total_trades = models.IntegerField(default=0)
    win_rate = models.FloatField(default=0)
    avg_return_pct = models.FloatField(default=0)
    max_drawdown_pct = models.FloatField(default=0)
    sharpe_ratio = models.FloatField(null=True, blank=True)
    verified = models.BooleanField(default=False)
    live_since = models.DateField(null=True, blank=True)
    description = models.TextField(blank=True)
    algo = models.ForeignKey("PreBuiltAlgo", null=True, blank=True, on_delete=models.SET_NULL, related_name="leaderboard_entries")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-avg_return_pct"]

    def __str__(self):
        return f"{self.name} ({self.index}) {self.avg_return_pct:+.1f}%"

    def risk_grade(self):
        if self.max_drawdown_pct < 10:
            return "A"
        if self.max_drawdown_pct < 20:
            return "B"
        if self.max_drawdown_pct < 35:
            return "C"
        return "D"


# ── Strategy Marketplace (Phase 3) ────────────────────────────────────────────


class StrategyListing(models.Model):
    """
    A published futures strategy that other users can subscribe to.

    Creator publishes one of their StrategyDeployments to the marketplace
    with a monthly price. Subscribers get proportional FuturesPosition copies.
    Revenue is split 70% creator / 30% platform.
    """

    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("active", "Active"),
        ("paused", "Paused"),
        ("delisted", "Delisted"),
    ]

    creator = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="strategy_listings"
    )
    deployment = models.OneToOneField(
        "StrategyDeployment",
        on_delete=models.CASCADE,
        related_name="listing",
        null=True,
        blank=True,
        help_text="The StrategyDeployment whose signals will be copied to subscribers",
    )
    title = models.CharField(max_length=120)
    tagline = models.CharField(max_length=200, blank=True)
    description = models.TextField(blank=True)
    instrument = models.CharField(
        max_length=32,
        default="NIFTY_FUT",
        help_text="Primary trading instrument (e.g. NIFTY_FUT, GOLD_MCX)",
    )
    monthly_price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0,
        help_text="Monthly subscription price in INR (0 = free)",
    )
    min_capital = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=50000,
        help_text="Minimum capital (INR) recommended for subscribers",
    )
    creator_revenue_pct = models.IntegerField(
        default=70,
        help_text="Creator's revenue share percentage (platform keeps the rest)",
    )
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="draft")
    is_approved = models.BooleanField(
        default=True,
        help_text="Admin approval gate (auto-approved for now)",
    )

    # Live performance stats — refreshed daily by compute_futures_leaderboard task
    total_trades = models.IntegerField(default=0)
    win_rate = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    avg_monthly_pnl_pct = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    max_drawdown_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    sharpe_ratio = models.DecimalField(max_digits=6, decimal_places=3, default=0)

    # Aggregate counts
    total_subscribers = models.IntegerField(default=0)
    total_revenue = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-total_subscribers", "-avg_monthly_pnl_pct"]

    def __str__(self):
        return f"{self.title} by {self.creator.username} [{self.status}]"

    @property
    def is_free(self):
        return float(self.monthly_price) == 0

    @property
    def risk_grade(self):
        dd = float(self.max_drawdown_pct)
        if dd < 10:
            return "A"
        if dd < 20:
            return "B"
        if dd < 35:
            return "C"
        return "D"

    @property
    def platform_revenue_pct(self):
        return 100 - self.creator_revenue_pct


class StrategySubscription(models.Model):
    """
    A user subscribed to copy a StrategyListing.
    When the listing's StrategyDeployment opens a FuturesPosition,
    this subscriber also gets a proportional position.
    """

    STATUS_CHOICES = [
        ("active", "Active"),
        ("paused", "Paused"),
        ("cancelled", "Cancelled"),
        ("expired", "Expired"),
    ]

    subscriber = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="strategy_subscriptions"
    )
    listing = models.ForeignKey(
        StrategyListing, on_delete=models.CASCADE, related_name="subscriptions"
    )
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="active")
    risk_multiplier = models.FloatField(
        default=1.0,
        help_text="Lot multiplier vs leader (1.0 = same lots, 0.5 = half lots)",
    )
    max_capital = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=50000,
        help_text="Max capital (INR) to deploy per position for this subscription",
    )
    paper_mode = models.BooleanField(default=True)
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Subscription expiry (null = no expiry for free strategies)",
    )

    # Performance tracking
    total_trades_copied = models.IntegerField(default=0)
    realised_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("subscriber", "listing")]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.subscriber.username} → {self.listing.title} [{self.status}]"

    @property
    def is_live(self):
        return self.status == "active" and (
            self.expires_at is None or self.expires_at > timezone.now()
        )


class StrategyRevenue(models.Model):
    """
    Records each subscription payment and 70/30 platform split.
    One row per subscriber per billing month.
    """

    listing = models.ForeignKey(
        StrategyListing, on_delete=models.CASCADE, related_name="revenue_records"
    )
    subscriber = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="marketplace_payments"
    )
    subscription = models.ForeignKey(
        StrategySubscription, on_delete=models.SET_NULL, null=True, blank=True
    )
    period_month = models.CharField(
        max_length=7,
        help_text="Billing month in YYYY-MM format (e.g. '2026-07')",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    creator_share = models.DecimalField(max_digits=10, decimal_places=2)
    platform_share = models.DecimalField(max_digits=10, decimal_places=2)
    paid_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("listing", "subscriber", "period_month")]
        ordering = ["-paid_at"]

    def __str__(self):
        return f"₹{self.amount} — {self.listing.title} from {self.subscriber.username} ({self.period_month})"


# ── Fund Manager Mode ─────────────────────────────────────────────────────────


class FundManagerProfile(models.Model):
    """SEBI RA / fund manager who manages multiple client accounts."""
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="fund_manager_profile"
    )
    display_name = models.CharField(max_length=100)
    sebi_ra_number = models.CharField(max_length=30, blank=True, help_text="SEBI RA Registration Number")
    is_active = models.BooleanField(default=True)
    max_clients = models.IntegerField(default=10)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.display_name} — Fund Manager"

    def client_count(self):
        return self.managed_clients.filter(is_active=True).count()


class ManagedClient(models.Model):
    """A client account managed by a FundManagerProfile."""
    STATUS_CHOICES = [
        ("active", "Active"),
        ("paused", "Paused"),
        ("terminated", "Terminated"),
    ]
    fund_manager = models.ForeignKey(
        FundManagerProfile, on_delete=models.CASCADE, related_name="managed_clients"
    )
    client_user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="managed_by", null=True, blank=True
    )
    client_name = models.CharField(max_length=100)
    client_email = models.EmailField(blank=True)
    # Broker credentials for this client
    broker = models.CharField(max_length=10, default="upstox")
    broker_access_token = models.TextField(blank=True)
    broker_client_id = models.CharField(max_length=64, blank=True)
    # Capital allocation
    allocated_capital = models.DecimalField(max_digits=14, decimal_places=2, default=100000)
    risk_multiplier = models.FloatField(default=1.0, help_text="Lot multiplier vs reference portfolio")
    # Performance tracking
    realised_pnl = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="active")
    is_active = models.BooleanField(default=True)
    added_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-added_at"]

    def __str__(self):
        return f"{self.client_name} → {self.fund_manager.display_name}"


class FundTrade(models.Model):
    """A trade executed across multiple managed clients simultaneously."""
    STATUS_CHOICES = [
        ("pending", "Pending"), ("partial", "Partial"), ("complete", "Complete"), ("failed", "Failed")
    ]
    fund_manager = models.ForeignKey(
        FundManagerProfile, on_delete=models.CASCADE, related_name="fund_trades"
    )
    signal_ref = models.ForeignKey(
        "accounts.TradeSignal", null=True, blank=True, on_delete=models.SET_NULL
    )
    index = models.CharField(max_length=20)
    direction = models.CharField(max_length=4)
    strike = models.IntegerField()
    lots_reference = models.IntegerField(default=1, help_text="Reference lots — each client scales by their risk_multiplier")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    clients_total = models.IntegerField(default=0)
    clients_filled = models.IntegerField(default=0)
    total_pnl = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def fill_rate(self):
        return f"{self.clients_filled}/{self.clients_total}"


# ── Phase 4: White-Label / PMS / Managed Algo ─────────────────────────────────


class BrokerTenant(models.Model):
    """
    A broker (or RIA/RMF) who white-labels the StrykeX platform for their retail clients.

    Revenue flow:
        StrykeX collects subscription fee from end client.
        Broker earns client_revenue_pct% of that fee as referral share.
        Tracked in TenantClient rows; settled monthly.

    Branding:
        name, logo_url, primary_color let the broker customise the UI
        (full white-label requires subdomain config in nginx — out of scope here).
    """

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="broker_tenant"
    )
    name = models.CharField(max_length=120, help_text="Brand name shown to clients")
    tagline = models.CharField(max_length=200, blank=True)
    logo_url = models.URLField(blank=True, help_text="Logo URL (HTTPS recommended)")
    primary_color = models.CharField(
        max_length=7, default="#3B82F6", help_text="Hex color for branding (e.g. #3B82F6)"
    )
    referral_code = models.CharField(
        max_length=16, unique=True,
        help_text="Clients sign up with ?ref=<this_code> to be attributed to this tenant",
    )
    client_revenue_pct = models.IntegerField(
        default=20,
        help_text="% of subscription revenue paid to broker for referred clients",
    )
    sebi_registration = models.CharField(
        max_length=30, blank=True, help_text="SEBI registration number (RA/RIA/RMF)"
    )
    is_active = models.BooleanField(default=True)
    is_approved = models.BooleanField(default=False, help_text="Admin must approve before activation")

    # Aggregated KPIs — refreshed by monthly revenue task
    total_clients = models.IntegerField(default=0)
    total_aum = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    total_referral_revenue = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-total_clients"]

    def __str__(self):
        return f"{self.name} [{self.referral_code}]"

    @property
    def platform_revenue_pct(self):
        return 100 - self.client_revenue_pct


class TenantClient(models.Model):
    """A user attributed to a BrokerTenant via referral code at signup."""

    tenant = models.ForeignKey(
        BrokerTenant, on_delete=models.CASCADE, related_name="clients"
    )
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="tenant_memberships"
    )
    # Running P&L used to compute referral revenue (updated by monthly task)
    realised_pnl = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    referral_revenue_earned = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    onboarded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("tenant", "user")]

    def __str__(self):
        return f"{self.user.username} → {self.tenant.name}"


class FuturesAuditLog(models.Model):
    """
    Immutable, append-only audit trail for every futures position lifecycle event.

    Designed for SEBI PMS (Portfolio Management Services) compliance:
    - One row per event (OPENED, CLOSED, ROLLED, SL_UPDATED, COPY_OPENED, etc.)
    - Never modified after creation (no save/update — only create)
    - Referenced by the monthly PMS snapshot and the audit trail export

    Usage:
        from autotrade.services.futures_audit import write_audit_event
        write_audit_event("OPENED", position=pos, user=pos.user, detail={...})
    """

    EVENT_CHOICES = [
        ("OPENED",          "Position Opened"),
        ("CLOSED",          "Position Closed"),
        ("ROLLED",          "Position Rolled Over"),
        ("SL_UPDATED",      "Stop-Loss Updated"),
        ("TARGET_UPDATED",  "Target Updated"),
        ("COPY_OPENED",     "Copy Position Opened"),
        ("COPY_CLOSED",     "Copy Position Closed"),
        ("FUND_EXEC",       "Fund Manager Bulk Execute"),
        ("FUND_CLIENT_ADD", "Managed Client Added"),
        ("FUND_CLIENT_REM", "Managed Client Removed"),
        ("MANAGED_START",   "Managed Algo Started"),
        ("MANAGED_STOP",    "Managed Algo Stopped"),
        ("EOD_SNAPSHOT",    "EOD Position Snapshot"),
        ("RISK_BREACH",     "Risk Limit Breached"),
    ]

    event_type = models.CharField(max_length=20, choices=EVENT_CHOICES, db_index=True)
    position = models.ForeignKey(
        "FuturesPosition",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="futures_audit"
    )
    instrument = models.CharField(max_length=32, blank=True)
    direction = models.CharField(max_length=8, blank=True)
    lots = models.IntegerField(default=0)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    detail = models.JSONField(
        default=dict,
        blank=True,
        help_text="Event-specific metadata: signal_confidence, reason, pnl, strategy_name, etc.",
    )
    is_paper = models.BooleanField(default=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["user", "-timestamp"], name="fal_user_ts_idx"),
            models.Index(fields=["event_type", "-timestamp"], name="fal_evt_ts_idx"),
            models.Index(fields=["instrument", "-timestamp"], name="fal_inst_ts_idx"),
        ]

    def __str__(self):
        return f"{self.timestamp:%Y-%m-%d %H:%M} [{self.event_type}] {self.instrument} {self.lots}L"


class ManagedAlgoConfig(models.Model):
    """
    Links a FundManagerProfile to a StrategyListing so that all their
    ManagedClients are automatically subscribed and receive copied positions.

    Performance fee: fund manager earns performance_fee_pct% of clients' profits
    (standard 2/20 model — 2% mgmt fee not yet implemented at infra level).
    """

    STATUS_CHOICES = [
        ("active",  "Active"),
        ("paused",  "Paused"),
        ("stopped", "Stopped"),
    ]

    fund_manager = models.ForeignKey(
        FundManagerProfile, on_delete=models.CASCADE, related_name="managed_algo_configs"
    )
    listing = models.ForeignKey(
        "StrategyListing", on_delete=models.CASCADE, related_name="managed_algo_configs"
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="active")
    performance_fee_pct = models.IntegerField(
        default=20,
        help_text="% of realized P&L charged as performance fee (0 = no fee)",
    )
    high_water_mark = models.DecimalField(
        max_digits=14, decimal_places=2, default=0,
        help_text="Highest cumulative P&L reached — performance fee only charged on new highs",
    )
    started_at = models.DateTimeField(auto_now_add=True)
    stopped_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = [("fund_manager", "listing")]

    def __str__(self):
        return f"{self.fund_manager.display_name} → {self.listing.title} [{self.status}]"


# ── Phase 5: ML Signal Enhancement + Portfolio Optimizer ──────────────────────


class MLFeatureWeight(models.Model):
    """
    Learned win-rate weight per (feature_name, bucket, index) triplet.

    Populated by `retrain_ml_weights` Celery task (Sunday 7 AM).
    Read by `ml_signal_enhancer.compute_ml_adjustment()` at signal time
    to adjust confidence up/down based on historically reliable feature combos.

    No external ML library — pure DB aggregation over resolved TradeSignal rows.
    This makes the system fully auditable and SEBI-explainable.
    """

    FEATURE_CHOICES = [
        ("vix_bucket",    "VIX Bucket (low/medium/high/extreme)"),
        ("pcr_bucket",    "PCR Bucket (very_bullish/bullish/neutral/bearish/very_bearish)"),
        ("regime",        "Market Regime (TREND_UP/TREND_DOWN/RANGE_BOUND/PANIC/etc.)"),
        ("grade_bucket",  "Signal Grade (A+A / B / C / D)"),
        ("time_bucket",   "Time of Day (morning/midday/afternoon)"),
        ("dte_bucket",    "Days to Expiry (near/mid/far)"),
        ("direction",     "Signal Direction (BULLISH/BEARISH/NEUTRAL)"),
    ]

    index = models.CharField(max_length=10, db_index=True)
    feature_name = models.CharField(max_length=20, choices=FEATURE_CHOICES)
    bucket = models.CharField(max_length=30, help_text="The specific bucket value (e.g. 'low', 'morning')")

    sample_size = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    win_rate = models.FloatField(default=0.0, help_text="Historical win rate for signals with this feature bucket")
    avg_pnl_pct = models.FloatField(default=0.0, help_text="Average P&L% for this bucket")
    # Confidence adjustment: +ve = boost confidence, -ve = reduce
    confidence_delta = models.IntegerField(
        default=0,
        help_text="Points to add/subtract from signal confidence for this bucket (range: -15 to +10)",
    )
    last_trained = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("index", "feature_name", "bucket")]
        ordering = ["index", "feature_name", "bucket"]

    def __str__(self):
        return f"{self.index} {self.feature_name}={self.bucket}: WR={self.win_rate:.0%} Δconf={self.confidence_delta:+d}"


class MLSignalScore(models.Model):
    """
    Per-signal ML scoring record — created when a signal is enhanced.

    Records the feature vector, base confidence, ML-adjusted confidence,
    and which weight version was used. Enables auditing whether the ML
    layer is helping or hurting, and rollback if it degrades performance.
    """

    signal = models.OneToOneField(
        "accounts.TradeSignal",
        on_delete=models.CASCADE,
        related_name="ml_score",
    )
    base_conf = models.IntegerField(help_text="Original rule-based confidence score (0-100)")
    ml_adjusted_conf = models.IntegerField(help_text="ML-adjusted confidence after feature weighting")
    net_adjustment = models.IntegerField(
        default=0, help_text="ml_adjusted_conf - base_conf (positive = ML boosted confidence)"
    )
    feature_vector = models.JSONField(
        default=dict,
        help_text="Feature buckets used: {vix_bucket, pcr_bucket, regime, grade_bucket, ...}",
    )
    ml_breakdown = models.JSONField(
        default=list,
        help_text="List of {feature, bucket, confidence_delta, win_rate} for each feature",
    )
    weight_version = models.DateField(help_text="Date of the MLFeatureWeight data used (last Sunday)")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Signal {self.signal_id}: base={self.base_conf} → ml={self.ml_adjusted_conf} ({self.net_adjustment:+d})"


class PortfolioOptConfig(models.Model):
    """
    Per-user portfolio optimizer configuration.

    Controls Kelly fraction, drawdown guard, and correlation risk limits.
    Used by `portfolio_optimizer.compute_kelly_sizing()` to recommend
    optimal lot sizing for the next trade.
    """

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="portfolio_opt_config"
    )
    enabled = models.BooleanField(
        default=True, help_text="When disabled, optimizer returns default 1 lot"
    )
    # Kelly Criterion settings
    kelly_fraction = models.FloatField(
        default=0.25,
        help_text="Fraction of Kelly formula to use (0.25 = quarter Kelly — conservative)",
    )
    # Drawdown guard
    max_drawdown_pct = models.FloatField(
        default=15.0,
        help_text="If portfolio drawdown exceeds this %, reduce lots by 50%",
    )
    drawdown_halt_pct = models.FloatField(
        default=25.0,
        help_text="If portfolio drawdown exceeds this %, halt new trades entirely",
    )
    # Correlation risk
    max_corr_positions = models.IntegerField(
        default=3,
        help_text="Max number of same-direction open positions before warning",
    )
    # Capital reference for sizing
    reference_capital = models.DecimalField(
        max_digits=12, decimal_places=2, default=100000,
        help_text="Capital base for Kelly sizing calculations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} OptConfig (Kelly={self.kelly_fraction} MaxDD={self.max_drawdown_pct}%)"


class TradeNote(models.Model):
    """
    Trade journal entry — post-trade reflection linked to an AutoTrade.
    Keeps trade history annotated with learnings, mistakes, and emotions.
    Designed to be quick-logged from the positions cockpit UI.
    """

    EMOTION_CHOICES = [
        ("confident", "Confident"),
        ("neutral", "Neutral"),
        ("fearful", "Fearful"),
        ("greedy", "Greedy"),
        ("fomo", "FOMO"),
        ("overtraded", "Over-traded"),
    ]
    MISTAKE_CHOICES = [
        ("none", "No mistake"),
        ("early_exit", "Exited too early"),
        ("late_exit", "Held too long"),
        ("oversize", "Position too large"),
        ("no_plan", "Traded without a plan"),
        ("chased", "Chased the move"),
        ("ignored_sl", "Ignored stop-loss"),
        ("wrong_direction", "Wrong direction"),
    ]
    GRADE_CHOICES = [
        ("A", "A — Perfect execution"),
        ("B", "B — Good, minor errors"),
        ("C", "C — Average, fixable issues"),
        ("D", "D — Poor execution"),
        ("F", "F — Rule violation"),
    ]

    trade = models.OneToOneField(
        AutoTrade,
        on_delete=models.CASCADE,
        related_name="journal",
        help_text="The trade this note is attached to",
    )
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="trade_notes"
    )

    # Pre-trade plan vs actual
    planned_entry = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    planned_sl = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    planned_target = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    # Post-trade reflection
    setup_notes = models.TextField(blank=True, help_text="Why did you enter? What did the chart show?")
    execution_notes = models.TextField(blank=True, help_text="Did you follow the plan? What went wrong?")
    lessons = models.TextField(blank=True, help_text="Key learning from this trade")

    # Emotion + mistake tagging
    emotion_at_entry = models.CharField(max_length=12, choices=EMOTION_CHOICES, default="neutral")
    emotion_at_exit = models.CharField(max_length=12, choices=EMOTION_CHOICES, default="neutral")
    mistake_type = models.CharField(max_length=16, choices=MISTAKE_CHOICES, default="none")

    # Trade grade (self-assessed)
    trade_grade = models.CharField(max_length=1, choices=GRADE_CHOICES, blank=True)

    # Tags for filtering (e.g. "gap-up", "news-trade", "VWAP-reject")
    tags = models.CharField(
        max_length=200, blank=True, help_text="Comma-separated tags: gap-up, news-trade, etc."
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="tn_user_date_idx"),
            models.Index(fields=["user", "mistake_type"], name="tn_user_mistake_idx"),
        ]

    def __str__(self):
        return f"Journal: {self.trade} [{self.trade_grade or '?'}]"

    @property
    def tag_list(self) -> list:
        return [t.strip() for t in self.tags.split(",") if t.strip()]
