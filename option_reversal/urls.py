from django.urls import path
from . import views
from .signals_listing import signals_listing_view, signal_detail_api

urlpatterns = [
    path("", views.reversal_list, name="option_reversal_list"),
    path("performance/", views.signal_performance_view, name="signal_performance"),
    path("listing/", signals_listing_view, name="signals_listing"),
    path("update/", views.update_reversals, name="update_reversals"),
    path("api/ticker/", views.market_ticker_api, name="market_ticker_api"),
    path(
        "api/performance/",
        views.performance_analytics_api,
        name="performance_analytics_api",
    ),
    path(
        "api/reliability/",
        views.reliability_summary_api,
        name="reliability_summary_api",
    ),
    path(
        "api/reliability/evolution/<int:signal_id>/",
        views.reliability_evolution_api,
        name="reliability_evolution_api",
    ),
    path(
        "api/reliability/trends/",
        views.live_reliability_trends_api,
        name="live_reliability_trends_api",
    ),
    path(
        "api/signal-detail/<int:signal_id>/",
        signal_detail_api,
        name="signal_detail_api",
    ),
]
