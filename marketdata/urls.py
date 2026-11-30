from django.urls import path
from django.views.generic import RedirectView
from . import views
from . import ai_studio_views
from .news_analysis.api import news_analysis_v2_api
from .news_ai.api import news_ai_api
from django.conf import settings

urlpatterns = [
    # =============================
    # 📊 PRIMARY INDEX DASHBOARDS
    # =============================
    # Default route → redirect to war room
    path("", RedirectView.as_view(url="/marketdata/war-room/", permanent=False)),
    # Legacy index pages → war room
    path("nifty/", RedirectView.as_view(url="/marketdata/war-room/", permanent=True), name="nifty_list"),
    path("sensex/", RedirectView.as_view(url="/marketdata/war-room/", permanent=True), name="sensex_list"),
    # Historical OHLCV data listing with filters (NIFTY/SENSEX/BANKNIFTY)
    path("history/", views.history_view, name="history_view"),
    # Session-row 1H/30M drill-down on the History page. Was pointed at a
    # permanent War Room redirect in 5ad8ba5, so the row injected the whole
    # War Room page instead of the bars (2026-10-09).
    path("accordion/<int:rec_id>/<str:interval>/", views.accordion_view, name="accordion_view"),
    # Summary popup (multi-language)
    path("summary_api", views.summary_api, name="summary_api"),
    path("news/", views.news_page, name="news_page"),
    path("news/board/", views.news_board_ajax, name="news_board_ajax"),
    path("news/bullets/", views.news_bullets, name="news_bullets"),
    path("news/predict/api/", views.news_predict_api, name="news_predict_api"),
    path("news/position/api/", views.news_position_api, name="news_position_api"),
    path("news/track-record/", views.news_track_record, name="news_track_record"),
    path("news/sector-sentiment/", views.sector_sentiment_view, name="sector_sentiment"),
    path("sector-screener/", views.sector_screener_view, name="sector_screener"),
    path("news/update/", views.update_news, name="update_news"),
    path("news/ai/analyze-news/", ai_studio_views.ai_analyze_news, name="ai_analyze_news"),
    path("news/ai/sentiment-stats/", ai_studio_views.news_sentiment_stats, name="news_sentiment_stats"),
    path("news/ai/latest-alert/", ai_studio_views.latest_news_alert, name="latest_news_alert"),
    path("api/news/", views.news_api, name="news_api"),
    path("api/news-counts/", views.news_counts_api, name="news_counts_api"),
    path("api/news/v2/", news_analysis_v2_api, name="news_analysis_v2_api"),
    # News AI Intelligence — read-only, informational summaries (never a signal)
    path("api/news-ai/", news_ai_api, name="news_ai_api"),
    path("set_language/", views.set_language, name="set_language"),
    # Index Pulse (live multi-index monitor)
    path("index-pulse/", views.market_monitor, name="market_monitor"),
    path("api/monitor/", views.market_monitor_api, name="market_monitor_api"),
    # Latest snapshot check (for auto-refresh)
    path(
        "latest-snapshot-time/", views.latest_snapshot_time, name="latest_snapshot_time"
    ),
    # Live trading updates (today's data only)
    path("api/today-data/", views.today_data_api, name="today_data_api"),
    path("api/live-quotes/", views.live_quotes_api, name="live_quotes_api"),
    path("api/strike-ltp/", views.strike_ltp_api, name="strike_ltp_api"),
    path("api/kpi/", views.kpi_api, name="kpi_api"),
    # =============================
    # 📊 OPTION BUYER SAFETY SYSTEM
    # =============================
    path("risk-gauge/", views.safety_dashboard, name="safety_dashboard"),
    # =============================
    # 📊 HISTORICAL DATA API (React page)
    # =============================
    path("api/historical/", views.historical_data_api, name="historical_data_api"),
    path("api/opening-candles/", views.opening_candles_api, name="opening_candles_api"),
    path("api/opening-width/", views.opening_width_api, name="opening_width_api"),
    path("api/intraday/", views.intraday_candle_api, name="intraday_candle_api"),
    # =============================
    # 📊 PATTERN DETECTION APIS
    # =============================
    path("api/scan-patterns/", views.scan_patterns_api, name="scan_patterns_api"),
    path(
        "api/pattern/<int:pattern_id>/details/",
        views.pattern_details_api,
        name="pattern_details_api",
    ),
    path("api/pattern-search/", views.pattern_search_api, name="pattern_search_api"),
    # =============================
    # 📊 PATTERN DETECTION PAGE
    # =============================
    path("candle-scanner/", views.pattern_detection_page, name="pattern_detection"),
    # =============================
    # 📊 WAR ROOM (single F&O command page)
    # =============================
    path("war-room/", views.unified_daily_setup, name="daily_trade_setup"),
    path(
        "signal-log/",
        RedirectView.as_view(url="/signal-log/", permanent=True, query_string=True),
        name="signal_history",
    ),
    path("signal-log/reset/", views.signal_history_reset, name="signal_history_reset"),
    path("trade-terminal/", views.unified_daily_setup, name="terminal"),
    path("api/live-setup/", views.live_setup_api, name="live_setup_api"),
    path("api/signal-state/", views.signal_state_api, name="signal_state_api"),
    path("api/price-action-shadow/", views.price_action_shadow_api, name="price_action_shadow_api"),
    path("api/realtime/", views.realtime_api, name="realtime_api"),
    path("fetch-daily-data/", views.fetch_daily_data_api, name="fetch_daily_data_api"),
    path(
        "force-generate-signal/",
        views.force_generate_signal_api,
        name="force_generate_signal_api",
    ),
    path("revalidate-entry/", views.revalidate_entry_api, name="revalidate_entry_api"),
    # Sync all indices at once
    path("sync-all/", views.sync_all_view, name="sync_all"),
    # Background sync status poll
    path("sync-status/", views.sync_status_view, name="sync_status"),
    # Bulk historical backfill (15-year)
    path("bulk-backfill/", views.bulk_backfill_view, name="bulk_backfill"),
    path("backfill-status/", views.backfill_status_view, name="backfill_status"),
    # ── In-app subscription page (sidebar Subscription link) ────────
    path("subscription/", views.in_app_subscription, name="in_app_subscription"),
    # ── Price Alerts (legacy — kept for existing bookmarks) ─────────
    path("price-alerts/", views.alerts_dashboard, name="alerts_dashboard"),
    path("api/generate-alert/", views.generate_alert_api, name="generate_alert_api"),
    path("api/alerts/status/", views.alerts_status_api, name="alerts_status_api"),
    path("api/auto-paper/", views.api_auto_paper, name="api_auto_paper"),
    path(
        "api/alerts/<int:alert_id>/close/",
        views.close_alert_api,
        name="close_alert_api",
    ),
    # ── Trade Decision Engine → redirect to War Room ───────────────
    path("decision/", views.unified_daily_setup, name="trade_decision"),
    # ── Market Intel (charting + technicals) ────────────────────────
    path("market-intel/", views.market_insights, name="market_insights"),
    path("api/insights-data/<str:symbol>/", views.insights_data, name="insights_data"),
    path("api/predict/<str:symbol>/", views.predict_signal, name="predict_signal"),
    # ── Chart data for Lightweight Charts (terminal) ────────────────
    path("api/chart-data/", views.chart_data_api, name="chart_data_api"),
    # ── Signal Chart — candlestick chart with CE/PE arrows ──────────
    path("signal-chart/", views.signal_chart_view, name="signal_chart"),
    path("api/signal-chart/", views.signal_chart_api, name="signal_chart_api"),
    # ── Swing Brief (overnight hold plan) ──────────────────────────
    path("swing-brief/", views.night_plan_view, name="night_plan"),
    path("api/night-plan/", views.night_plan_api, name="night_plan_api"),
    path("api/overnight-monitor/", views.overnight_monitor_api, name="overnight_monitor_api"),
    path("api/feed-health/", views.feed_health_api, name="feed_health_api"),
    # ── Strategy Lab (backtest engine) ──────────────────────────────
    path("strategy-lab/", views.backtest_view, name="backtest"),
    path("api/backtest/run/", views.backtest_run_api, name="backtest_run_api"),
    path("api/backtest/status/", views.backtest_status_api, name="backtest_status_api"),
    path("api/backtest/bhav/", views.backtest_bhav_api, name="backtest_bhav_api"),
    path("walk-forward/", views.walk_forward_report, name="walk_forward"),
    # ── Upstox OAuth ─────────────────────────────────────────────────
    path("upstox/auth/", views.upstox_auth, name="upstox_auth"),
    path("upstox/callback/", views.upstox_callback, name="upstox_callback"),
    path("upstox/status/", views.upstox_status, name="upstox_status"),
    # ── Trading Discipline → risk gauge ─────────────────────────────
    path("discipline/", RedirectView.as_view(url="/marketdata/risk-gauge/", permanent=True), name="discipline"),
    # ── Stop Hunt API (page removed — embedded in War Room) ──────────
    path("stop-hunt/", RedirectView.as_view(url="/marketdata/war-room/", permanent=True), name="stop_hunt"),
    path("api/stop-hunt/", views.stop_hunt_api, name="stop_hunt_api"),
    # ── Research → strategy lab (page removed, API kept) ─────────────
    path("research/", RedirectView.as_view(url="/marketdata/strategy-lab/", permanent=True), name="research_dashboard"),
    path("api/research/run-backtest/", views.research_run_backtest_api, name="research_run_backtest"),
    path("api/research/reports/", views.research_reports_api, name="research_reports_api"),
    # ── IV Rank API ──────────────────────────────────────────────────
    path("api/iv-rank/", views.iv_rank_api, name="iv_rank_api"),
    # ── Payoff Diagram API ───────────────────────────────────────────
    path("api/payoff/", views.payoff_diagram_api, name="payoff_diagram_api"),
    # ── PCR History Chart API ────────────────────────────────────────
    path("api/pcr-history/", views.pcr_history_api, name="pcr_history_api"),
    # ── Events & Earnings Calendar API ──────────────────────────────
    path("api/events/", views.events_api, name="events_api"),
    # ── Stock Scanner ────────────────────────────────────────────────
    path("stock-scanner/", views.stock_screener, name="stock_screener"),
    path("api/screener/", views.screener_data_api, name="screener_data_api"),

    # ── Legacy URL redirects (permanent — keeps old bookmarks working) ──────
    path("daily-setup/",    RedirectView.as_view(url="/marketdata/war-room/",       permanent=True, query_string=True)),
    path("daily-setup/<path:rest>", RedirectView.as_view(url="/marketdata/war-room/", permanent=True)),
    path("terminal/",       RedirectView.as_view(url="/marketdata/trade-terminal/", permanent=True)),
    path("night-plan/",     RedirectView.as_view(url="/marketdata/swing-brief/",    permanent=True)),
    path("safety/",         RedirectView.as_view(url="/marketdata/risk-gauge/",     permanent=True)),
    path("monitor/",        RedirectView.as_view(url="/marketdata/index-pulse/",    permanent=True)),
    path("signal-history/", RedirectView.as_view(url="/signal-log/",     permanent=True)),
    path("signal-history/reset/", RedirectView.as_view(url="/signal-log/reset/", permanent=True)),
    path("screener/",       RedirectView.as_view(url="/marketdata/stock-scanner/",  permanent=True)),
    path("insights/",       RedirectView.as_view(url="/marketdata/market-intel/",   permanent=True)),
    path("patterns/",       RedirectView.as_view(url="/marketdata/candle-scanner/", permanent=True)),
    path("backtest/",       RedirectView.as_view(url="/marketdata/strategy-lab/",   permanent=True)),
    path("alerts/",         RedirectView.as_view(url="/marketdata/price-alerts/",   permanent=True)),
]

# ── VPIE endpoints (feature-flag-gated) ──────────────────────────────────────
if getattr(settings, "VPIE_ENABLED", True):
    from . import vpie_views

    urlpatterns += [
        path("vpie/", vpie_views.vpie_result_api, name="vpie_result"),
        path("vpie/sessions/", vpie_views.vpie_sessions_api, name="vpie_sessions"),
        path("vpie/status/", vpie_views.vpie_status_api, name="vpie_status"),
        path("vpie/card/", vpie_views.vpie_card_view, name="vpie_card"),
    ]

# ── MSE endpoints (feature-flag-gated) ───────────────────────────────────────
if getattr(settings, "MSE_ENABLED", True):
    from . import mse_views

    urlpatterns += [
        path("mse/", mse_views.mse_result_api, name="mse_result"),
        path("mse/scores/", mse_views.mse_scores_api, name="mse_scores"),
        path("mse/levels/", mse_views.mse_levels_api, name="mse_levels"),
        path("mse/card/", mse_views.mse_card_view, name="mse_card"),
    ]

# ── IDE endpoints (feature-flag-gated) ───────────────────────────────────────
if getattr(settings, "IDE_ENABLED", True):
    from . import ide_views

    urlpatterns += [
        path("ide/", ide_views.ide_result_api, name="ide_result"),
        path("ide/score/", ide_views.ide_score_api, name="ide_score"),
        path(
            "ide/participants/", ide_views.ide_participants_api, name="ide_participants"
        ),
        path("ide/card/", ide_views.ide_card_view, name="ide_card"),
    ]

# ── TRE endpoints (feature-flag-gated) ───────────────────────────────────────
if getattr(settings, "TRE_ENABLED", True):
    from . import tre_views

    urlpatterns += [
        path("tre/", tre_views.tre_result_api, name="tre_result"),
        path("tre/score/", tre_views.tre_score_api, name="tre_score"),
        path("tre/card/", tre_views.tre_card_view, name="tre_card"),
    ]

# ── Market Analyst AI endpoints (feature-flag-gated) ─────────────────────────
if getattr(settings, "ANALYST_ENABLED", True):
    from . import analyst_views

    urlpatterns += [
        path("analyst/", analyst_views.analyst_result_api, name="analyst_result"),
        path(
            "analyst/refresh/",
            analyst_views.analyst_refresh_api,
            name="analyst_refresh",
        ),
        path("analyst/card/", analyst_views.analyst_card_view, name="analyst_card"),
    ]

# ── AI Chat ───────────────────────────────────────────────────────────────────
from . import ai_chat_views

urlpatterns += [
    path("ai-chat/", ai_chat_views.ai_chat_page, name="ai_chat"),
    path("ai-chat/api/", ai_chat_views.ai_chat_api, name="ai_chat_api"),
    path("ai-chat/context/", ai_chat_views.ai_chat_context, name="ai_chat_context"),
]

# ── 0DTE War Room ─────────────────────────────────────────────────────────────
from . import zero_dte_views

urlpatterns += [
    path("0dte/", zero_dte_views.zero_dte_page, name="zero_dte"),
    path("0dte/api/", zero_dte_views.zero_dte_api, name="zero_dte_api"),
]

# ── Live AI Shadow (advisory-only; views self-gate on the flag) ───────────────
from . import live_shadow_views

urlpatterns += [
    path("live-ai/panel/", live_shadow_views.live_ai_panel, name="live_ai_panel"),
    path("live-ai/panel/<str:index>/", live_shadow_views.live_ai_panel, name="live_ai_panel_index"),
    path("live-ai/api/", live_shadow_views.live_ai_api, name="live_ai_api"),
    path("live-ai/trigger/", live_shadow_views.live_ai_trigger, name="live_ai_trigger"),
]

# ── CE–PE Meeting Point (research / display only) ────────────────────────────
from . import meet_point_views  # noqa: E402

urlpatterns += [
    path("meet-point/", meet_point_views.meet_point_page, name="meet_point"),
    path("api/meet-point/", meet_point_views.meet_point_api, name="meet_point_api"),
]
