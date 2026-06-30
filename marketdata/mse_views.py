"""
Market Structure Engine — API views.

Endpoints (all under /marketdata/mse/):
  GET  mse/                    JSON — full MSE result for ?index=NIFTY
  GET  mse/scores/             JSON — just the three scores + structure type
  GET  mse/levels/             JSON — key price levels (PDH/PDL/PDC, OR, swings)
  GET  mse/card/               HTML — embeddable dashboard card
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render

logger = logging.getLogger(__name__)

_VALID_INDICES = {"NIFTY", "BANKNIFTY", "SENSEX"}


def _get_index(request: HttpRequest) -> str:
    return (request.GET.get("index") or "NIFTY").upper()


def _mse(index: str) -> dict:
    from .services.market_structure_engine import get_mse_result

    return get_mse_result(index)


# ─────────────────────────────────────────────────────────────────────────────
# Full result
# ─────────────────────────────────────────────────────────────────────────────


def mse_result_api(request: HttpRequest) -> JsonResponse:
    """GET /marketdata/mse/?index=NIFTY — full MSE JSON."""
    index = _get_index(request)
    if index not in _VALID_INDICES:
        return JsonResponse({"error": f"Unknown index: {index}"}, status=400)
    result = _mse(index)
    return JsonResponse({"status": "ok", "data": result})


# ─────────────────────────────────────────────────────────────────────────────
# Scores summary
# ─────────────────────────────────────────────────────────────────────────────


def mse_scores_api(request: HttpRequest) -> JsonResponse:
    """GET /marketdata/mse/scores/?index=NIFTY — scores + structure type only."""
    index = _get_index(request)
    if index not in _VALID_INDICES:
        return JsonResponse({"error": f"Unknown index: {index}"}, status=400)
    r = _mse(index)
    return JsonResponse(
        {
            "status": "ok",
            "index": index,
            "structure_type": r["structure_type"],
            "confidence": r["confidence"],
            "market_structure_score": r["market_structure_score"],
            "institutional_bias_score": r["institutional_bias_score"],
            "trade_readiness_score": r["trade_readiness_score"],
            "drivers": r.get("drivers", []),
        }
    )


# ─────────────────────────────────────────────────────────────────────────────
# Key price levels
# ─────────────────────────────────────────────────────────────────────────────


def mse_levels_api(request: HttpRequest) -> JsonResponse:
    """GET /marketdata/mse/levels/?index=NIFTY — key price levels JSON."""
    index = _get_index(request)
    if index not in _VALID_INDICES:
        return JsonResponse({"error": f"Unknown index: {index}"}, status=400)
    r = _mse(index)
    return JsonResponse(
        {
            "status": "ok",
            "index": index,
            "levels": {
                "prev_day_high": r.get("prev_day_high"),
                "prev_day_low": r.get("prev_day_low"),
                "prev_day_close": r.get("prev_day_close"),
                "opening_range_high": r.get("opening_range_high"),
                "opening_range_low": r.get("opening_range_low"),
                "last_swing_high": r.get("last_swing_high"),
                "last_swing_low": r.get("last_swing_low"),
                "current_price": r.get("current_price"),
                "vpie_poc": r.get("vpie", {}).get("poc"),
                "vpie_vah": r.get("vpie", {}).get("vah"),
                "vpie_val": r.get("vpie", {}).get("val"),
                "orb": r.get("orb"),
                "orbd": r.get("orbd"),
            },
        }
    )


# ─────────────────────────────────────────────────────────────────────────────
# Dashboard card (HTML)
# ─────────────────────────────────────────────────────────────────────────────


def mse_card_view(request: HttpRequest) -> HttpResponse:
    """GET /marketdata/mse/card/?index=NIFTY — embeddable HTML card."""
    index = _get_index(request)
    if index not in _VALID_INDICES:
        index = "NIFTY"
    r = _mse(index)

    # Colour mapping for structure type
    _type_color = {
        "BULLISH": ("var(--green)", "#166534"),
        "BEARISH": ("var(--red)", "#7f1d1d"),
        "REVERSAL": ("#F59E0B", "#78350f"),
        "RANGE": ("#6366F1", "#1e1b4b"),
    }
    st = r.get("structure_type", "RANGE")
    badge_fg, badge_bg = _type_color.get(st, ("#6366F1", "#1e1b4b"))

    # Colour for IBS bar
    ibs = r.get("institutional_bias_score", 50)
    if ibs >= 60:
        ibs_color = "var(--green)"
    elif ibs <= 40:
        ibs_color = "var(--red)"
    else:
        ibs_color = "#6366F1"

    ctx = {
        "r": r,
        "index": index,
        "badge_fg": badge_fg,
        "badge_bg": badge_bg,
        "ibs_color": ibs_color,
        "ibs_left": ibs >= 55,  # bias leans bullish
        "ibs_right": ibs <= 45,  # bias leans bearish
    }
    return render(request, "marketdata/mse_card.html", ctx)
