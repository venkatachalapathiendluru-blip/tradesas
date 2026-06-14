import secrets
from django.db import models
from django.utils import timezone
from django.contrib.auth.models import User
from datetime import timedelta


class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    google_id = models.CharField(max_length=200, blank=True, null=True, unique=True)
    avatar = models.URLField(blank=True, null=True)
    phone = models.CharField(max_length=20, blank=True, null=True)
    telegram_chat_id = models.CharField(max_length=50, blank=True, null=True)
    telegram_indices = models.CharField(
        max_length=100, default="NIFTY,SENSEX", blank=True,
        help_text="Comma-separated indices the user wants Telegram alerts for"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.email} profile"


class Subscription(models.Model):
    PLAN_FREE = "free"
    PLAN_MONTHLY = "monthly"
    PLAN_YEARLY = "yearly"

    PLAN_CHOICES = [
        (PLAN_FREE, "Free (3 signals/day)"),
        (PLAN_MONTHLY, "Monthly Pro - Rs.99/mo"),
        (PLAN_YEARLY, "Yearly Pro - Rs.999/yr"),
    ]

    STATUS_ACTIVE = "active"
    STATUS_TRIAL = "trial"
    STATUS_EXPIRED = "expired"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_TRIAL, "Trial"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="subscription")
    plan = models.CharField(max_length=20, choices=PLAN_CHOICES, default=PLAN_FREE)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_TRIAL)
    active_until = models.DateTimeField(null=True, blank=True)
    razorpay_subscription_id = models.CharField(max_length=100, blank=True, null=True)
    razorpay_plan_id = models.CharField(max_length=100, blank=True, null=True)
    signals_used_today = models.IntegerField(default=0)
    signals_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    FREE_DAILY_LIMIT = 3

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.email} - {self.plan} ({self.status})"

    @property
    def is_pro(self):
        # Superusers/staff always get full Pro access — no subscription needed
        if self.user.is_superuser or self.user.is_staff:
            return True
        return (
            self.plan in (self.PLAN_MONTHLY, self.PLAN_YEARLY)
            and self.status == self.STATUS_ACTIVE
            and (self.active_until is None or self.active_until > timezone.now())
        )

    @property
    def is_active(self):
        return self.is_pro or self.status == self.STATUS_TRIAL

    def can_view_signal(self):
        if self.is_pro:
            return True
        today = timezone.now().date()
        if self.signals_date != today:
            self.signals_used_today = 0
            self.signals_date = today
            self.save(update_fields=["signals_used_today", "signals_date"])
        return self.signals_used_today < self.FREE_DAILY_LIMIT

    def record_signal_view(self):
        today = timezone.now().date()
        if self.signals_date != today:
            self.signals_used_today = 0
            self.signals_date = today
        self.signals_used_today += 1
        self.save(update_fields=["signals_used_today", "signals_date"])

    def activate(self, plan, days=30):
        self.plan = plan
        self.status = self.STATUS_ACTIVE
        self.active_until = timezone.now() + timedelta(days=days)
        self.save()


class TradeSignal(models.Model):
    INDEX_CHOICES = [("NIFTY", "NIFTY"), ("SENSEX", "SENSEX"), ("BANKNIFTY", "BANKNIFTY")]
    DIRECTION_CHOICES = [("CE", "CE - Buy Call"), ("PE", "PE - Buy Put"), ("WAIT", "Wait")]
    CONFIDENCE_CHOICES = [("HIGH", "High"), ("MEDIUM", "Medium"), ("LOW", "Low")]

    index = models.CharField(max_length=10, choices=INDEX_CHOICES)
    direction = models.CharField(max_length=4, choices=DIRECTION_CHOICES)
    confidence = models.CharField(max_length=8, choices=CONFIDENCE_CHOICES)
    confidence_score = models.IntegerField(default=0)

    spot = models.FloatField()
    atm = models.IntegerField()
    strike = models.IntegerField()

    entry_lo = models.FloatField()
    entry_hi = models.FloatField()
    target1 = models.FloatField()
    target2 = models.FloatField()
    stop_loss = models.FloatField()

    sniper_bias = models.CharField(max_length=20, blank=True)
    sniper_score = models.FloatField(default=0)
    reversal_bias = models.CharField(max_length=20, blank=True)
    reversal_score = models.FloatField(default=0)
    pattern_type = models.CharField(max_length=50, blank=True)
    pattern_score = models.FloatField(default=0)
    pcr = models.FloatField(default=0)
    vix = models.FloatField(default=0)

    reason = models.TextField(blank=True)
    is_premium = models.BooleanField(default=False)
    is_sent_telegram = models.BooleanField(default=False)

    # Outcome tracking
    OUTCOME_CHOICES = [
        ("PENDING", "Pending"),
        ("WIN_T1",  "Win – Target 1 hit"),
        ("WIN_T2",  "Win – Target 2 hit"),
        ("LOSS",    "Loss – SL hit"),
        ("EXPIRED", "Expired – no entry"),
    ]
    outcome = models.CharField(max_length=10, choices=OUTCOME_CHOICES, default="PENDING")
    exit_price = models.FloatField(null=True, blank=True)
    pnl_pct = models.FloatField(null=True, blank=True)

    # Failure / trap analysis (filled in by resolve_signal_outcomes task)
    TRAP_CHOICES = [
        ("",           "None"),
        ("STOP_HUNT",  "Stop Hunt — Big Players"),
        ("BULL_TRAP",  "Bull Trap — PCR Extreme"),
        ("BEAR_TRAP",  "Bear Trap — PCR Extreme"),
        ("NEWS_IMPACT","News / Event Impact"),
        ("OI_WALL",    "OI Wall at Strike"),
        ("IV_CRUSH",   "IV Crush on Expiry"),
        ("MAX_PAIN",   "Max Pain Pull"),
        ("TECHNICAL",  "Technical Failure"),
    ]
    trap_type      = models.CharField(max_length=15, choices=TRAP_CHOICES, blank=True, default="")
    failure_reason = models.TextField(blank=True, default="")
    # Risk label stamped at generation time if a high-impact event falls on signal day
    event_risk     = models.CharField(max_length=40, blank=True, default="")

    generated_at = models.DateTimeField(auto_now_add=True)
    valid_until = models.DateTimeField(null=True, blank=True)

    # Intraday auto-resolution (set when a new opposing signal fires mid-session)
    resolved_at     = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-generated_at"]
        indexes = [
            models.Index(fields=["index", "generated_at"]),
            models.Index(fields=["direction", "confidence"]),
        ]

    def __str__(self):
        return f"{self.index} {self.direction} [{self.confidence}] @ {self.generated_at:%Y-%m-%d %H:%M}"

    @property
    def confidence_color(self):
        return {"HIGH": "green", "MEDIUM": "yellow", "LOW": "red"}.get(self.confidence, "gray")


class MarketEvent(models.Model):
    """
    Scheduled high-impact events that can move the market ≥ 1%.
    Seeded via management command; used by signal engine and failure analyser.
    """
    EVENT_TYPE_CHOICES = [
        ("RBI_MPC",       "RBI Monetary Policy Committee"),
        ("US_FED",        "US Federal Reserve FOMC"),
        ("US_CPI",        "US CPI Inflation Data"),
        ("US_NFP",        "US Non-Farm Payrolls"),
        ("INDIA_CPI",     "India CPI Inflation Data"),
        ("INDIA_GDP",     "India GDP Data"),
        ("INDIA_BUDGET",  "Union Budget"),
        ("EXPIRY_MONTHLY","Monthly F&O Expiry"),
        ("EXPIRY_WEEKLY", "Weekly F&O Expiry"),
        ("ELECTION",      "Election Results"),
        ("GLOBAL",        "Global Risk Event"),
        ("OTHER",         "Other"),
    ]
    SEVERITY_CHOICES = [
        ("HIGH",   "High — ±2 % move likely"),
        ("MEDIUM", "Medium — ±1 % move likely"),
        ("LOW",    "Low — < 0.5 % move"),
    ]

    date          = models.DateField(db_index=True)
    event_type    = models.CharField(max_length=20, choices=EVENT_TYPE_CHOICES)
    title         = models.CharField(max_length=200)
    severity      = models.CharField(max_length=10, choices=SEVERITY_CHOICES, default="HIGH")
    expected_bias = models.CharField(max_length=20, default="VOLATILE",
                        help_text="BULLISH / BEARISH / VOLATILE / UNKNOWN")
    # Filled in post-event by resolve task (for backtesting)
    actual_nifty_move_pct = models.FloatField(null=True, blank=True)
    notes         = models.TextField(blank=True)
    created_at    = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date"]
        indexes  = [models.Index(fields=["date", "severity"])]

    def __str__(self):
        return f"{self.date} [{self.severity}] {self.event_type}: {self.title}"


class APIToken(models.Model):
    SCOPE_CHOICES = [
        ("read",  "Read-only"),
        ("trade", "Trade execution"),
        ("admin", "Full access"),
    ]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="api_token")
    key = models.CharField(max_length=64, unique=True, db_index=True)
    scope = models.CharField(max_length=10, choices=SCOPE_CHOICES, default="read")
    rate_limit = models.CharField(max_length=30, blank=True, help_text="e.g. 100/hour, 1000/day")
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = secrets.token_urlsafe(40)
        super().save(*args, **kwargs)

    def regenerate(self):
        self.key = secrets.token_urlsafe(40)
        self.save(update_fields=["key"])

    def is_expired(self):
        if self.expires_at and timezone.now() > self.expires_at:
            return True
        return False

    def __str__(self):
        return f"Token({self.user.email}) [{self.scope}]"
