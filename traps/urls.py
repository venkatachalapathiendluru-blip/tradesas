from django.urls import path
from . import views

app_name = "traps"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("api/flow/", views.api_flow, name="api_flow"),
    path("api/signals/", views.api_signals, name="api_signals"),
    path("api/run/", views.api_run_now, name="api_run"),
    path("api/cvd/", views.api_cvd, name="api_cvd"),
    path("api/signal/", views.api_trading_signal, name="api_signal"),
    path("api/vpie/", views.api_vpie, name="api_vpie"),
    path("api/mse/", views.api_mse, name="api_mse"),
    path("api/footprint/", views.api_footprint, name="api_footprint"),
]
