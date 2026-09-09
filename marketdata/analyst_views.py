"""
Market Analyst AI — API views.

GET  /marketdata/analyst/            JSON — full analysis
POST /marketdata/analyst/refresh/    JSON — force refresh (bypasses cache)
GET  /marketdata/analyst/card/       HTML — dashboard card
"""

from __future__ import annotations

import logging

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required
from django_ratelimit.decorators import ratelimit

logger = logging.getLogger(__name__)
_VALID = {"NIFTY", "BANKNIFTY", "SENSEX"}


def _idx(request: HttpRequest) -> str:
    return (request.GET.get("index") or "NIFTY").upper()


def _get(index: str, force: bool = False) -> dict:
    from .market_analyst_engine import get_analyst_result

    return get_analyst_result(index, force_refresh=force)


# ── Full result ──────────────────────────────────────────────────────────────


def analyst_result_api(request: HttpRequest) -> JsonResponse:
    idx = _idx(request)
    if idx not in _VALID:
        return JsonResponse({"error": f"Unknown index: {idx}"}, status=400)
    return JsonResponse({"status": "ok", "data": _get(idx)})


# ── Force refresh ─────────────────────────────────────────────────────────────


@csrf_exempt
@require_POST
@ratelimit(key="user_or_ip", rate="60/h", method="POST", block=True)
@login_required
def analyst_refresh_api(request: HttpRequest) -> JsonResponse:
    """Force a (paid LLM) analyst recompute — requires auth + throttled."""
    idx = _idx(request)
    if idx not in _VALID:
        return JsonResponse({"error": f"Unknown index: {idx}"}, status=400)
    result = _get(idx, force=True)
    return JsonResponse(
        {
            "status": "ok",
            "generated_at": result.get("generated_at"),
            "used_llm": result.get("used_llm"),
            "confidence": result.get("confidence"),
        }
    )


# ── Dashboard card (HTML) ─────────────────────────────────────────────────────


def analyst_card_view(request: HttpRequest) -> HttpResponse:
    idx = _idx(request)
    if idx not in _VALID:
        idx = "NIFTY"
    r = _get(idx)

    _dir_color = {
        "BULLISH": "#22c55e",
        "BEARISH": "#ef4444",
        "RANGE": "#6366F1",
    }
    _conf_color = {
        "High": ("#22c55e", "rgba(34,197,94,.12)"),
        "Moderate": ("#eab308", "rgba(234,179,8,.12)"),
        "Low": ("#64748b", "rgba(100,116,139,.12)"),
    }
    _risk_color = {
        "Low": "#22c55e",
        "Moderate": "#eab308",
        "High": "#f97316",
        "Extreme": "#ef4444",
    }
    _cat_color = {
        "High Conviction": "#22c55e",
        "Strong": "#4ade80",
        "Moderate": "#eab308",
        "Watch": "#f97316",
        "Avoid": "#ef4444",
    }

    conf = r.get("confidence", "Low")
    conf_fg, conf_bg = _conf_color.get(conf, ("#64748b", "rgba(100,116,139,.12)"))

    ctx = {
        "r": r,
        "index": idx,
        "dir_color": _dir_color.get(r.get("direction", "RANGE"), "#6366F1"),
        "conf_fg": conf_fg,
        "conf_bg": conf_bg,
        "risk_color": _risk_color.get(r.get("risk_level", "High"), "#f97316"),
        "cat_color": _cat_color.get(r.get("tre_category", "Watch"), "#f97316"),
    }
    return render(request, "marketdata/analyst_card.html", ctx)
