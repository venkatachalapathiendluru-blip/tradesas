from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone


class AutoTradeProfile(models.Model):
    """Per-user auto-trade configuration and Upstox token."""

    CONF_CHOICES = [
        ('HIGH',   'HIGH signals only'),
        ('MEDIUM', 'MEDIUM + HIGH signals'),
    ]
    INDEX_CHOICES = 'NIFTY,BANKNIFTY,SENSEX'

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='autotrade_profile')

    # Upstox per-user token (separate from the platform's data-feed token)
    upstox_access_token = models.TextField(blank=True)
    upstox_connected_at = models.DateTimeField(null=True, blank=True)
    upstox_token_expiry = models.DateTimeField(null=True, blank=True)
    margin_available    = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    margin_refreshed_at = models.DateTimeField(null=True, blank=True)

    # Settings
    enabled     = models.BooleanField(default=False)
    paper_mode  = models.BooleanField(default=True)   # always start paper
    lots_per_trade   = models.IntegerField(default=1)
    max_open_trades  = models.IntegerField(default=2)
    daily_loss_limit = models.DecimalField(max_digits=8, decimal_places=2, default=3000)
    min_confidence   = models.CharField(max_length=8, choices=CONF_CHOICES, default='HIGH')
    indices          = models.CharField(max_length=64, default='NIFTY,SENSEX',
                                        help_text='Comma-separated: NIFTY,SENSEX,BANKNIFTY')

    # Virtual trading balance (paper mode)
    virtual_balance         = models.DecimalField(max_digits=14, decimal_places=2, default=100000)
    virtual_balance_initial = models.DecimalField(max_digits=14, decimal_places=2, default=100000)

    # Daily P&L tracking (reset each day)
    daily_pnl      = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    pnl_reset_date = models.DateField(null=True, blank=True)

    # Webhook token (unique per user, for TradingView integration)
    webhook_token  = models.CharField(max_length=64, unique=True, null=True, blank=True)

    # Futures trading settings
    futures_enabled    = models.BooleanField(default=False)
    futures_paper_mode = models.BooleanField(default=True)
    futures_lots       = models.IntegerField(default=1)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} autotrade ({'LIVE' if not self.paper_mode else 'PAPER'})"

    @property
    def is_connected(self):
        return bool(self.upstox_access_token)

    def reset_daily_pnl_if_needed(self):
        today = timezone.now().date()
        if self.pnl_reset_date != today:
            self.daily_pnl = 0
            self.pnl_reset_date = today
            self.save(update_fields=['daily_pnl', 'pnl_reset_date'])

    def within_loss_limit(self):
        self.reset_daily_pnl_if_needed()
        return float(self.daily_pnl) > -float(self.daily_loss_limit)

    def index_list(self):
        return [i.strip().upper() for i in self.indices.split(',') if i.strip()]


class AutoTrade(models.Model):
    """Single auto-executed trade (paper or live)."""

    STATUS = [
        ('PENDING',   'Pending'),
        ('OPEN',      'Open'),
        ('CLOSED',    'Closed'),
        ('FAILED',    'Failed'),
        ('CANCELLED', 'Cancelled'),
    ]
    EXIT_REASONS = [
        ('TARGET', 'Target Hit'),
        ('SL',     'Stop Loss'),
        ('MANUAL', 'Manual Exit'),
        ('EOD',    'End of Day'),
        ('ERROR',  'Error'),
    ]

    user         = models.ForeignKey(User, on_delete=models.CASCADE, related_name='auto_trades')
    index        = models.CharField(max_length=16)      # NIFTY / SENSEX / BANKNIFTY
    strike       = models.IntegerField()
    option_type  = models.CharField(max_length=4)        # CE / PE

    instrument_token = models.CharField(max_length=64, blank=True)
    lots      = models.IntegerField(default=1)
    lot_size  = models.IntegerField(default=75)
    quantity  = models.IntegerField(default=75)           # lots × lot_size

    # Upstox order IDs
    buy_order_id = models.CharField(max_length=64, blank=True)
    sl_order_id  = models.CharField(max_length=64, blank=True)

    entry_price  = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sl_price     = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    target_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    exit_price   = models.DecimalField(max_digits=10, decimal_places=2, null=True)

    pnl         = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    brokerage   = models.DecimalField(max_digits=10, decimal_places=2, default=20)
    taxes       = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    net_pnl     = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    status      = models.CharField(max_length=12, choices=STATUS, default='PENDING')
    exit_reason = models.CharField(max_length=8, choices=EXIT_REASONS, blank=True)
    paper_trade = models.BooleanField(default=True)
    deployment  = models.ForeignKey('StrategyDeployment', null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name='trades')

    # Partial booking + trailing SL
    half_exited      = models.BooleanField(default=False)      # True after 50% booked at T1
    trailing_sl_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    t1_price         = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    signal_ref = models.CharField(max_length=128, blank=True)  # e.g. "TradePlan:42"
    notes      = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    closed_at  = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return (f"{self.user.username} | {self.index} {self.strike} {self.option_type} "
                f"| {self.status} | {'PAPER' if self.paper_trade else 'LIVE'}")


class UpstoxInstrumentCache(models.Model):
    """Daily cache of NSE/BSE F&O instrument keys from Upstox master."""

    instrument_key  = models.CharField(max_length=64, unique=True)
    exchange        = models.CharField(max_length=16)
    name            = models.CharField(max_length=32)   # NIFTY, BANKNIFTY, SENSEX
    tradingsymbol   = models.CharField(max_length=64)
    expiry          = models.DateField()
    strike          = models.FloatField()
    lot_size        = models.IntegerField()
    instrument_type = models.CharField(max_length=4)    # CE / PE
    refreshed_at    = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['name', 'strike', 'instrument_type', 'expiry']),
        ]

    def __str__(self):
        return f"{self.tradingsymbol} [{self.instrument_key}]"


class FuturesPosition(models.Model):
    """Open or closed futures position (paper or live)."""

    DIRECTION = [("LONG","Long"),("SHORT","Short")]
    STATUS    = [("OPEN","Open"),("CLOSED","Closed"),("ROLLED","Rolled")]
    EXIT_REASONS = [
        ("TARGET","Target Hit"),("SL","Stop Loss"),("MANUAL","Manual"),
        ("EOD","End of Day"),("ROLLOVER","Rollover"),("KILL","Kill Switch"),
    ]

    user           = models.ForeignKey(User, on_delete=models.CASCADE, related_name="futures_positions")
    strategy_name  = models.CharField(max_length=100, blank=True)
    instrument     = models.CharField(max_length=32)           # NIFTY_FUT
    instrument_key = models.CharField(max_length=64, blank=True)
    expiry         = models.DateField(null=True, blank=True)
    direction      = models.CharField(max_length=8, choices=DIRECTION)
    lots           = models.IntegerField(default=1)
    lot_size       = models.IntegerField(default=75)
    quantity       = models.IntegerField(default=75)
    entry_price    = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    exit_price     = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    sl_price       = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    target_price   = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    buy_order_id   = models.CharField(max_length=64, blank=True)
    sl_order_id    = models.CharField(max_length=64, blank=True)
    unrealized_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    realized_pnl   = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    margin_used    = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status         = models.CharField(max_length=8, choices=STATUS, default="OPEN")
    exit_reason    = models.CharField(max_length=16, choices=EXIT_REASONS, blank=True)
    paper_trade    = models.BooleanField(default=True)
    notes          = models.TextField(blank=True)
    opened_at      = models.DateTimeField(auto_now_add=True)
    closed_at      = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]

    def __str__(self):
        return f"{self.user.username}|{self.instrument}|{self.direction}|{self.status}"

    @property
    def pnl_per_lot(self):
        ep = float(self.exit_price or 0)
        ent = float(self.entry_price)
        if not ep:
            return 0
        diff = ep - ent
        return diff * self.lot_size if self.direction == "LONG" else -diff * self.lot_size

    @property
    def total_pnl(self):
        return round(self.pnl_per_lot * self.lots, 2)


class StrategyDeployment(models.Model):
    """A user's deployed algo strategy — tracks state and cumulative P&L."""

    STATE_CHOICES = [
        ('WAITING', 'Waiting for Entry Signal'),
        ('RUNNING', 'Live — Position Open'),
        ('PAUSED',  'Paused for Today'),
        ('STOPPED', 'Stopped'),
    ]
    STRATEGY_TYPES = [
        ('CE_BUY',    'Option Buy CE'),
        ('PE_BUY',    'Option Buy PE'),
        ('STRADDLE',  'Short Straddle'),
        ('STRANGLE',  'Short Strangle'),
        ('FUTURES_L', 'Futures Long'),
        ('FUTURES_S', 'Futures Short'),
        ('CUSTOM',    'Custom'),
    ]

    user            = models.ForeignKey(User, on_delete=models.CASCADE, related_name='deployments')
    name            = models.CharField(max_length=120)
    strategy_type   = models.CharField(max_length=12, choices=STRATEGY_TYPES, default='CE_BUY')
    index           = models.CharField(max_length=20, default='NIFTY')
    multiplier      = models.PositiveIntegerField(default=1)
    capital_per_lot = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    state           = models.CharField(max_length=10, choices=STATE_CHOICES, default='WAITING')
    paper_mode      = models.BooleanField(default=True)

    deployed_at     = models.DateTimeField(auto_now_add=True)
    paused_at       = models.DateTimeField(null=True, blank=True)
    paused_until    = models.DateField(null=True, blank=True)   # auto-resume next trading day
    stopped_at      = models.DateTimeField(null=True, blank=True)

    # Link to marketplace algo (if deployed from Pre-Built Algos)
    algo            = models.ForeignKey('PreBuiltAlgo', null=True, blank=True,
                                        on_delete=models.SET_NULL, related_name='user_deployments')

    # Cached cumulative stats (updated by daily snapshot task)
    total_pnl       = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_trades    = models.IntegerField(default=0)

    class Meta:
        ordering = ['-deployed_at']

    def __str__(self):
        return f"{self.user.username} | {self.name} | {self.state}"

    @property
    def is_active(self):
        return self.state in ('WAITING', 'RUNNING')

    @property
    def capital_deployed(self):
        return float(self.capital_per_lot) * self.multiplier

    def open_trades(self):
        return self.trades.filter(status='OPEN')

    def has_open_positions(self):
        return self.open_trades().exists()

    def today_pnl(self):
        from django.utils import timezone
        import pytz
        today = timezone.now().astimezone(pytz.timezone('Asia/Kolkata')).date()
        closed = self.trades.filter(status='CLOSED', closed_at__date=today)
        return float(sum(t.pnl for t in closed))

    def running_pnl(self):
        """Unrealized P&L from open positions."""
        return float(sum(t.pnl for t in self.open_trades()))


class DailyPnLSnapshot(models.Model):
    """One row per user per date — pre-computed P&L for calendar & charts."""

    user        = models.ForeignKey(User, on_delete=models.CASCADE, related_name='pnl_snapshots')
    date        = models.DateField()
    gross_pnl   = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_pnl     = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    brokerage   = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    taxes       = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    trades_count = models.IntegerField(default=0)
    wins        = models.IntegerField(default=0)
    losses      = models.IntegerField(default=0)
    paper_mode  = models.BooleanField(default=False)

    class Meta:
        unique_together = [['user', 'date', 'paper_mode']]
        ordering = ['-date']

    def __str__(self):
        mode = 'PAPER' if self.paper_mode else 'LIVE'
        return f"{self.user.username} | {self.date} | {mode} | ₹{self.gross_pnl}"


class PreBuiltAlgo(models.Model):
    """Marketplace algo — shown in Pre-Built Algos section."""

    RISK_CHOICES = [('LOW', 'Low Risk'), ('MEDIUM', 'Medium Risk'), ('HIGH', 'High Risk')]
    CATEGORY_CHOICES = [
        ('INDEX_OPTIONS_BUY',  'Index Options Buying'),
        ('INDEX_OPTIONS_SELL', 'Index Options Selling'),
        ('STOCK_OPTIONS_BUY',  'Stock Options Buying'),
        ('STOCK_OPTIONS_SELL', 'Stock Options Selling'),
        ('INDEX_FUTURES',      'Index Futures'),
        ('STOCK_FUTURES',      'Stock Futures'),
        ('EQUITY',             'Equity Futures'),
    ]
    TYPE_CHOICES = [
        ('INDIVIDUAL', 'Individual Algo'),
        ('BUNDLED',    'Bundled Algos'),
        ('ALGOFOLIO',  'AlgoFolio'),
    ]

    name             = models.CharField(max_length=120)
    slug             = models.SlugField(unique=True)
    description      = models.TextField()
    provider         = models.CharField(max_length=100, default='TradeAssist Pro LLP')
    algo_type        = models.CharField(max_length=12, choices=TYPE_CHOICES, default='INDIVIDUAL')
    category         = models.CharField(max_length=25, choices=CATEGORY_CHOICES, default='INDEX_OPTIONS_BUY')
    risk_level       = models.CharField(max_length=8, choices=RISK_CHOICES, default='HIGH')
    min_investment   = models.DecimalField(max_digits=12, decimal_places=2, default=150000)

    # Direction tags
    is_multi_directional = models.BooleanField(default=False)
    is_bullish       = models.BooleanField(default=False)
    is_bearish       = models.BooleanField(default=False)
    is_neutral       = models.BooleanField(default=False)

    # Market conditions
    market_type      = models.CharField(max_length=50, blank=True)
    trade_frequency  = models.CharField(max_length=20, blank=True)

    # Pre-computed backtest stats
    win_rate         = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    profit_factor    = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    rr_ratio         = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    max_drawdown     = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    return_6m        = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    return_1y        = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    return_2y        = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    return_3y        = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    dm_return        = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    deployed_users   = models.IntegerField(default=0)

    # Featured flags
    is_featured             = models.BooleanField(default=False)
    is_highest_win_rate     = models.BooleanField(default=False)
    is_most_deployed        = models.BooleanField(default=False)
    is_most_profitable      = models.BooleanField(default=False)
    is_recommended          = models.BooleanField(default=False)

    is_active        = models.BooleanField(default=True)
    sort_order       = models.IntegerField(default=0)
    created_at       = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['sort_order', '-deployed_users']

    def __str__(self):
        return f"{self.name} [{self.algo_type}]"

    def direction_tags(self):
        tags = []
        if self.is_multi_directional:
            tags.append(('Multi Directional', 'blue'))
        if self.is_bullish:
            tags.append(('Bull', 'green'))
        if self.is_bearish:
            tags.append(('Bear', 'red'))
        if self.is_neutral:
            tags.append(('Neutral', 'yellow'))
        return tags

    @property
    def net_profit_1y(self):
        return round(float(self.min_investment) * float(self.return_1y) / 100, 2)

    @property
    def net_profit_display(self):
        v = self.net_profit_1y
        sign = '+' if v >= 0 else '-'
        return f"{sign}₹{abs(v):,.0f}"


class AlgoComponent(models.Model):
    """Sub-algo inside a bundled algo / algofolio with its weight."""

    algo       = models.ForeignKey(PreBuiltAlgo, on_delete=models.CASCADE, related_name='components')
    sub_algo   = models.ForeignKey(PreBuiltAlgo, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name='parent_bundles')
    name       = models.CharField(max_length=120)
    weight     = models.IntegerField(default=33)
    sort_order = models.IntegerField(default=0)

    class Meta:
        ordering = ['sort_order']

    def __str__(self):
        return f"{self.algo.name} → {self.name} ({self.weight}%)"


class KillSwitchLog(models.Model):
    """Audit log for every kill switch activation."""
    user          = models.ForeignKey(User, on_delete=models.CASCADE)
    reason        = models.CharField(max_length=255)
    options_closed = models.IntegerField(default=0)
    futures_closed = models.IntegerField(default=0)
    triggered_at  = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"KillSwitch {self.user.username} {self.triggered_at:%Y-%m-%d %H:%M}"
