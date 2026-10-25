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


# Signal engines a user can choose to auto-trade (TradeSignal.strategy_source).
SIGNAL_SOURCE_CHOICES = [
    ("TREND", "Trend (master engine)"),
    ("SMARTMONEY", "Smart Money"),
    ("VOLPROFILE", "Volume Profile"),
    ("SCALP", "Quick Scalp"),
    ("OCCHAIN", "Option-Chain OI"),
    ("NIGHTPLAN", "Night Plan (overnight)"),
]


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
    # Daily profit goal. NULL = follow the platform default
    # (settings.AUTOTRADE_DEFAULT_DAILY_TARGET); a number is this user's own goal.
    # Once realised P&L reaches it, new entries stop for the rest of the day.
    daily_profit_target = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True,
        help_text="Own daily profit goal in rupees; empty = platform default",
    )
    # Latch: the day the goal was reached. Keeps trading stopped even if a
    # trade closing later in the day pulls realised P&L back under the goal.
    target_reached_on = models.DateField(null=True, blank=True)
    min_confidence = models.CharField(
        max_length=8, choices=CONF_CHOICES, default="HIGH"
    )
    indices = models.CharField(
        max_length=64,
        default="NIFTY,SENSEX",
        help_text="Comma-separated: NIFTY,SENSEX,BANKNIFTY",
    )
    # Which signal engines this user auto-trades. TREND is the master engine
    # (the only one that traded before this setting existed); the others are
    # opt-in. Engine auto-weighting still blocks any engine whose rolling
    # win rate is below 35%, whatever the user ticks.
    signal_sources = models.CharField(
        max_length=120,
        default="TREND",
        help_text="Comma-separated: " + ",".join(k for k, _ in SIGNAL_SOURCE_CHOICES),
    )
    # Position sizing: FIXED = lots_per_trade; CAPITAL = lots derived from
    # trading_capital and risk_per_trade_pct for each trade's actual SL risk.
    sizing_mode = models.CharField(
        max_length=8,
        choices=[("FIXED", "Fixed lots"), ("CAPITAL", "Based on capital")],
        default="FIXED",
    )
    trading_capital = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    risk_per_trade_pct = models.DecimalField(max_digits=4, decimal_places=2, default=2)
    # War Room "Auto Paper" toggle — persisted per user so it survives
    # new tabs/sessions (previously sessionStorage-only, resetting to OFF).
    auto_paper_enabled = models.BooleanField(
        default=False,
        help_text="War Room Auto Paper toggle (persisted per user)",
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

    # ── Day-end handling ──────────────────────────────────────────────────────
    # carry_forward=True: this user's positions are NOT force-closed by
    # eod_close_all — they are held past the session. (A live MIS position is
    # still squared off by the broker at its own cutoff; carry-forward is only
    # guaranteed for paper and NRML positions.)
    carry_forward = models.BooleanField(
        default=False,
        help_text="Hold positions past the session instead of auto-closing at 3:24 PM",
    )
    # Set when the user cancels the 10-second "closing all positions" popup.
    # eod_close_all leaves that user's positions alone for the rest of the day.
    eod_close_skip_date = models.DateField(
        null=True,
        blank=True,
        help_text="Date on which the user cancelled the EOD auto-close",
    )

    def reset_daily_pnl_if_needed(self):
        today = timezone.now().date()
        if self.pnl_reset_date != today:
            self.daily_pnl = 0
            self.trades_today = 0
            self.trades_today_date = today
            self.pnl_reset_date = today
            # The loss streak is a SESSION breaker, so it resets with the
            # session. Without this it deadlocks: N losses block all trading,
            # and a blocked account can never book the win that would clear
            # the streak — the user would be locked out permanently. The
            # kill switch (which does NOT auto-reset) stays the hard stop.
            self.consecutive_losses = 0
            self.save(
                update_fields=[
                    "daily_pnl",
                    "trades_today",
                    "trades_today_date",
                    "pnl_reset_date",
                    "consecutive_losses",
                ]
            )

    def within_loss_limit(self):
        self.reset_daily_pnl_if_needed()
        return float(self.daily_pnl) > -float(self.daily_loss_limit)

    # ── Daily profit goal ────────────────────────────────────────────────────
    @staticmethod
    def system_daily_target() -> float:
        from django.conf import settings

        return max(float(getattr(settings, "AUTOTRADE_DEFAULT_DAILY_TARGET", 0) or 0), 0.0)

    @staticmethod
    def system_daily_loss_limit() -> float:
        from django.conf import settings

        return max(float(getattr(settings, "AUTOTRADE_DEFAULT_DAILY_LOSS", 3000) or 3000), 500.0)

    @property
    def target_is_custom(self) -> bool:
        return self.daily_profit_target is not None

    def effective_daily_target(self) -> float:
        """Rupee goal in force for this user (0 = no goal)."""
        if self.daily_profit_target is not None:
            return max(float(self.daily_profit_target), 0.0)
        return self.system_daily_target()

    def target_reached(self) -> bool:
        """True once today's realised P&L met the goal (latched for the day)."""
        self.reset_daily_pnl_if_needed()
        today = timezone.now().date()
        if self.target_reached_on == today:
            return True
        goal = self.effective_daily_target()
        if goal > 0 and float(self.daily_pnl) >= goal:
            self.target_reached_on = today
            self.save(update_fields=["target_reached_on"])
            return True
        return False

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
        if self.target_reached():
            return (
                False,
                f"Daily profit target ₹{self.effective_daily_target():,.0f} reached — "
                "trading resumes tomorrow",
            )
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
        self.target_reached()  # latch the moment the goal is met

    def index_list(self):
        return [i.strip().upper() for i in self.indices.split(",") if i.strip()]

    def source_list(self):
        return [
            s.strip().upper() for s in (self.signal_sources or "").split(",") if s.strip()
        ]

    def accepts_source(self, strategy_source):
        return (strategy_source or "TREND").upper() in self.source_list()


class AutoTrade(models.Model):
    """Single auto-executed trade (paper or live)."""

    STATUS = [
        ("PENDING", "Pending"),
        ("OPEN", "Open"),
        ("CLOSED", "Closed"),
        ("FAILED", "Failed"),
        ("CANCELLED", "Cancelled"),
        ("BROKER_FAILED", "Broker Failed"),
    ]
    EXIT_REASONS = [
        ("TARGET", "Target Hit"),
        ("SL", "Stop Loss"),
        ("TRAIL_SL", "Trailing SL"),
        ("TIMESTOP", "Time Stop"),
        ("MANUAL", "Manual Exit"),
        ("EOD", "End of Day"),
        ("DRAWDOWN", "Drawdown Circuit"),
        ("SL_FAIL", "SL Failed"),
        ("ERROR", "Error"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="auto_trades")
    index = models.CharField(max_length=16)  # NIFTY / SENSEX / BANKNIFTY
    strike = models.IntegerField()
    option_type = models.CharField(max_length=4)  # CE / PE

    # ── Immutable exact-contract identity (forensic audit 2026-09-17) ───
    # The trade was opened against ONE specific expiry/key. Persisting it here
    # (from the accepted quote) lets exits/telemetry prove same-contract
    # equality instead of independently re-resolving the nearest expiry.
    expiry = models.DateField(
        null=True, blank=True,
        help_text="Exact contract expiry (IST date) the trade was filled against",
    )
    # Entry quote provenance: the actual accepted quote that set entry_price.
    # Persisted at fill time — the audit found paper fills outside the signal
    # entry zone AND blank instrument tokens on every row.
    entry_quote_observed_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Instant the accepted entry quote was observed (payload time)",
    )
    entry_quote_age_s = models.FloatField(
        null=True, blank=True,
        help_text="Cache-wrapper refresh age in seconds at entry fill",
    )
    entry_quote_source = models.CharField(
        max_length=32, blank=True, default="",
        help_text="Accepted entry quote source label (upstox / angelone / …)",
    )
    entry_quote_provenance = models.CharField(
        max_length=32, blank=True, default="",
        help_text="Accepted entry quote provenance (REAL_LIVE / FRESH_CACHE)",
    )

    instrument_token = models.CharField(max_length=64, blank=True)
    lots = models.IntegerField(default=1)
    lot_size = models.IntegerField(default=65)
    quantity = models.IntegerField(default=65)  # lots × lot_size

    # MIS = intraday, force-squared by eod_close_all at 3:24 PM.
    # NRML = overnight carry (Night Plan swing trades) — exempt from EOD
    # close and the intraday time-stop; broker DAY SL orders die at close,
    # so monitor_positions enforces the SL in software from the next session.
    PRODUCT_TYPES = [("MIS", "Intraday (MIS)"), ("NRML", "Overnight (NRML)")]
    product_type = models.CharField(
        max_length=4, choices=PRODUCT_TYPES, default="MIS", db_index=True
    )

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
    status = models.CharField(max_length=14, choices=STATUS, default="PENDING")
    EXECUTION_STATES = [
        ("VALIDATING", "Validating"),
        ("SUBMITTING", "Submitting"),
        ("ACCEPTED", "Accepted"),
        ("PARTIALLY_FILLED", "Partially filled"),
        ("PARTIAL", "Partial — poll-verified partial fill"),
        ("FILLED", "Filled"),
        ("REJECTED", "Rejected"),
        ("CANCELLED", "Cancelled"),
        ("FAILED", "Failed"),
        ("UNKNOWN", "Unknown — broker outcome unclear, reconcile"),
    ]
    # Separate broker execution state from legacy position lifecycle status.
    execution_state = models.CharField(
        max_length=20, choices=EXECUTION_STATES, default="FILLED", db_index=True
    )
    idempotency_key = models.CharField(max_length=128, null=True, blank=True, unique=True)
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

    # T1 exit-order execution fields (P0 real-broker half-exit).
    # These track the *second* order leg (the T1 software SELL of the first
    # half) independently from the buy leg. They are the only place the T1
    # exit may set half_exited/trailing_sl_price/pnl — always derived from a
    # broker-confirmed fill quantity, never from an assumed full fill.
    T1_EXIT_STATES = [
        ("", "No T1 exit order submitted"),
        ("SUBMITTING", "Submitting"),
        ("ACCEPTED", "Order accepted by broker"),
        ("PARTIALLY_FILLED", "Partially filled"),
        ("FILLED", "Filled"),
        ("REJECTED", "Rejected"),
        ("UNKNOWN", "Unknown — broker outcome unclear, reconcile"),
    ]
    t1_exit_state = models.CharField(
        max_length=20, choices=T1_EXIT_STATES, default="", blank=True, db_index=True
    )
    t1_exit_order_id = models.CharField(max_length=100, blank=True)
    t1_exit_fill_qty_actual = models.IntegerField(
        null=True, blank=True, help_text="Broker-confirmed filled quantity for the T1 exit leg"
    )
    t1_exit_fill_price_actual = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Broker-confirmed average fill price for the T1 exit leg",
    )
    t1_exit_verified = models.BooleanField(
        default=False, help_text="True once the T1 exit order fill was confirmed via broker API"
    )
    t1_exit_is_partial = models.BooleanField(
        default=False, help_text="True if the T1 exit order only partially filled"
    )
    t1_exit_submitted_at = models.DateTimeField(
        null=True, blank=True, help_text="When the T1 exit order was submitted to the broker"
    )
    # Redis-assisted dedupe for the T1 exit leg (mirrors buy-leg idempotency_key).
    t1_idempotency_key = models.CharField(
        max_length=128, null=True, blank=True, unique=True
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

    # ── Exit-trigger quote observability (SL/TARGET telemetry) ──────────────
    # Forensic telemetry captured at the instant the exit was decided. These
    # fields document WHICH market quote (and its provenance) caused the close.
    # Purely observational: they never influence the decision that produced
    # them. NULL when the close was not driven by an accepted quote (MANUAL /
    # EOD-only paths) or the underlying feed carried no bid/ask. Historical
    # rows have no telemetry (no backfill — this was added 2026-09-15).
    exit_trigger_ltp = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Accepted trigger LTP that caused the exit",
    )
    exit_trigger_bid = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Quote bid at trigger (NULL when the feed carried no bid/ask)",
    )
    exit_trigger_ask = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Quote ask at trigger (NULL when the feed carried no bid/ask)",
    )
    exit_trigger_mid = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="(bid+ask)/2 at trigger (NULL when bid/ask unavailable)",
    )
    exit_trigger_source = models.CharField(
        max_length=32, blank=True,
        help_text="Quote source at trigger (e.g. upstox / angelone / broker)",
    )
    exit_trigger_data_source = models.CharField(
        max_length=32, blank=True,
        help_text="Quote data_source at trigger (canonical provider label)",
    )
    exit_trigger_instrument_key = models.CharField(
        max_length=64, blank=True,
        help_text="Instrument key (exchange|token) of the trigger quote",
    )
    exit_trigger_received_at = models.CharField(
        max_length=64, blank=True,
        help_text="Feed received_at of the trigger quote (verbatim stamp)",
    )
    exit_trigger_age_s = models.FloatField(
        null=True, blank=True,
        help_text="Age (seconds) of the accepted trigger quote",
    )
    exit_trigger_provenance = models.CharField(
        max_length=32, blank=True,
        help_text="Canonical provenance of the trigger quote (REAL_LIVE / FRESH_CACHE)",
    )

    # Peak movement while open — MAX FAVORABLE / MAX ADVERSE move vs realized P&L
    max_favorable_ltp = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Highest premium seen while the position was open",
    )
    max_adverse_ltp = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Lowest premium seen while the position was open",
    )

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

    # ── Net P&L: one definition for every reader ────────────────────────────
    # `net_pnl` is the persisted answer; this fallback exists because rows
    # closed before net_pnl was ever written (all history) still have NULL and
    # were previously shown as GROSS on every "net" surface — the calendar in
    # analytics.py and the trade-memory bridge included.
    #
    # PAPER positions are never charged brokerage/taxes (the virtual-balance
    # refund in tasks._close_trade returns cost + pnl with no charge), so net
    # equals gross for them. LIVE positions subtract both charges.
    def derived_net_pnl(self) -> float:
        gross = float(self.pnl or 0)
        if self.paper_trade:
            return round(gross, 2)
        return round(gross - float(self.brokerage or 0) - float(self.taxes or 0), 2)

    def net_pnl_value(self) -> float:
        """Net P&L to report. Persisted value wins; else derived from charges."""
        if self.net_pnl is not None:
            return float(self.net_pnl)
        return self.derived_net_pnl()

    def apply_net_pnl(self) -> float:
        """Recompute net_pnl from the CURRENT pnl and persist it on save().

        Called by every close path (tasks._close_trade and
        api_views._close_trade_locally) so a closed trade always carries its
        own net figure instead of leaving NULL for readers to guess at.
        """
        self.net_pnl = self.derived_net_pnl()
        return float(self.net_pnl)

    def pnl_entry_price(self) -> float:
        """Entry price realized P&L is measured from.

        A live trade's ``entry_price`` is the quote the decision was taken
        at; what was actually paid is the broker's average fill
        (``fill_price_actual``, set by verify_pending_fills). P&L — and so
        the daily loss limit — is measured from the fill once the broker has
        confirmed it, so entry slippage is not left out. Without a confirmed
        fill (and for paper trades, whose entry_price IS the simulated fill)
        it falls back to ``entry_price``; live_policy refuses new live
        entries while P&L was booked on that unconfirmed basis.
        """
        if not self.paper_trade and self.fill_price_actual is not None and float(self.fill_price_actual) > 0:
            return float(self.fill_price_actual)
        return float(self.entry_price or 0)

    def remaining_open_qty(self) -> int:
        """Open quantity still held by this position.

        Single source of truth for the broker passive SL quantity (P0-3): a
        stop must never protect more than the current open quantity, and it
        must never be shrunk on unconfirmed facts.

        T1 books ``floor(quantity / 2)`` (see ``tasks._check_trade``), so once
        ``half_exited`` is set the remaining open quantity is
        ``quantity - floor(quantity / 2)``. Before a confirmed T1 booking —
        and on any rejected/unknown T1 — nothing is subtracted.

        When a broker-confirmed T1 exit fill exists (``t1_exit_fill_qty_actual``),
        that real quantity is authoritative: the remainder is
        ``quantity - t1_exit_fill_qty_actual``. This handles partial T1 fills
        (e.g. intended 50 but 40 actually sold → 60 still open) and also keeps
        legacy rows (``half_exited`` set, no fill field) on the floor-half rule.
        """
        if self.t1_exit_fill_qty_actual not in (None, 0):
            return max(self.quantity - self.t1_exit_fill_qty_actual, 0)
        if self.half_exited:
            return max(self.quantity - (self.quantity // 2), 0)
        return self.quantity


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

    # Which BaseStrategy plugin executes this algo (e.g. "option_buying", "vwap_cross")
    strategy_plugin = models.CharField(
        max_length=64,
        blank=True,
        default="option_buying",
        help_text="BaseStrategy plugin slug used when this algo is deployed",
    )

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
    # Live multi-client execution is unlocked ONLY by a superuser setting this
    # in Django admin. Default False; never set by page visits or user input.
    live_execution_approved = models.BooleanField(default=False)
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


# ── Phase 6: Advanced Risk Dashboard + Conditional Orders ─────────────────────


class PortfolioRiskSnapshot(models.Model):
    """
    Point-in-time portfolio risk snapshot — written every 30 min during market hours
    and at EOD. Stores Greek aggregates, VaR, and stress scenario impacts.

    VaR methodology: parametric (Gaussian), using 30-day DailyPnL history as the
    return series. 1% VaR = loss not expected to be exceeded 99% of the time.

    Stress scenarios model six parallel states:
        NIFTY ±1%, ±2%, ±3% — applied to all open FuturesPosition rows
        via approximate delta (1 = LONG, -1 = SHORT) × lot_size × spot_pct_change.

    Not for live order gating — informational only. No trading decisions are
    blocked based on these numbers; use PortfolioOptConfig.drawdown_halt_pct for that.
    """

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="risk_snapshots")
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    # Net Greeks across all open positions (options via BS + futures via delta=1)
    net_delta = models.FloatField(default=0.0)
    net_theta = models.FloatField(default=0.0)
    net_vega = models.FloatField(default=0.0)
    net_gamma = models.FloatField(default=0.0)

    # Parametric VaR (₹)
    var_99 = models.FloatField(default=0.0, help_text="1% VaR — 99% confidence level (₹)")
    var_95 = models.FloatField(default=0.0, help_text="5% VaR — 95% confidence level (₹)")

    # Stress scenarios — P&L impact in ₹ for each move
    stress_nifty_down_3pct = models.FloatField(default=0.0)
    stress_nifty_down_2pct = models.FloatField(default=0.0)
    stress_nifty_down_1pct = models.FloatField(default=0.0)
    stress_nifty_up_1pct = models.FloatField(default=0.0)
    stress_nifty_up_2pct = models.FloatField(default=0.0)
    stress_nifty_up_3pct = models.FloatField(default=0.0)
    stress_vix_spike = models.FloatField(default=0.0, help_text="VIX +5 scenario (options only)")

    # Portfolio state at snapshot time
    open_positions = models.IntegerField(default=0)
    total_margin_used = models.FloatField(default=0.0)
    total_unrealized_pnl = models.FloatField(default=0.0)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [models.Index(fields=["user", "-timestamp"], name="prs_user_ts_idx")]

    def __str__(self):
        return f"{self.user.username} risk@{self.timestamp:%H:%M} VaR99=₹{self.var_99:,.0f}"


class ConditionalOrder(models.Model):
    """
    Rules-based entry trigger — fires a futures trade when a market condition is met.

    Checked every 60 seconds by `check_conditional_orders_all` Celery task.
    When triggered, calls futures_executor.execute_futures_signal() with a synthetic
    signal, then marks the order as TRIGGERED (single-fire — does not repeat).

    Example use:
        "Buy NIFTY LONG 1 lot if spot crosses above 24500"
        "Buy GOLD LONG 2 lots at 9:20 AM"
        "Buy USDINR SHORT if spot drops below 83.50"
    """

    STATUS_CHOICES = [
        ("pending",   "Pending — waiting for trigger"),
        ("triggered", "Triggered — order placed"),
        ("cancelled", "Cancelled by user"),
        ("expired",   "Expired without triggering"),
        ("failed",    "Trigger condition met but order failed"),
    ]

    TRIGGER_CHOICES = [
        ("SPOT_ABOVE",    "Spot price crosses above trigger_price"),
        ("SPOT_BELOW",    "Spot price crosses below trigger_price"),
        ("PREMIUM_ABOVE", "Option/futures premium crosses above trigger_price"),
        ("PREMIUM_BELOW", "Option/futures premium crosses below trigger_price"),
        ("TIME_REACHED",  "Specific time of day reached (trigger_price ignored)"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="conditional_orders")
    instrument = models.CharField(max_length=32, help_text="e.g. NIFTY_FUT, GOLD_MCX, USDINR_FUT")
    direction = models.CharField(max_length=8, choices=[("LONG", "LONG"), ("SHORT", "SHORT")])
    lots = models.IntegerField(default=1)

    trigger_type = models.CharField(max_length=20, choices=TRIGGER_CHOICES)
    trigger_price = models.FloatField(help_text="Price level to trigger at (ignored for TIME_REACHED)")
    trigger_time = models.TimeField(
        null=True, blank=True,
        help_text="Only for TIME_REACHED — fire at this IST time",
    )

    # Optional link to an existing strategy deployment for context
    linked_deployment = models.ForeignKey(
        "StrategyDeployment",
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="conditional_orders",
    )

    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="pending", db_index=True)
    paper_mode = models.BooleanField(default=True)
    expires_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Auto-expire the trigger if not fired by this datetime",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    triggered_at = models.DateTimeField(null=True, blank=True)
    trigger_note = models.TextField(blank=True, help_text="Result of the trigger execution")

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "status"], name="co_user_status_idx")]

    def __str__(self):
        return f"{self.user.username} {self.trigger_type} {self.instrument} {self.direction} [{self.status}]"

    @property
    def is_active(self):
        return self.status == "pending"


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


# ── Phase 7: Scalp Scanner ────────────────────────────────────────────────────

class ScanResult(models.Model):
    """
    Per-instrument scalp signal snapshot written by `run_scalp_scan` Celery task every 5 min.
    Latest row per instrument = current scanner state.
    """
    DIRECTION_CHOICES = [("LONG", "Long"), ("SHORT", "Short"), ("WAIT", "Wait")]
    GRADE_CHOICES = [("A+", "A+"), ("A", "A"), ("B", "B"), ("C", "C"), ("D", "D")]

    instrument = models.CharField(max_length=32, db_index=True)
    direction = models.CharField(max_length=8, choices=DIRECTION_CHOICES, default="WAIT")
    score = models.IntegerField(default=0, help_text="0-100 composite score")
    grade = models.CharField(max_length=2, choices=GRADE_CHOICES, default="D")
    entry_price = models.FloatField(null=True, blank=True)
    sl_price = models.FloatField(null=True, blank=True)
    target_price = models.FloatField(null=True, blank=True)
    spot = models.FloatField(null=True, blank=True)
    rationale = models.TextField(blank=True)
    conditions_met = models.IntegerField(default=0)
    conditions_total = models.IntegerField(default=5)
    scanned_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-scanned_at", "-score"]
        indexes = [
            models.Index(fields=["instrument", "-scanned_at"], name="scan_inst_time_idx"),
        ]

    def __str__(self):
        return f"ScanResult({self.instrument} {self.direction} {self.score} @ {self.scanned_at:%H:%M})"

    @property
    def rr(self) -> float:
        """Risk:Reward ratio."""
        if not all([self.entry_price, self.sl_price, self.target_price]):
            return 0.0
        risk = abs(self.entry_price - self.sl_price)
        reward = abs(self.target_price - self.entry_price)
        return round(reward / risk, 2) if risk > 0 else 0.0


# ── Phase 7: Smart Alert Engine ───────────────────────────────────────────────

class SmartAlert(models.Model):
    """
    User-defined multi-condition alerts.

    Condition types:
        SPOT_CROSS_ABOVE / SPOT_CROSS_BELOW — spot crosses a level
        IV_RANK_ABOVE / IV_RANK_BELOW       — IV rank crosses a threshold
        PCR_ABOVE / PCR_BELOW               — PCR crosses a level
        SCAN_SIGNAL                          — any scanner signal fires for an instrument
        SIGNAL_DIRECTION                     — signal engine fires CE or PE for an index
        VIX_ABOVE / VIX_BELOW               — VIX crosses threshold

    Delivery: Telegram (default) + email (optional) + webhook (if configured)
    """
    CONDITION_CHOICES = [
        ("SPOT_CROSS_ABOVE", "Spot Crosses Above"),
        ("SPOT_CROSS_BELOW", "Spot Crosses Below"),
        ("IV_RANK_ABOVE",    "IV Rank Above"),
        ("IV_RANK_BELOW",    "IV Rank Below"),
        ("PCR_ABOVE",        "PCR Above"),
        ("PCR_BELOW",        "PCR Below"),
        ("SCAN_SIGNAL",      "Scanner Signal Fires"),
        ("SIGNAL_DIRECTION", "Signal Engine Direction"),
        ("VIX_ABOVE",        "VIX Above"),
        ("VIX_BELOW",        "VIX Below"),
    ]
    STATUS_CHOICES = [
        ("active",   "Active"),
        ("paused",   "Paused"),
        ("fired",    "Fired (once)"),
        ("expired",  "Expired"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="smart_alerts")
    name = models.CharField(max_length=80)
    instrument = models.CharField(max_length=32, help_text="e.g. NIFTY, BANKNIFTY, GOLD_MCX")
    condition_type = models.CharField(max_length=24, choices=CONDITION_CHOICES)
    threshold_value = models.FloatField(null=True, blank=True, help_text="Numeric threshold (spot/IVR/PCR/VIX level)")
    direction_filter = models.CharField(max_length=8, blank=True, help_text="CE or PE (for SIGNAL_DIRECTION)")

    # Delivery channels
    notify_telegram = models.BooleanField(default=True)
    notify_email = models.BooleanField(default=False)
    notify_webhook = models.BooleanField(default=False)

    # Repeat vs one-shot
    repeat = models.BooleanField(default=False, help_text="Re-arm after firing (else moves to 'fired')")
    cooldown_minutes = models.IntegerField(default=30, help_text="Min gap between repeat firings")

    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="active", db_index=True)
    fired_count = models.IntegerField(default=0)
    last_fired_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    # Prev value for cross detection
    _prev_value = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "status"], name="alert_user_status_idx"),
        ]

    def __str__(self):
        return f"SmartAlert({self.name}: {self.condition_type} {self.threshold_value})"
