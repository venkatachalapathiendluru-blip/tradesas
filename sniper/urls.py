# sniper/urls.py
from django.urls import path
from . import views

app_name = "sniper"

urlpatterns = [
    # === MAIN DASHBOARD ===
    path("dashboard/", views.sniper_dashboard, name="sniper_dashboard"),

    # === INDEX-SPECIFIC DASHBOARDS ===
    path("dashboard/nifty/", views.sniper_dashboard, {"index": "NIFTY"}, name="sniper_nifty"),
    path("dashboard/banknifty/", views.sniper_dashboard, {"index": "BANKNIFTY"}, name="sniper_banknifty"),
    path("dashboard/sensex/", views.sniper_dashboard, {"index": "SENSEX"}, name="sniper_sensex"),

    # === JSON API ===
    path("api/", views.sniper_api, name="sniper_api"),
]
