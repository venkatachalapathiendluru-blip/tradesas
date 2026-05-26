from django.contrib import admin
from django.http import JsonResponse, FileResponse, Http404
from django.urls import path, include, re_path
from pathlib import Path
import importlib.util

_REACT_INDEX = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"

def _react_app(request, **kwargs):
    if not _REACT_INDEX.exists():
        raise Http404("React app not built — run: cd frontend && npm run build")
    return FileResponse(open(_REACT_INDEX, "rb"), content_type="text/html")

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/tunnel_url", lambda request: JsonResponse({"tunnel_url": None}, status=204)),
    path("", include("accounts.urls", namespace="accounts")),  # auth + signals + pricing
    path("", include("dashboard.urls")),
    path("marketdata/", include("marketdata.urls")),
    # path("api/accounts/", include("accounts.urls")),
    path("option-reversals/", include("option_reversal.urls")),
    path("option_chain/", include("optionchain.urls")),
    path("sniper/", include("sniper.urls", namespace="sniper")),

    # Near-Expiry Trade Prediction System
    path("market-intelligence/trade-plans/", include("trade_plans.urls", namespace="trade_plans")),
    
    # Pattern Insights Dashboard
    path("market-intelligence/pattern-insights/", include("trade_plans.pattern_urls", namespace="pattern_insights")),
    
    # Daily Insights
    path('market-intelligence/daily-insights/', include('trade_plans.daily_urls')),
    
    # Daily Market Patterns
    path('market-intelligence/daily-patterns/', include('trade_plans.daily_pattern_urls')),
]

if importlib.util.find_spec("rest_framework") is not None:
    urlpatterns.append(path("api/", include("marketdata.api_urls")))

# React SPA catch-all — must be LAST
urlpatterns += [re_path(r"^app/.*$", _react_app)]
