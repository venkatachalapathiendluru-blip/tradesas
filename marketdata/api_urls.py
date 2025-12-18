# marketdata/api_urls.py
"""
URL Configuration for Safety System API
"""

from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .api_views import (
    ATRViewSet,
    VIXViewSet,
    OIViewSet,
    IVViewSet,
    MarketStructureViewSet,
    SafetyEngineViewSet,
    SafetyDashboardAPI
)

# Create router
router = DefaultRouter()
router.register(r'atr', ATRViewSet, basename='atr')
router.register(r'vix', VIXViewSet, basename='vix')
router.register(r'oi', OIViewSet, basename='oi')
router.register(r'iv', IVViewSet, basename='iv')
router.register(r'structure', MarketStructureViewSet, basename='structure')
router.register(r'safety-engine', SafetyEngineViewSet, basename='safety-engine')

urlpatterns = [
    # Router URLs
    path('', include(router.urls)),

    # Consolidated dashboard API
    path('safety-dashboard/', SafetyDashboardAPI.as_view(), name='safety-dashboard'),
]

"""
API Endpoints Available:

1. ATR Endpoints:
   GET  /api/atr/                    - List all ATR data
   GET  /api/atr/{id}/               - Get specific ATR
   GET  /api/atr/latest/             - Get latest ATR
   GET  /api/atr/history/            - Get ATR history
   Query params: ?index=NIFTY&interval=1d&days=30

2. VIX Endpoints:
   GET  /api/vix/                    - List all VIX data
   GET  /api/vix/{id}/               - Get specific VIX
   GET  /api/vix/latest/             - Get latest VIX
   GET  /api/vix/history/            - Get VIX history
   Query params: ?days=30

3. Open Interest Endpoints:
   GET  /api/oi/                     - List all OI data
   GET  /api/oi/{id}/                - Get specific OI
   GET  /api/oi/latest/              - Get latest OI
   GET  /api/oi/history/             - Get OI history
   Query params: ?index=NIFTY&hours=24

4. Implied Volatility Endpoints:
   GET  /api/iv/                     - List all IV data
   GET  /api/iv/{id}/                - Get specific IV
   GET  /api/iv/latest/              - Get latest IV
   GET  /api/iv/history/             - Get IV history
   Query params: ?index=NIFTY&hours=24

5. Market Structure Endpoints:
   GET  /api/structure/              - List all structure data
   GET  /api/structure/{id}/         - Get specific structure
   GET  /api/structure/latest/       - Get latest structure
   Query params: ?index=NIFTY&interval=5m

6. Safety Engine Endpoints:
   GET  /api/safety-engine/          - List all safety scores
   GET  /api/safety-engine/{id}/     - Get specific score
   GET  /api/safety-engine/latest/   - Get latest score (full details)
   GET  /api/safety-engine/summary/  - Get summary (lightweight)
   POST /api/safety-engine/update/   - Trigger update
   Query params: ?index=NIFTY

7. Consolidated Dashboard:
   GET  /api/safety-dashboard/       - Get all indicators at once
   Query params: ?index=NIFTY

Example Usage:
-------------
# Get latest safety score
curl http://localhost:8000/api/safety-engine/latest/?index=NIFTY

# Get dashboard data
curl http://localhost:8000/api/safety-dashboard/?index=NIFTY

# Trigger update
curl -X POST http://localhost:8000/api/safety-engine/update/ \
     -H "Content-Type: application/json" \
     -d '{"index": "NIFTY"}'

# Get ATR history
curl http://localhost:8000/api/atr/history/?index=NIFTY&days=7
"""
