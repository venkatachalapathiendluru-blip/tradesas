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
