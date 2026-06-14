from django.urls import path
from django.views.generic import RedirectView
from . import views, api_views

app_name = "autotrade"

urlpatterns = [
    # ── Existing pages ──────────────────────────────────────────────────────
    path("",                     RedirectView.as_view(url="/autotrade/portfolio/", permanent=False), name="dashboard"),
    path("dashboard/",           views.dashboard,        name="autotrade_dashboard"),
    path("settings/",            views.settings_view,    name="settings"),
    path("toggle/",              views.toggle_autotrade, name="toggle"),
    path("exit/<int:trade_id>/", views.manual_exit,      name="exit"),
    path("api/trades/",          views.api_trades,       name="api_trades"),
    path("upstox/connect/",      views.connect_upstox,    name="connect_upstox"),
    path("upstox/callback/",     views.upstox_callback,   name="upstox_callback"),
    path("upstox/disconnect/",   views.disconnect_upstox, name="disconnect_upstox"),

    # ── Portfolio pages ─────────────────────────────────────────────────────
    path("portfolio/",                views.portfolio_page,   name="portfolio"),
    path("portfolio/deploy/",         views.deploy_strategy,  name="deploy_strategy"),
    path("strategy/<int:dep_id>/",    views.strategy_detail,  name="strategy_detail"),

    # ── Pre-Built Algo Marketplace ──────────────────────────────────────────
    path("pre-built/",                      views.prebuilt_overview,   name="prebuilt_overview"),
    path("pre-built/individual/",           views.prebuilt_individual, name="prebuilt_individual"),
    path("pre-built/bundled/",              views.prebuilt_bundled,    name="prebuilt_bundled"),
    path("pre-built/<slug:slug>/",          views.prebuilt_detail,     name="prebuilt_detail"),
    path("pre-built/<slug:slug>/deploy/",   views.prebuilt_deploy,     name="prebuilt_deploy"),

    # ── My Algos ────────────────────────────────────────────────────────────
    path("my-algos/",               views.my_algos,          name="my_algos"),

    # ── Strategy Builder ────────────────────────────────────────────────────
    path("strategy-builder/",       views.strategy_builder,  name="strategy_builder"),

    # ── Account ─────────────────────────────────────────────────────────────
    path("my-account/",             views.my_account,        name="my_account"),
    path("my-account/update/",      views.account_update,    name="account_update"),

    # ── Support ─────────────────────────────────────────────────────────────
    path("contact/",                views.contact_us,        name="contact_us"),
    path("faq/",                    views.faq,               name="faq"),

    # ── Mode toggle ─────────────────────────────────────────────────────────
    path("api/mode/",                 api_views.set_trading_mode,   name="api_mode"),

    # ── Portfolio summary ───────────────────────────────────────────────────
    path("api/portfolio-summary/",    api_views.portfolio_summary,  name="api_portfolio_summary"),

    # ── Deployments ─────────────────────────────────────────────────────────
    path("api/deployments/",                          api_views.deployment_list,       name="api_deployments"),
    path("api/deployments/<int:dep_id>/pause/",       api_views.deployment_pause,      name="api_dep_pause"),
    path("api/deployments/<int:dep_id>/resume/",      api_views.deployment_resume,     name="api_dep_resume"),
    path("api/deployments/<int:dep_id>/stop/",        api_views.deployment_stop,       name="api_dep_stop"),
    path("api/deployments/<int:dep_id>/squareoff/",   api_views.deployment_squareoff,  name="api_dep_squareoff"),

    # ── Master controls ─────────────────────────────────────────────────────
    path("api/squareoff-all/",        api_views.squareoff_all,      name="api_squareoff_all"),
    path("api/pause-all/",            api_views.pause_all,          name="api_pause_all"),
    path("api/stop-all/",             api_views.stop_all,           name="api_stop_all"),

    # ── Position popup ──────────────────────────────────────────────────────
    path("api/positions/<int:dep_id>/", api_views.position_popup,   name="api_positions"),

    # ── Strategy analytics + transactions ───────────────────────────────────
    path("api/strategy/<int:dep_id>/analytics/",    api_views.strategy_analytics,  name="api_analytics"),
    path("api/strategy/<int:dep_id>/transactions/", api_views.transaction_history, name="api_transactions"),

    # ── P&L Calendar ────────────────────────────────────────────────────────
    path("api/pnl-calendar/",         api_views.pnl_calendar,       name="api_pnl_calendar"),

    # ── Broker ──────────────────────────────────────────────────────────────
    path("api/broker-status/",        api_views.broker_status,      name="api_broker_status"),
    path("api/broker-refresh-margin/", api_views.refresh_margin,    name="api_refresh_margin"),

    # ── Order history + trade detail ────────────────────────────────────────
    path("api/order-history/",          api_views.order_history,    name="api_order_history"),
    path("api/trade/<int:trade_id>/detail/", api_views.trade_detail, name="api_trade_detail"),
    path("api/deployment/<int:dep_id>/restart/", api_views.deployment_restart, name="api_dep_restart"),
]
