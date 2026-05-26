from django.urls import path
from . import views

urlpatterns = [
    # =============================
    # 📊 PRIMARY INDEX DASHBOARDS
    # =============================

    # Default route → NIFTY Dashboard
    path("", views.nifty_list, name="record_list"),

    # Index-specific daily market data
    path("nifty/", views.nifty_list, name="nifty_list"),
    path("sensex/", views.sensex_list, name="sensex_list"),
    path("banknifty/", views.banknifty_list, name="banknifty_list"),

    # Accordion data (hourly, m30, etc.)
    path("accordion/<int:rec_id>/<str:interval>/", views.accordion_view, name="accordion_view"),

    # Summary popup (multi-language)
    path("summary_api", views.summary_api, name="summary_api"),

    path("live-nifty/", views.live_nifty_data, name="live_nifty_data"),
    path("news/", views.news_page, name="news_page"),
    path("news/update/", views.update_news, name="update_news"),
    path("set_language/", views.set_language, name="set_language"),
    path("ticker/", views.live_ticker, name="live_ticker"),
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
    # 📊 DAILY TRADE SETUP (F&O Command Centre)
    # =============================
    path("daily-setup/", views.daily_trade_setup, name="daily_trade_setup"),
    path("terminal/", views.daily_trade_setup, name="terminal"),
    path("api/live-setup/", views.live_setup_api, name="live_setup_api"),
    path("api/realtime/", views.realtime_api, name="realtime_api"),

    # Sync all indices at once
    path("sync-all/", views.sync_all_view, name="sync_all"),
    # Background sync status poll
    path("sync-status/", views.sync_status_view, name="sync_status"),

    # ── Trade Alert System ──────────────────────────────────────────
    path("alerts/", views.alerts_dashboard, name="alerts_dashboard"),
    path("api/generate-alert/", views.generate_alert_api, name="generate_alert_api"),
    path("api/alerts/status/", views.alerts_status_api, name="alerts_status_api"),
    path("api/alerts/<int:alert_id>/close/", views.close_alert_api, name="close_alert_api"),

    # ── Trade Decision Engine ───────────────────────────────────────
    path("decision/", views.trade_decision, name="trade_decision"),

    # ── Market Insights (charting + technicals) ─────────────────────
    path("insights/", views.market_insights, name="market_insights"),
    path("api/insights-data/<str:symbol>/", views.insights_data, name="insights_data"),
    path("api/predict/<str:symbol>/", views.predict_signal, name="predict_signal"),

    # ── Claude AI Analysis ──────────────────────────────────────────
    path("api/claude-analysis/", views.claude_analysis_api, name="claude_analysis_api"),

    # ── Chart data for Lightweight Charts (terminal) ────────────────
    path("api/chart-data/", views.chart_data_api, name="chart_data_api"),

    # ── Night Holding Plan ───────────────────────────────────────────
    path("night-plan/", views.night_plan_view, name="night_plan"),
    path("api/night-plan/", views.night_plan_api, name="night_plan_api"),

    # ── Backtest System ──────────────────────────────────────────────
    path("backtest/",              views.backtest_view,       name="backtest"),
    path("api/backtest/run/",      views.backtest_run_api,    name="backtest_run_api"),
    path("api/backtest/status/",   views.backtest_status_api, name="backtest_status_api"),
    path("api/backtest/bhav/",     views.backtest_bhav_api,   name="backtest_bhav_api"),
]
