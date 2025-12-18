# trade_plans/admin.py

from django.contrib import admin
from .models import TradePlan, TradeExecution, TradePlanSettings


@admin.register(TradePlan)
class TradePlanAdmin(admin.ModelAdmin):
    list_display = [
        "id", "instrument", "side", "strike", "expiry_date",
        "confidence_bucket", "status", "result", "created_at"
    ]
    list_filter = ["instrument", "side", "status", "confidence_bucket", "result"]
    search_fields = ["instrument", "strike", "reason_text"]
    ordering = ["-created_at"]
    readonly_fields = ["created_at", "updated_at", "predicted_at"]


@admin.register(TradeExecution)
class TradeExecutionAdmin(admin.ModelAdmin):
    list_display = [
        "id", "tradeplan", "actual_entry_price", "exit_price",
        "pnl", "sl_hit", "target_hit", "created_at"
    ]
    list_filter = ["sl_hit", "target_hit", "closed_by_user"]
    ordering = ["-created_at"]


@admin.register(TradePlanSettings)
class TradePlanSettingsAdmin(admin.ModelAdmin):
    list_display = ["base_lot", "max_lots", "enabled", "auto_execute_enabled"]
