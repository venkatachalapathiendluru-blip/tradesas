from django.contrib import admin
from .models import Strategy, StrategyBacktestResult, WebhookConfig


@admin.register(Strategy)
class StrategyAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "user",
        "instrument",
        "timeframe",
        "status",
        "is_template",
        "is_public",
        "updated_at",
    ]
    list_filter = ["status", "instrument", "is_template", "is_public"]
    search_fields = ["name", "user__username"]
    readonly_fields = ["created_at", "updated_at"]
    actions = ["activate_paper", "activate_live", "pause_all"]

    def activate_paper(self, request, qs):
        qs.update(status="paper")

    activate_paper.short_description = "Set status → Paper"

    def activate_live(self, request, qs):
        qs.update(status="live")

    activate_live.short_description = "Set status → Live"

    def pause_all(self, request, qs):
        qs.update(status="paused")

    pause_all.short_description = "Pause selected"


@admin.register(StrategyBacktestResult)
class BacktestAdmin(admin.ModelAdmin):
    list_display = [
        "strategy",
        "from_date",
        "to_date",
        "status",
        "total_trades",
        "win_rate",
        "total_pnl",
        "sharpe_ratio",
    ]
    list_filter = ["status"]
    readonly_fields = ["created_at"]


@admin.register(WebhookConfig)
class WebhookAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "user",
        "strategy",
        "is_active",
        "trigger_count",
        "last_triggered",
        "created_at",
    ]
    list_filter = ["is_active"]
    readonly_fields = ["token", "created_at"]
