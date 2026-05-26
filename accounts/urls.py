from django.urls import path
from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_page, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("auth/google/", views.google_auth, name="google_auth"),
    path("signals/", views.signal_feed, name="signals"),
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
]
