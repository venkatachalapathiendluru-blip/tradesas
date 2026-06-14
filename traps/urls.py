from django.urls import path
from . import views

app_name = "traps"

urlpatterns = [
    path("",          views.dashboard,   name="dashboard"),
    path("api/flow/",    views.api_flow,    name="api_flow"),
    path("api/signals/", views.api_signals, name="api_signals"),
    path("api/run/",     views.api_run_now, name="api_run"),
    path("api/cvd/",     views.api_cvd,           name="api_cvd"),
    path("api/signal/",  views.api_trading_signal, name="api_signal"),
]
