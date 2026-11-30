from django.urls import path
from django.views.generic import RedirectView
from . import views
from . import api_views as accounts_api
from . import legal_views

app_name = "accounts"

urlpatterns = [
    path("public/signals/", views.public_signals_preview, name="public_signals"),
    path("public/market/", views.public_market_snapshot, name="public_market"),
    path("login/", views.login_page, name="login"),
    path("register/", views.register_page, name="register"),
    path("logout/", views.logout_view, name="logout"),
    path("auth/google/", views.google_auth, name="google_auth"),
    path("auth/google/login/", views.google_login_redirect, name="google_login"),
    path("auth/google/callback/", views.google_login_callback, name="google_callback"),
    path(
        "auth/google/callback",
        views.google_login_callback,
        name="google_callback_noslash",
    ),
    path("signal-log/", views.signals_page, name="signals"),
    path("signals/", RedirectView.as_view(url="/signal-log/", permanent=True)),
    path("pricing/", views.pricing, name="pricing"),
    # Legal & contact (public) — required before taking paid subscriptions
    path("terms/", legal_views.legal_page, {"slug": "terms"}, name="legal_terms"),
    path("privacy/", legal_views.legal_page, {"slug": "privacy"}, name="legal_privacy"),
    path("refund/", legal_views.legal_page, {"slug": "refund"}, name="legal_refund"),
    path("risk-disclosure/", legal_views.legal_page, {"slug": "risk-disclosure"}, name="legal_risk"),
    path("contact/", legal_views.legal_page, {"slug": "contact"}, name="legal_contact"),
    path("guide/", views.user_guide, name="guide"),
    path("profile/", views.profile, name="profile"),
    path("telegram/link/", views.telegram_link, name="telegram_link"),
    path("telegram/unlink/", views.telegram_unlink, name="telegram_unlink"),
    path("webhooks/", views.webhooks_page, name="webhooks"),
    path("webhooks/save/", views.webhook_save, name="webhook_save"),
    path("webhooks/<int:wh_id>/delete/", views.webhook_delete, name="webhook_delete"),
    path("webhooks/<int:wh_id>/test/", views.webhook_test, name="webhook_test"),
    path("payment/subscribe/", views.razorpay_subscribe, name="razorpay_subscribe"),
    path("payment/verify/", views.razorpay_verify, name="razorpay_verify"),
    path("payment/webhook/", views.razorpay_webhook, name="razorpay_webhook"),
    path("dashboard/", views.main_dashboard, name="dashboard"),
    path("api/live-ltp/", views.live_ltp_api, name="live_ltp"),
    path("api/groww-chain/", views.groww_chain_api, name="groww_chain"),
    path("backtest/", RedirectView.as_view(url="/marketdata/strategy-lab/", permanent=True), name="backtest"),
    path("api/backtest/", views.backtest_api, name="backtest_api"),
    path("performance/", RedirectView.as_view(url="/autotrade/pnl-book/", permanent=True), name="performance"),
    path("strategy-builder/", RedirectView.as_view(url="/autotrade/algo-forge/", permanent=True), name="strategy_builder"),
    path("api/signal-count/", views.signal_count_api, name="signal_count"),
    path("api/risk-agree/", views.risk_agree_api, name="risk_agree"),
    path("api/start-trial/", views.start_trial_api, name="start_trial"),
    path("api/set-preference/", views.set_index_preference, name="set_preference"),
    path("api/send-otp/", views.send_otp_api, name="send_otp"),
    path("api/verify-otp/", views.verify_otp_api, name="verify_otp"),
    path("onboarding/", views.onboarding, name="onboarding"),
    # Token-based auth
    path("auth/token/", views.token_login, name="token_login"),
    path("api/token/regenerate/", views.regenerate_token, name="regenerate_token"),
    # Password reset
    path("forgot-password/", views.forgot_password, name="forgot_password"),
    path(
        "reset-password/<str:uidb64>/<str:token>/",
        views.reset_password,
        name="reset_password",
    ),
    # PIN-based quick login
    path("auth/pin/", views.pin_login, name="pin_login"),
    path("api/pin/update/", views.update_login_pin, name="update_login_pin"),
    # API key management (DRF)
    path("api/tokens/", accounts_api.list_api_tokens, name="api_list_tokens"),
    path(
        "api/tokens/regenerate/",
        accounts_api.regenerate_api_token,
        name="api_regenerate",
    ),
    path("api/tokens/toggle/", accounts_api.toggle_api_token, name="api_toggle"),
    # Account deletion (data-retention policy D1)
    path("api/delete-account/", accounts_api.delete_account, name="delete_account"),
    # Trade Journal
    path("journal/", views.journal_list, name="journal"),
    path("journal/create/", views.journal_create, name="journal_create"),
    path("journal/<int:entry_id>/delete/", views.journal_delete, name="journal_delete"),
    # Events Calendar
    path("events/", views.events_calendar, name="events_calendar"),
    path("api/events/", views.api_events, name="api_events"),
    # Admin Panel
    path("admin-panel/users/", views.admin_users, name="admin_users"),
    path(
        "admin-panel/users/action/",
        views.admin_user_action,
        name="admin_user_action",
    ),
    path("admin-panel/revenue/", views.admin_revenue, name="admin_revenue"),
    path("admin-panel/pnl/", views.admin_pnl, name="admin_pnl"),
    path("admin-panel/sharing/", views.admin_sharing, name="admin_sharing"),
    # Referral System
    path("referral/", views.referral_dashboard, name="referral_dashboard"),
    path("referral/validate/<str:code>/", views.referral_code_validate, name="referral_code_validate"),
    # Coupon / promo codes
    path("coupon/validate/", views.coupon_validate, name="coupon_validate"),
]
