"""
Institutional Data Engine — API views.

Endpoints (all under /marketdata/ide/):
  GET ide/                  JSON — full IDE result for ?index=NIFTY
  GET ide/score/            JSON — just score + sentiment + top drivers
  GET ide/participants/     JSON — FII / DII / Client / Pro breakdown table
  GET ide/card/             HTML — embeddable dashboard card
"""

from __future__ import annotations

import logging

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render

logger = logging.getLogger(__name__)

_VALID_INDICES = {"NIFTY", "BANKNIFTY", "SENSEX"}


def _get_index(request: HttpRequest) -> str:
    return (request.GET.get("index") or "NIFTY").upper()


def _ide(index: str) -> dict:
    from .services.institutional_data_engine import get_ide_result

    return get_ide_result(index)


# ─────────────────────────────────────────────────────────────────────────────
# Full result
# ─────────────────────────────────────────────────────────────────────────────


def ide_result_api(request: HttpRequest) -> JsonResponse:
    """GET /marketdata/ide/?index=NIFTY — full IDE JSON."""
    index = _get_index(request)
    if index not in _VALID_INDICES:
        return JsonResponse({"error": f"Unknown index: {index}"}, status=400)
    return JsonResponse({"status": "ok", "data": _ide(index)})


# ─────────────────────────────────────────────────────────────────────────────
# Score summary
# ─────────────────────────────────────────────────────────────────────────────


def ide_score_api(request: HttpRequest) -> JsonResponse:
    """GET /marketdata/ide/score/?index=NIFTY — score + sentiment + top 5 drivers."""
    index = _get_index(request)
    if index not in _VALID_INDICES:
        return JsonResponse({"error": f"Unknown index: {index}"}, status=400)
    r = _ide(index)
    return JsonResponse(
        {
            "status": "ok",
            "index": index,
            "score": r["score"],
            "sentiment": r["sentiment"],
            "drivers": r.get("drivers", [])[:5],
            "pcr": r.get("pcr", {}),
            "oi_buildup": r.get("oi_buildup"),
            "oi_buildup_label": r.get("oi_buildup_label"),
            "fii_long_short_ratio": r.get("fii_long_short_ratio"),
            "data_date": r.get("data_date"),
            "has_participant_data": r.get("has_participant_data"),
        }
    )


# ─────────────────────────────────────────────────────────────────────────────
# Participant table
# ─────────────────────────────────────────────────────────────────────────────


def ide_participants_api(request: HttpRequest) -> JsonResponse:
    """GET /marketdata/ide/participants/?index=NIFTY — participant breakdown."""
    index = _get_index(request)
    if index not in _VALID_INDICES:
        return JsonResponse({"error": f"Unknown index: {index}"}, status=400)
    r = _ide(index)
    return JsonResponse(
        {
            "status": "ok",
            "index": index,
            "data_date": r.get("data_date"),
            "participants": r.get("participant_table", []),
            "has_data": r.get("has_participant_data", False),
        }
    )


# ─────────────────────────────────────────────────────────────────────────────
# Dashboard card (HTML)
# ─────────────────────────────────────────────────────────────────────────────


def ide_card_view(request: HttpRequest) -> HttpResponse:
    """GET /marketdata/ide/card/?index=NIFTY — embeddable HTML card."""
    index = _get_index(request)
    if index not in _VALID_INDICES:
        index = "NIFTY"
    r = _ide(index)

    _sentiment_color = {
        "Strong Bullish": ("var(--green)", "#14532d"),
        "Bullish": ("#4ade80", "#166534"),
        "Neutral": ("#6366F1", "#1e1b4b"),
        "Bearish": ("#f87171", "#7f1d1d"),
        "Strong Bearish": ("var(--red)", "#450a0a"),
    }
    sentiment = r.get("sentiment", "Neutral")
    badge_fg, badge_bg = _sentiment_color.get(sentiment, ("#6366F1", "#1e1b4b"))

    score = r.get("score", 50)
    if score >= 60:
        score_color = "var(--green)"
    elif score >= 40:
        score_color = "#6366F1"
    else:
        score_color = "var(--red)"

    ctx = {
        "r": r,
        "index": index,
        "badge_fg": badge_fg,
        "badge_bg": badge_bg,
        "score_color": score_color,
    }
    return render(request, "marketdata/ide_card.html", ctx)
