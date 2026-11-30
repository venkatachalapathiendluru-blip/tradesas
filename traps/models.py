from django.db import models
from django.utils import timezone

# ─── Provenance vocabulary (canonical — see marketdata/buyer_setup.py) ───────
PROVENANCE_VALUES = [
    ("REAL_LIVE", "REAL_LIVE"),
    ("FRESH_CACHE", "FRESH_CACHE"),
    ("STALE_CACHE", "STALE_CACHE"),
    ("HISTORICAL", "HISTORICAL"),
    ("THEORETICAL", "THEORETICAL"),
    ("ESTIMATED", "ESTIMATED"),
    ("SYNTHETIC", "SYNTHETIC"),
    ("PLACEHOLDER", "PLACEHOLDER"),
    ("UNKNOWN", "UNKNOWN"),
]

INDEX_CHOICES = [
    ("NIFTY", "NIFTY"),
    ("BANKNIFTY", "BANKNIFTY"),
    ("SENSEX", "SENSEX"),
]


# ─── OI Snapshot (every 5 min per strike) ──────────────────────────────────


class OISnapshot(models.Model):
    INDEX_CHOICES = INDEX_CHOICES

    index = models.CharField(max_length=20, choices=INDEX_CHOICES)
    strike = models.IntegerField()
    timestamp = models.DateTimeField(db_index=True)
    spot = models.FloatField(default=0)

    # Immutable exact-contract identity (forensic audit 2026-09-17): the
    # captured row only has meaning when its expiry/key are known. Without
    # these, captured level crossings (T1/SL evidence) cannot be proven to be
    # the same contract as the signal they are matched to.
    #
    # A single OISnapshot row carries BOTH sides of one strike, so its two
    # contracts need two keys. `call_instrument_key`/`put_instrument_key`
    # capture each side's exact contract; the legacy singular `instrument_key`
    # remains for schema backward-compatibility but is not populated by
    # capture (a dual-sided row has no single honest key).
    expiry = models.DateField(null=True, blank=True, db_index=True)
    instrument_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    call_instrument_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    put_instrument_key = models.CharField(max_length=64, blank=True, default="", db_index=True)

    call_oi = models.BigIntegerField(default=0)
    put_oi = models.BigIntegerField(default=0)
    call_volume = models.BigIntegerField(default=0)
    put_volume = models.BigIntegerField(default=0)
    call_iv = models.FloatField(default=0)
    put_iv = models.FloatField(default=0)
    call_ltp = models.FloatField(default=0)
    put_ltp = models.FloatField(default=0)
    call_bid = models.FloatField(default=0)
    call_ask = models.FloatField(default=0)
    put_bid = models.FloatField(default=0)
    put_ask = models.FloatField(default=0)

    pcr_overall = models.FloatField(default=1.0)
    max_pain = models.FloatField(default=0)

    provenance = models.CharField(
        max_length=16,
        choices=PROVENANCE_VALUES,
        default="UNKNOWN",
        blank=True,
        help_text=(
            "Canonical provenance of the captured data. Capture-only rows are "
            "REAL_LIVE; synthetic chains are rejected at write time."
        ),
    )

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["index", "timestamp"]),
            models.Index(fields=["index", "strike", "timestamp"]),
        ]

    def __str__(self):
        return f"{self.index} {self.strike} @ {self.timestamp:%H:%M}"


# ─── Trap Signal ────────────────────────────────────────────────────────────


class TrapSignal(models.Model):
    TRAP_TYPES = [
        ("BUYER_TRAP", "Buyer Trap"),
        ("SELLER_TRAP", "Seller Trap"),
        ("FAKE_BREAKOUT", "Fake Breakout"),
        ("FAKE_BREAKDOWN", "Fake Breakdown"),
        ("LIQUIDITY_SWEEP_HIGH", "Liquidity Sweep High"),
        ("LIQUIDITY_SWEEP_LOW", "Liquidity Sweep Low"),
        ("BIG_MOVE_SETUP", "Big Move Setup"),
        ("PCR_EXTREME", "PCR Extreme"),
        ("MAX_PAIN_MAGNET", "Max Pain Magnet"),
        ("OI_UNWIND", "OI Unwind"),
        ("COMPRESSION", "Compression Breakout"),
        ("ORDER_BLOCK", "Order Block Retest"),
        ("FVG_FILL", "Fair Value Gap Fill"),
        ("INSTITUTIONAL_BUILD", "Institutional Buildup"),
    ]
    ACTION_CHOICES = [
        ("BUY_CE", "Buy Call (BUY CE)"),
        ("BUY_PE", "Buy Put (BUY PE)"),
        ("STRADDLE", "Buy Straddle"),
        ("WAIT", "Wait for Confirmation"),
    ]
    STATUS_CHOICES = [
        ("ACTIVE", "Active"),
        ("TRIGGERED", "Triggered"),
        ("EXPIRED", "Expired"),
        ("INVALID", "Invalid"),
    ]
    INDEX_CHOICES = [
        ("NIFTY", "NIFTY"),
        ("BANKNIFTY", "BANKNIFTY"),
        ("SENSEX", "SENSEX"),
    ]

    index = models.CharField(max_length=20, choices=INDEX_CHOICES)
    trap_type = models.CharField(max_length=30, choices=TRAP_TYPES)
    action = models.CharField(max_length=10, choices=ACTION_CHOICES)
    confidence = models.IntegerField(default=50, help_text="0-100 score")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="ACTIVE")

    spot = models.FloatField(default=0)
    strike = models.IntegerField(default=0)
    expiry = models.CharField(max_length=20, blank=True)

    entry_lo = models.FloatField(default=0)
    entry_hi = models.FloatField(default=0)
    target1 = models.FloatField(default=0)
    target2 = models.FloatField(default=0)
    stop_loss = models.FloatField(default=0)

    pcr_at_signal = models.FloatField(default=1.0)
    vix_at_signal = models.FloatField(default=0)
    max_pain = models.FloatField(default=0)

    trigger_reasons = models.JSONField(default=list)
    missed_reasons = models.JSONField(default=list)

    key_level = models.FloatField(default=0, help_text="S/R / OB level that triggered")
    oi_flow_score = models.IntegerField(default=0, help_text="-100 to +100")

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["index", "status", "created_at"])]

    def __str__(self):
        return f"[{self.trap_type}] {self.index} → {self.action} ({self.confidence}%)"

    @property
    def is_active(self):
        if self.status != "ACTIVE":
            return False
        if self.expires_at and timezone.now() > self.expires_at:
            return False
        return True

    @property
    def confidence_label(self):
        if self.confidence >= 75:
            return "HIGH"
        if self.confidence >= 55:
            return "MEDIUM"
        return "LOW"

    @property
    def confidence_color(self):
        if self.confidence >= 75:
            return "green"
        if self.confidence >= 55:
            return "gold"
        return "red"


# ─── Smart Money Levels (computed daily at 8:45 AM) ─────────────────────────


class SmartMoneyLevel(models.Model):
    LEVEL_TYPES = [
        ("ORDER_BLOCK_BULL", "Bullish Order Block"),
        ("ORDER_BLOCK_BEAR", "Bearish Order Block"),
        ("FVG_BULL", "Bullish Fair Value Gap"),
        ("FVG_BEAR", "Bearish Fair Value Gap"),
        ("LIQUIDITY_HIGH", "Liquidity — Equal Highs"),
        ("LIQUIDITY_LOW", "Liquidity — Equal Lows"),
        ("SUPPORT", "Key Support"),
        ("RESISTANCE", "Key Resistance"),
        ("MAX_PAIN", "Max Pain Level"),
        ("PREV_HIGH", "Previous Day High"),
        ("PREV_LOW", "Previous Day Low"),
        ("WEEKLY_HIGH", "Weekly High"),
        ("WEEKLY_LOW", "Weekly Low"),
    ]
    INDEX_CHOICES = [
        ("NIFTY", "NIFTY"),
        ("BANKNIFTY", "BANKNIFTY"),
        ("SENSEX", "SENSEX"),
    ]

    index = models.CharField(max_length=20, choices=INDEX_CHOICES)
    date = models.DateField(db_index=True)
    level_type = models.CharField(max_length=25, choices=LEVEL_TYPES)
    price = models.FloatField()
    price_high = models.FloatField(default=0, help_text="For zones: upper bound")
    price_low = models.FloatField(default=0, help_text="For zones: lower bound")
    strength = models.IntegerField(default=50, help_text="0-100 significance")
    description = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["price"]
        indexes = [models.Index(fields=["index", "date", "is_active"])]

    def __str__(self):
        return f"{self.index} {self.level_type} @ {self.price}"

    @property
    def is_bullish(self):
        return self.level_type in (
            "ORDER_BLOCK_BULL",
            "FVG_BULL",
            "LIQUIDITY_LOW",
            "SUPPORT",
            "PREV_LOW",
            "WEEKLY_LOW",
        )

    @property
    def color_class(self):
        if self.level_type in (
            "ORDER_BLOCK_BULL",
            "FVG_BULL",
            "SUPPORT",
            "LIQUIDITY_LOW",
        ):
            return "green"
        if self.level_type in (
            "ORDER_BLOCK_BEAR",
            "FVG_BEAR",
            "RESISTANCE",
            "LIQUIDITY_HIGH",
        ):
            return "red"
        return "blue"


# ─── Order Flow Bar (every 1 min per ATM±8 strike) ──────────────────────────


class OrderFlowBar(models.Model):
    """
    Captures bid/ask/ltp/volume per strike per minute.
    Used to compute CVD, absorption, block trades, and GEX.
    """

    INDEX_CHOICES = [
        ("NIFTY", "NIFTY"),
        ("BANKNIFTY", "BANKNIFTY"),
        ("SENSEX", "SENSEX"),
    ]

    index = models.CharField(max_length=20, choices=INDEX_CHOICES, db_index=True)
    strike = models.IntegerField()
    side = models.CharField(max_length=2)  # CE / PE
    timestamp = models.DateTimeField(db_index=True)

    # Immutable exact-contract identity (forensic audit 2026-09-17): captured
    # orderflow must survive on the same contract it came from. The audit found
    # no expiry on any captured row, so level-crossing evidence (T1/SL that the
    # outcome resolver needs) could not be proven same-contract.
    expiry = models.DateField(null=True, blank=True, db_index=True)
    instrument_key = models.CharField(max_length=64, blank=True, default="", db_index=True)

    ltp = models.FloatField(default=0)
    bid = models.FloatField(default=0)
    ask = models.FloatField(default=0)
    mid = models.FloatField(default=0)  # (bid+ask)/2
    spread = models.FloatField(default=0)  # ask-bid (wider = thin liquidity)
    volume = models.BigIntegerField(default=0)  # cumulative vol at capture time
    oi = models.BigIntegerField(default=0)
    iv = models.FloatField(default=0)

    # Computed fields
    volume_delta = models.BigIntegerField(default=0)  # new vol this bar vs previous
    aggression = models.FloatField(default=0)  # +1=buy, -1=sell, 0=neutral
    delta = models.FloatField(default=0)  # volume_delta * aggression (signed)
    is_block = models.BooleanField(default=False)  # volume spike >3× 10-bar avg

    provenance = models.CharField(
        max_length=16,
        choices=PROVENANCE_VALUES,
        default="UNKNOWN",
        blank=True,
        help_text=(
            "Canonical provenance of the captured data. Capture-only rows are "
            "REAL_LIVE; synthetic chains are rejected at write time."
        ),
    )

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["index", "side", "timestamp"]),
            models.Index(fields=["index", "strike", "side", "timestamp"]),
        ]

    def __str__(self):
        return f"{self.index} {self.strike}{self.side} δ={self.delta:+.0f} @ {self.timestamp:%H:%M}"


# ─── Capture Session Ledger (per-index, per-IST-day tape coverage) ───────────
# One row per (index, session_date) recorded the first time tape rows exist for
# that session. Expected minutes come from the canonical market-hours calendar
# (marketdata.market_utils / expiry_calendar), NOT from the presence of rows —
# so a session where capture vanished entirely is still recorded as MISSING and
# the coverage report can show expected vs observed vs missing per session.


class CaptureSession(models.Model):
    STATUS_CHOICES = [
        ("COMPLETE", "COMPLETE"),
        ("PARTIAL", "PARTIAL"),
        ("MISSING", "MISSING"),
    ]
    INDEX_CHOICES = INDEX_CHOICES

    index = models.CharField(max_length=20, choices=INDEX_CHOICES, db_index=True)
    session_date = models.DateField(db_index=True)  # IST trading date
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="MISSING")
    expected_minutes = models.IntegerField(default=375)  # 9:15–15:30 IST
    observed_minutes = models.IntegerField(default=0)
    missing_minutes = models.IntegerField(default=0)
    completeness_pct = models.FloatField(default=0.0)
    gaps = models.JSONField(default=list, help_text="List of {start, end} missing minute windows (IST HH:MM)")
    first_capture = models.DateTimeField(null=True, blank=True)
    last_capture = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-session_date", "index"]
        constraints = [
            models.UniqueConstraint(
                fields=["index", "session_date"],
                name="uniq_capture_session_index_date",
            )
        ]

    def __str__(self):
        return f"{self.index} {self.session_date} {self.status} {self.completeness_pct}%"

    @property
    def completeness_label(self) -> str:
        if self.completeness_pct >= 99.9:
            return "COMPLETE"
        if self.completeness_pct >= 50.0:
            return "PARTIAL"
        return "MISSING"
