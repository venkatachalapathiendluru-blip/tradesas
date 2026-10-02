"""
marketdata.live_shadow_views — read-only UI/API for the Live AI Shadow.

Feature-flag gated (LIVE_AI_SHADOW_ENABLED).  Purely advisory display of
``LiveAIObservation`` rows + a manual-analysis trigger for the operator.
Nothing here reads secrets or mutates trading state.
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render

from marketdata.live_ai_shadow import is_enabled, latest_observations, process_event

logger = logging.getLogger(__name__)


def _flag() -> bool:
    return is_enabled()


def live_ai_panel(request, index="NIFTY"):
    """Render the Live AI Shadow panel fragment for the War Room / Terminal."""
    if not _flag():
        return JsonResponse({"error": "disabled"}, status=404)
    observations = latest_observations(index=index, limit=10)
    return render(
        request,
        "marketdata/partials/live_ai_panel.html",
        {"observations": observations, "panel_index": index.upper(), "live_ai_enabled": True},
    )


def live_ai_api(request):
    """JSON feed of the latest shadow observations (read-only)."""
    index = (request.GET.get("index") or "NIFTY").upper()
    if not _flag():
        return JsonResponse({"enabled": False, "observations": []}, status=404)
    return JsonResponse(
        {"enabled": True, "index": index, "observations": latest_observations(index, limit=16)}
    )


def live_ai_trigger(request):
    """Operator-only manual shadow analysis trigger (advisory; async-safe).

    Shipped ONLY as the integration hook the CAI panel needs — the scheduled
    scan is the primary driver; this simply reuses the same isolated path.
    """
    if not _flag():
        return JsonResponse({"enabled": False, "message": "live AI shadow disabled"})
    if not request.method == "POST":
        return JsonResponse({"error": "POST only"}, status=405)
    index = (request.GET.get("index") or "NIFTY").upper()
    event_type = (request.POST.get("event_type") or "SIGNAL_VALIDITY").upper()
    from marketdata.events import make_event_id
    from django.utils import timezone

    ev = {
        "event_id": make_event_id(index, event_type, timezone.now(), manual="1"),
        "event_type": event_type,
        "index": index,
        "trigger": "manual",
    }
    obs = process_event(ev, force=True)
    if not obs:
        return JsonResponse({"enabled": True, "message": "skip"}, status=200)
    return JsonResponse({"enabled": True, "observation": obs})