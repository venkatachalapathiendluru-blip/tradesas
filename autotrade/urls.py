from django.urls import path
from django.views.generic import RedirectView
from . import views, api_views
# Note: all URL names unchanged so {% url %} tags keep working

app_name = "autotrade"

urlpatterns = [
    # ── Existing pages ──────────────────────────────────────────────────────
    path(
        "",
        RedirectView.as_view(url="/autotrade/portfolio/", permanent=False),
        name="dashboard",
    ),
    path("dashboard/", views.dashboard, name="autotrade_dashboard"),
    path("simulator/", views.simulator_page, name="simulator"),
    path("broker-setup/", views.settings_view, name="settings"),
    path("toggle/", views.toggle_autotrade, name="toggle"),
    path("kill-switch/", views.kill_switch_view, name="kill_switch"),
    path("exit/<int:trade_id>/", views.manual_exit, name="exit"),
    path("api/trades/", views.api_trades, name="api_trades"),
    path("open-trades/", views.positions_page, name="positions"),
    path("orders/", views.orders_page, name="orders"),
    path("api/live-positions/", views.api_live_positions, name="api_live_positions"),
    path("api/position/<int:trade_id>/update-sl/", views.update_sl, name="update_sl"),
    path(
        "api/position/<int:trade_id>/update-target/",
        views.update_target,
        name="update_target",
    ),
    path(
        "api/position/<int:trade_id>/average/",
        views.average_position,
        name="average_position",
    ),
    path("upstox/connect/", views.connect_upstox, name="connect_upstox"),
    path("upstox/callback/", views.upstox_callback, name="upstox_callback"),
    path("upstox/disconnect/", views.disconnect_upstox, name="disconnect_upstox"),
    path("kite/connect/", views.connect_kite, name="connect_kite"),
    path("kite/callback/", views.kite_callback, name="kite_callback"),
    path("kite/disconnect/", views.disconnect_kite, name="disconnect_kite"),
    path("dhan/connect/", views.connect_dhan, name="connect_dhan"),
    path("dhan/disconnect/", views.disconnect_dhan, name="disconnect_dhan"),
    path("fyers/connect/", views.connect_fyers, name="connect_fyers"),
    path("fyers/callback/", views.fyers_callback, name="fyers_callback"),
    path("fyers/disconnect/", views.disconnect_fyers, name="disconnect_fyers"),
    path("angelone/connect/", views.connect_angel_one, name="connect_angel_one"),
    path("angelone/disconnect/", views.disconnect_angel_one, name="disconnect_angel_one"),
    path("icici/connect/", views.connect_icici, name="connect_icici"),
    path("icici/callback/", views.icici_callback, name="icici_callback"),
    path("icici/disconnect/", views.disconnect_icici, name="disconnect_icici"),
    path("api/broker/set/", views.set_active_broker, name="api_set_broker"),
    # ── P&L Book ────────────────────────────────────────────────────────────
    path("pnl-book/", views.portfolio_page, name="portfolio"),
    path("portfolio/deploy/", views.deploy_strategy, name="deploy_strategy"),
    path("strategy/<int:dep_id>/", views.strategy_detail, name="strategy_detail"),
    # ── Algo Vault (pre-built strategy marketplace) ─────────────────────────
    path("algo-vault/", views.prebuilt_overview, name="prebuilt_overview"),
    path("algo-vault/single/", views.prebuilt_individual, name="prebuilt_individual"),
    path("algo-vault/combo/", views.prebuilt_bundled, name="prebuilt_bundled"),
    path("algo-vault/<slug:slug>/", views.prebuilt_detail, name="prebuilt_detail"),
    path("algo-vault/<slug:slug>/deploy/", views.prebuilt_deploy, name="prebuilt_deploy"),
    # ── Active Bots (running algos) ─────────────────────────────────────────
    path("active-bots/", views.my_algos, name="my_algos"),
    # ── Algo Forge (custom strategy builder) ────────────────────────────────
    path("algo-forge/", views.strategy_builder, name="strategy_builder"),
    # ── Trader Profile ──────────────────────────────────────────────────────
    path("trader-profile/", views.my_account, name="my_account"),
    path("trader-profile/update/", views.account_update, name="account_update"),
    path("trader-profile/trading-prefs/", views.trading_prefs_update, name="trading_prefs_update"),
    path("trader-profile/daily-goal/", views.daily_goal_update, name="daily_goal_update"),
    path("trader-profile/notifications/", views.notifications_update, name="notifications_update"),
    # ── Support / Help ──────────────────────────────────────────────────────
    path("support/", views.contact_us, name="contact_us"),
    path("help/", views.faq, name="faq"),
    # ── Mode toggle ─────────────────────────────────────────────────────────
    path("api/mode/", api_views.set_trading_mode, name="api_mode"),
    # ── Portfolio summary ───────────────────────────────────────────────────
    path(
        "api/portfolio-summary/",
        api_views.portfolio_summary,
        name="api_portfolio_summary",
    ),
    # ── Deployments ─────────────────────────────────────────────────────────
    path("api/deployments/", api_views.deployment_list, name="api_deployments"),
    path(
        "api/deployments/<int:dep_id>/pause/",
        api_views.deployment_pause,
        name="api_dep_pause",
    ),
    path(
        "api/deployments/<int:dep_id>/resume/",
        api_views.deployment_resume,
        name="api_dep_resume",
    ),
    path(
        "api/deployments/<int:dep_id>/stop/",
        api_views.deployment_stop,
        name="api_dep_stop",
    ),
    path(
        "api/deployments/<int:dep_id>/squareoff/",
        api_views.deployment_squareoff,
        name="api_dep_squareoff",
    ),
    # ── Master controls ─────────────────────────────────────────────────────
    path("api/squareoff-all/", api_views.squareoff_all, name="api_squareoff_all"),
    path(
        "api/close-trade/<int:trade_id>/", api_views.close_trade, name="api_close_trade"
    ),
    path("api/pause-all/", api_views.pause_all, name="api_pause_all"),
    path("api/stop-all/", api_views.stop_all, name="api_stop_all"),
    # ── Position popup ──────────────────────────────────────────────────────
    path("api/positions/<int:dep_id>/", api_views.position_popup, name="api_positions"),
    # ── Strategy analytics + transactions ───────────────────────────────────
    path(
        "api/strategy/<int:dep_id>/analytics/",
        api_views.strategy_analytics,
        name="api_analytics",
    ),
    path(
        "api/strategy/<int:dep_id>/transactions/",
        api_views.transaction_history,
        name="api_transactions",
    ),
    # ── P&L Calendar ────────────────────────────────────────────────────────
    path("api/quick-execute/", api_views.quick_execute, name="api_quick_execute"),
    path("api/pnl-calendar/", api_views.pnl_calendar, name="api_pnl_calendar"),
    # ── Broker ──────────────────────────────────────────────────────────────
    path("api/broker-status/", api_views.broker_status, name="api_broker_status"),
    path("api/broker-account/", api_views.broker_account, name="api_broker_account"),
    path(
        "api/broker-refresh-margin/",
        api_views.refresh_margin,
        name="api_refresh_margin",
    ),
    # ── Order history + trade detail ────────────────────────────────────────
    path("api/order-history/", api_views.order_history, name="api_order_history"),
    path("api/trade-alerts/", api_views.trade_alerts, name="api_trade_alerts"),
    path(
        "api/trade/<int:trade_id>/detail/",
        api_views.trade_detail,
        name="api_trade_detail",
    ),
    path(
        "api/deployment/<int:dep_id>/restart/",
        api_views.deployment_restart,
        name="api_dep_restart",
    ),
    # ── Strategy Builder (Algo Forge) ──────────────────────────────────────
    path("api/save-strategy/", api_views.save_strategy, name="api_save_strategy"),
    # ── Gate status (for daily setup page) ─────────────────────────────────
    path("api/gate-status/", api_views.gate_status, name="api_gate_status"),
    # ── My Algos helpers ────────────────────────────────────────────────────
    path("api/pnl-summary/", api_views.pnl_summary, name="api_pnl_summary"),
    path("api/set-mode/", api_views.set_trading_mode, name="api_set_mode"),
    # ── Trading activation ───────────────────────────────────────────────────
    path("api/go-live/", api_views.go_live, name="api_go_live"),
    path("api/activate-all/", api_views.activate_all_algos, name="api_activate_all"),
    path("api/switch-virtual/", api_views.switch_to_virtual, name="api_switch_virtual"),
    path("api/manual-execute/", api_views.manual_execute_trade, name="api_manual_execute"),

    # ── Multi-Leg Strategy Builder ──────────────────────────────────────────
    path("multi-leg/", views.multi_leg_builder, name="multi_leg_builder"),
    path("api/multi-leg/create/", views.api_multi_leg_create, name="api_multi_leg_create"),
    path("api/multi-leg/<int:strategy_id>/deploy/", views.api_multi_leg_deploy, name="api_multi_leg_deploy"),
    path("api/multi-leg/<int:strategy_id>/delete/", views.api_multi_leg_delete, name="api_multi_leg_delete"),
    path("api/multi-leg/greeks/", views.api_multi_leg_greeks, name="api_multi_leg_greeks"),
    # ── Algo Leaderboard ────────────────────────────────────────────────────
    path("leaderboard/", views.algo_leaderboard, name="leaderboard"),
    # ── Fund Manager Mode ───────────────────────────────────────────────────
    path("fund-manager/", views.fund_manager_dashboard, name="fund_manager"),
    path("api/fund/execute/", views.api_fund_execute, name="api_fund_execute"),
    # ── TradingView Webhook ─────────────────────────────────────────────────
    path("api/webhook/tradingview/", api_views.tradingview_webhook, name="tradingview_webhook"),
    # ── Portfolio Greeks API ─────────────────────────────────────────────────
    path("api/portfolio-greeks/", views.api_portfolio_greeks, name="portfolio_greeks"),
    path("api/mtm-chart/", views.api_mtm_chart, name="mtm_chart"),
    # ── Trade Journal API ────────────────────────────────────────────────────
    path("journal/", views.journal_page, name="journal_page"),
    path("journal/api/", views.journal_list, name="journal_list"),
    path("journal/save/", views.journal_save, name="journal_save"),
    path("journal/<int:trade_id>/", views.journal_get, name="journal_get"),
    # ── Trade Explain API ────────────────────────────────────────────────────
    path("trade/<int:trade_id>/explain/", views.trade_explain, name="trade_explain"),
    # ── Futures Trading ─────────────────────────────────────────────────────
    path("futures/", views.futures_war_room, name="futures_war_room"),
    path("api/futures/positions/", views.api_futures_positions, name="api_futures_positions"),
    path("api/futures/close/<int:pos_id>/", views.api_futures_close, name="api_futures_close"),
    path("api/futures/deploy/", views.api_futures_deploy, name="api_futures_deploy"),
    path("api/futures/scanner-order/", views.api_scanner_futures_order, name="api_scanner_futures_order"),
    path("api/futures/instruments/", views.api_futures_instruments, name="api_futures_instruments"),
    # ── Strategy Marketplace (Phase 3) ──────────────────────────────────────
    path("futures/marketplace/", views.futures_marketplace, name="futures_marketplace"),
    path("futures/creator/", views.futures_creator_dashboard, name="futures_creator"),
    path("api/futures/publish/", views.api_futures_publish, name="api_futures_publish"),
    path("api/futures/subscribe/<int:listing_id>/", views.api_futures_subscribe, name="api_futures_subscribe"),
    path("api/futures/unsubscribe/<int:sub_id>/", views.api_futures_unsubscribe, name="api_futures_unsubscribe"),
    # ── Phase 4: PMS Audit / White-Label / Managed Algo ────────────────────
    path("pms/", views.pms_audit_trail, name="pms_audit"),
    path("white-label/", views.white_label_setup, name="white_label"),
    path("managed-algo/", views.managed_algo_dashboard, name="managed_algo"),
    # ── Phase 5: Portfolio Optimizer / ML Signal Enhancement ────────────────
    path("portfolio-optimizer/", views.portfolio_optimizer_view, name="portfolio_optimizer"),
    path("api/portfolio-optimize/", views.api_portfolio_optimize, name="api_portfolio_optimize"),
    # ── Phase 6: Risk Dashboard + Conditional Orders + Attribution ──────────
    path("risk/", views.risk_dashboard, name="risk_dashboard"),
    path("health/", views.algo_health, name="algo_health"),
    path("api/risk-summary/", views.api_risk_summary, name="api_risk_summary"),
    path("api/performance-attribution/", views.api_performance_attribution, name="api_performance_attribution"),
    # ── Phase 7: Scalp Scanner + Smart Alerts + API Key Management ──────────
    path("scanner/", views.scanner_dashboard, name="scanner"),
    path("api/scanner/", views.api_scanner_results, name="api_scanner_results"),
    path("alerts/", views.smart_alerts_dashboard, name="smart_alerts"),
    path("api-keys/", views.api_key_management, name="api_key_management"),
    # ── Strategy Guide ──────────────────────────────────────────────────────
    path("strategy-guide/", views.strategy_guide, name="strategy_guide"),
    # ── User & Admin Guide ──────────────────────────────────────────────────
    path("user-guide/", views.user_admin_guide, name="user_admin_guide"),
    # ── Legacy URL redirects (permanent) ────────────────────────────────────
    path("portfolio/",           RedirectView.as_view(url="/autotrade/pnl-book/",      permanent=True)),
    path("positions/",           RedirectView.as_view(url="/autotrade/open-trades/",   permanent=True)),
    path("settings/",            RedirectView.as_view(url="/autotrade/broker-setup/",  permanent=True)),
    path("my-account/",          RedirectView.as_view(url="/autotrade/trader-profile/",permanent=True)),
    path("my-account/update/",   RedirectView.as_view(url="/autotrade/trader-profile/update/", permanent=True)),
    path("my-algos/",            RedirectView.as_view(url="/autotrade/active-bots/",   permanent=True)),
    path("strategy-builder/",    RedirectView.as_view(url="/autotrade/algo-forge/",    permanent=True)),
    path("contact/",             RedirectView.as_view(url="/autotrade/support/",       permanent=True)),
    path("faq/",                 RedirectView.as_view(url="/autotrade/help/",          permanent=True)),
    path("pre-built/",           RedirectView.as_view(url="/autotrade/algo-vault/",    permanent=True)),
    path("pre-built/individual/",RedirectView.as_view(url="/autotrade/algo-vault/single/", permanent=True)),
    path("pre-built/bundled/",   RedirectView.as_view(url="/autotrade/algo-vault/combo/",  permanent=True)),
]
