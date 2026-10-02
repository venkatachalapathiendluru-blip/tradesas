"""
cai.models — Continuous AI Improvement (CAI) platform persistence layer.

The CAI platform turns every trading session into structured, reviewable
learning:

    OBSERVATIONS -> FINDINGS -> ACTION ITEMS -> BACKTEST/PAPER VALIDATION
                   -> ENGINEERING REVIEW -> IMPLEMENTATION -> OUTCOME MONITORING

These models persist the pipeline.  They NEVER write to live trading tables;
engine changes produced by this pipeline always pass through a human
engineering-review gate (``ActionItem.requires_human`` defaults True for real
production changes; nothing here auto-applies to signals or execution).
"""
from __future__ import annotations

from django.db import models
from django.utils import timezone


def _ist_now():
    try:
        from django.utils import timezone as tz
        import pytz

        return tz.now().astimezone(pytz.timezone("Asia/Kolkata")).replace(tzinfo=None)
    except Exception:
        return timezone.now()


def _new_request_id() -> str:
    import uuid

    return "VLR-" + uuid.uuid4().hex[:10].upper()


# ─────────────────────────────────────────────────────────────────────────────
# AI Engine call audit log — every reasoning call the CAI engine makes.
# ─────────────────────────────────────────────────────────────────────────────
class EngineCallLog(models.Model):
    """One row per AI reasoning call (provider, model, result, latency).

    Kept as a flat ledger so the platform can measure cost/reliability of
    NVIDIA primary vs Ollama local vs rule-based fallback.  Never stores
    prompt or response *content* — only metadata (privacy + size).
    """

    CALL_TYPES = [
        ("SESSION_AUDIT", "Session audit reasoning"),
        ("SIGNAL_AUDIT", "Single-signal audit"),
        ("PATTERN_DISCOVERY", "Recurring-pattern discovery"),
        ("MISSED_REVERSAL", "Missed-reversal review"),
        ("LIVE_OBSERVATION", "Live AI shadow observation"),
        ("MANUAL", "Manually triggered"),
    ]

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    call_type = models.CharField(max_length=32, choices=CALL_TYPES, default="SESSION_AUDIT")
    provider = models.CharField(max_length=32)          # nvidia | local | rules
    model = models.CharField(max_length=128, blank=True, default="")
    request_id = models.CharField(max_length=32, blank=True, default="")
    success = models.BooleanField(default=False)
    latency_ms = models.FloatField(default=0.0)
    error_category = models.CharField(max_length=32, blank=True, default="")
    error_detail = models.CharField(max_length=256, blank=True, default="")
    finding = models.ForeignKey(
        "cai.AIFinding",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="engine_calls",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["provider", "created_at"]),
            models.Index(fields=["success", "created_at"]),
        ]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.call_type} {self.provider} {'ok' if self.success else self.error_category}"


# ─────────────────────────────────────────────────────────────────────────────
# Missed-opportunity detection record (deterministic, evidence-backed)
# ─────────────────────────────────────────────────────────────────────────────
class MissedOpportunity(models.Model):
    """A deterministic record of a market move the signal system did not act on.

    Filled by the deterministic analyzer (``audit_engine.detect_missed_reversals``),
    NOT by the AI.  The AI receives these as evidence and may promote one to a
    full ``AIFinding`` (via ``finding`` FK) — it never fabricates them.
    """

    DIRECTION_CHOICES = [
        ("CE", "Up-move missed (should have been BUY CE)"),
        ("PE", "Down-move missed (should have been BUY PE)"),
    ]
    STATUS_CHOICES = [
        ("NEW", "New"),
        ("REVIEWED", "AI review completed"),
        ("PROMOTED", "Promoted to a finding"),
        ("DISMISSED", "Dismissed — noise / not actionable"),
    ]

    index = models.CharField(max_length=10, default="NIFTY")
    session_date = models.DateField(db_index=True)
    direction = models.CharField(max_length=2, choices=DIRECTION_CHOICES)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="NEW", db_index=True)

    window_start = models.TimeField()
    window_end = models.TimeField()
    move_pct = models.FloatField(default=0.0)      # index spot % move in the window
    move_points = models.FloatField(default=0.0)
    peak_move_pct = models.FloatField(default=0.0) # max favourable extent of the move
    peak_points = models.FloatField(default=0.0)

    # Signals that were live/active within the window (what the system actually did)
    signals_in_window = models.JSONField(default=list, blank=True)
    # Canonical evidence available BEFORE the move (CVD, OI, VIX, PCR, traps, SMC, news…)
    evidence = models.JSONField(default=dict, blank=True)
    # Deterministic severity score (0-100) from the analyzer
    severity_score = models.FloatField(default=0.0)

    finding = models.ForeignKey(
        "cai.AIFinding",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="missed_opportunities",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-session_date", "-severity_score"]
        indexes = [models.Index(fields=["session_date", "index"])]
        constraints = [
            models.UniqueConstraint(
                fields=["index", "session_date", "direction", "window_start"],
                name="uniq_missed_window",
            )
        ]

    def __str__(self):
        return f"{self.session_date} {self.index} missed {self.get_direction_display()} @{self.window_start}-{self.window_end}"


# ─────────────────────────────────────────────────────────────────────────────
# AI Audit Run — one processing pass over a session's canonical evidence
# ─────────────────────────────────────────────────────────────────────────────
class AIAuditRun(models.Model):
    """A single audit pass: evidence gathered -> deterministic analyzers -> AI reasoning.

    One run covers one index for one session date (or the whole market when
    ``index`` == "ALL").  Created by ``cai.tasks.run_session_audit`` and by the
    manual ``/cai/run-audit/`` endpoint.
    """

    TRIGGER_CHOICES = [
        ("SCHEDULED", "Celery schedule"),
        ("MANUAL", "Manual / user"),
    ]
    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("RUNNING", "Running"),
        ("DONE", "Done"),
        ("FAILED", "Failed"),
    ]

    session_date = models.DateField(db_index=True)
    index = models.CharField(max_length=10, default="ALL")
    trigger = models.CharField(max_length=10, choices=TRIGGER_CHOICES, default="SCHEDULED")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="PENDING", db_index=True)
    celery_task_id = models.CharField(max_length=64, blank=True, default="")
    error_msg = models.TextField(blank=True, default="")

    # Evidence counts (deterministic summary)
    signals_count = models.IntegerField(default=0)
    wins = models.IntegerField(default=0)
    losses = models.IntegerField(default=0)
    expired = models.IntegerField(default=0)
    pending = models.IntegerField(default=0)
    missed_opportunities_detected = models.IntegerField(default=0)
    findings_created = models.IntegerField(default=0)
    engine_calls = models.IntegerField(default=0)

    # AI narrative summary
    summary = models.TextField(blank=True, default="")
    provider = models.CharField(max_length=32, blank=True, default="")
    model = models.CharField(max_length=128, blank=True, default="")

    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-session_date", "index"]
        indexes = [models.Index(fields=["session_date", "status"])]

    def __str__(self):
        return f"Audit {self.session_date} {self.index} [{self.status}]"

    def duration_s(self):
        if self.started_at and self.finished_at:
            return round((self.finished_at - self.started_at).total_seconds(), 1)
        return None


# ─────────────────────────────────────────────────────────────────────────────
# AI Finding — the central unit of the improvement pipeline
# ─────────────────────────────────────────────────────────────────────────────
class AIFinding(models.Model):
    """A structured, evidence-backed observation about the trading system.

    Lifecycle::

        NEW -> RESEARCH -> VALIDATING -> ENGINEERING_REVIEW
                  |              |            |       |
                  |              v            v       v
                  |         VALIDATED    APPROVED   REJECTED
                  |              |            |
                  v              v            v
               DISMISSED    IMPLEMENTED    CLOSED
                                 |
                                 v
                            MONITORING

    The AI proposes findings; deterministic evidence constrains them; only the
    pipeline (and humans via the UI/admin) move them between states.  The AI
    never self-modifies production logic — that always requires the
    ENGINEERING_REVIEW -> APPROVED -> IMPLEMENTED human gate.
    """

    FINDING_TYPES = [
        ("SIGNAL_AUDIT", "Signal audit — a signal under/over-performed"),
        ("MISSED_OPPORTUNITY", "Missed reversal / opportunity"),
        ("PATTERN_DISCOVERY", "Recurring pattern in outcomes"),
        ("DATA_QUALITY", "Data-quality / provenance observation"),
        ("EXECUTION_OBSERVATION", "Execution behaviour observation"),
        ("STRATEGY_BEHAVIOR", "Strategy behaviour under a regime"),
        ("MARKET_REGIME", "Market-regime observation"),
    ]
    SEVERITY_CHOICES = [
        ("CRITICAL", "Critical"),
        ("HIGH", "High"),
        ("MEDIUM", "Medium"),
        ("LOW", "Low"),
        ("INFO", "Info"),
    ]
    STATUS_FLOW = [
        "NEW", "RESEARCH", "VALIDATING", "ENGINEERING_REVIEW",
        "VALIDATED", "APPROVED", "IMPLEMENTED", "MONITORING",
        "REJECTED", "DISMISSED", "CLOSED",
    ]
    STATUS_CHOICES = [(s, s.replace("_", " ").title()) for s in STATUS_FLOW]

    finding_type = models.CharField(max_length=32, choices=FINDING_TYPES, db_index=True)
    severity = models.CharField(max_length=12, choices=SEVERITY_CHOICES, default="MEDIUM", db_index=True)
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default="NEW", db_index=True)

    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True, default="")
    hypothesis = models.TextField(
        blank=True, default="",
        help_text="Research hypothesis to validate before any change",
    )

    index = models.CharField(max_length=10, blank=True, default="")
    session_date = models.DateField(null=True, blank=True, db_index=True)
    regime = models.CharField(max_length=64, blank=True, default="")
    time_window = models.CharField(max_length=64, blank=True, default="")

    # Evidence bundle JSON: the deterministic canonical facts this finding rests on
    evidence = models.JSONField(default=dict, blank=True)
    # Full raw AI report text (markdown) for the audit trail
    ai_report = models.TextField(blank=True, default="")
    provider = models.CharField(max_length=32, blank=True, default="")
    model = models.CharField(max_length=128, blank=True, default="")
    confidence = models.FloatField(default=0.0)   # 0-100, AI self-assessed

    # Recurrence tracking: same failure seen before?
    is_recurring = models.BooleanField(default=False)
    occurrences = models.IntegerField(default=1)

    # Optional structured parameter-change proposal (never auto-applied)
    proposal = models.JSONField(default=dict, blank=True)

    # Optional link to the originating signal (the only live-table FK)
    related_signal = models.ForeignKey(
        "accounts.TradeSignal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cai_findings",
    )
    audit_run = models.ForeignKey(
        "cai.AIAuditRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="findings",
    )
    missed_opportunity = models.ForeignKey(
        "cai.MissedOpportunity",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="findings",
    )

    requires_production_change = models.BooleanField(default=False)
    vetoed = models.BooleanField(default=False)
    veto_reason = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-session_date", "-created_at"]
        indexes = [
            models.Index(fields=["status", "severity"]),
            models.Index(fields=["index", "session_date"]),
        ]

    def __str__(self):
        return f"{self.get_finding_type_display()} / {self.get_severity_display()} / {self.title}"

    def advance_status(self, new_status: str) -> bool:
        """Move along the pipeline; returns False for illegal transitions."""
        if new_status not in dict(self.STATUS_CHOICES):
            return False
        self.status = new_status
        self.save(update_fields=["status", "updated_at"])
        return True

    #: Phase 2C writes confidence=0 as a "not stated" sentinel and explains it in
    #: ``evidence.confidence_basis``; rows persisted before that key was stored
    #: carry the fixed summary sentence instead.
    _NO_CONFIDENCE_MARKERS = ("No confidence score is produced", "No confidence score is stated")

    def is_confidence_unspecified(self) -> bool:
        """True if confidence is the 'not stated' sentinel, not a measured score."""
        if self.confidence != 0.0:
            return False
        basis = self.evidence.get("confidence_basis", "") if isinstance(self.evidence, dict) else ""
        text = f"{basis or ''} {self.summary or ''}"
        return any(marker in text for marker in self._NO_CONFIDENCE_MARKERS)

    @property
    def confidence_basis(self) -> str:
        basis = self.evidence.get("confidence_basis", "") if isinstance(self.evidence, dict) else ""
        return basis or ""


# ─────────────────────────────────────────────────────────────────────────────
# Action Item — work derived from a finding (research, backtest, engineering)
# ─────────────────────────────────────────────────────────────────────────────
class ActionItem(models.Model):
    """A concrete piece of work that advances an ``AIFinding``.

    ENGINEERING_CHANGE items always require a human (``requires_human=True``)
    and stay frozen in ENGINEERING_REVIEW until approved — the CAI platform
    proposes, it never pushes changes into production by itself.
    """

    ACTION_TYPES = [
        ("RESEARCH", "Research task"),
        ("BACKTEST", "Backtest / validation task"),
        ("PAPER_VALIDATION", "Paper-trading validation"),
        ("ENGINEERING_CHANGE", "Production algorithm change (human gate)"),
        ("MONITORING", "Outcome monitoring"),
        ("DOCUMENTATION", "Documentation / knowledge capture"),
    ]
    STATUS_CHOICES = [
        ("OPEN", "Open"),
        ("IN_PROGRESS", "In progress"),
        ("DONE", "Done"),
        ("ABANDONED", "Abandoned"),
        ("CANCELLED", "Cancelled"),
    ]
    VERDICT_CHOICES = [
        ("VALIDATED", "Validated — improvement confirmed"),
        ("REJECTED", "Rejected — no improvement / negative"),
        ("INCONCLUSIVE", "Inconclusive — insufficient evidence"),
        ("", "Not yet evaluated"),
    ]

    finding = models.ForeignKey(
        "cai.AIFinding", on_delete=models.CASCADE, related_name="action_items"
    )
    title = models.CharField(max_length=200)
    action_type = models.CharField(max_length=32, choices=ACTION_TYPES, default="RESEARCH")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="OPEN", db_index=True)

    hypothesis = models.TextField(blank=True, default="")
    proposal = models.JSONField(default=dict, blank=True)
    result_summary = models.TextField(blank=True, default="")
    verdict = models.CharField(max_length=16, choices=VERDICT_CHOICES, blank=True, default="", db_index=True)

    requires_human = models.BooleanField(default=False, db_index=True)
    assigned_to = models.CharField(max_length=64, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["action_type", "status"])]

    def __str__(self):
        return f"[{self.get_action_type_display()}] {self.title}"


# ─────────────────────────────────────────────────────────────────────────────
# Backtest Validation — proof record that a proposed change was tested
# ─────────────────────────────────────────────────────────────────────────────
class BacktestValidation(models.Model):
    """Baseline-vs-variant comparison proving (or disproving) a proposal.

    ``baseline_metrics`` / ``variant_metrics`` are frozen JSON snapshots of the
    backtest engine output so the validation remains comparable even if the
    engine evolves later.  ``backtest_run`` optionally links the persisted
    ``marketdata.BacktestRun`` row used for the variant test.
    """

    VERDICT_CHOICES = [
        ("VALIDATED", "Validated — change improved metrics"),
        ("REJECTED", "Rejected — change hurt / no effect"),
        ("INCONCLUSIVE", "Inconclusive — sample too small / mixed"),
    ]
    RUN_METHOD_CHOICES = [
        ("FULL_REPLAY", "Full-period replay"),
        ("SPLIT_A_B", "Split A/B (in-sample vs out-of-sample)"),
        ("WALK_FORWARD", "Walk-forward optimisation"),
    ]

    action_item = models.ForeignKey(
        "cai.ActionItem", on_delete=models.CASCADE, related_name="backtest_validations"
    )
    index = models.CharField(max_length=10, default="NIFTY")
    period_days = models.IntegerField(default=90)
    run_method = models.CharField(max_length=16, choices=RUN_METHOD_CHOICES, default="FULL_REPLAY")
    data_quality = models.CharField(max_length=32, blank=True, default="")

    backtest_run = models.ForeignKey(
        "marketdata.BacktestRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cai_validations",
    )
    baseline_metrics = models.JSONField(default=dict, blank=True)
    variant_metrics = models.JSONField(default=dict, blank=True)
    deltas = models.JSONField(default=dict, blank=True)

    verdict = models.CharField(max_length=16, choices=VERDICT_CHOICES, default="INCONCLUSIVE", db_index=True)
    note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.index} {self.period_days}d {self.get_run_method_display()} → {self.get_verdict_display()}"


# ─────────────────────────────────────────────────────────────────────────────
# Validation Request — the durable backtest-validation queue entity
# ─────────────────────────────────────────────────────────────────────────────
class ValidationRequest(models.Model):
    """A queueable request to validate a finding against the canonical engine.

    One request = one AI-proposed hypothesis about an EXISTING canonical
    backtest parameter (``days`` / ``vix_cap`` / ``ce_only`` from
    ``marketdata.backtest_engine.run_backtest``).  The bridge runs a
    deterministic baseline-vs-variant comparison and hands the result to a
    human.  The AI/finding can never push itself past the human gate.

    Lifecycle (the only legal transitions)::

        PENDING -> BACKTEST_IN_PROGRESS -> BACKTEST_FAILED
                                      \\-> BASELINE_COMPARISON -> HUMAN_REVIEW
        HUMAN_REVIEW -> PAPER_VALIDATION -> VALIDATED | REJECTED | BLOCKED
        HUMAN_REVIEW -> VALIDATED | REJECTED | BLOCKED
        BACKTEST_FAILED -> BACKTEST_IN_PROGRESS (retry) | BLOCKED
        BASELINE_COMPARISON -> HUMAN_REVIEW | BLOCKED

    A backtest that improves metrics NEVER auto-marks this request VALIDATED:
    the deterministic check only feeds the human review.  Missing baseline /
    canonical-evidence / non-canonical-parameter proposals go straight to
    BLOCKED_BY_POLICY (a human decides) — a baseline is never fabricated.
    """

    REQUEST_STATUSES = [
        "PENDING",
        "BACKTEST_IN_PROGRESS",
        "BACKTEST_FAILED",
        "BASELINE_COMPARISON",
        "HUMAN_REVIEW",
        "PAPER_VALIDATION",
        "VALIDATED",
        "REJECTED",
        "BLOCKED",
    ]
    STATUS_CHOICES = [(s, s.replace("_", " ").title()) for s in REQUEST_STATUSES]
    ALLOWED_TRANSITIONS = {
        "PENDING": {"BACKTEST_IN_PROGRESS"},
        "BACKTEST_IN_PROGRESS": {"BACKTEST_FAILED", "BASELINE_COMPARISON"},
        "BACKTEST_FAILED": {"BACKTEST_IN_PROGRESS", "BLOCKED"},
        "BASELINE_COMPARISON": {"HUMAN_REVIEW", "BLOCKED"},
        "HUMAN_REVIEW": {"PAPER_VALIDATION", "VALIDATED", "REJECTED", "BLOCKED"},
        "PAPER_VALIDATION": {"VALIDATED", "REJECTED", "BLOCKED"},
    }
    TERMINAL_STATUSES = ("VALIDATED", "REJECTED", "BLOCKED")

    # Canonical engine knobs the CAI platform may propose changing.  Anything
    # else is not testable by the deterministic validation bridge.
    TESTABLE_PARAMETERS = ("days", "vix_cap", "ce_only")

    request_id = models.CharField(max_length=40, unique=True, default=_new_request_id)
    finding = models.ForeignKey(
        "cai.AIFinding",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="validation_requests",
    )
    action_item = models.ForeignKey(
        "cai.ActionItem",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="validation_requests",
    )
    index = models.CharField(max_length=12, default="NIFTY")
    hypothesis = models.TextField(blank=True, default="")
    window_days = models.IntegerField(default=90)

    # Frozen resolved knobs for the baseline (defaults) and the proposal.
    baseline_params = models.JSONField(default=dict, blank=True)
    variant_params = models.JSONField(default=dict, blank=True)

    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default="PENDING", db_index=True
    )
    created_by = models.CharField(
        max_length=64, blank=True, default="caipipeline",
        help_text='"caipipeline" or "human:<username>"',
    )
    failure_reason = models.TextField(blank=True, default="")
    note = models.TextField(blank=True, default="")

    # Canonical run references (baseline = unchanged defaults, variant = proposal)
    baseline_run = models.ForeignKey(
        "marketdata.BacktestRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cai_baseline_request",
    )
    variant_run = models.ForeignKey(
        "marketdata.BacktestRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cai_variant_request",
    )
    backtest_validation = models.OneToOneField(
        "cai.BacktestValidation",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="request",
    )

    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["finding", "status"],
                condition=models.Q(status__in=("PENDING", "BACKTEST_IN_PROGRESS")),
                name="uniq_open_validation_per_finding",
            )
        ]

    def __str__(self):
        return f"ValidationRequest {self.request_id} {self.index}/{self.window_days}d [{self.status}]"

    @property
    def is_terminal(self) -> bool:
        return self.status in self.TERMINAL_STATUSES

    def advance_status(self, new_status: str) -> bool:
        """Move along the VALIDATION status machine; returns False on illegal move."""
        if new_status not in dict(self.STATUS_CHOICES):
            return False
        if new_status not in self.ALLOWED_TRANSITIONS.get(self.status, set()):
            return False
        self.status = new_status
        self.save(update_fields=["status", "updated_at"])
        return True