from django.urls import path
from . import views

urlpatterns = [
    path("", views.api_docs, name="api_docs"),
    path("signals/", views.api_signals, name="api_signals"),
    path("market/snapshot/", views.api_market_snapshot, name="api_market_snapshot"),
    path("option-chain/", views.api_option_chain, name="api_option_chain"),
    path("backtest/", views.api_backtest, name="api_backtest"),
    path("events/", views.api_events, name="api_events"),
    # Token management (session-authenticated)
    path("token/", views.api_token_info, name="api_token_info"),
]
