"""Read-only API for the News AI Intelligence layer.

Exposes user-safe fields only: no model name, no provider error text, no
prompt, no credentials.  A GET never triggers inference and never writes —
localisation is dispatched as a background job, and analysis is dispatched by
the ingestion Celery task.
"""
from __future__ import annotations

import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from marketdata.news_ai import config
from marketdata.news_ai.service import queue_localizations

logger = logging.getLogger(__name__)

DISCLAIMER = "AI news explanation is informational only — it is not a trading signal."


def _briefing_payload(briefing, lang: str) -> dict:
    return {
        "ai_summary": briefing.summary_for(lang),
        "ai_category": briefing.category,
        "ai_market_relevance": briefing.market_relevance,
        "ai_market_impact": briefing.market_impact,
        "ai_affected_assets": briefing.affected_assets or [],
        "ai_why_it_matters": briefing.why_it_matters,
        "ai_confidence": briefing.confidence,
        "ai_status": briefing.status,
        "ai_language": lang if briefing.has_language(lang) else "en",
        "ai_prompt_version": briefing.prompt_version,
        "ai_analyzed_at": briefing.analyzed_at.isoformat() if briefing.analyzed_at else None,
    }


@login_required
@require_GET
def news_ai_api(request):
    """GET /marketdata/api/news-ai/ — stored AI briefings, newest first.

    Query params:
      lang   : en | te | ta | hi | kn | ml (default en)
      limit  : 1..50 (default 20)
    """
    lang = config.normalise_language(request.GET.get("lang", "en"))
    try:
        limit = max(1, min(int(request.GET.get("limit", 20)), 50))
    except (TypeError, ValueError):
        limit = 20

    from marketdata.models import NewsAIBriefing

    try:
        rows = list(
            NewsAIBriefing.objects.select_related("item")
            .order_by("-created_at")[:limit]
        )
    except Exception:
        # Exception text is never returned — it can disclose internal details.
        logger.exception("news_ai_api failed")
        return JsonResponse(
            {
                "ok": False,
                "notice": DISCLAIMER,
                "error": "News AI analysis is temporarily unavailable. Please retry.",
            },
            status=503,
        )

    # Localisation is a background job: never block the response on the model.
    try:
        queue_localizations(rows, lang)
    except Exception:
        logger.info("news_ai: localisation dispatch skipped")

    return JsonResponse(
        {
            "ok": True,
            "notice": DISCLAIMER,
            "as_of": timezone.now().isoformat(),
            "language": lang,
            "prompt_version": config.NEWS_AI_PROMPT_VERSION,
            "count": len(rows),
            "articles": [
                {
                    "key": r.item.key,
                    "title": r.item.title,
                    "source": r.item.source,
                    "url": r.item.url,
                    "published_at": r.item.published_at.isoformat()
                    if r.item.published_at
                    else None,
                    **_briefing_payload(r, lang),
                }
                for r in rows
            ],
        }
    )
