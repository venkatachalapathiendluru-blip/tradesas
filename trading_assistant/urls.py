from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
import importlib.util
from trading_assistant.views import health_check, tasks_health

urlpatterns = [
    path("health/", health_check, name="health_check"),
    path("health/tasks/", tasks_health, name="tasks_health"),
    path("admin/", admin.site.urls),
    path("", include("accounts.urls", namespace="accounts")),
    path("", include("dashboard.urls")),
    path("marketdata/", include("marketdata.urls")),
    path("reversal-signals/", include("option_reversal.urls")),
    path("option-chain/", include("optionchain.urls")),
    # Legacy redirects
    path("option-reversals/", RedirectView.as_view(url="/reversal-signals/", permanent=True)),
    path("option_chain/", RedirectView.as_view(url="/option-chain/", permanent=True)),
    path("sniper/", include("sniper.urls", namespace="sniper")),
    # Legacy market-intelligence routes → redirect to daily-setup
    path(
        "market-intelligence/trade-plans/",
        RedirectView.as_view(url="/marketdata/daily-setup/", permanent=True),
    ),
    path(
        "market-intelligence/pattern-insights/",
        RedirectView.as_view(url="/marketdata/daily-setup/", permanent=True),
    ),
    path(
        "market-intelligence/daily-insights/",
        RedirectView.as_view(url="/marketdata/daily-setup/", permanent=True),
    ),
    path(
        "market-intelligence/daily-patterns/",
        RedirectView.as_view(url="/marketdata/daily-setup/", permanent=True),
    ),
    # AutoTrade — automated order execution
    path("autotrade/", include("autotrade.urls", namespace="autotrade")),
    # Strategy Builder + Portfolio + Webhooks
    path("strategy/", include("strategy.urls", namespace="strategy")),
    # Smart Money & Trap Detection — dedicated SMC cockpit
    path("traps/", include("traps.urls", namespace="traps")),
    # Copy Trading
    path("copy-trading/", include("copytrade.urls", namespace="copytrade")),
    # CAI — Continuous AI Improvement platform
    path("cai/", include("cai.urls", namespace="cai")),
    path("jarvis/", include("jarvis.urls", namespace="jarvis")),
    # Public API v1 (token-authenticated)
    path("api/v1/", include("publicapi.urls")),
]

if importlib.util.find_spec("rest_framework") is not None:
    urlpatterns.append(path("api/", include("marketdata.api_urls")))
