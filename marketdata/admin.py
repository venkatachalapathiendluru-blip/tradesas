from django.contrib import admin
from .models import (
    RegimeRecord, RegimeAccuracy, IndexConfig, clear_index_config_cache,
    BacktestRun, BacktestTrade, MarketNews, FiiDiiRecord,
    MarketTrap, CandlestickPattern, TradeAlert, HistoricalOptionSnapshot,
    LiveAIObservation,
    NewsAnalysisConfiguration, NewsArticle, NewsEvent, NewsEventArticle,
    NewsAnalysis, NewsIndexImpact, NewsEvidence, NewsMarketReaction,
    NewsAnalysisComparison,
    NewsFlowItem, NewsAIBriefing,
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


@admin.register(NewsFlowItem)
class NewsFlowItemAdmin(admin.ModelAdmin):
    list_display = ("title", "source", "sentiment", "impact", "first_seen")
    list_filter = ("sentiment", "horizon_basis")
    search_fields = ("title", "source")
    ordering = ("-first_seen",)


@admin.register(NewsAIBriefing)
class NewsAIBriefingAdmin(admin.ModelAdmin):
    """Read-only observability for the News AI Intelligence layer.

    Informational explanations only — nothing here is a trade instruction and
    nothing here feeds the signal or execution pipeline.
    """

    list_display = (
        "item", "status", "category", "market_relevance", "market_impact",
        "confidence", "prompt_version", "model_name", "analyzed_at",
    )
    list_filter = ("status", "category", "market_relevance", "market_impact", "prompt_version")
    search_fields = ("item__title", "summary_en")
    readonly_fields = ("created_at", "updated_at")
    ordering = ("-created_at",)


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


@admin.register(LiveAIObservation)
class LiveAIObservationAdmin(admin.ModelAdmin):
    """Live AI shadow observations (advisory only — review + post-market grade).

    Read-mostly list view.  The AI never mutates trading state; its value is
    the CAI learning loop (cai_evaluation grades feed the audit ledger).
    """
    list_display = [
        "observation_id", "timestamp", "index", "event_type", "event_type_live",
        "context_status", "position_context", "review_action", "provider",
        "status", "cai_evaluation",
    ]
    list_filter = ["index", "status", "event_type", "provider", "cai_evaluation"]
    search_fields = ["observation_id", "event_id", "index"]
    readonly_fields = [
        "observation_id", "timestamp", "event_type", "signal", "position",
        "market_state_ref", "evidence", "evidence_provenance", "provider", "model",
        "prompt_version", "context_status", "position_context",
        "event_type_live", "reversal_risk", "evidence_summary", "ai_analysis",
        "uncertainty", "review_action", "confidence", "status",
        "event_detection_latency_ms", "evidence_build_latency_ms",
        "ai_request_latency_ms", "persistence_latency_ms", "tenant", "audit_run",
    ]
    date_hierarchy = "timestamp"
    ordering = ["-timestamp"]


@admin.register(NewsAnalysisConfiguration)
class NewsAnalysisConfigurationAdmin(admin.ModelAdmin):
    list_display = ("config_version", "status", "scoring_version", "mapping_version", "created_at")
    list_filter = ("status",)
    search_fields = ("config_version", "notes")
    readonly_fields = ("created_at",)
    ordering = ("-created_at",)


@admin.register(NewsArticle)
class NewsArticleAdmin(admin.ModelAdmin):
    list_display = ("id", "provider", "source", "title", "published_at", "fetched_at", "timestamp_status")
    list_filter = ("provider", "source", "ingestion_method", "timestamp_status")
    search_fields = ("title", "url", "provider_article_id", "identity_hash")
    readonly_fields = tuple(field.name for field in NewsArticle._meta.fields)
    ordering = ("-fetched_at",)


@admin.register(NewsEvent)
class NewsEventAdmin(admin.ModelAdmin):
    list_display = ("event_id", "canonical_title", "event_category", "event_status", "first_seen_at", "last_updated_at")
    list_filter = ("event_category", "event_status", "event_timestamp_quality", "duration")
    search_fields = ("canonical_title",)
    readonly_fields = tuple(field.name for field in NewsEvent._meta.fields)
    ordering = ("-last_updated_at",)


@admin.register(NewsEventArticle)
class NewsEventArticleAdmin(admin.ModelAdmin):
    list_display = ("event", "article", "membership_method", "similarity", "analysis_version", "created_at")
    list_filter = ("membership_method", "analysis_version")
    readonly_fields = tuple(field.name for field in NewsEventArticle._meta.fields)


@admin.register(NewsAnalysis)
class NewsAnalysisAdmin(admin.ModelAdmin):
    list_display = ("id", "article", "event", "status", "article_tone", "importance", "analysis_method", "scoring_version", "created_at")
    list_filter = ("status", "article_tone", "importance", "analysis_method", "scoring_version")
    search_fields = ("article__title", "event__canonical_title", "provider", "model")
    readonly_fields = tuple(field.name for field in NewsAnalysis._meta.fields)
    ordering = ("-created_at",)


@admin.register(NewsIndexImpact)
class NewsIndexImpactAdmin(admin.ModelAdmin):
    list_display = ("analysis", "index", "status", "direction", "impact", "option_support", "mapping_version")
    list_filter = ("index", "status", "direction", "impact", "mapping_version")
    readonly_fields = tuple(field.name for field in NewsIndexImpact._meta.fields)


@admin.register(NewsEvidence)
class NewsEvidenceAdmin(admin.ModelAdmin):
    list_display = ("analysis", "article", "source_field", "evidence_type", "extraction_method", "created_at")
    list_filter = ("source_field", "evidence_type", "extraction_method")
    search_fields = ("article__title", "evidence_text")
    readonly_fields = tuple(field.name for field in NewsEvidence._meta.fields)


@admin.register(NewsMarketReaction)
class NewsMarketReactionAdmin(admin.ModelAdmin):
    list_display = ("event", "index", "state", "observed_at", "created_at")
    list_filter = ("index", "state")
    readonly_fields = tuple(field.name for field in NewsMarketReaction._meta.fields)


@admin.register(NewsAnalysisComparison)
class NewsAnalysisComparisonAdmin(admin.ModelAdmin):
    list_display = ("article", "comparison_status", "legacy_sentiment", "shadow_article_tone", "legacy_option_verdict", "created_at")
    list_filter = ("comparison_status", "legacy_sentiment", "shadow_article_tone")
    search_fields = ("article__title",)
    readonly_fields = tuple(field.name for field in NewsAnalysisComparison._meta.fields)
