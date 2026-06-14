from django.urls import path
from . import views
from . import api_views as accounts_api

app_name = "accounts"

urlpatterns = [
    path("public/signals/", views.public_signals_preview, name="public_signals"),
    path("public/market/", views.public_market_snapshot, name="public_market"),
    path("login/", views.login_page, name="login"),
    path("register/", views.register_page, name="register"),
    path("logout/", views.logout_view, name="logout"),
    path("auth/google/", views.google_auth, name="google_auth"),
    path("signals/", views.signals_page, name="signals"),
    path("pricing/", views.pricing, name="pricing"),
    path("guide/", views.user_guide, name="guide"),
    path("profile/", views.profile, name="profile"),
    path("payment/subscribe/", views.razorpay_subscribe, name="razorpay_subscribe"),
    path("payment/verify/", views.razorpay_verify, name="razorpay_verify"),
    path("payment/webhook/", views.razorpay_webhook, name="razorpay_webhook"),
    path("dashboard/", views.main_dashboard, name="dashboard"),
    path("api/live-ltp/", views.live_ltp_api, name="live_ltp"),
    path("api/groww-chain/", views.groww_chain_api, name="groww_chain"),
    path("backtest/", views.backtest_view, name="backtest"),
    path("api/backtest/", views.backtest_api, name="backtest_api"),
    path("performance/", views.performance_analytics, name="performance"),
    path("strategy-builder/", views.strategy_builder, name="strategy_builder"),
    path("api/signal-count/", views.signal_count_api, name="signal_count"),
    # Token-based auth
    path("auth/token/", views.token_login, name="token_login"),
    path("auth/token/form/", views.token_login_form, name="token_login_form"),
    path("api/token/regenerate/", views.regenerate_token, name="regenerate_token"),
    # API key management (DRF)
    path("api/tokens/", accounts_api.list_api_tokens, name="api_list_tokens"),
    path("api/tokens/regenerate/", accounts_api.regenerate_api_token, name="api_regenerate"),
    path("api/tokens/toggle/", accounts_api.toggle_api_token, name="api_toggle"),
]
