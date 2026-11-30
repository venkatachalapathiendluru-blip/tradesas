import secrets
from django.db import models
from django.utils import timezone
from django.contrib.auth.models import User
from django.contrib.auth.hashers import make_password, check_password
from datetime import timedelta


class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    google_id = models.CharField(max_length=200, blank=True, null=True, unique=True)
    avatar = models.URLField(blank=True, null=True)
    phone = models.CharField(max_length=20, blank=True, null=True)
    telegram_chat_id = models.CharField(max_length=50, blank=True, null=True)
    telegram_indices = models.CharField(
        max_length=100,
        default="NIFTY,SENSEX",
        blank=True,
        help_text="Comma-separated indices the user wants Telegram alerts for",
    )
    session_key = models.CharField(max_length=40, blank=True, null=True)
    risk_agreed_at = models.DateTimeField(null=True, blank=True)
    phone_verified = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    # Quick-login PIN (hashed) — 4-8 chars, set by user in Profile → Settings
    login_pin_hash = models.CharField(max_length=256, blank=True, null=True)
    login_pin_enabled = models.BooleanField(default=False)
    # Notification preferences (Trader Profile → Notifications). Critical
    # safety alerts (positions that could not be closed) ignore these.
    notify_signals = models.BooleanField(
        default=True, help_text="Telegram signal broadcasts (entries, SL/target hits)"
    )
    notify_telegram = models.BooleanField(
        default=True, help_text="Master switch for all non-critical Telegram messages"
    )
    notify_morning_digest = models.BooleanField(
        default=True, help_text="9 AM morning digest email"
    )
    notify_order_alerts = models.BooleanField(
        default=True, help_text="Telegram message when own AutoTrade opens / closes"
    )

    def set_login_pin(self, raw_pin):
        self.login_pin_hash = make_password(raw_pin)
        self.login_pin_enabled = True

    def check_login_pin(self, raw_pin):
        if not self.login_pin_enabled or not self.login_pin_hash:
            return False
        return check_password(raw_pin, self.login_pin_hash)

    def clear_login_pin(self):
        self.login_pin_hash = None
        self.login_pin_enabled = False

    def __str__(self):
        return f"{self.user.email} profile"


class TrialGuard(models.Model):
    """
    One row per trial start. Hashed identity signals — never stores plaintext.
    Used to detect multi-account trial abuse across IP, device, and phone.
    Admin can flag rows manually; flagged users cannot start new trials.
    """
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="trial_guard"
    )
    ip_hash = models.CharField(max_length=64, db_index=True, blank=True)
    device_fp = models.CharField(max_length=64, db_index=True, blank=True)
    phone_hash = models.CharField(max_length=64, db_index=True, blank=True)
    email_domain = models.CharField(max_length=120, db_index=True, blank=True)
    flagged = models.BooleanField(default=False, db_index=True)
    flag_reason = models.CharField(max_length=200, blank=True)
    trial_started_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["ip_hash", "trial_started_at"])]

    def __str__(self):
        return f"TrialGuard({self.user.email}, flagged={self.flagged})"


def entitled_user_ids():
    """IDs of active users with full (Pro) access: a paid plan or a running
    trial (Subscription.is_active), plus every superuser/staff account even
    without a Subscription row. Alert fan-outs used raw status="active" +
    plan in (monthly, yearly) filters, which dropped trial, lifetime, daily
    and institutional subscribers and admins."""
    ids = set(
        User.objects.filter(is_active=True)
        .filter(models.Q(is_superuser=True) | models.Q(is_staff=True))
        .values_list("id", flat=True)
    )
    for sub in Subscription.objects.select_related("user").filter(user__is_active=True):
        try:
            if sub.is_active:
                ids.add(sub.user_id)
        except Exception:
            continue
    return ids


class Subscription(models.Model):
    # ── Active billing plans ───────────────────────────────────────────────────
    PLAN_FREE      = "free"
    PLAN_DAILY     = "daily"     # ₹299/day
    PLAN_MONTHLY   = "monthly"   # ₹2,999/mo
    PLAN_YEARLY    = "yearly"    # ₹27,999/yr
    PLAN_LIFETIME  = "lifetime"  # ₹44,999 one-time
    # ── Legacy (keep for existing subscribers) ────────────────────────────────
    PLAN_STARTER = "starter"
    PLAN_STARTER_YEAR = "starter_year"
    PLAN_PRO = "pro"
    PLAN_PRO_YEAR = "pro_year"
    PLAN_INSTITUTIONAL = "institutional"
    PLAN_INST_YEAR = "inst_year"

    PLAN_CHOICES = [
        (PLAN_FREE,      "Free"),
        (PLAN_DAILY,     "Day Pass — ₹299/day"),
        (PLAN_MONTHLY,   "Monthly — ₹2,999/mo"),
        (PLAN_YEARLY,    "Yearly — ₹27,999/yr"),
        (PLAN_LIFETIME,  "Lifetime — ₹44,999"),
        # Legacy
        (PLAN_STARTER,        "Legacy Starter"),
        (PLAN_STARTER_YEAR,   "Legacy Starter Yearly"),
        (PLAN_PRO,            "Legacy Pro"),
        (PLAN_PRO_YEAR,       "Legacy Pro Yearly"),
        (PLAN_INSTITUTIONAL,  "Legacy Institutional"),
        (PLAN_INST_YEAR,      "Legacy Institutional Yearly"),
    ]

    # All plans that unlock Pro features
    _ALL_PAID = {
        PLAN_DAILY, PLAN_MONTHLY, PLAN_YEARLY, PLAN_LIFETIME,
        PLAN_STARTER, PLAN_STARTER_YEAR, PLAN_PRO, PLAN_PRO_YEAR,
        PLAN_INSTITUTIONAL, PLAN_INST_YEAR,
    }
    _PRO_PLANS = _ALL_PAID  # single product — all paid = full access
    _INST_PLANS = {PLAN_LIFETIME, PLAN_INSTITUTIONAL, PLAN_INST_YEAR}  # API access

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

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="subscription"
    )
    plan = models.CharField(max_length=20, choices=PLAN_CHOICES, default=PLAN_FREE)
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_EXPIRED
    )
    active_until = models.DateTimeField(null=True, blank=True)
    razorpay_subscription_id = models.CharField(max_length=100, blank=True, null=True)
    razorpay_plan_id = models.CharField(max_length=100, blank=True, null=True)
    signals_used_today = models.IntegerField(default=0)
    signals_date = models.DateField(null=True, blank=True)
    # Algo slots: how many deployed algos allowed
    algo_slots = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    FREE_DAILY_LIMIT = 3

    # ── Algo slot limits by plan ──────────────────────────────────────────────
    ALGO_SLOTS_BY_PLAN = {
        "free": 0,
        "daily": 5,       # Day Pass gets same full access
        "monthly": 20,
        "yearly": 20,
        "lifetime": 999,
        "starter": 20, "starter_year": 20,
        "pro": 20, "pro_year": 20,
        "institutional": 999, "inst_year": 999,
    }

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.email} - {self.plan} ({self.status})"

    def _is_valid(self):
        if self.plan == self.PLAN_LIFETIME and self.status == self.STATUS_ACTIVE:
            return True  # lifetime never expires
        return self.status == self.STATUS_ACTIVE and (
            self.active_until is None or self.active_until > timezone.now()
        )

    @property
    def is_pro(self):
        if self.user.is_superuser or self.user.is_staff:
            return True
        return self.plan in self._ALL_PAID and self._is_valid()

    @property
    def has_stock_signals(self):
        """Pro and Institutional plans get stock F&O signals."""
        if self.user.is_superuser or self.user.is_staff:
            return True
        return self.plan in self._PRO_PLANS and self._is_valid()

    @property
    def has_live_trading(self):
        """Pro+ can connect live broker and trade."""
        if self.user.is_superuser or self.user.is_staff:
            return True
        return self.plan in self._PRO_PLANS and self._is_valid()

    @property
    def has_api_access(self):
        """Institutional only."""
        if self.user.is_superuser or self.user.is_staff:
            return True
        return self.plan in self._INST_PLANS and self._is_valid()

    @property
    def max_algo_slots(self):
        if self.user.is_superuser or self.user.is_staff:
            return 999
        return self.ALGO_SLOTS_BY_PLAN.get(self.plan, 0)

    @property
    def is_on_trial(self):
        """True only if the user is currently in an active free trial window."""
        return (
            self.status == self.STATUS_TRIAL
            and self.active_until is not None
            and self.active_until > timezone.now()
        )

    @property
    def trial_days_remaining(self):
        if not self.is_on_trial:
            return 0
        return max(0, (self.active_until - timezone.now()).days)

    @property
    def trial_hours_remaining(self):
        """Useful for the last day display ("expires in 6h")."""
        if not self.is_on_trial:
            return 0
        delta = self.active_until - timezone.now()
        return max(0, int(delta.total_seconds() / 3600))

    @property
    def is_active(self):
        """Trial users and paid users both get full feature access."""
        return self.is_pro or self.is_on_trial

    @property
    def has_ever_trialed(self):
        """True if this subscription was ever set to trial status."""
        return self.status in (
            self.STATUS_TRIAL, self.STATUS_ACTIVE,
            self.STATUS_EXPIRED, self.STATUS_CANCELLED,
        ) and self.active_until is not None

    def start_trial(self, days=7):
        """Activate a free trial. No-op if already on paid plan or trial used."""
        if self.is_pro or self.is_on_trial:
            return
        self.status = self.STATUS_TRIAL
        self.active_until = timezone.now() + timedelta(days=days)
        self.save(update_fields=["status", "active_until", "updated_at"])

    @property
    def plan_label(self):
        labels = {
            "free": "Free",
            "daily": "Day Pass",
            "monthly": "Monthly",
            "yearly": "Yearly",
            "lifetime": "Lifetime",
            "starter": "Legacy Starter", "starter_year": "Legacy Starter Yearly",
            "pro": "Legacy Pro", "pro_year": "Legacy Pro Yearly",
            "institutional": "Legacy Institutional", "inst_year": "Legacy Institutional Yearly",
        }
        return labels.get(self.plan, self.plan.title())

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


class PricingPlan(models.Model):
    """Admin-editable pricing table — single source of truth for all pricing pages."""

    key = models.CharField(max_length=30, unique=True)
    display_name = models.CharField(max_length=50)
    tagline = models.CharField(max_length=200, blank=True)
    badge_label = models.CharField(max_length=60, blank=True, help_text="e.g. ⭐ MOST POPULAR")

    # Prices in ₹ (INR) — converted to paise by the payment view
    monthly_price = models.IntegerField(default=0)
    yearly_price = models.IntegerField(default=0, help_text="0 = not available")

    # Maps to Subscription.plan choices
    monthly_plan_key = models.CharField(max_length=30)
    yearly_plan_key = models.CharField(max_length=30, blank=True)

    algo_slots = models.IntegerField(default=0)
    color_hex = models.CharField(max_length=12, default="#3b82f6")
    is_featured = models.BooleanField(default=False)
    is_contact_sales = models.BooleanField(default=False, help_text="Show 'Contact Sales' instead of checkout")
    sort_order = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)

    # JSON list: [{"text": "...", "included": true/false}]
    features = models.JSONField(default=list)

    class Meta:
        ordering = ["sort_order"]
        verbose_name = "Pricing Plan"
        verbose_name_plural = "Pricing Plans"

    def __str__(self):
        return f"{self.display_name} — ₹{self.monthly_price}/mo"

    @property
    def yearly_save_pct(self):
        if not self.monthly_price or not self.yearly_price:
            return 0
        annual = self.monthly_price * 12
        return round((annual - self.yearly_price) / annual * 100)

    @property
    def monthly_price_paise(self):
        return self.monthly_price * 100

    @property
    def yearly_price_paise(self):
        return self.yearly_price * 100


class TradeSignal(models.Model):
    INDEX_CHOICES = [
        ("NIFTY", "NIFTY"),
        ("SENSEX", "SENSEX"),
        ("BANKNIFTY", "BANKNIFTY"),
    ]
    DIRECTION_CHOICES = [
        ("CE", "CE - Buy Call"),
        ("PE", "PE - Buy Put"),
        ("WAIT", "Wait"),
    ]
    CONFIDENCE_CHOICES = [("HIGH", "High"), ("MEDIUM", "Medium"), ("LOW", "Low")]

    index = models.CharField(max_length=10, choices=INDEX_CHOICES)
    direction = models.CharField(max_length=4, choices=DIRECTION_CHOICES)
    confidence = models.CharField(max_length=8, choices=CONFIDENCE_CHOICES)
    confidence_score = models.IntegerField(default=0)

    spot = models.FloatField()
    atm = models.IntegerField()
    strike = models.IntegerField()

    # ── Immutable exact-contract identity (forensic audit 2026-09-17) ───
    # The signal is only actionable against ONE specific expiry/key. Without
    # these fields a later consumer (resolution, paper auto-fill, UI quote)
    # cannot prove it is looking at the same contract that generated the
    # entry/target levels. Index+strike+side alone is NOT full identity.
    expiry = models.DateField(
        null=True, blank=True, db_index=True,
        help_text="Exact contract expiry (IST date) the signal levels were built for",
    )
    exchange_segment = models.CharField(
        max_length=16, blank=True, default="",
        help_text="NSE_FO or BSE_FO — unambiguous exchange/segment",
    )
    instrument_key = models.CharField(
        max_length=64, blank=True, default="", db_index=True,
        help_text="Exact immutable instrument key (e.g. NSE_FO|69797) at generation",
    )
    lot_size = models.IntegerField(
        null=True, blank=True,
        help_text="Contract lot size in force at signal generation time",
    )
    # Accepted-premium quote provenance: when was the exact quote that the
    # entry/target levels were computed from actually observed, and how old
    # was the carrier cache at that instant. This is what makes the
    # signal → buyer_setup → entry → exit chain auditable.
    quote_observed_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Instant the accepted premium quote was observed (payload time)",
    )
    quote_age_s = models.FloatField(
        null=True, blank=True,
        help_text="Cache-wrapper refresh age in seconds at generation",
    )
    quote_source = models.CharField(
        max_length=32, blank=True, default="",
        help_text="Quote source label (upstox / angelone / …)", 
    )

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

    # Signal type — MAIN (swing, 1-session hold) or SCALP (quick 10–20 pt, 15 min)
    # NEWS is written at runtime by marketdata.secondary_signal_tasks (NEWS engine).
    SIGNAL_TYPE_CHOICES = [("MAIN", "Main Swing"), ("SCALP", "Scalp"), ("NEWS", "News")]
    signal_type = models.CharField(
        max_length=10, choices=SIGNAL_TYPE_CHOICES, default="MAIN"
    )

    # Which engine produced this signal — orthogonal to signal_type (hold-duration),
    # used to group/label signals by strategy in the war-room UI.
    STRATEGY_SOURCE_CHOICES = [
        ("TREND", "Short-Term Signal"),
        ("SCALP", "Quick Scalp Signal"),
        ("VOLPROFILE", "Volume Profile Signal"),
        ("SMARTMONEY", "Smart Money Signal"),
        ("NIGHTPLAN", "Long-Time Signal"),
        ("HARMONICS", "Harmonics Signal"),
        # OCCHAIN has been written at runtime by marketdata.oc_chain_engine
        # since it shipped but was never declared here, so it never appeared in
        # the signal-log filter and rendered as a raw "OCCHAIN" string in the
        # option-chain quick-execute menu.
        ("OCCHAIN", "Option Chain Signal"),
        ("NEWS", "News Signal"),
    ]
    strategy_source = models.CharField(
        max_length=20,
        choices=STRATEGY_SOURCE_CHOICES,
        default="TREND",
        db_index=True,
    )

    # Outcome tracking
    OUTCOME_CHOICES = [
        ("PENDING", "Pending"),
        ("WIN_T1", "Win – Target 1 hit"),
        ("WIN_T2", "Win – Target 2 hit"),
        ("LOSS", "Loss – SL hit"),
        ("EXPIRED", "Expired – no entry"),
    ]
    outcome = models.CharField(
        max_length=10, choices=OUTCOME_CHOICES, default="PENDING"
    )
    exit_price = models.FloatField(null=True, blank=True)
    pnl_pct = models.FloatField(null=True, blank=True)

    # Failure / trap analysis (filled in by resolve_signal_outcomes task)
    TRAP_CHOICES = [
        ("", "None"),
        ("STOP_HUNT", "Stop Hunt — Big Players"),
        ("BULL_TRAP", "Bull Trap — PCR Extreme"),
        ("BEAR_TRAP", "Bear Trap — PCR Extreme"),
        ("NEWS_IMPACT", "News / Event Impact"),
        ("OI_WALL", "OI Wall at Strike"),
        ("IV_CRUSH", "IV Crush on Expiry"),
        ("MAX_PAIN", "Max Pain Pull"),
        ("TECHNICAL", "Technical Failure"),
    ]
    trap_type = models.CharField(
        max_length=15, choices=TRAP_CHOICES, blank=True, default=""
    )
    failure_reason = models.TextField(blank=True, default="")
    # Risk label stamped at generation time if a high-impact event falls on signal day
    event_risk = models.CharField(max_length=40, blank=True, default="")

    generated_at = models.DateTimeField(auto_now_add=True)
    valid_until = models.DateTimeField(null=True, blank=True)

    # Intraday auto-resolution (set when a new opposing signal fires mid-session)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["-generated_at"]
        indexes = [
            models.Index(fields=["index", "generated_at"]),
            models.Index(fields=["direction", "confidence"]),
            # resolve_signal_outcomes runs at 3:35 PM on all PENDING signals
            models.Index(fields=["outcome"], name="ts_outcome_idx"),
            # 30-day win-rate query: filter by index + outcome + date range
            models.Index(fields=["index", "outcome", "generated_at"], name="ts_index_outcome_date_idx"),
        ]

    def __str__(self):
        return f"{self.index} {self.direction} [{self.confidence}] @ {self.generated_at:%Y-%m-%d %H:%M}"

    def save(self, *args, **kwargs):
        # Intraday stop cap (autotrade/services/stop_cap.py) — on creation only,
        # so every save path (master engine, secondary engines, views) publishes
        # the same stop the algo trades; history is never rewritten.
        if self._state.adding and self.direction in ("CE", "PE") and self.stop_loss:
            try:
                from autotrade.services.stop_cap import MAX_INTRADAY_SL_PCT, cap_signal_stop

                capped = cap_signal_stop(self.entry_lo, self.entry_hi, self.stop_loss, self.strategy_source)
                if capped != self.stop_loss:
                    self.reason = (self.reason or "") + (
                        f" | stop {'capped at ' + format(MAX_INTRADAY_SL_PCT, 'g') + '%' if float(capped) > float(self.stop_loss) else 'widened to the engine minimum'}: ₹{float(self.stop_loss):g} → ₹{float(capped):g}")
                    self.stop_loss = capped
            except Exception:
                pass
        super().save(*args, **kwargs)

    @property
    def confidence_color(self):
        return {"HIGH": "green", "MEDIUM": "yellow", "LOW": "red"}.get(
            self.confidence, "gray"
        )


class MarketEvent(models.Model):
    """
    Scheduled high-impact events that can move the market ≥ 1%.
    Seeded via management command; used by signal engine and failure analyser.
    """

    EVENT_TYPE_CHOICES = [
        ("RBI_MPC", "RBI Monetary Policy Committee"),
        ("US_FED", "US Federal Reserve FOMC"),
        ("US_CPI", "US CPI Inflation Data"),
        ("US_NFP", "US Non-Farm Payrolls"),
        ("INDIA_CPI", "India CPI Inflation Data"),
        ("INDIA_GDP", "India GDP Data"),
        ("INDIA_BUDGET", "Union Budget"),
        ("EXPIRY_MONTHLY", "Monthly F&O Expiry"),
        ("EXPIRY_WEEKLY", "Weekly F&O Expiry"),
        ("ELECTION", "Election Results"),
        ("GLOBAL", "Global Risk Event"),
        ("OTHER", "Other"),
    ]
    SEVERITY_CHOICES = [
        ("HIGH", "High — ±2 % move likely"),
        ("MEDIUM", "Medium — ±1 % move likely"),
        ("LOW", "Low — < 0.5 % move"),
    ]

    date = models.DateField(db_index=True)
    event_type = models.CharField(max_length=20, choices=EVENT_TYPE_CHOICES)
    title = models.CharField(max_length=200)
    severity = models.CharField(max_length=10, choices=SEVERITY_CHOICES, default="HIGH")
    release_time = models.TimeField(
        null=True,
        blank=True,
        help_text="Release time in IST (e.g. 18:00). Blank = the standard time for this event type, if any.",
    )
    expected_bias = models.CharField(
        max_length=20,
        default="VOLATILE",
        help_text="BULLISH / BEARISH / VOLATILE / UNKNOWN",
    )
    # Filled in post-event by resolve task (for backtesting)
    actual_nifty_move_pct = models.FloatField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date"]
        indexes = [models.Index(fields=["date", "severity"])]

    def __str__(self):
        return f"{self.date} [{self.severity}] {self.event_type}: {self.title}"


class APIToken(models.Model):
    SCOPE_CHOICES = [
        ("read", "Read-only"),
        ("trade", "Trade execution"),
        ("admin", "Full access"),
    ]
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="api_token"
    )
    key = models.CharField(max_length=64, unique=True, db_index=True)
    scope = models.CharField(max_length=10, choices=SCOPE_CHOICES, default="read")
    rate_limit = models.CharField(
        max_length=30, blank=True, help_text="e.g. 100/hour, 1000/day"
    )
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


class TradeJournalEntry(models.Model):
    """Per-trade journal: notes, mood, tags, lessons learned."""

    MOOD_CHOICES = [
        ("calm", "Calm & Focused"),
        ("anxious", "Anxious"),
        ("fomo", "FOMO"),
        ("revenge", "Revenge Trade"),
        ("confident", "Confident"),
        ("uncertain", "Uncertain"),
    ]
    TAG_CHOICES = [
        ("followed_plan", "Followed Plan"),
        ("impulse", "Impulse Entry"),
        ("correct_thesis", "Correct Thesis"),
        ("wrong_thesis", "Wrong Thesis"),
        ("early_exit", "Exited Too Early"),
        ("late_exit", "Held Too Long"),
        ("sized_right", "Good Position Size"),
        ("oversized", "Oversized Position"),
        ("good_sl", "Respected Stop Loss"),
        ("moved_sl", "Moved Stop Loss"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="journal_entries")
    signal = models.OneToOneField(
        "TradeSignal", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="journal_entry"
    )

    entry_reason = models.TextField(blank=True, help_text="Why did you take this trade?")
    exit_reason = models.TextField(blank=True, help_text="Why did you exit?")
    lessons = models.TextField(blank=True, help_text="What did you learn?")
    mood = models.CharField(max_length=20, choices=MOOD_CHOICES, blank=True)
    tags = models.JSONField(default=list, help_text="List of tag keys")
    rating = models.IntegerField(null=True, blank=True, help_text="Trade quality 1-5")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "-created_at"])]

    def get_tags_display(self):
        tag_map = dict(self.TAG_CHOICES)
        return [tag_map.get(t, t) for t in (self.tags or [])]

    def __str__(self):
        return f"Journal({self.user.username}) {self.created_at:%Y-%m-%d}"


class EventCalendar(models.Model):
    """Upcoming market events: RBI MPC, FOMC, Budget, Q-Results, Expiry days, Holidays."""

    EVENT_TYPES = [
        ("rbi", "RBI MPC"),
        ("fomc", "FOMC"),
        ("budget", "Budget / Union Budget"),
        ("earnings", "Q Results / Earnings"),
        ("expiry", "F&O Expiry"),
        ("holiday", "Market Holiday"),
        ("data", "Economic Data"),
    ]
    IMPACT_CHOICES = [
        ("high", "High"),
        ("medium", "Medium"),
        ("low", "Low"),
    ]

    date = models.DateField(db_index=True)
    title = models.CharField(max_length=200)
    event_type = models.CharField(max_length=20, choices=EVENT_TYPES)
    impact = models.CharField(max_length=10, choices=IMPACT_CHOICES, default="medium")
    index_affected = models.CharField(max_length=50, default="NIFTY,SENSEX,BANKNIFTY")
    strategy_note = models.TextField(blank=True)

    class Meta:
        ordering = ["date"]
        indexes = [models.Index(fields=["date"])]

    def __str__(self):
        return f"{self.date} — {self.title} ({self.event_type})"

    @property
    def days_away(self):
        from django.utils import timezone
        return (self.date - timezone.now().date()).days

    @property
    def impact_color(self):
        return {"high": "#ef4444", "medium": "#f59e0b", "low": "#22c55e"}.get(self.impact, "#94a3b8")


# ── Referral System ────────────────────────────────────────────────────────────

class ReferralCode(models.Model):
    """Each user gets one unique referral code at account creation."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="referral_code")
    code = models.CharField(max_length=12, unique=True, db_index=True)
    credit_balance = models.IntegerField(default=0, help_text="₹ credit accumulated via referrals")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self.code:
            import secrets, string
            alphabet = string.ascii_uppercase + string.digits
            for _ in range(20):
                candidate = "".join(secrets.choice(alphabet) for _ in range(8))
                if not ReferralCode.objects.filter(code=candidate).exists():
                    self.code = candidate
                    break
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.username} — {self.code} (₹{self.credit_balance})"

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["code"], name="rc_code_idx")]


class ReferralSignup(models.Model):
    """Tracks who signed up using whose referral code."""
    referrer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="referrals_made")
    referred = models.OneToOneField(User, on_delete=models.CASCADE, related_name="referral_signup")
    code_used = models.CharField(max_length=12)
    credit_awarded = models.IntegerField(default=50, help_text="₹ credited to referrer")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.referrer.username} → {self.referred.username} (+₹{self.credit_awarded})"

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["referrer", "-created_at"], name="rs_referrer_date_idx")]


# ── User Action Audit Log ──────────────────────────────────────────────────────

class UserAuditLog(models.Model):
    """
    Immutable append-only log of significant user actions.
    Written by views and signal handlers — never modified after creation.
    Provides compliance trail, security forensics, and admin visibility.
    """

    # ── Action categories ──────────────────────────────────────────────────────
    ACTION_CHOICES = [
        # Auth
        ("LOGIN_OK",           "Login success"),
        ("LOGIN_FAIL",         "Login failed"),
        ("LOGOUT",             "Logout"),
        ("PASSWORD_CHANGED",   "Password changed"),
        ("GOOGLE_AUTH",        "Google OAuth login"),
        # Subscription
        ("SUB_CREATED",        "Subscription created"),
        ("SUB_UPGRADED",       "Subscription upgraded"),
        ("SUB_CANCELLED",      "Subscription cancelled"),
        ("SUB_EXPIRED",        "Subscription expired"),
        ("PAYMENT_OK",         "Payment successful"),
        ("PAYMENT_FAIL",       "Payment failed"),
        # API keys
        ("API_KEY_CREATED",    "API key created"),
        ("API_KEY_ROTATED",    "API key rotated"),
        ("API_KEY_REVOKED",    "API key revoked"),
        # AutoTrade
        ("AUTOTRADE_ENABLED",  "AutoTrade enabled"),
        ("AUTOTRADE_DISABLED", "AutoTrade disabled"),
        ("KILL_SWITCH",        "Kill switch triggered"),
        ("DRAWDOWN_LIMIT",     "Drawdown limit tripped"),
        # Broker
        ("BROKER_CONNECTED",   "Broker connected"),
        ("BROKER_DISCONNECTED","Broker disconnected"),
        ("BROKER_TOKEN_SAVED", "Broker token saved"),
        # Profile
        ("PROFILE_UPDATED",    "Profile updated"),
        ("RISK_AGREED",        "Risk disclaimer agreed"),
        # Admin actions
        ("ADMIN_ACTION",       "Admin action"),
    ]

    user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="audit_logs",
        help_text="Null for failed logins where user is unknown",
    )
    action = models.CharField(max_length=30, choices=ACTION_CHOICES, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    detail = models.JSONField(default=dict, blank=True, help_text="Action-specific metadata")
    success = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="ual_user_date_idx"),
            models.Index(fields=["action", "-created_at"], name="ual_action_date_idx"),
        ]

    def __str__(self):
        user_str = self.user.username if self.user else "anonymous"
        return f"{self.created_at:%Y-%m-%d %H:%M} [{self.action}] {user_str}"

    @classmethod
    def log(
        cls,
        action: str,
        user=None,
        request=None,
        detail: dict = None,
        success: bool = True,
    ) -> "UserAuditLog":
        """
        Convenience class method — call from anywhere to write an audit entry.

        Usage:
            UserAuditLog.log("LOGIN_OK", user=user, request=request)
            UserAuditLog.log("KILL_SWITCH", user=user, detail={"reason": "manual"})
        """
        ip = None
        ua = ""
        if request is not None:
            x_fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
            ip = x_fwd.split(",")[0].strip() if x_fwd else request.META.get("REMOTE_ADDR")
            ua = request.META.get("HTTP_USER_AGENT", "")[:300]

        return cls.objects.create(
            user=user,
            action=action,
            ip_address=ip,
            user_agent=ua,
            detail=detail or {},
            success=success,
        )


# ── Coupon / Promo Code System ─────────────────────────────────────────────────

class Coupon(models.Model):
    """
    Promo codes that apply a discount at checkout (before Razorpay order creation).

    Usage: admin creates a code (e.g. LAUNCH50), user enters it on the pricing page,
    frontend calls /accounts/coupon/validate/<code>/?plan=monthly to get the
    discounted amount, then uses that amount to create the Razorpay order.

    The Razorpay order/subscription is created with the discounted amount by the
    razorpay_subscribe view when a valid coupon_code is passed in the POST body.
    """

    DISCOUNT_FLAT = "flat"         # ₹ off
    DISCOUNT_PCT  = "pct"          # % off

    DISCOUNT_CHOICES = [
        (DISCOUNT_FLAT, "Flat ₹ discount"),
        (DISCOUNT_PCT,  "Percentage discount"),
    ]

    code = models.CharField(max_length=20, unique=True, db_index=True)
    discount_type = models.CharField(max_length=4, choices=DISCOUNT_CHOICES, default=DISCOUNT_PCT)
    discount_value = models.DecimalField(max_digits=8, decimal_places=2, help_text="₹ for flat, % for pct")
    max_uses = models.PositiveIntegerField(default=0, help_text="0 = unlimited")
    used_count = models.PositiveIntegerField(default=0)
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    applicable_plans = models.CharField(
        max_length=200, blank=True,
        help_text="Comma-separated plan keys (empty = all plans). E.g. monthly,yearly"
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.code} ({self.get_discount_type_display()} {self.discount_value})"

    @property
    def is_valid(self) -> bool:
        from django.utils import timezone as tz
        now = tz.now()
        if not self.is_active:
            return False
        if self.max_uses > 0 and self.used_count >= self.max_uses:
            return False
        if self.valid_from and now < self.valid_from:
            return False
        if self.valid_until and now > self.valid_until:
            return False
        return True

    def applies_to_plan(self, plan: str) -> bool:
        if not self.applicable_plans:
            return True
        return plan in [p.strip() for p in self.applicable_plans.split(",")]

    def compute_discount_paise(self, original_paise: int) -> int:
        """Returns discount amount in paise (capped at original price)."""
        import decimal
        if self.discount_type == self.DISCOUNT_FLAT:
            flat_paise = int(self.discount_value * 100)
            return min(flat_paise, original_paise)
        pct = float(self.discount_value)
        return min(int(original_paise * pct / 100), original_paise)

    def record_use(self):
        """Thread-safe increment of used_count."""
        Coupon.objects.filter(pk=self.pk).update(used_count=models.F("used_count") + 1)
        self.used_count += 1


class OutboundWebhook(models.Model):
    """
    User-defined outbound webhook endpoint.
    StrykeX POSTs signed JSON payloads to this URL when subscribed events fire.

    Supported events:
      signal.new        — new TradeSignal generated
      signal.resolved   — signal outcome resolved (WIN/LOSS/EXPIRED)
      autotrade.opened  — AutoTrade position opened
      autotrade.closed  — AutoTrade position closed
    """

    SUPPORTED_EVENTS = [
        "signal.new",
        "signal.resolved",
        "autotrade.opened",
        "autotrade.closed",
    ]

    user   = models.ForeignKey(User, on_delete=models.CASCADE, related_name="outbound_webhooks")
    name   = models.CharField(max_length=80)
    url    = models.URLField(max_length=500)
    secret = models.CharField(max_length=64, blank=True)
    events = models.CharField(max_length=200, default="signal.new")
    is_active = models.BooleanField(default=True)

    # Diagnostics
    last_fired_at     = models.DateTimeField(null=True, blank=True)
    last_status_code  = models.PositiveSmallIntegerField(null=True, blank=True)
    failure_count     = models.PositiveSmallIntegerField(default=0)
    created_at        = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "is_active"], name="webhook_user_active_idx"),
        ]

    def __str__(self):
        return f"{self.user.username} → {self.name} ({self.url[:40]})"

    @property
    def event_list(self) -> list:
        return [e.strip() for e in self.events.split(",") if e.strip()]

    def subscribes_to(self, event: str) -> bool:
        return event in self.event_list


# ── Site settings (admin-editable, one row) ──────────────────────────────────
# Business, compliance and price details the owner edits in Django Admin →
# "Site settings" instead of .env (20 Oct 2026). Seeded with BRACKETED dummy
# values ("[Company name]"); public pages treat any bracketed value as missing
# and show "to be filled" — a placeholder is never presented as a real fact.

def is_placeholder(value) -> bool:
    v = str(value or "").strip()
    return not v or (v.startswith("[") and v.endswith("]"))


def _validate_sebi_ra(value):
    import re

    from django.core.exceptions import ValidationError

    v = str(value or "").strip()
    if is_placeholder(v) or re.fullmatch(r"INH\d{9}", v):
        return
    raise ValidationError("Enter the SEBI RA number exactly as issued (INH followed by 9 digits), "
                          "or leave the [placeholder]. A made-up number must never be shown publicly.")


class SiteSettings(models.Model):
    """Singleton (pk=1). Read through get_site_settings(); cache cleared on save."""

    brand = models.CharField(max_length=80, default="TradeAssist Pro")
    company_name = models.CharField(max_length=160, default="[Registered company name]")
    address = models.TextField(default="[Registered office address]")
    support_email = models.EmailField(default="support@tradeassist.in")
    support_phone = models.CharField(max_length=40, default="[Support phone]")
    grievance_officer = models.CharField(max_length=120, default="[Grievance officer name]")
    jurisdiction = models.CharField(max_length=80, default="[City for courts]",
                                    help_text="City whose courts have jurisdiction (Terms §9)")

    sebi_ra_number = models.CharField(
        max_length=20, default="[INH000000000]", validators=[_validate_sebi_ra],
        help_text="SEBI Research Analyst registration (INH + 9 digits). Required before charging for "
                  "buy/sell calls. While it is a [placeholder], the site says content is education only.")

    legal_reviewed = models.BooleanField(default=False, help_text="Tick once a lawyer has reviewed the legal pages")
    legal_reviewed_by = models.CharField(max_length=120, blank=True, default="")
    legal_reviewed_on = models.DateField(null=True, blank=True)
    legal_updated = models.DateField(default=timezone.localdate, help_text="'Last updated' date on legal pages")

    price_monthly = models.PositiveIntegerField(default=2999, help_text="₹ per month (Razorpay charges this)")
    price_yearly = models.PositiveIntegerField(default=27999, help_text="₹ per year (Razorpay charges this)")
    price_lifetime = models.PositiveIntegerField(default=44999, help_text="₹ one-time (Razorpay charges this)")

    # Razorpay plan ids created per (plan, amount) — a price change must never
    # reuse a plan created at the old amount.
    razorpay_plan_ids = models.JSONField(default=dict, blank=True, editable=False)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Site settings"
        verbose_name_plural = "Site settings"

    def __str__(self):
        return "Site settings"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)
        from django.core.cache import cache

        cache.delete(SITE_SETTINGS_CACHE_KEY)

    @property
    def missing(self):
        """Fields still holding a placeholder (shown to staff on legal pages)."""
        names = ("company_name", "address", "support_phone", "grievance_officer", "jurisdiction", "sebi_ra_number")
        return [n for n in names if is_placeholder(getattr(self, n))]

    def plan_price_paise(self, plan):
        return {"monthly": self.price_monthly, "yearly": self.price_yearly,
                "lifetime": self.price_lifetime}.get(plan, 0) * 100


SITE_SETTINGS_CACHE_KEY = "site_settings:v1"


def get_site_settings():
    """The settings row (created with dummy values on first use); cached 60 s."""
    from django.core.cache import cache

    hit = cache.get(SITE_SETTINGS_CACHE_KEY)
    if hit is not None:
        return hit
    obj, _ = SiteSettings.objects.get_or_create(pk=1)
    cache.set(SITE_SETTINGS_CACHE_KEY, obj, 60)
    return obj
