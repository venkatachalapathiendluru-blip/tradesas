from django.urls import path
from . import views

app_name = "autotrade"

urlpatterns = [
    path("",                   views.dashboard,        name="dashboard"),
    path("settings/",          views.settings_view,    name="settings"),
    path("toggle/",            views.toggle_autotrade, name="toggle"),
    path("exit/<int:trade_id>/", views.manual_exit,    name="exit"),
    path("api/trades/",        views.api_trades,       name="api_trades"),
    # Upstox OAuth per-user
    path("upstox/connect/",    views.connect_upstox,   name="connect_upstox"),
    path("upstox/callback/",   views.upstox_callback,  name="upstox_callback"),
    path("upstox/disconnect/", views.disconnect_upstox, name="disconnect_upstox"),
]
