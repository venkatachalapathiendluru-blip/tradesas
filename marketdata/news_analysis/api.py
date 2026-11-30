"""Authenticated read-only shadow news API; refresh explicitly runs isolated analysis."""

from collections import defaultdict

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from marketdata.news_analysis.config import SCORING_VERSION


def _comparison_stats():
    from marketdata.models import NewsAnalysisComparison

    rows = list(NewsAnalysisComparison.objects.all().order_by("-created_at")[:2000])
    total = len(rows)
    old_to_new = {
        "BULLISH": "BULLISH", "POSITIVE": "BULLISH",
        "BEARISH": "BEARISH", "NEGATIVE": "BEARISH",
        "NEUTRAL": "NEUTRAL",
    }
    tone_counts = {"compared": 0, "matches": 0, "disagreements": 0, "unavailable": 0}
    for row in rows:
        old = old_to_new.get(row.legacy_sentiment.upper())
        new = row.shadow_article_tone
        if not old or new == "UNKNOWN":
            tone_counts["unavailable"] += 1
        else:
            tone_counts["compared"] += 1
            tone_counts["matches" if old == new else "disagreements"] += 1
    return {
        "comparison_rows_sampled": total,
        "article_tone": tone_counts,
        "legacy_high_impact_vs_importance": {
            "status": "NOT_COMPARABLE_WITHOUT_CALIBRATED_IMPORTANCE",
            "matches": None,
            "disagreements": None,
        },
        "legacy_option_verdict_vs_shadow_support": {
            "status": "NOT_COMPARABLE_UNTIL_LEGACY_VERDICT_IS_CAPTURED_WITH_ANALYSIS",
            "matches": None,
            "disagreements": None,
        },
        "interpretation": "DIFFERENCES_ARE_OBSERVATIONS_NOT_ERRORS",
        "label_data": "LABEL_DATA_REQUIRED",
    }


def _shadow_run_payload(run):
    return {
        "processed": run["processed"],
        "failed": run["failed"],
        "deduplicated": run["deduplicated"],
    }


def _ingest_for_refresh():
    """Explicit refresh path: fetch the live bundle and run shadow ingestion.

    Isolated on purpose — this is the ONLY place in this module that writes.
    It is never called by a plain read.
    """
    from marketdata.news_engine import get_news_intelligence
    from marketdata.news_analysis.ingestion import ingest_news_bundle

    bundle = get_news_intelligence(force=True)
    metrics = ingest_news_bundle(bundle)
    return {
        "processed": metrics["articles_accepted"],
        "failed": metrics["shadow_failures"],
        "deduplicated": metrics["articles_deduplicated"],
    }


@login_required
@require_GET
def news_analysis_v2_api(request):
    """Read-only shadow analysis view.

    A GET WITHOUT `refresh=1` performs NO writes: it does not fetch RSS, does
    not ingest, and does not create or update any NewsAnalysis/NewsEvent row.
    Writing happens only on the explicit `refresh=1` request.
    """
    from marketdata.models import NewsAnalysis, NewsEventArticle

    run = {"processed": 0, "failed": 0, "deduplicated": 0}
    try:
        if request.GET.get("refresh") == "1":
            run = _ingest_for_refresh()

        analyses = list(
            NewsAnalysis.objects.select_related("article", "event")
            .prefetch_related("index_impacts")
            .order_by("-created_at")[:200]
        )
        latest_by_event = {}
        for analysis in analyses:
            latest_by_event.setdefault(analysis.event_id, analysis)
        grouped = defaultdict(lambda: {"bullish": [], "bearish": [], "uncertain": []})
        event_rows = []
        for analysis in latest_by_event.values():
            index_rows = {}
            for row in analysis.index_impacts.all():
                value = {
                    "relevance": row.relevance,
                    "direction": row.direction,
                    "impact": row.impact,
                    "status": row.status,
                    "evidence": row.evidence,
                    "transmission_mechanisms": row.transmission_mechanisms,
                    "option_support": row.option_support or analysis.option_support,
                    "confidence_level": analysis.confidence_level,
                    "confidence_basis": analysis.confidence_basis,
                    "market_reaction": analysis.market_reaction,
                }
                index_rows[row.index] = value
                driver = {
                    "event_id": str(analysis.event_id),
                    "headline": analysis.event.canonical_title,
                    "category": analysis.event.event_category,
                    "article_tone": analysis.article_tone,
                    "importance_status": analysis.importance_status,
                    "importance_components": analysis.importance_components,
                    "freshness": analysis.freshness_status,
                    "novelty": analysis.novelty,
                    "source_class": analysis.source_class,
                }
                bucket = "bullish" if row.direction == "BULLISH" else "bearish" if row.direction == "BEARISH" else "uncertain"
                if row.relevance in {"DIRECT", "INDIRECT_CANDIDATE"}:
                    grouped[row.index][bucket].append(driver)
            event_rows.append({
                "event_id": str(analysis.event_id),
                "article_id": analysis.article_id,
                "headline": analysis.article.title,
                "source": analysis.article.source,
                "url": analysis.article.url,
                "published_at": analysis.article.published_at.isoformat() if analysis.article.published_at else None,
                "created_at": analysis.created_at.isoformat(),
                "event_type": analysis.event.event_category,
                "event_candidates": analysis.event.metadata.get("event_candidates", []),
                "article_tone": analysis.article_tone,
                "tone_basis": analysis.tone_basis,
                "importance": analysis.importance,
                "importance_status": analysis.importance_status,
                "importance_components": analysis.importance_components,
                "sectors": analysis.sector_impacts,
                "indices": index_rows,
                "freshness": analysis.freshness_status,
                "freshness_age_seconds": analysis.freshness_age_seconds,
                "novelty": analysis.novelty,
                "confidence_level": analysis.confidence_level,
                "confidence_basis": analysis.confidence_basis,
                "market_reaction": analysis.market_reaction,
                "option_support": analysis.option_support,
                "analysis_method": analysis.analysis_method,
                "failure_code": analysis.failure_code,
                "scoring_version": analysis.scoring_version,
                "config_version": analysis.config_version,
            })
        index_summary = {}
        for index in ("NIFTY", "SENSEX", "BANKNIFTY"):
            drivers = grouped[index]
            index_summary[index] = {
                "aggregate_direction": "UNKNOWN",
                "status": "CONFLICTING_DRIVERS" if drivers["bullish"] and drivers["bearish"] else "SHADOW_UNCALIBRATED",
                "bullish_drivers": drivers["bullish"],
                "bearish_drivers": drivers["bearish"],
                "uncertain_drivers": drivers["uncertain"],
            }
        return JsonResponse({
            "as_of": timezone.now().isoformat(),
            "status": "SHADOW",
            "notice": "SHADOW — NOT USED FOR TRADING",
            "scoring_version": SCORING_VERSION,
            "run": _shadow_run_payload(run),
            "read_only": request.GET.get("refresh") != "1",
            "indices": index_summary,
            "events": event_rows,
            "comparison_statistics": _comparison_stats(),
            "historical_validation": {
                "status": "NOT_VALIDATED",
                "label_data": "LABEL_DATA_REQUIRED",
                "metrics": {
                    "event_classification_accuracy": None,
                    "index_relevance_accuracy": None,
                    "directional_accuracy": None,
                    "freshness_correctness": None,
                    "duplicate_clustering_precision": None,
                    "confidence_calibration": None,
                    "option_support_usefulness": None,
                },
            },
        })
    except Exception:
        return JsonResponse({
            "as_of": timezone.now().isoformat(),
            "status": "UNAVAILABLE",
            "notice": "SHADOW — NOT USED FOR TRADING",
            "scoring_version": SCORING_VERSION,
            "run": run,
            "events": [],
            "error": "SHADOW_ANALYSIS_UNAVAILABLE",
        }, status=503)
