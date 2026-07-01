from django.contrib import admin
from .models import (
    RegimeRecord, RegimeAccuracy, IndexConfig, clear_index_config_cache,
    BacktestRun, BacktestTrade, MarketNews, FiiDiiRecord,
    MarketTrap, CandlestickPattern, TradeAlert, HistoricalOptionSnapshot,
)


@admin.register(RegimeRecord)
class RegimeRecordAdmin(admin.ModelAdmin):
    list_display = ("timestamp", "index", "regime", "vix", "pcr", "stability_label")
    list_filter = ("index", "regime", "stability_label")
    search_fields = ("index", "regime")
    date_hierarchy = "date"
    ordering = ("-timestamp",)


@admin.register(RegimeAccuracy)
class RegimeAccuracyAdmin(admin.ModelAdmin):
    list_display = ("index", "regime", "sample_size", "win_rate", "avg_pnl_pct")
    list_filter = ("index", "regime")


@admin.register(IndexConfig)
class IndexConfigAdmin(admin.ModelAdmin):
    list_display = ("index", "lot_size", "strike_step", "expiry_weekday",
                    "expiry_frequency", "is_active", "updated_at", "notes")
    list_editable = ("lot_size", "strike_step", "is_active")
    ordering = ("index",)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        clear_index_config_cache()
        self.message_user(request, f"IndexConfig saved — in-memory cache cleared. New lot size active immediately.")


@admin.register(BacktestRun)
class BacktestRunAdmin(admin.ModelAdmin):
    list_display = ("index", "period_days", "status", "total_trades", "wins", "losses",
                    "accuracy_pct", "total_pnl_pct", "data_quality", "run_date")
    list_filter = ("index", "status", "data_quality")
    ordering = ("-run_date",)
    readonly_fields = ("run_date", "celery_task_id")
    actions = ["reset_to_failed"]

    @admin.action(description="Reset stuck RUNNING runs to FAILED")
    def reset_to_failed(self, request, qs):
        n = qs.filter(status="RUNNING").update(status="FAILED", error_msg="Reset by admin")
        self.message_user(request, f"{n} run(s) reset to FAILED.")


@admin.register(BacktestTrade)
class BacktestTradeAdmin(admin.ModelAdmin):
    list_display = ("run", "trade_date", "signal_dir", "outcome", "pnl_pct", "option_entry", "option_exit")
    list_filter = ("signal_dir", "outcome")
    search_fields = ("run__index",)
    ordering = ("-trade_date",)


@admin.register(MarketNews)
class MarketNewsAdmin(admin.ModelAdmin):
    list_display = ("title", "source", "sentiment", "impact_score", "published_dt")
    list_filter = ("sentiment",)
    search_fields = ("title", "source")
    ordering = ("-published_dt",)


@admin.register(FiiDiiRecord)
class FiiDiiRecordAdmin(admin.ModelAdmin):
    list_display = ("date", "fii_net", "dii_net", "fii_buy", "fii_sell", "dii_buy", "dii_sell")
    ordering = ("-date",)


@admin.register(MarketTrap)
class MarketTrapAdmin(admin.ModelAdmin):
    list_display = ("date", "trap_type", "confidence", "trap_detected", "fii_dii_signal")
    list_filter = ("trap_type", "trap_detected")
    ordering = ("-date",)


@admin.register(CandlestickPattern)
class CandlestickPatternAdmin(admin.ModelAdmin):
    list_display = ("pattern_type", "timeframe", "confidence", "reaction_direction", "detected_at")
    list_filter = ("pattern_type", "timeframe", "reaction_direction")
    ordering = ("-detected_at",)


@admin.register(TradeAlert)
class TradeAlertAdmin(admin.ModelAdmin):
    list_display = ("index", "direction", "strike", "timeframe", "created_at")
    list_filter = ("index", "direction", "timeframe")
    ordering = ("-created_at",)


@admin.register(HistoricalOptionSnapshot)
class HistoricalOptionSnapshotAdmin(admin.ModelAdmin):
    list_display = ("date", "index", "expiry", "strike", "option_type", "close_price", "open_int")
    list_filter = ("index", "option_type")
    ordering = ("-date", "strike")


# ── Additional models ──────────────────────────────────────────────────────────
from marketdata.models import (NightPlanLog, SniperLevel, MarketSignal, TradeResult,
                                StockSignal, SignalFailureDiagnosis, MarketSnapshot)


@admin.register(NightPlanLog)
class NightPlanLogAdmin(admin.ModelAdmin):
    list_display = ["index", "date", "bias", "confidence", "strike"]
    list_filter = ["index", "bias"]
    ordering = ["-date"]


@admin.register(SniperLevel)
class SniperLevelAdmin(admin.ModelAdmin):
    list_display = ["index", "date", "sniper", "upper", "lower", "atm"]
    list_filter = ["index"]
    ordering = ["-date"]


@admin.register(MarketSignal)
class MarketSignalAdmin(admin.ModelAdmin):
    list_display = ["side", "strike", "ltp", "oi", "est_profit"]
    list_filter = ["side"]


@admin.register(TradeResult)
class TradeResultAdmin(admin.ModelAdmin):
    list_display = ["alert", "outcome", "exit_price", "pnl_pct", "closed_at"]
    list_filter = ["outcome"]
    ordering = ["-closed_at"]


@admin.register(StockSignal)
class StockSignalAdmin(admin.ModelAdmin):
    list_display = ["symbol", "direction", "grade", "score", "spot"]
    list_filter = ["direction", "grade", "sector"]
    search_fields = ["symbol"]
    ordering = ["-id"]


@admin.register(SignalFailureDiagnosis)
class SignalFailureDiagnosisAdmin(admin.ModelAdmin):
    list_display = ["alert", "primary_reason", "created_at"]
    list_filter = ["primary_reason"]
    ordering = ["-created_at"]


@admin.register(MarketSnapshot)
class MarketSnapshotAdmin(admin.ModelAdmin):
    list_display = ["index", "timestamp", "close", "atm", "sniper"]
    list_filter = ["index"]
    ordering = ["-timestamp"]
