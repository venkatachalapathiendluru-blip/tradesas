"""Claude reads the news — queue, contract and precedence.

Every stored story (NewsFlowItem) gets a NewsVerdict row. It starts PENDING
with the code-core score snapshotted; a reader (Claude CLI today, the
Anthropic API later) fetches pending stories, decides sentiment / score /
impact, and submits them through ``submit`` — the single write path, which
validates every field. ``overlay`` / ``effective_for_item`` apply the rule:

    Claude's verdict once CLAUDE_DONE, otherwise the code-core score.

Display paths only (News page, close→open read, position panel, news
caution). Trading engines read the raw bundle and keep the code score until a
backtest shows Claude's reads improve results.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import logging

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

PROMPT_VERSION = "news-review-v1"
QUEUE_LOOKBACK_DAYS = 3          # stories older than this are not queued
SENTIMENTS = ("BULLISH", "BEARISH", "NEUTRAL")
CONFIDENCES = ("HIGH", "MEDIUM", "LOW")
HORIZONS = ("INTRADAY", "NEXT_OPEN", "DAYS", "WEEKS")
INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")
READERS = ("claude-cli", "anthropic-api")
SCORE_MIN, SCORE_MAX = -5.0, 5.0


def title_hash(item) -> str:
    return hashlib.sha1(f"{item.title}|{(item.excerpt or '')[:400]}".encode("utf-8", "ignore")).hexdigest()


# ── Queue ───────────────────────────────────────────────────────────────────

def enqueue(now=None) -> dict:
    """Create PENDING verdicts for recent stories; mark changed ones STALE."""
    from marketdata.models import NewsFlowItem, NewsVerdict

    now = now or timezone.now()
    since = now - _dt.timedelta(days=QUEUE_LOOKBACK_DAYS)
    items = list(NewsFlowItem.objects.filter(first_seen__gte=since).select_related("verdict"))
    created = stale = 0
    new_rows = []
    for it in items:
        try:
            v = it.verdict
        except NewsVerdict.DoesNotExist:
            v = None
        h = title_hash(it)
        if v is None:
            new_rows.append(NewsVerdict(item=it, code_sentiment=it.sentiment, code_score=it.score,
                                        code_impact=it.impact, title_hash=h))
        elif v.status == NewsVerdict.STATUS_DONE and v.title_hash and v.title_hash != h:
            v.status, v.title_hash = NewsVerdict.STATUS_STALE, h
            v.save(update_fields=["status", "title_hash", "updated_at"])
            stale += 1
    if new_rows:
        NewsVerdict.objects.bulk_create(new_rows, ignore_conflicts=True)
        created = len(new_rows)
    if created or stale:
        from django.core.cache import cache

        cache.delete(STATS_KEY)        # the page's queue counter reads it
    return {"created": created, "stale": stale}


def _priority_key(it, close_ts):
    """Read first: since the last close, market-relevant, high impact, newest."""
    ts = it.published_at or it.first_seen
    return (0 if ts and ts >= close_ts else 1,
            0 if it.is_market_relevant else 1,
            -(it.impact or 0),
            -(ts.timestamp() if ts else 0))


def pending(limit=40, include_irrelevant=True):
    """Stories waiting for a read, highest priority first, as plain dicts."""
    from marketdata.models import NewsVerdict
    from marketdata.overnight_monitor import IST, last_india_close

    close_ts = last_india_close()
    qs = (NewsVerdict.objects.filter(status__in=[NewsVerdict.STATUS_PENDING, NewsVerdict.STATUS_STALE])
          .select_related("item"))
    rows = [v for v in qs if include_irrelevant or v.item.is_market_relevant]
    rows.sort(key=lambda v: _priority_key(v.item, close_ts))
    out = []
    for v in rows[: max(1, int(limit))]:
        it = v.item
        ts = it.published_at or it.first_seen
        out.append({
            "id": it.id,
            "title": it.title,
            "source": it.source,
            "published_ist": ts.astimezone(IST).strftime("%a %d %b %H:%M") if ts else "",
            "since_last_close": bool(ts and ts >= close_ts),
            "excerpt": (it.excerpt or "")[:600],
            "url": it.url,
            "code": {"sentiment": v.code_sentiment or it.sentiment, "score": round(v.code_score, 2),
                     "impact": v.code_impact, "market_relevant": it.is_market_relevant,
                     "categories": it.categories},
            "status": v.status,
        })
    return out


# ── Write path (the only one) ───────────────────────────────────────────────

class VerdictError(ValueError):
    pass


def _clean(raw: dict) -> dict:
    """Validate one submitted verdict; raises VerdictError with a clear reason."""
    if not isinstance(raw, dict):
        raise VerdictError("each verdict must be an object")
    try:
        sid = int(raw.get("id"))
    except (TypeError, ValueError):
        raise VerdictError("id must be the story id from `news_review pending`")
    if raw.get("skip"):
        return {"id": sid, "skip": True, "reason": str(raw.get("reason") or "")[:300]}
    sentiment = str(raw.get("sentiment") or "").upper()
    if sentiment not in SENTIMENTS:
        raise VerdictError(f"id {sid}: sentiment must be one of {SENTIMENTS}")
    try:
        score = float(raw.get("score"))
        impact = int(raw.get("impact"))
    except (TypeError, ValueError):
        raise VerdictError(f"id {sid}: score (number) and impact (integer) are required")
    if not SCORE_MIN <= score <= SCORE_MAX:
        raise VerdictError(f"id {sid}: score {score} outside {SCORE_MIN}…{SCORE_MAX}")
    if not 0 <= impact <= 100:
        raise VerdictError(f"id {sid}: impact {impact} outside 0…100")
    # Direction and sign must agree; NEUTRAL means a small score
    if sentiment == "BULLISH" and score <= 0 or sentiment == "BEARISH" and score >= 0:
        raise VerdictError(f"id {sid}: {sentiment} needs a {'positive' if sentiment == 'BULLISH' else 'negative'} score")
    # NEUTRAL means no direction at all; a lean must be called BULLISH or
    # BEARISH with a low impact (2026-10-11: "neutral" reads with ±0.5–1 leans
    # hid stories the user could see were directional).
    if sentiment == "NEUTRAL" and abs(score) > 0.5:
        raise VerdictError(f"id {sid}: NEUTRAL score must be within ±0.5 — a lean is BULLISH/BEARISH with low impact")
    confidence = str(raw.get("confidence") or "MEDIUM").upper()
    horizon = str(raw.get("horizon") or "INTRADAY").upper()
    if confidence not in CONFIDENCES:
        raise VerdictError(f"id {sid}: confidence must be one of {CONFIDENCES}")
    if horizon not in HORIZONS:
        raise VerdictError(f"id {sid}: horizon must be one of {HORIZONS}")
    indices = [str(x).upper() for x in (raw.get("indices") or []) if str(x).upper() in INDICES]
    sectors = [str(x)[:30] for x in (raw.get("sectors") or [])][:8]
    relevant = raw.get("market_relevant")
    return {
        "id": sid, "skip": False, "sentiment": sentiment, "score": round(score, 2), "impact": impact,
        "confidence": confidence, "horizon": horizon, "indices": indices, "sectors": sectors,
        # A scored (non-skip) read means Claude judged it market news; it must
        # not stay hidden as "general" because the code classified it so.
        "market_relevant": True if relevant is None else bool(relevant),
        "option_note": str(raw.get("option_note") or "")[:200],
        "reason": str(raw.get("reason") or "")[:300],
    }


def submit(verdicts, reader="claude-cli", model_name="", batch=""):
    """Validate and save verdicts. All-or-nothing per call: one bad row rejects
    the batch with the reason, so a reader can fix and resubmit."""
    from marketdata.models import NewsVerdict

    if reader not in READERS:
        raise VerdictError(f"reader must be one of {READERS}")
    if isinstance(verdicts, dict):
        verdicts = verdicts.get("verdicts") or [verdicts]
    cleaned = [_clean(v) for v in verdicts or []]
    ids = [c["id"] for c in cleaned]
    if len(set(ids)) != len(ids):
        raise VerdictError("a story id appears twice in this batch")
    rows = {v.item_id: v for v in NewsVerdict.objects.filter(item_id__in=ids).select_related("item")}
    missing = [i for i in ids if i not in rows]
    if missing:
        raise VerdictError(f"unknown story ids (not queued): {missing[:10]}")
    now = timezone.now()
    batch = batch or now.strftime("%Y%m%d-%H%M%S")
    done = skipped = 0
    with transaction.atomic():
        for c in cleaned:
            v = rows[c["id"]]
            v.reader, v.model_name, v.prompt_version, v.batch, v.read_at = (
                reader, (model_name or "")[:80], PROMPT_VERSION, batch, now)
            v.title_hash = title_hash(v.item)
            if c["skip"]:
                v.status, v.reason = NewsVerdict.STATUS_SKIPPED, c["reason"]
                v.market_relevant = False
                skipped += 1
            else:
                v.status = NewsVerdict.STATUS_DONE
                for f in ("sentiment", "score", "impact", "confidence", "horizon", "indices", "sectors",
                          "market_relevant", "option_note", "reason"):
                    setattr(v, f, c[f])
                done += 1
            v.save()
    try:
        from django.core.cache import cache

        cache.delete(STATS_KEY)
        try:
            cache.incr(GEN_KEY)
        except ValueError:
            cache.set(GEN_KEY, 1, None)
    except Exception:
        pass
    return {"done": done, "skipped": skipped, "batch": batch}


GEN_KEY = "news_verdict:generation"


def generation() -> int:
    from django.core.cache import cache

    return int(cache.get(GEN_KEY) or 0)


# ── Precedence: Claude once read, else code ─────────────────────────────────

def _verdicts_by_key(keys):
    from marketdata.models import NewsVerdict

    return {v.item.key: v for v in NewsVerdict.objects.filter(item__key__in=list(keys)).select_related("item")}


def _apply(a: dict, v) -> dict:
    """Copy of article ``a`` with Claude's read applied (code values kept as code_*)."""
    from marketdata.models import NewsVerdict

    out = dict(a)
    out["code_sentiment"], out["code_score"], out["code_impact"] = a.get("sentiment"), a.get("score"), a.get("impact")
    if v is None:
        out["verdict_source"], out["claude_status"] = "code", "PENDING"
        return out
    out["claude_status"] = v.status
    if v.status == NewsVerdict.STATUS_DONE:
        out.update(sentiment=v.sentiment, score=v.score, impact=v.impact,
                   claude_confidence=v.confidence, claude_horizon=(v.horizon or "").replace("_", " ").lower(),
                   claude_horizon_code=v.horizon or "",
                   claude_note=v.option_note, claude_reason=v.reason, verdict_source="claude")
        out["is_high_impact"] = (v.impact or 0) >= _high_impact_threshold()
        if v.market_relevant is not None:
            out["is_market_relevant"] = v.market_relevant
    elif v.status == NewsVerdict.STATUS_SKIPPED:
        out.update(verdict_source="claude", claude_reason=v.reason, is_market_relevant=False,
                   sentiment="NEUTRAL", score=0.0)
    else:
        out["verdict_source"] = "code"
    return out


def _high_impact_threshold():
    try:
        from marketdata.news_engine import IMPACT_HIGH_THRESHOLD

        return IMPACT_HIGH_THRESHOLD
    except Exception:
        return 60


def overlay(articles):
    """Bundle articles with Claude's verdicts applied — for DISPLAY only."""
    from marketdata.news_flow import article_key

    arts = list(articles or [])
    if not arts:
        return arts
    try:
        keys = {article_key(a): a for a in arts if a.get("title")}
        by_key = _verdicts_by_key(keys)
    except Exception as exc:
        logger.debug("verdict overlay skipped: %s", exc)
        return arts
    return [_apply(a, by_key.get(article_key(a))) if a.get("title") else a for a in arts]


def effective_for_item(item, rescored: dict) -> dict:
    """Since-close rows: Claude's read of a stored item over its rescored dict."""
    try:
        v = item.verdict
    except Exception:
        v = None
    return _apply(rescored, v)


# ── Code-score audit against Claude's reads ─────────────────────────────────
# Claude's reads are the labelled set for the keyword scorer: every rule change
# in news_engine can be measured here without another Claude call.
# A read with |score| < AGREE_MIN_SCORE (or a skip) counts as "no index effect".
AGREE_MIN_SCORE = 1.0


def code_agreement(limit_mismatches=40):
    """Re-score every Claude-read story with the CURRENT rules and compare."""
    from collections import Counter

    from marketdata.models import NewsVerdict
    from marketdata.news_since_close import _rescore

    cm, bad = Counter(), []
    rows = NewsVerdict.objects.filter(status__in=[NewsVerdict.STATUS_DONE, NewsVerdict.STATUS_SKIPPED])
    for v in rows.select_related("item").iterator():
        if v.status == NewsVerdict.STATUS_SKIPPED or abs(v.score or 0) < AGREE_MIN_SCORE:
            truth = "NEUTRAL"
        else:
            truth = v.sentiment
        a = _rescore(v.item)
        cm[(truth, a["sentiment"])] += 1
        if a["sentiment"] != "NEUTRAL" and a["sentiment"] != truth:
            bad.append({"id": v.item_id, "code": a["sentiment"], "code_score": a["score"], "rules": a["reason"],
                        "claude": truth, "claude_score": v.score, "title": v.item.title[:160]})
    called = sum(n for (t, c), n in cm.items() if c != "NEUTRAL")
    right = cm[("BULLISH", "BULLISH")] + cm[("BEARISH", "BEARISH")]
    directional = sum(n for (t, c), n in cm.items() if t != "NEUTRAL")
    return {
        "stories": sum(cm.values()), "code_calls": called, "right": right,
        "flipped": cm[("BULLISH", "BEARISH")] + cm[("BEARISH", "BULLISH")],
        "no_effect_called": cm[("NEUTRAL", "BULLISH")] + cm[("NEUTRAL", "BEARISH")],
        "false_bearish": sum(n for (t, c), n in cm.items() if c == "BEARISH" and t != "BEARISH"),
        "precision_pct": round(100 * right / called, 1) if called else None,
        "recall_pct": round(100 * right / directional, 1) if directional else None,
        "matrix": {f"{t}->{c}": n for (t, c), n in sorted(cm.items())},
        "mismatches": sorted(bad, key=lambda b: -abs(b["code_score"]))[:limit_mismatches],
    }


# ── Status for the page / CLI ───────────────────────────────────────────────

STATS_KEY = "news_verdict:stats:v1"


def stats():
    from django.core.cache import cache
    from django.db.models import Count, Max

    from marketdata.models import NewsVerdict

    hit = cache.get(STATS_KEY)
    if hit:
        return hit
    by = dict(NewsVerdict.objects.values_list("status").annotate(n=Count("id")))
    last = NewsVerdict.objects.filter(read_at__isnull=False).aggregate(m=Max("read_at"))["m"]
    out = {"done": by.get(NewsVerdict.STATUS_DONE, 0), "pending": by.get(NewsVerdict.STATUS_PENDING, 0),
           "stale": by.get(NewsVerdict.STATUS_STALE, 0), "skipped": by.get(NewsVerdict.STATUS_SKIPPED, 0),
           "last_read": last.astimezone(_ist()).strftime("%d %b %H:%M") if last else None}
    out["waiting"] = out["pending"] + out["stale"]
    cache.set(STATS_KEY, out, 60)
    return out


def _ist():
    from marketdata.overnight_monitor import IST

    return IST
