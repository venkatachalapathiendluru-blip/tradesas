from django.urls import path
from . import views

urlpatterns = [
    # =============================
    # 📊 PRIMARY INDEX DASHBOARDS
    # =============================

    # Default route → redirect to daily setup
    path("", views.nifty_list, name="record_list"),

    # Index-specific daily market data (legacy — now redirect)
    path("nifty/", views.nifty_list, name="nifty_list"),
    path("sensex/", views.sensex_list, name="sensex_list"),

    # Session history (global sidebar version)
    path("history/", views.history_view, name="history_view"),

    # Accordion data (hourly, m30, etc.)
    path("accordion/<int:rec_id>/<str:interval>/", views.accordion_view, name="accordion_view"),

    # Summary popup (multi-language)
    path("summary_api", views.summary_api, name="summary_api"),

    path("news/", views.news_page, name="news_page"),
    path("news/update/", views.update_news, name="update_news"),
    path("set_language/", views.set_language, name="set_language"),
    # Market Monitor (live overview)
    path("monitor/", views.market_monitor, name="market_monitor"),
    path("api/monitor/", views.market_monitor_api, name="market_monitor_api"),

    # Latest snapshot check (for auto-refresh)
    path("latest-snapshot-time/", views.latest_snapshot_time, name="latest_snapshot_time"),

    # Live trading updates (today's data only)
    path("api/today-data/", views.today_data_api, name="today_data_api"),
    path("api/live-quotes/", views.live_quotes_api, name="live_quotes_api"),

    # =============================
    # 📊 OPTION BUYER SAFETY SYSTEM
    # =============================
    path("safety/", views.safety_dashboard, name="safety_dashboard"),

    # =============================
    # 📊 HISTORICAL DATA API (React page)
    # =============================
    path("api/historical/", views.historical_data_api, name="historical_data_api"),

    # =============================
    # 📊 PATTERN DETECTION APIS
    # =============================
    path("api/scan-patterns/", views.scan_patterns_api, name="scan_patterns_api"),
    path("api/pattern/<int:pattern_id>/details/", views.pattern_details_api, name="pattern_details_api"),
    path("api/pattern-search/", views.pattern_search_api, name="pattern_search_api"),

    # =============================
    # 📊 PATTERN DETECTION PAGE
    # =============================
    path("patterns/", views.pattern_detection_page, name="pattern_detection"),

    # =============================
    # 📊 UNIFIED DAILY SETUP (single F&O command page)
    # =============================
    path("daily-setup/", views.unified_daily_setup, name="daily_trade_setup"),
    path("signal-history/", views.signal_history, name="signal_history"),
    path("signal-history/reset/", views.signal_history_reset, name="signal_history_reset"),
    path("terminal/", views.unified_daily_setup, name="terminal"),
    path("api/live-setup/", views.live_setup_api, name="live_setup_api"),
    path("api/realtime/", views.realtime_api, name="realtime_api"),
    path("fetch-daily-data/", views.fetch_daily_data_api, name="fetch_daily_data_api"),
    path("force-generate-signal/", views.force_generate_signal_api, name="force_generate_signal_api"),
    path("revalidate-entry/", views.revalidate_entry_api, name="revalidate_entry_api"),

    # Sync all indices at once
    path("sync-all/", views.sync_all_view, name="sync_all"),
    # Background sync status poll
    path("sync-status/", views.sync_status_view, name="sync_status"),
    # Bulk historical backfill (15-year)
    path("bulk-backfill/", views.bulk_backfill_view, name="bulk_backfill"),
    path("backfill-status/", views.backfill_status_view, name="backfill_status"),

    # ── Trade Alert System ──────────────────────────────────────────
    path("alerts/", views.alerts_dashboard, name="alerts_dashboard"),
    path("api/generate-alert/", views.generate_alert_api, name="generate_alert_api"),
    path("api/alerts/status/", views.alerts_status_api, name="alerts_status_api"),
    path("api/alerts/<int:alert_id>/close/", views.close_alert_api, name="close_alert_api"),

    # ── Trade Decision Engine → redirect to unified page ───────────
    path("decision/", views.unified_daily_setup, name="trade_decision"),

    # ── Market Insights (charting + technicals) ─────────────────────
    path("insights/", views.market_insights, name="market_insights"),
    path("api/insights-data/<str:symbol>/", views.insights_data, name="insights_data"),
    path("api/predict/<str:symbol>/", views.predict_signal, name="predict_signal"),

    # ── Chart data for Lightweight Charts (terminal) ────────────────
    path("api/chart-data/", views.chart_data_api, name="chart_data_api"),

    # ── Signal Chart — candlestick chart with CE/PE arrows ──────────
    path("signal-chart/", views.signal_chart_view, name="signal_chart"),
    path("api/signal-chart/", views.signal_chart_api, name="signal_chart_api"),

    # ── Night Holding Plan ───────────────────────────────────────────
    path("night-plan/", views.night_plan_view, name="night_plan"),
    path("api/night-plan/", views.night_plan_api, name="night_plan_api"),

    # ── Backtest System ──────────────────────────────────────────────
    path("backtest/",              views.backtest_view,       name="backtest"),
    path("api/backtest/run/",      views.backtest_run_api,    name="backtest_run_api"),
    path("api/backtest/status/",   views.backtest_status_api, name="backtest_status_api"),
    path("api/backtest/bhav/",     views.backtest_bhav_api,   name="backtest_bhav_api"),

    # ── Upstox OAuth ─────────────────────────────────────────────────
    path("upstox/auth/",       views.upstox_auth,     name="upstox_auth"),
    path("upstox/callback/",   views.upstox_callback, name="upstox_callback"),
    path("upstox/status/",     views.upstox_status,   name="upstox_status"),

    # ── Trading Discipline ───────────────────────────────────────────
    path("discipline/", views.discipline_page, name="discipline"),

    # ── Stop Hunt Radar (embedded in Daily Setup) ───────────────────
    path("stop-hunt/", views.stop_hunt_redirect, name="stop_hunt"),
    path("api/stop-hunt/", views.stop_hunt_api, name="stop_hunt_api"),

    # ── Research & Signal Analytics Dashboard ────────────────────────
    path("research/", views.research_dashboard, name="research_dashboard"),
    path("api/research/run-backtest/", views.research_run_backtest_api, name="research_run_backtest"),
    path("api/research/reports/", views.research_reports_api, name="research_reports_api"),

]
