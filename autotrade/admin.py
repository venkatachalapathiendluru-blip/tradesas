from django.contrib import admin
from .models import (
    AutoTradeProfile,
    AutoTrade,
    UpstoxInstrumentCache,
    FuturesPosition,
    KillSwitchLog,
    TradeNote,
)


@admin.register(AutoTradeProfile)
class AutoTradeProfileAdmin(admin.ModelAdmin):
    list_display = [
        "user",
        "enabled",
        "paper_mode",
        "futures_enabled",
        "futures_paper_mode",
        "daily_pnl",
        "daily_loss_limit",
    ]
    list_filter = ["enabled", "paper_mode", "futures_enabled"]
    search_fields = ["user__username", "user__email"]


@admin.register(AutoTrade)
class AutoTradeAdmin(admin.ModelAdmin):
    list_display = [
        "user",
        "index",
        "strike",
        "option_type",
        "status",
        "pnl",
        "paper_trade",
        "created_at",
    ]
    list_filter = ["status", "option_type", "paper_trade", "index"]
    search_fields = ["user__username"]


@admin.register(FuturesPosition)
class FuturesPositionAdmin(admin.ModelAdmin):
    list_display = [
        "user",
        "instrument",
        "direction",
        "lots",
        "status",
        "realized_pnl",
        "paper_trade",
        "opened_at",
    ]
    list_filter = ["status", "direction", "instrument", "paper_trade"]
    search_fields = ["user__username", "strategy_name"]


@admin.register(KillSwitchLog)
class KillSwitchAdmin(admin.ModelAdmin):
    list_display = [
        "user",
        "reason",
        "options_closed",
        "futures_closed",
        "triggered_at",
    ]
    readonly_fields = ["triggered_at"]


@admin.register(UpstoxInstrumentCache)
class InstrumentCacheAdmin(admin.ModelAdmin):
    list_display = [
        "tradingsymbol",
        "name",
        "expiry",
        "strike",
        "instrument_type",
        "lot_size",
    ]
    list_filter = ["name", "instrument_type"]
    search_fields = ["tradingsymbol", "name"]


@admin.register(TradeNote)
class TradeNoteAdmin(admin.ModelAdmin):
    list_display = ["user", "trade", "trade_grade", "emotion_at_entry", "mistake_type", "created_at"]
    list_filter = ["trade_grade", "mistake_type", "emotion_at_entry"]
    search_fields = ["user__username", "setup_notes", "lessons", "tags"]
    readonly_fields = ["created_at", "updated_at"]


# ── Additional models ──────────────────────────────────────────────────────────
from autotrade.models import (PreBuiltAlgo, StrategyDeployment, AlgoLeaderboardEntry,
                               SmartAlert, ScanResult, DailyPnLSnapshot)


@admin.register(PreBuiltAlgo)
class PreBuiltAlgoAdmin(admin.ModelAdmin):
    list_display = ["name", "category", "algo_type", "risk_level"]
    list_filter = ["category", "algo_type", "risk_level"]
    search_fields = ["name", "description", "slug"]
    ordering = ["name"]


@admin.register(StrategyDeployment)
class StrategyDeploymentAdmin(admin.ModelAdmin):
    list_display = ["user", "name", "strategy_type", "index", "state", "capital_per_lot"]
    list_filter = ["state", "strategy_type", "index"]
    search_fields = ["user__username", "name"]


@admin.register(AlgoLeaderboardEntry)
class AlgoLeaderboardEntryAdmin(admin.ModelAdmin):
    list_display = ["name", "index", "strategy_type", "win_rate", "avg_return_pct", "total_trades"]
    list_filter = ["strategy_type", "period_days"]
    search_fields = ["name", "index"]


@admin.register(SmartAlert)
class SmartAlertAdmin(admin.ModelAdmin):
    list_display = ["user", "name", "instrument", "condition_type", "direction_filter", "notify_telegram"]
    list_filter = ["condition_type", "direction_filter", "notify_telegram"]
    search_fields = ["user__username", "name", "instrument"]


@admin.register(ScanResult)
class ScanResultAdmin(admin.ModelAdmin):
    list_display = ["instrument", "direction", "grade", "score", "entry_price"]
    list_filter = ["direction", "grade"]
    search_fields = ["instrument"]
    ordering = ["-id"]


@admin.register(DailyPnLSnapshot)
class DailyPnLSnapshotAdmin(admin.ModelAdmin):
    list_display = ["user", "date", "gross_pnl", "net_pnl", "trades_count"]
    list_filter = ["date"]
    search_fields = ["user__username"]
    date_hierarchy = "date"


from .models import FundManagerProfile  # noqa: E402


@admin.register(FundManagerProfile)
class FundManagerProfileAdmin(admin.ModelAdmin):
    """Only superusers may view/change fund-manager approval."""
    list_display = ["display_name", "user", "is_active", "live_execution_approved", "created_at"]
    list_filter = ["live_execution_approved", "is_active"]
    search_fields = ["user__username", "display_name"]

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
