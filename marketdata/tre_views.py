"""
Trade Readiness Engine — API views.

GET /marketdata/tre/                 JSON — full TRE result
GET /marketdata/tre/score/           JSON — score + category + drivers only
GET /marketdata/tre/card/            HTML — embeddable dashboard card
"""

from __future__ import annotations

import logging

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render

logger = logging.getLogger(__name__)
_VALID_INDICES = {"NIFTY", "BANKNIFTY", "SENSEX"}


def _index(request: HttpRequest) -> str:
    return (request.GET.get("index") or "NIFTY").upper()


def _tre(index: str) -> dict:
    from .tre_engine import get_tre_result

    return get_tre_result(index)


# ── Full result ──────────────────────────────────────────────────────────────


def tre_result_api(request: HttpRequest) -> JsonResponse:
    idx = _index(request)
    if idx not in _VALID_INDICES:
        return JsonResponse({"error": f"Unknown index: {idx}"}, status=400)
    return JsonResponse({"status": "ok", "data": _tre(idx)})


# ── Score summary ────────────────────────────────────────────────────────────


def tre_score_api(request: HttpRequest) -> JsonResponse:
    idx = _index(request)
    if idx not in _VALID_INDICES:
        return JsonResponse({"error": f"Unknown index: {idx}"}, status=400)
    r = _tre(idx)
    return JsonResponse(
        {
            "status": "ok",
            "index": idx,
            "score": r["score"],
            "category": r["category"],
            "category_color": r["category_color"],
            "direction": r["direction"],
            "risk_level": r["risk_level"],
            "explanation": r["explanation"],
            "entry_zone": r.get("entry_zone"),
            "invalidation_price": r.get("invalidation_price"),
            "drivers": r.get("drivers", [])[:7],
        }
    )


# ── Dashboard card (HTML) ────────────────────────────────────────────────────


def tre_card_view(request: HttpRequest) -> HttpResponse:
    idx = _index(request)
    if idx not in _VALID_INDICES:
        idx = "NIFTY"
    r = _tre(idx)

    _risk_colors = {
        "Low": ("#22c55e", "rgba(34,197,94,.12)"),
        "Moderate": ("#eab308", "rgba(234,179,8,.12)"),
        "High": ("#f97316", "rgba(249,115,22,.12)"),
        "Extreme": ("#ef4444", "rgba(239,68,68,.12)"),
    }
    risk_fg, risk_bg = _risk_colors.get(
        r["risk_level"], ("#6366F1", "rgba(99,102,241,.12)")
    )

    _dir_colors = {
        "BULLISH": "#22c55e",
        "BEARISH": "#ef4444",
        "RANGE": "#6366F1",
    }
    dir_color = _dir_colors.get(r["direction"], "#6366F1")

    ctx = {
        "r": r,
        "index": idx,
        "risk_fg": risk_fg,
        "risk_bg": risk_bg,
        "dir_color": dir_color,
    }
    return render(request, "marketdata/tre_card.html", ctx)
