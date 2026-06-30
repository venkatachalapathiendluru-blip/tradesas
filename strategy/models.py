from django.db import models
from django.contrib.auth.models import User

TIMEFRAME_CHOICES = [
    ("1m", "1 Min"),
    ("5m", "5 Min"),
    ("15m", "15 Min"),
    ("1h", "1 Hour"),
    ("1d", "Daily"),
]
INSTRUMENT_CHOICES = [
    ("NIFTY_FUT", "NIFTY Futures"),
    ("BANKNIFTY_FUT", "BANKNIFTY Futures"),
    ("SENSEX_FUT", "SENSEX Futures"),
    ("FINNIFTY_FUT", "FINNIFTY Futures"),
    ("NIFTY_OPT", "NIFTY Options"),
    ("BANKNIFTY_OPT", "BANKNIFTY Options"),
    ("SENSEX_OPT", "SENSEX Options"),
]
STATUS_CHOICES = [
    ("draft", "Draft"),
    ("backtesting", "Backtesting"),
    ("paper", "Paper Trading"),
    ("live", "Live"),
    ("paused", "Paused"),
    ("archived", "Archived"),
]


class Strategy(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="strategies")
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    instrument = models.CharField(
        max_length=32, choices=INSTRUMENT_CHOICES, default="NIFTY_FUT"
    )
    instrument_type = models.CharField(
        max_length=8,
        default="futures",
        choices=[
            ("futures", "Index Futures"),
            ("options", "Index Options"),
            ("both", "Futures + Options"),
        ],
    )
    timeframe = models.CharField(max_length=8, default="5m", choices=TIMEFRAME_CHOICES)
    entry_conditions = models.JSONField(default=list)
    exit_conditions = models.JSONField(default=list)
    lots_mode = models.CharField(
        max_length=16,
        default="fixed",
        choices=[
            ("fixed", "Fixed Lots"),
            ("capital_pct", "% of Capital"),
            ("risk_based", "Risk-Based"),
        ],
    )
    lots = models.IntegerField(default=1)
    capital_pct = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    risk_per_trade = models.DecimalField(max_digits=8, decimal_places=2, default=1000)
    sl_type = models.CharField(
        max_length=16,
        default="points",
        choices=[
            ("points", "Fixed Points"),
            ("pct", "Percentage"),
            ("atr", "ATR Multiple"),
        ],
    )
    sl_value = models.DecimalField(max_digits=8, decimal_places=2, default=50)
    target_type = models.CharField(
        max_length=16,
        default="rr",
        choices=[
            ("points", "Fixed Points"),
            ("rr", "Risk:Reward"),
            ("indicator", "Indicator"),
        ],
    )
    target_rr = models.DecimalField(max_digits=4, decimal_places=1, default=2.0)
    max_daily_loss = models.DecimalField(max_digits=10, decimal_places=2, default=3000)
    max_drawdown_pct = models.DecimalField(max_digits=5, decimal_places=2, default=10)
    max_open_trades = models.IntegerField(default=1)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="draft")
    is_public = models.BooleanField(default=False)
    marketplace_price = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )
    is_template = models.BooleanField(default=False)
    template_win_rate = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True
    )
    template_avg_monthly_pnl = models.IntegerField(null=True, blank=True)
    marketplace_rating = models.DecimalField(max_digits=3, decimal_places=1, default=0)
    marketplace_purchases = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name_plural = "Strategies"

    def __str__(self):
        return f"{self.name} [{self.status}]"

    @property
    def index_name(self):
        return self.instrument.replace("_FUT", "").replace("_OPT", "")

    @property
    def is_futures(self):
        return "_FUT" in self.instrument

    @property
    def status_color(self):
        return {
            "live": "green",
            "paper": "blue",
            "draft": "gray",
            "paused": "yellow",
            "archived": "gray",
            "backtesting": "purple",
        }.get(self.status, "gray")


class StrategyBacktestResult(models.Model):
    strategy = models.ForeignKey(
        Strategy, on_delete=models.CASCADE, related_name="backtest_results"
    )
    from_date = models.DateField()
    to_date = models.DateField()
    status = models.CharField(
        max_length=16,
        default="RUNNING",
        choices=[("RUNNING", "Running"), ("DONE", "Done"), ("ERROR", "Error")],
    )
    total_trades = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    win_rate = models.DecimalField(max_digits=5, decimal_places=1, default=0)
    total_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    avg_pnl = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    max_drawdown = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    sharpe_ratio = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    equity_final = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    return_pct = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    equity_curve = models.JSONField(default=list)
    trade_log = models.JSONField(default=list)
    error_msg = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class StrategyAlgo(models.Model):
    """
    Backtesting-focused algo profile for strategy app.
    Distinct from autotrade.PreBuiltAlgo (marketplace card) — stores equity curves,
    monthly returns, config JSON, and IS/OOS backtest windows.
    Renamed from PreBuiltAlgo (2026-06-30) to avoid name collision.
    """
    ALGO_TYPE_CHOICES = [
        ("combo", "Multi-Directional Combo"),
        ("orb", "Opening Range Breakout"),
        ("signal", "TradeAssist Signal"),
        ("trend", "Trend Following"),
    ]
    INDEX_CHOICES = [
        ("NIFTY", "NIFTY 50"),
        ("SENSEX", "SENSEX"),
        ("BANKNIFTY", "BANKNIFTY"),
    ]

    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    description = models.TextField()
    index = models.CharField(max_length=12, choices=INDEX_CHOICES, default="NIFTY")
    algo_type = models.CharField(
        max_length=16, choices=ALGO_TYPE_CHOICES, default="combo"
    )
    tags = models.JSONField(default=list)
    min_capital = models.IntegerField(default=50000)
    is_active = models.BooleanField(default=True)
    is_high_risk = models.BooleanField(default=False)

    win_rate_1y = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    profit_factor = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    rr_ratio = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    max_drawdown_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    return_6m = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    return_1y = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    gross_pnl_1y = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_trades_1y = models.IntegerField(default=0)
    avg_monthly_return = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    backtest_from = models.DateField(null=True, blank=True)
    backtest_to = models.DateField(null=True, blank=True)
    equity_curve_1y = models.JSONField(default=list)
    monthly_returns = models.JSONField(default=dict)

    best_conditions = models.CharField(max_length=100, default="Trending Market")
    rationale = models.CharField(max_length=100, default="Price Action")
    trade_frequency = models.CharField(
        max_length=8,
        default="Medium",
        choices=[("Low", "Low"), ("Medium", "Medium"), ("High", "High")],
    )
    deployed_users_count = models.IntegerField(default=0)
    config = models.JSONField(default=dict)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-deployed_users_count"]
        db_table = "strategy_prebuiltalgo"  # keep existing DB table name — no data migration needed

    def __str__(self):
        return f"{self.name} [{self.index}]"

    @property
    def lot_size(self):
        try:
            from marketdata.models import get_index_config
            return get_index_config(self.index)["lot_size"]
        except Exception:
            return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(self.index, 65)


# Backward-compat alias — remove after all callsites updated
PreBuiltAlgo = StrategyAlgo


class DeployedAlgo(models.Model):
    MODE_CHOICES = [("paper", "Paper (Virtual)"), ("live", "Live")]
    STATUS_CHOICES = [
        ("active", "Active"),
        ("paused", "Paused"),
        ("stopped", "Stopped"),
    ]

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="deployed_algos"
    )
    algo = models.ForeignKey(
        StrategyAlgo, on_delete=models.CASCADE, related_name="deployments"
    )
    mode = models.CharField(max_length=8, choices=MODE_CHOICES, default="paper")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="active")
    multiplier = models.IntegerField(default=1)
    lots = models.IntegerField(default=1)

    total_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    today_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_trades = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    pnl_reset_date = models.DateField(null=True, blank=True)

    deployed_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "algo")
        ordering = ["-deployed_at"]

    def __str__(self):
        return f"{self.user.username} → {self.algo.name} [{self.mode}]"

    @property
    def win_rate(self):
        return round(self.wins / self.total_trades * 100, 1) if self.total_trades else 0


class AlgoTrade(models.Model):
    EXIT_CHOICES = [
        ("SL", "Stop Loss"),
        ("TARGET", "Target Hit"),
        ("EOD", "EOD Close"),
        ("MANUAL", "Manual Exit"),
    ]

    deployed_algo = models.ForeignKey(
        DeployedAlgo, on_delete=models.CASCADE, related_name="trades"
    )
    index = models.CharField(max_length=12)
    strike = models.IntegerField()
    option_type = models.CharField(max_length=2)
    expiry = models.DateField(null=True, blank=True)

    entry_price = models.DecimalField(max_digits=10, decimal_places=2)
    exit_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    sl_price = models.DecimalField(max_digits=10, decimal_places=2)
    target_price = models.DecimalField(max_digits=10, decimal_places=2)

    lots = models.IntegerField(default=1)
    lot_size = models.IntegerField(default=65)
    quantity = models.IntegerField(default=65)

    pnl = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    pnl_pct = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    points_captured = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )

    entry_time = models.DateTimeField(auto_now_add=True)
    exit_time = models.DateTimeField(null=True, blank=True)
    exit_reason = models.CharField(max_length=10, choices=EXIT_CHOICES, blank=True)

    upstox_order_id = models.CharField(max_length=64, blank=True)
    paper_trade = models.BooleanField(default=True)
    status = models.CharField(
        max_length=10,
        default="OPEN",
        choices=[("OPEN", "Open"), ("CLOSED", "Closed"), ("FAILED", "Failed")],
    )
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-entry_time"]

    def __str__(self):
        return f"{self.deployed_algo.algo.name} {self.index} {self.strike}{self.option_type}"


class AlgoDailyPnL(models.Model):
    deployed_algo = models.ForeignKey(
        DeployedAlgo, on_delete=models.CASCADE, related_name="daily_pnl_records"
    )
    date = models.DateField()
    pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    trades_count = models.IntegerField(default=0)
    win_count = models.IntegerField(default=0)
    loss_count = models.IntegerField(default=0)

    class Meta:
        unique_together = ("deployed_algo", "date")
        ordering = ["-date"]

    def __str__(self):
        return f"{self.deployed_algo} | {self.date} | ₹{self.pnl}"


class WebhookConfig(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="webhooks")
    strategy = models.ForeignKey(
        Strategy, on_delete=models.SET_NULL, null=True, blank=True
    )
    name = models.CharField(max_length=100)
    token = models.CharField(max_length=64, unique=True)
    is_active = models.BooleanField(default=True)
    last_triggered = models.DateTimeField(null=True, blank=True)
    trigger_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} ({self.user.username})"

    def get_webhook_url(self):
        from django.conf import settings

        base = getattr(settings, "SITE_URL", "http://127.0.0.1:8002")
        return f"{base}/strategy/webhook/{self.token}/"
