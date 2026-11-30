"""Shadow news ingestion service.

Feeds already-fetched/normalized legacy news items (from
`marketdata.news_engine.fetch_articles`) into the isolated shadow News
Analysis system, then persists one legacy-vs-shadow NewsAnalysisComparison
snapshot per analysis.

Guarantees:
* ONE FETCH -> EXISTING SYSTEM -> SHADOW SYSTEM. This module never fetches
  RSS itself; it consumes the same normalized article dicts the existing
  engine already produced, so no duplicate feed requests are made.
* Exact-identity dedup only (provider + canonical URL, exact URL hash,
  exact content hash, trusted provider_event_id). Title similarity is never
  used as duplicate/event evidence.
* Per-article failure isolation: an exception below is logged with article
  identity/source/stage/exception/scoring version/timestamp and swallowed, so
  a shadow failure can never break legacy ingestion or the calling task.
* Timestamp safety: `published_at`/`fetched_at`/`created_at` are never
  rewritten; a missing or naive publication time is preserved as missing
  rather than converted to "now".
"""

import logging

logger = logging.getLogger("news_analysis.shadow.ingestion")

# Evidence-based relevance levels produced by map_event_to_indices.
_EVIDENCED_RELEVANCE = {"DIRECT", "INDIRECT_CANDIDATE"}


def _sentiment_label(item):
    """Legacy article sentiment may be a string or a {"label": ...} dict."""
    sentiment = item.get("sentiment")
    if isinstance(sentiment, dict):
        return sentiment.get("label")
    return sentiment


def _build_analysis_input(item):
    """Map one normalized legacy article dict onto the shadow analysis input.

    This mirrors the field mapping used pre-ingestion so the shadow system
    always sees the same canonical RSS publication metadata. Trusted provider
    event ids (when present on the feed item) are forwarded for exact-event
    clustering — exact identity only, never title similarity.
    """
    article_input = {
        "provider": item.get("source") or "UNKNOWN",
        "source": item.get("source") or "UNKNOWN",
        "url": item.get("url") or "",
        "title": item.get("title") or "",
        "summary": item.get("summary") or "",
        "published_at": item.get("published_at"),
        "ingestion_method": "RSS",
        "legacy_categories": item.get("categories") or [],
        "legacy_sectors": item.get("sectors") or [],
    }
    if item.get("provider_event_id"):
        article_input["provider_event_id"] = item["provider_event_id"]
        article_input["trusted_provider_event_id"] = True
    return article_input


def _count_index_mappings(indices):
    """Split index slots into evidence-backed vs no-evidence counts."""
    available = unknown = 0
    for value in (indices or {}).values():
        relevance = value.get("relevance")
        if relevance in _EVIDENCED_RELEVANCE:
            available += 1
        else:
            unknown += 1
    return available, unknown


def ingest_one_article(item, legacy_mood="UNKNOWN"):
    """Analyze one normalized legacy article in the shadow system.

    Returns an outcome dict, or raises — callers must isolate per article.
    """
    from marketdata.models import NewsAnalysis
    from marketdata.news_analysis.config import SCORING_VERSION
    from marketdata.news_analysis.service import analyze_article, persist_shadow_comparison

    article_input = _build_analysis_input(item)
    stage = "analysis"
    try:
        result = analyze_article(article_input, persist=True)
    except Exception as exc:
        logger.error(
            "shadow_ingest_failure stage=%s exception=%s article_title=%r source=%r url=%r scoring_version=%s ts=%s",
            stage, type(exc).__name__, article_input.get("title"),
            article_input.get("source"), article_input.get("url"), SCORING_VERSION,
            timezone_now_iso(),
        )
        raise

    analysis_id = result.get("analysis_id")
    comparison_status = None
    comparison_created = False
    comparison_error = False
    if analysis_id:
        analysis = NewsAnalysis.objects.get(pk=analysis_id)
        # Only one initial comparator snapshot per analysis; reruns must not
        # inflate agreement/disagreement counts.
        if not analysis.comparisons.exists():
            stage = "comparison"
            try:
                comparison = persist_shadow_comparison(
                    article_id=result["article_id"],
                    event_id=result["event_id"],
                    analysis_id=analysis_id,
                    old_snapshot={
                        "sentiment": _sentiment_label(item),
                        "impact": item.get("impact"),
                        "aggregate_direction": legacy_mood,
                        "is_high_impact": bool(item.get("is_high_impact")),
                    },
                    new_result={
                        "article_tone": result["article_tone"],
                        "importance": result["importance"],
                        "indices": {key: value["direction"] for key, value in result["indices"].items()},
                        "option_support": {
                            key: result.get("option_support") for key in result["indices"].keys()
                        },
                    },
                )
                comparison_status = comparison.get("comparison_status")
                comparison_created = True
            except Exception as exc:
                # The comparator snapshot is supplementary observability data;
                # a failure here must not fail the already-persisted analysis.
                comparison_error = True
                logger.error(
                    "shadow_ingest_failure stage=%s exception=%s article_id=%s event_id=%s analysis_id=%s scoring_version=%s ts=%s",
                    stage, type(exc).__name__, result.get("article_id"),
                    result.get("event_id"), analysis_id, SCORING_VERSION, timezone_now_iso(),
                )

    available, unknown = _count_index_mappings(result.get("indices") or {})
    return {
        "article_id": result.get("article_id"),
        "event_id": result.get("event_id"),
        "analysis_id": analysis_id,
        "article_tone": result.get("article_tone"),
        "deduplicated": bool(result.get("deduplicated")),
        "novelty": result.get("novelty", "UNKNOWN"),
        "analysis_method": result.get("analysis_method", "RULES"),
        "comparison_status": comparison_status,
        "comparison_created": comparison_created,
        "comparison_error": comparison_error,
        "index_mappings_available": available,
        "index_mappings_unknown": unknown,
    }


def _empty_metrics():
    return {
        "articles_seen": 0,
        "articles_accepted": 0,
        "articles_deduplicated": 0,
        "analyses_created": 0,
        "events_created": 0,
        "events_updated": 0,
        "comparisons_created": 0,
        "comparison_status": {},
        "comparison_agreements": 0,
        "comparison_disagreements": 0,
        "comparison_unavailable": 0,
        "index_mappings_available": 0,
        "index_mappings_unknown": 0,
        "analysis_methods": {},
        "llm_fallback": 0,
        "shadow_failures": 0,
        "errors": [],
    }


def ingest_news_bundle(bundle, legacy_mood=None, *, limit=None):
    """Shadow-ingest a legacy news bundle; never raises.

    `bundle` is the dict returned by `marketdata.news_engine.get_news_intelligence`
    which already contains the normalized `articles` list produced by the
    existing single fetch. `legacy_mood` overrides the bundle aggregate label.
    `limit` bounds the number of articles processed (offline/low-power runs).
    """
    from marketdata.news_analysis.config import SCORING_VERSION

    metrics = _empty_metrics()
    articles = list((bundle or {}).get("articles") or [])
    if limit is not None:
        articles = articles[: int(limit)]
    metrics["articles_seen"] = len(articles)
    mood = legacy_mood or ((bundle or {}).get("sentiment") or {}).get("label", "UNKNOWN")

    for item in articles:
        try:
            outcome = ingest_one_article(item, mood)
        except Exception as exc:
            metrics["shadow_failures"] += 1
            metrics["errors"].append(
                f"{type(exc).__name__}:{exc}"
            )
            logger.warning(
                "shadow_ingest_failure stage=bundle exception=%s article_title=%r source=%r url=%r scoring_version=%s ts=%s",
                type(exc).__name__, item.get("title"), item.get("source"),
                item.get("url"), SCORING_VERSION, timezone_now_iso(),
            )
            continue

        metrics["articles_accepted"] += 1
        if outcome["deduplicated"]:
            metrics["articles_deduplicated"] += 1
        else:
            metrics["analyses_created"] += 1
        if outcome["novelty"] == "UPDATE_TO_EXISTING_EVENT":
            metrics["events_updated"] += 1
        elif outcome["novelty"] in {"NEW_EVENT", "UNKNOWN"}:
            metrics["events_created"] += 1
        metrics["index_mappings_available"] += outcome["index_mappings_available"]
        metrics["index_mappings_unknown"] += outcome["index_mappings_unknown"]
        method = outcome["analysis_method"]
        metrics["analysis_methods"][method] = metrics["analysis_methods"].get(method, 0) + 1
        if outcome["analysis_method"] == "RULES_FALLBACK":
            metrics["llm_fallback"] += 1
        status = outcome.get("comparison_status")
        if outcome["comparison_created"] and status:
            metrics["comparisons_created"] += 1
            metrics["comparison_status"][status] = metrics["comparison_status"].get(status, 0) + 1
            if status in {"DIRECTION_DISAGREEMENT", "IMPACT_DISAGREEMENT"}:
                metrics["comparison_disagreements"] += 1
            elif status == "AGREEMENT":
                metrics["comparison_agreements"] += 1
            else:
                metrics["comparison_unavailable"] += 1

    logger.info(
        "shadow_ingest_run seen=%s accepted=%s deduplicated=%s analyses_created=%s "
        "events_created=%s events_updated=%s comparisons_created=%s "
        "agreements=%s disagreements=%s unavailable=%s mappings_available=%s "
        "mappings_unknown=%s llm_fallback=%s failures=%s scoring_version=%s",
        metrics["articles_seen"], metrics["articles_accepted"],
        metrics["articles_deduplicated"], metrics["analyses_created"],
        metrics["events_created"], metrics["events_updated"],
        metrics["comparisons_created"], metrics["comparison_agreements"],
        metrics["comparison_disagreements"], metrics["comparison_unavailable"],
        metrics["index_mappings_available"], metrics["index_mappings_unknown"],
        metrics["llm_fallback"], metrics["shadow_failures"], SCORING_VERSION,
    )
    return metrics


def timezone_now_iso():
    from django.utils import timezone

    return timezone.now().isoformat()