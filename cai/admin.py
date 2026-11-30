from django.contrib import admin

from cai.models import (
    AIAuditRun,
    AIFinding,
    ActionItem,
    BacktestValidation,
    EngineCallLog,
    MissedOpportunity,
    ValidationRequest,
)


@admin.register(AIAuditRun)
class AIAuditRunAdmin(admin.ModelAdmin):
    list_display = ("session_date", "index", "trigger", "status", "signals_count", "wins", "losses", "expired", "pending", "missed_opportunities_detected", "findings_created", "provider", "model")
    list_filter = ("index", "status", "trigger")
    search_fields = ("index", "summary")
    readonly_fields = ("started_at", "finished_at")


@admin.register(MissedOpportunity)
class MissedOpportunityAdmin(admin.ModelAdmin):
    list_display = ("id", "index", "session_date", "direction", "status", "window_start", "window_end", "move_pct", "severity_score", "signals_in_window", "finding")
    list_filter = ("index", "status", "direction")
    search_fields = ("index",)


@admin.register(AIFinding)
class AIFindingAdmin(admin.ModelAdmin):
    list_display = ("id", "finding_type", "severity", "title", "index", "session_date", "status", "confidence", "is_recurring", "provider", "requires_production_change")
    list_filter = ("finding_type", "severity", "status", "index")
    search_fields = ("title", "summary", "hypothesis")


@admin.register(ActionItem)
class ActionItemAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "action_type", "status", "requires_human", "proposal", "created_at")
    list_filter = ("action_type", "status", "requires_human")
    search_fields = ("title",)


@admin.register(BacktestValidation)
class BacktestValidationAdmin(admin.ModelAdmin):
    list_display = ("id", "action_item", "index", "period_days", "run_method", "data_quality", "verdict", "backtest_run")
    list_filter = ("run_method", "data_quality", "verdict")


@admin.register(ValidationRequest)
class ValidationRequestAdmin(admin.ModelAdmin):
    list_display = ("request_id", "status", "index", "window_days", "finding", "action_item", "created_by", "created_at")
    list_filter = ("status", "index", "created_by")
    search_fields = ("request_id", "hypothesis", "failure_reason")
    readonly_fields = ("created_at", "updated_at", "started_at", "finished_at")


@admin.register(EngineCallLog)
class EngineCallLogAdmin(admin.ModelAdmin):
    list_display = ("id", "created_at", "call_type", "provider", "model", "success", "latency_ms", "error_category")
    list_filter = ("provider", "success", "call_type")
    readonly_fields = ("created_at",)