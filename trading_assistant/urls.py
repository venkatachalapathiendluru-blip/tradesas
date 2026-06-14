from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
import importlib.util

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("accounts.urls", namespace="accounts")),
    path("", include("dashboard.urls")),
    path("marketdata/", include("marketdata.urls")),
    path("option-reversals/", include("option_reversal.urls")),
    path("option_chain/", include("optionchain.urls")),
    path("sniper/", include("sniper.urls", namespace="sniper")),

    # Trade Plans → redirect to Daily Setup (superseded)
    path("market-intelligence/trade-plans/", RedirectView.as_view(url="/marketdata/daily-setup/", permanent=False)),
    path("market-intelligence/pattern-insights/", RedirectView.as_view(url="/marketdata/daily-setup/", permanent=False)),
    path("market-intelligence/daily-insights/", RedirectView.as_view(url="/marketdata/daily-setup/", permanent=False)),
    path("market-intelligence/daily-patterns/", RedirectView.as_view(url="/marketdata/daily-setup/", permanent=False)),

    # AutoTrade — automated order execution
    path("autotrade/", include("autotrade.urls", namespace="autotrade")),

    # Strategy Builder + Portfolio + Webhooks
    path("strategy/", include("strategy.urls", namespace="strategy")),

    # Smart Money & Trap Detection → merged into Daily Setup
    path("traps/", RedirectView.as_view(url="/marketdata/daily-setup/", permanent=False)),
]

if importlib.util.find_spec("rest_framework") is not None:
    urlpatterns.append(path("api/", include("marketdata.api_urls")))
