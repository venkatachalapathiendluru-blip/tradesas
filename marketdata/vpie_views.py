"""
VPIE API views — marketdata/vpie_views.py

Endpoints:
  GET /marketdata/vpie/            Full VPIE result (JSON)
  GET /marketdata/vpie/sessions/   All session profiles (JSON)
  GET /marketdata/vpie/status/     Lightweight status check (JSON)
  GET /marketdata/vpie/card/       HTML dashboard card (embed in daily-setup)

All endpoints:
  • Are feature-flag-gated (VPIE_ENABLED)
  • Return graceful JSON on error — never expose tracebacks
  • Require login (consistent with rest of app)
  • Never touch existing views, models, or signal engine
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

INDEX_CHOICES = ("NIFTY", "BANKNIFTY", "SENSEX")


def _enabled() -> bool:
    return getattr(settings, "VPIE_ENABLED", True)


def _idx(request) -> str:
    v = request.GET.get("index", "NIFTY").upper()
    return v if v in INDEX_CHOICES else "NIFTY"


# ── JSON: full VPIE result ────────────────────────────────────────────────────


@login_required
@require_GET
def vpie_result_api(request):
    """
    Full volume profile result for a single index.
    Cached 5 s in Redis — typical response time < 2 ms.
    """
    if not _enabled():
        return JsonResponse({"state": "FEATURE_DISABLED", "has_data": False})
    try:
        from marketdata.services.volume_profile_engine import get_vpie_result

        return JsonResponse(get_vpie_result(_idx(request)))
    except Exception as exc:
        return JsonResponse({"state": "ERROR", "error": str(exc), "has_data": False})


# ── JSON: all session profiles ────────────────────────────────────────────────


@login_required
@require_GET
def vpie_sessions_api(request):
    """Day, 1h, 30m, 15m, 5m profiles for a single index in one call."""
    if not _enabled():
        return JsonResponse({"state": "FEATURE_DISABLED", "has_data": False})
    idx = _idx(request)
    try:
        from marketdata.services.volume_profile_engine import (
            _compute_day_profile,
            _compute_rolling_profile,
            SESSIONS,
            _r,
            _k_meta,
        )

        rc = _r()
        meta = rc.hgetall(_k_meta(idx)) if rc else {}

        sessions = {"day": _compute_day_profile(idx)}
        for name, window_s in SESSIONS.items():
            sessions[name] = _compute_rolling_profile(idx, window_s)

        return JsonResponse(
            {
                "index": idx,
                "sessions": sessions,
                "tick_count": int(meta.get("tick_count", 0)),
                "last_price": float(meta.get("last_price", 0)),
                "has_data": int(meta.get("tick_count", 0)) >= 5,
            }
        )
    except Exception as exc:
        return JsonResponse({"state": "ERROR", "error": str(exc), "has_data": False})


# ── JSON: lightweight status ──────────────────────────────────────────────────


@login_required
@require_GET
def vpie_status_api(request):
    """Tick count, last price, enabled flag — for health checks and monitoring."""
    if not _enabled():
        return JsonResponse({"enabled": False})
    idx = _idx(request)
    try:
        from marketdata.services.volume_profile_engine import get_status

        return JsonResponse(get_status(idx))
    except Exception as exc:
        return JsonResponse({"enabled": True, "error": str(exc)})


# ── HTML: dashboard card ──────────────────────────────────────────────────────


@login_required
@require_GET
def vpie_card_view(request):
    """
    Render the VPIE dashboard card.
    Intended for HTMX partial or <iframe> embed in the daily-setup page.
    """
    vpie_enabled = _enabled()
    idx = _idx(request)

    data: dict = {"state": "INSUFFICIENT_DATA", "has_data": False}
    if vpie_enabled:
        try:
            from marketdata.services.volume_profile_engine import get_vpie_result

            data = get_vpie_result(idx)
        except Exception:
            pass

    return render(
        request,
        "marketdata/vpie_card.html",
        {
            "vpie_enabled": vpie_enabled,
            "index": idx,
            "vpie": data,
            # Session tabs are rendered in this order. Kept here rather than
            # split() in the template because Django has no `split` filter.
            "vpie_sessions": ["5m", "15m", "30m", "day"],
            "has_data": data.get("has_data", False),
            "active_nav": "vpie",
        },
    )
