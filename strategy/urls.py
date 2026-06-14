from django.urls import path
from . import views

app_name = "strategy"

urlpatterns = [
    path("",                           views.strategy_list,           name="list"),
    path("create/",                    views.strategy_create,         name="create"),
    path("<int:pk>/",                  views.strategy_detail,         name="detail"),
    path("<int:pk>/status/",           views.strategy_update_status,  name="update_status"),
    path("<int:pk>/backtest/",         views.strategy_run_backtest,   name="run_backtest"),
    path("<int:pk>/clone/",            views.strategy_clone_template, name="clone"),
    path("webhooks/",                  views.webhook_list,            name="webhooks"),
    path("webhooks/create/",           views.webhook_create,          name="webhook_create"),
    path("webhook/<str:token>/",       views.tradingview_webhook,     name="tradingview_webhook"),
    path("portfolio/",                 views.portfolio_dashboard,     name="portfolio"),
    path("kill-switch/",               views.kill_switch,             name="kill_switch"),
    # ── Pre-Built Algos ──────────────────────────────────────────────────────
    path("algos/",                     views.algo_list,               name="algo_list"),
    path("algos/portfolio/",           views.algo_portfolio,          name="algo_portfolio"),
    path("algos/<slug:slug>/",         views.algo_detail,             name="algo_detail"),
    path("algos/<slug:slug>/deploy/",  views.algo_deploy,             name="algo_deploy"),
    path("algos/<slug:slug>/stop/",    views.algo_stop,               name="algo_stop"),
]
