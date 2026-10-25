"""
marketdata Celery tasks — aggregation module.

Celery's autodiscover_tasks() discovers only `tasks.py`.  Sub-modules with
non-standard names (vpie_tasks, mse_tasks, ide_tasks) are imported here so
their @shared_task decorators register against the Celery app at startup.
"""

from marketdata.vpie_tasks import (  # noqa: F401
    vpie_reset_session,
    vpie_cleanup_ticks,
)

from marketdata.secondary_signal_tasks import (  # noqa: F401
    generate_secondary_signals,
)

from marketdata.watchdog_tasks import (  # noqa: F401
    pipeline_watchdog,
)

from marketdata.big_move_watchdog import (  # noqa: F401
    big_move_watchdog,
)

from marketdata.mse_tasks import (  # noqa: F401
    mse_capture_opening_range,
    mse_warmup_cache,
)

from marketdata.ide_tasks import (  # noqa: F401
    ide_download_participant_data,
    ide_warmup_cache,
)

from marketdata.tre_tasks import (  # noqa: F401
    tre_warmup_cache,
)

from marketdata.analyst_tasks import (  # noqa: F401
    analyst_warmup_cache,
    analyst_morning_brief,
)

from marketdata.signal_context import evaluate_signal_context  # noqa: F401

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="marketdata.refresh_market_holidays", ignore_result=True)
def refresh_market_holidays():
    """Pull the official exchange holiday calendar (Upstox) every morning so
    order gates and session badges pick up newly announced holidays."""
    from marketdata.holidays import refresh

    n = refresh()
    return f"{n} F&O holidays cached" if n else "Upstox unavailable — kept previous calendar"


@shared_task(name="marketdata.price_action_shadow_scan", ignore_result=True)
def price_action_shadow_scan():
    """Record what the price-action engine would signal (no trades, no signals,
    no database writes — see marketdata/price_action_shadow.py)."""
    import datetime as _dt
    import time as _time

    from marketdata.price_action_shadow import IST, run_scan

    now = _dt.datetime.now(IST)
    if now.minute % 5 == 0 and now.second < 8:
        _time.sleep(8 - now.second)         # let the closing 1-minute candle finalise
    return f"{run_scan()} shadow setups recorded"


@shared_task(name="marketdata.price_action_shadow_resolve", ignore_result=True)
def price_action_shadow_resolve():
    """Score recorded shadow setups against the real 1-minute candles."""
    from marketdata.price_action_shadow import resolve_pending

    return f"{resolve_pending()} shadow setups resolved"


@shared_task(name="marketdata.sync_vix_closes")
def sync_vix_closes():
    """Store India VIX daily closes in VIXIndicator (marketdata/vix_history.py) —
    52 readers fell back to defaults while the table was empty (2026-10-16)."""
    from marketdata.vix_history import sync

    return f"vix closes written: {sync('1mo')}"


STOCK_NIGHT_PICKS_KEY = "night_plan:stock_picks"            # fresh copy, 1 h
STOCK_NIGHT_PICKS_LAST_KEY = "night_plan:stock_picks:last"   # last good, 24 h
STOCK_NIGHT_PICKS_LOCK = "night_plan:stock_picks:refreshing"


@shared_task(name="marketdata.refresh_stock_night_picks")
def refresh_stock_night_picks():
    """Build the Night Plan's stock overnight picks off the request path.
    top_stock_night_picks takes ~12 s (20 Oct 2026); the page used to build it
    inline whenever the 1 h cache expired, so the first visitor each hour waited."""
    from django.core.cache import cache

    try:
        from marketdata.stock_signal_engine import top_stock_night_picks

        picks = top_stock_night_picks(n=5)
        cache.set(STOCK_NIGHT_PICKS_KEY, picks, 3600)
        cache.set(STOCK_NIGHT_PICKS_LAST_KEY, picks, 86400)
        return f"stock night picks: {len(picks)}"
    except Exception as e:
        return f"stock night picks failed: {e}"
    finally:
        cache.delete(STOCK_NIGHT_PICKS_LOCK)


@shared_task(name="marketdata.refresh_news_engine")
def refresh_news_engine():
    """Prewarm the news-intelligence cache so /marketdata/news/ page loads
    never block on the slow RSS fetch (runs every 3 min via celery beat).

    After the existing engine fetches and scores the bundle, the same
    normalized articles are shadow-ingested by the isolated News Analysis
    system. A shadow failure is logged and swallowed — it must never change
    the legacy refresh result.
    """
    try:
        from marketdata.news_engine import (
            get_news_intelligence,
            compute_sector_sentiment,
        )

        bundle = get_news_intelligence(force=True)
        compute_sector_sentiment(force=True)
        _shadow_ingest_after_refresh(bundle)
        _news_flow_after_refresh(bundle)
        return "news cache warmed"
    except Exception as e:  # keep the worker alive on any feed failure
        return f"news warm failed: {e}"


def _news_flow_after_refresh(bundle):
    """Store the classified articles once, then let NVIDIA triage new ones.
    Best-effort: never propagates (display/analysis layer only)."""
    try:
        from marketdata.news_flow import persist_articles

        persist_articles(bundle.get("articles") or [])
    except Exception as exc:
        logger.warning("news_flow persist failed: %s", exc)
        return
    try:
        # New stories wait for Claude's read (marketdata/news_verdict.py);
        # the code score stands in until then.
        from marketdata.news_verdict import enqueue as _verdict_enqueue

        _verdict_enqueue()
    except Exception as exc:
        logger.warning("news verdict enqueue failed: %s", exc)
    try:
        # Close → open window for the News page, rebuilt from the rows just stored
        from marketdata.news_since_close import build as _since_close

        for _idx in ("NIFTY", "BANKNIFTY", "SENSEX"):   # News page + War Room tabs
            _since_close(index=_idx, force=True)
    except Exception as exc:
        logger.warning("news since close prewarm failed: %s", exc)
    try:
        from django.conf import settings

        if getattr(settings, "NEWS_LLM_ENABLED", False):
            classify_news_llm.delay()  # separate task: a slow LLM never blocks the refresh
    except Exception as exc:
        logger.warning("news_llm dispatch failed: %s", exc)
    _news_ai_after_refresh()


def _news_ai_after_refresh():
    """Queue the News AI Intelligence pass for freshly stored articles.

    Separate task on purpose: NVIDIA is slow, and an explanation must never
    delay, block or fail the news refresh. A dispatch failure is logged only.
    """
    try:
        analyze_news_ai.delay()
    except Exception as exc:
        logger.info("news_ai dispatch failed: %s", exc)


@shared_task(name="marketdata.classify_news_llm", soft_time_limit=240, time_limit=270)
def classify_news_llm():
    """NVIDIA NIM triage of newly stored articles (advisory, cached per article).
    Off unless NEWS_LLM_ENABLED (21 Oct 2026: NVIDIA removed — model 404, rate
    limits; each run could hold a main-queue worker up to 270 s every 3 min)."""
    from django.conf import settings

    if not getattr(settings, "NEWS_LLM_ENABLED", False):
        return "news_llm disabled"
    from marketdata.news_llm import classify_pending

    return classify_pending()


@shared_task(
    name="marketdata.analyze_news_ai",
    # batch of NEWS_AI_BATCH_SIZE (6) sequential calls x NEWS_AI_TIMEOUT (90s)
    soft_time_limit=600,
    time_limit=660,
    max_retries=0,
)
def analyze_news_ai():
    """NVIDIA plain-language briefing for recently stored news articles.

    INFORMATIONAL ONLY — writes ``NewsAIBriefing`` rows and nothing else.
    Never creates a TradeSignal, never reaches an order, never reads a broker
    token. Retries are bounded per article inside the service (MAX_ATTEMPTS),
    so this task does not self-retry and can never loop forever.
    """
    from marketdata.news_ai.service import analyse_pending

    return analyse_pending()


@shared_task(
    name="marketdata.localize_news_ai",
    soft_time_limit=120,
    time_limit=150,
    max_retries=0,
    # 2 model calls per task → ≤24 req/min, leaving NVIDIA free-tier headroom
    # (≈40/min) for the news analysis + other AI jobs sharing the key.
    rate_limit="12/m",
)
def localize_news_ai(briefing_id, lang="en"):
    """Translate one stored briefing into a user-selected language.

    Fired only when a reader picks a language the summary is not cached in, so
    switching language never blocks a page load on the model. Idempotent: an
    already-translated language is a no-op.
    """
    from marketdata.news_ai.service import localize_summary

    return localize_summary(briefing_id, lang)


@shared_task(
    name="marketdata.pretranslate_news_ai",
    soft_time_limit=120,
    time_limit=150,
    max_retries=0,
    # Background pre-translation (on arrival + 10-min sweep). Own rate bucket
    # so it never queues ahead of a reader's language switch; 6/m + the
    # reader's 12/m ≈ 36 calls/min, inside the NVIDIA free tier (~40/min).
    rate_limit="6/m",
)
def pretranslate_news_ai(briefing_id, lang="te"):
    from marketdata.news_ai.service import localize_summary

    return localize_summary(briefing_id, lang)


@shared_task(name="marketdata.pretranslate_news_sweep", soft_time_limit=60, time_limit=90)
def pretranslate_news_sweep():
    """Store translations for recent relevant stories that are still missing
    one (e.g. the on-arrival translation hit a rate limit)."""
    from marketdata.news_ai.service import pretranslate_sweep

    return f"queued {pretranslate_sweep()} translations"


def _shadow_ingest_after_refresh(bundle):
    """Shadow-only ingestion hook; any failure is logged, never propagated."""
    from marketdata.news_analysis.config import SCORING_VERSION
    from marketdata.news_analysis.ingestion import ingest_news_bundle

    try:
        ingest_news_bundle(bundle)
    except Exception as exc:
        logger.warning(
            "shadow_ingest_failure stage=refresh_task exception=%s scoring_version=%s",
            type(exc).__name__, SCORING_VERSION,
        )


@shared_task(name="marketdata.generate_news_digest", bind=True, max_retries=2,
             soft_time_limit=240, time_limit=300)
def generate_news_digest(self, lang="te", date=None, slot=None):
    """Market digest for the slot that is due (08:45 / 12:30 / 16:00), or for an
    explicit (date, slot) — a reader's language for the digest already on
    screen. Generated once per slot+language (marketdata/news_ai/digest.py); a
    failed NVIDIA call retries after 10 minutes, up to MAX_ATTEMPTS."""
    import datetime as _d

    from marketdata.news_ai import digest

    due = (_d.date.fromisoformat(date), slot) if date and slot else digest.due_slot()
    if not due:
        return "no slot due"
    row = digest.build(*due, lang=lang)
    if row.status == "FAILED" and row.attempts < digest.MAX_ATTEMPTS:
        raise self.retry(countdown=600)
    return f"{row.date} {row.slot} {row.status}"


@shared_task(name="marketdata.resolve_night_plans")
def resolve_night_plans():
    """Resolve yesterday's NightPlanLog outcomes so the swing-brief track record
    stays accurate even when nobody visits the page (runs 5:00 PM IST Mon-Fri)."""
    try:
        from marketdata.views import _resolve_night_plan_outcomes

        _resolve_night_plan_outcomes()
        return "night plan outcomes resolved"
    except Exception as e:  # keep the worker alive on any feed failure
        return f"night plan resolve failed: {e}"


@shared_task(name="marketdata.open_outlook_log")
def open_outlook_log_task():
    """09:10 IST weekdays — store the News page's pre-open call per index
    (marketdata/open_outlook_log.py). Display/track record only."""
    from marketdata.open_outlook_log import log_session

    return log_session()


@shared_task(name="marketdata.open_outlook_grade")
def open_outlook_grade_task():
    """10:20 IST weekdays — grade the pre-open calls against the actual open."""
    from marketdata.open_outlook_log import grade_pending

    return grade_pending()


@shared_task(name="marketdata.beat_heartbeat")
def beat_heartbeat_task():
    """Every minute: a plain Redis key (no Django prefix) that the external
    deploy/healthcheck.sh reads to prove Celery beat + a worker are alive."""
    import os
    import time

    import redis

    redis.Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0")).set("ta:beat_hb", int(time.time()), ex=3600)
    return "ok"
