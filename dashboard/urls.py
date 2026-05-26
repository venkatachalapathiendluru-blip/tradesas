from django.urls import path
from .views import dashboard
from .trade_now_view import trade_now, trade_now_api, live_price_api, session_api

urlpatterns = [
    path("", dashboard, name="dashboard"),
    path("trade-now/", trade_now, name="trade_now"),
    path("api/trade-now/", trade_now_api, name="trade_now_api"),
    path("api/live-price/", live_price_api, name="live_price_api"),
    path("api/market-session/", session_api, name="session_api"),
]
