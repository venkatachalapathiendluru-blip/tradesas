from django.contrib import admin
from django.urls import path, include

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("dashboard.urls")),
    path("marketdata/", include("marketdata.urls")),
    # path("api/accounts/", include("accounts.urls")),
    path("option-reversals/", include("option_reversal.urls")),
    path("option_chain/", include("optionchain.urls")),
    path("sniper/", include("sniper.urls", namespace="sniper")),

    # Option Buyer Safety System API
    path("api/", include("marketdata.api_urls")),

    # Near-Expiry Trade Prediction System
    path("market-intelligence/trade-plans/", include("trade_plans.urls", namespace="trade_plans")),
    
    # Pattern Insights Dashboard
    path("market-intelligence/pattern-insights/", include("trade_plans.pattern_urls", namespace="pattern_insights")),
    
    # Daily Insights
    path('market-intelligence/daily-insights/', include('trade_plans.daily_urls')),
    
    # Daily Market Patterns
    path('market-intelligence/daily-patterns/', include('trade_plans.daily_pattern_urls')),
]
