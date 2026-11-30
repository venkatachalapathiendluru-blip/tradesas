# sniper/urls.py
from django.urls import path
from . import views

app_name = "sniper"

urlpatterns = [
    # === MAIN DASHBOARD ===
    path("dashboard/", views.sniper_dashboard, name="sniper_dashboard"),
    # === INDEX-SPECIFIC DASHBOARDS ===
    path(
        "dashboard/nifty/",
        views.sniper_dashboard,
        {"index": "NIFTY"},
        name="sniper_nifty",
    ),
    path(
        "dashboard/sensex/",
        views.sniper_dashboard,
        {"index": "SENSEX"},
        name="sniper_sensex",
    ),
    # === JSON API ===
    path("api/", views.sniper_api, name="sniper_api"),
    # === INTRADAY SNIPER (first 5-minute candle strategy) ===
    path("intraday/", views.sniper_intraday_card, name="intraday_card"),
    path("intraday/api/", views.sniper_intraday_api, name="intraday_api"),
]
