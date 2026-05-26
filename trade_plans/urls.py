# trade_plans/urls.py
"""
URL Configuration for Trade Plans
"""

from django.urls import path, include
from rest_framework.routers import DefaultRouter

from .api_views import (
    TradePlanViewSet,
    TradePlanSettingsView,
    MarketIntelligenceLatestView
)
from . import views

# Create router for API
router = DefaultRouter()
router.register(r"trade-plans", TradePlanViewSet, basename="tradeplan")

app_name = "trade_plans"

urlpatterns = [
    # Web Views
    path("", views.trade_plans_dashboard, name="dashboard"),
    path("history/", views.trade_plans_history, name="history"),
    path("settings/", views.trade_plans_settings_view, name="settings"),
    path("plan/<int:plan_id>/", views.trade_plan_detail, name="detail"),
    path("predict/", views.prediction_tracker, name="prediction_tracker"),
    
    # API endpoints
    path("api/", include(router.urls)),
    path("api/trade-plans/settings/", TradePlanSettingsView.as_view(), name="api-settings"),
    path("api/market-intelligence/latest/", MarketIntelligenceLatestView.as_view(), name="api-mie-latest"),
]

"""
API Endpoints:

1. Trade Plans:
   GET    /api/trade-plans/              - List all plans (with filters)
   POST   /api/trade-plans/              - Create new plan (admin)
   GET    /api/trade-plans/{id}/         - Get specific plan
   GET    /api/trade-plans/latest/       - Get latest pending/ready plan
   POST   /api/trade-plans/{id}/execute/ - Execute a plan
   POST   /api/trade-plans/{id}/dismiss/ - Dismiss/cancel a plan
   POST   /api/trade-plans/generate/     - Manually trigger plan generation
   GET    /api/trade-plans/stats/        - Get statistics

   Query params for list:
   - instrument: NIFTY, BANKNIFTY, SENSEX
   - status: PENDING, READY, EXECUTED, EXPIRED, CANCELLED, CLOSED
   - date_from, date_to: Date range
   - confidence: LOW, MEDIUM, HIGH

2. Settings:
   GET    /api/trade-plans/settings/     - Get current settings
   PUT    /api/trade-plans/settings/     - Update settings

3. Market Intelligence:
   GET    /api/market-intelligence/latest/ - Get MIE with latest plan
"""
