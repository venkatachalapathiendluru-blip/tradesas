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
    # Phase 7: new endpoints
    path("scanner/", views.api_scanner, name="api_scanner"),
    path("futures/positions/", views.api_futures_positions, name="api_futures_positions"),
    path("risk/", views.api_risk_summary, name="api_risk_summary"),
    path("keys/", views.api_key_info, name="api_key_info"),
]
