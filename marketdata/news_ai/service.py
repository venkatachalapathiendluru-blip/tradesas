"""News AI Intelligence — service layer.

Reads a stored English article (``NewsFlowItem.title`` + ``.excerpt``), asks the
NVIDIA model for a short plain-language briefing in a controlled shape, and
persists it on ``NewsAIBriefing``.

BOUNDARY — this module is INFORMATIONAL ONLY.  It has no reference to signals,
AutoTrade, broker adapters, order placement, SmartAlert, copy trading or market
scoring.  Its only writes are the ``NewsAIBriefing`` rows.  A wrong or hostile
model answer therefore cannot create a TradeSignal or an order; the worst case
is a wrong sentence of prose on the News page.

Flow:  article stored -> background task -> NVIDIA -> briefing row -> News page.
Nothing here runs on the HTTP request path.
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from marketdata.models import NewsAIBriefing, NewsFlowItem
from marketdata.news_ai import config, prompts, schemas
from marketdata.news_ai.provider import NewsAIUnavailable, generate, is_enabled

logger = logging.getLogger(__name__)


# ── Read helpers ──────────────────────────────────────────────────────────────

def attach_briefings(articles: list, lang: str = "en") -> list:
    """Attach stored AI data to the News page article dicts.

    Pure read: no provider call, no write. Articles without a briefing get
    ``ai = {"status": "PENDING"}`` (or ``UNAVAILABLE`` when the layer is off)
    so the template can render the right state.
    """
    code = config.normalise_language(lang)
    keys = []
    for a in articles or []:
        key = a.get("key")
        if not key:
            from marketdata.news_flow import article_key

            key = article_key(a)
            a["key"] = key
        keys.append(key)
    if not keys:
        return articles

    rows = {
        b.item.key: b
        for b in NewsAIBriefing.objects.filter(
            item__key__in=set(keys)
        ).select_related("item")
    }
    enabled = is_enabled()
    for a in articles:
        briefing = rows.get(a.get("key"))
        a["ai"] = _ui_payload(briefing, code) if briefing else (
            {"status": "PENDING"} if enabled else {"status": "UNAVAILABLE"}
        )
    return articles


def _ui_payload(briefing, lang: str) -> dict:
    """User-safe projection of a briefing. No model name, no error detail."""
    if briefing is None:
        return {"status": "PENDING"}
    status = briefing.status
    localized = lang != "en" and briefing.has_language(lang)
    payload = {
        "status": status,
        "category": briefing.category,
        "market_relevance": briefing.market_relevance,
        "market_impact": briefing.market_impact,
        "confidence": briefing.confidence,
        "affected_assets": briefing.affected_assets or [],
        "summary": briefing.summary_for(lang),
        "why_it_matters": briefing.why_it_matters,
        "analyzed_at": briefing.analyzed_at,
        "prompt_version": briefing.prompt_version,
        "is_localized": localized,
        "localized_language": lang if localized else "",
    }
    if status == NewsAIBriefing.STATUS_COMPLETED and not payload["summary"]:
        payload["status"] = "PENDING"
    return payload


# ── Write path (background only) ──────────────────────────────────────────────

def _get_or_create(item: NewsFlowItem) -> NewsAIBriefing:
    briefing, created = NewsAIBriefing.objects.get_or_create(item=item)
    return briefing


def _mark_failure(item: NewsFlowItem, error: str) -> str:
    """Record a bounded, redacted failure and park after MAX_ATTEMPTS."""
    briefing = _get_or_create(item)
    briefing.attempts = (briefing.attempts or 0) + 1
    briefing.last_error = (error or "unknown")[:200]
    briefing.status = (
        NewsAIBriefing.STATUS_SKIPPED
        if briefing.attempts >= config.MAX_ATTEMPTS
        else NewsAIBriefing.STATUS_FAILED
    )
    briefing.save(update_fields=["attempts", "last_error", "status", "updated_at"])
    return briefing.status


def analyze_item(item: NewsFlowItem, *, force: bool = False) -> str:
    """Analyse one stored article. Returns the resulting briefing status.

    Idempotent: an already-completed briefing for the current prompt version is
    returned untouched, so an article is never sent to the model twice.
    """
    if not is_enabled():
        return NewsAIBriefing.STATUS_SKIPPED

    briefing = _get_or_create(item)
    if (
        not force
        and briefing.status == NewsAIBriefing.STATUS_COMPLETED
        and briefing.summary_en
        and briefing.prompt_version == config.NEWS_AI_PROMPT_VERSION
    ):
        return briefing.status
    if briefing.attempts >= config.MAX_ATTEMPTS and not force:
        return NewsAIBriefing.STATUS_SKIPPED

    try:
        text, provider_name, model_name = generate(
            prompts.SYSTEM_PROMPT,
            prompts.build_article_prompt(item.title, item.excerpt, item.source),
            max_tokens=int(getattr(settings, "NEWS_AI_MAX_TOKENS", 1500)),
        )
    except NewsAIUnavailable as exc:
        status = _mark_failure(item, str(exc))
        logger.info("news_ai: provider unavailable for item %s (%s)", item.pk, status)
        return status
    except Exception as exc:  # never let an unexpected error escape the task
        status = _mark_failure(item, type(exc).__name__)
        logger.warning("news_ai: unexpected provider error (%s)", type(exc).__name__)
        return status

    try:
        clean = schemas.parse_briefing(text)
    except schemas.ModelOutputError as exc:
        status = _mark_failure(item, str(exc)[:200])
        logger.info("news_ai: unusable model output (%s)", exc)
        return status

    briefing.status = NewsAIBriefing.STATUS_COMPLETED
    briefing.summary_en = clean["summary_en"]
    briefing.why_it_matters = clean["why_it_matters"]
    briefing.category = clean["category"]
    briefing.market_relevance = clean["market_relevance"]
    briefing.market_impact = clean["market_impact"]
    briefing.confidence = clean["confidence"]
    briefing.affected_assets = clean["affected_assets"]
    briefing.provider = (provider_name or "")[:40]
    briefing.model_name = (model_name or "")[:120]
    briefing.prompt_version = config.NEWS_AI_PROMPT_VERSION
    briefing.analyzed_at = timezone.now()
    briefing.last_error = ""
    briefing.save(
        update_fields=[
            "status", "summary_en", "why_it_matters", "category",
            "market_relevance", "market_impact", "confidence", "affected_assets",
            "provider", "model_name", "prompt_version", "analyzed_at",
            "last_error", "updated_at",
        ]
    )
    return briefing.status


def _queued_filter():
    """Articles this background pass is allowed to work on.

    Expressed entirely from fields and constants that already exist.
    ``status``, ``attempts`` and ``prompt_version`` are exactly what
    ``_mark_failure`` and ``analyze_item`` already maintain, so a retryable
    failure (``FAILED`` with attempts below the cap) is already
    distinguishable from an exhausted one (``SKIPPED``, parked once attempts
    reach ``MAX_ATTEMPTS``) — no schema change is needed.

    * no briefing row ............................. never analysed
    * PENDING / FAILED, attempts < MAX_ATTEMPTS ... bounded retry
    * COMPLETED at a stale prompt version ........ reanalysis after a bump
    * COMPLETED at the current prompt version ..... done, never re-queued
    * SKIPPED (attempts >= MAX_ATTEMPTS) .......... permanently parked
    """
    max_attempts = config.MAX_ATTEMPTS
    retryable = Q(
        ai_briefing__status__in=[
            NewsAIBriefing.STATUS_PENDING,
            NewsAIBriefing.STATUS_FAILED,
        ],
        ai_briefing__attempts__lt=max_attempts,
    )
    stale_prompt = (
        Q(
            ai_briefing__status=NewsAIBriefing.STATUS_COMPLETED,
            ai_briefing__attempts__lt=max_attempts,
        )
        & ~Q(ai_briefing__prompt_version=config.NEWS_AI_PROMPT_VERSION)
    )
    return Q(ai_briefing__isnull=True) | retryable | stale_prompt


def pending_items(limit: int, lookback_h: int = config.DEFAULT_LOOKBACK_H):
    """Stored articles awaiting analysis, newest/highest-impact first.

    Covers never-analysed articles, bounded retries of PENDING/FAILED rows and
    prompt-version reanalysis of COMPLETED rows. Parked (SKIPPED) rows and rows
    already completed at the current prompt version are excluded, so repeated
    passes over the same feed never repeat completed inference.
    """
    from datetime import timedelta

    since = timezone.now() - timedelta(hours=lookback_h)
    return list(
        NewsFlowItem.objects.filter(first_seen__gte=since)
        .filter(_queued_filter())
        .order_by("-impact", "-first_seen")[:limit]
    )


# ── Cross-worker claim (bounded, fail-closed) ─────────────────────────────────
# select_for_update() cannot serialise Celery workers on SQLite, and holding a
# row lock across a ~45s provider call would serialise the whole queue. So
# ownership is marked with a Redis SET-NX (cache.add) — the same primitive the
# execution gates already use. Fail-closed: when the claim cannot be taken the
# item is simply left for the next pass, so a cache outage can only delay
# analysis, never duplicate it.

_CLAIM_NAMESPACE = "news-ai:claim"


def _claim_timeout_s() -> int:
    """Claim lifetime, derived from the configured provider timeout.

    Reuses NEWS_AI_TIMEOUT rather than introducing a new timing constant. The
    claim only has to outlive one provider call; its expiry is what lets a
    worker that dies mid-analysis release the item for the next pass.
    """
    from django.conf import settings

    try:
        return max(60, int(getattr(settings, "NEWS_AI_TIMEOUT", 45)) * 4)
    except (TypeError, ValueError):
        return 180


def _claim_key(item: NewsFlowItem) -> str:
    return f"{_CLAIM_NAMESPACE}:{item.pk}:{config.NEWS_AI_PROMPT_VERSION}"


def _claim(item: NewsFlowItem) -> bool:
    """Take exclusive ownership of *item* for this pass. False = not ours.

    Fails closed on a real conflict (``False`` = another worker holds it) and
    open only when the cache itself is unreachable — this layer is advisory, so
    a duplicated model call costs a little, whereas refusing to work would
    silently disable the feature.
    """
    try:
        taken = cache.add(_claim_key(item), "CLAIMED", timeout=_claim_timeout_s())
    except Exception as exc:
        logger.info("news_ai: claim unavailable for item %s (%s)", item.pk, type(exc).__name__)
        return True
    if taken is None:  # django-redis returns None when IGNORE_EXCEPTIONS hides an error
        return True
    return bool(taken)


def _release(item: NewsFlowItem) -> None:
    """Drop the claim so the next pass can pick the item up immediately.

    The claim only has to cover the in-flight window; the TTL exists purely to
    recover from a worker that dies mid-analysis.
    """
    try:
        cache.delete(_claim_key(item))
    except Exception:
        pass


def _safe_analyze(item: NewsFlowItem):
    """``analyze_item`` that can never raise — one bad row never stops a pass."""
    try:
        return analyze_item(item)
    except Exception as exc:  # belt and braces: never let an error escape the task
        logger.warning("news_ai: analysis raised for item %s (%s)", item.pk, type(exc).__name__)
        return None


def analyse_pending(limit: int = None, lookback_h: int = config.DEFAULT_LOOKBACK_H) -> dict:
    """Analyse up to *limit* stored articles. Returns counters, never raises."""
    from django.conf import settings

    out = {"pending": 0, "completed": 0, "failed": 0, "skipped": 0}
    if not is_enabled():
        return out
    try:
        limit = int(limit or getattr(settings, "NEWS_AI_BATCH_SIZE", 6))
    except (TypeError, ValueError):
        limit = 6

    try:
        items = pending_items(limit, lookback_h)
    except Exception as exc:
        logger.warning("news_ai: pending query failed (%s)", type(exc).__name__)
        return out
    out["pending"] = len(items)

    for item in items:
        if not _claim(item):
            # Another worker owns this item in this pass; it stays queued.
            continue
        try:
            status = _safe_analyze(item)
        finally:
            _release(item)
        if status is None:
            continue
        if status == NewsAIBriefing.STATUS_COMPLETED:
            out["completed"] += 1
        elif status == NewsAIBriefing.STATUS_SKIPPED:
            out["skipped"] += 1
        else:
            out["failed"] += 1
    return out


# ── Localisation (lazy, cached per language) ─────────────────────────────────

def localize_summary(briefing_id: int, lang: str) -> bool:
    """Translate an existing briefing into *lang* and cache it. No-op if present.

    Called from a background task only. Returns True when a new translation was
    stored.
    """
    code = config.normalise_language(lang)
    if code == "en" or not is_enabled():
        return False
    try:
        briefing = NewsAIBriefing.objects.select_related("item").get(pk=briefing_id)
    except NewsAIBriefing.DoesNotExist:
        return False
    if briefing.status != NewsAIBriefing.STATUS_COMPLETED or not briefing.summary_en:
        return False
    if briefing.has_language(code):
        return False

    try:
        text, _, _ = generate(
            prompts.LOCALIZE_SYSTEM_PROMPT,
            prompts.build_localize_prompt(briefing.summary_en, config.LANGUAGES[code]),
            max_tokens=400,
        )
    except NewsAIUnavailable as exc:
        logger.info("news_ai: localisation unavailable (%s)", str(exc)[:80])
        return False
    except Exception as exc:
        logger.warning("news_ai: localisation raised (%s)", type(exc).__name__)
        return False

    translated = " ".join(text.split())[: config.SUMMARY_MAX_CHARS].strip()
    if not translated:
        return False
    localized = dict(briefing.localized or {})
    localized[code] = translated
    try:
        with transaction.atomic():
            NewsAIBriefing.objects.filter(pk=briefing.pk).update(localized=localized)
    except IntegrityError:
        return False
    return True


def queue_localizations(briefings, lang: str) -> int:
    """Dispatch background localisation jobs for briefs missing *lang*.

    Fired from the News page so a language switch never blocks on the provider.
    Safe to call repeatedly — already-cached languages are skipped.
    """
    code = config.normalise_language(lang)
    if code == "en" or not is_enabled():
        return 0
    queued = 0
    for briefing in briefings or []:
        if briefing.has_language(code):
            continue
        try:
            from marketdata.tasks import localize_news_ai

            localize_news_ai.delay(briefing.pk, code)
            queued += 1
        except Exception as exc:  # broker down must not break the page
            logger.info("news_ai: localisation dispatch failed (%s)", type(exc).__name__)
    return queued
