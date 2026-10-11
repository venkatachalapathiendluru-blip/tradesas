"""How long a story keeps counting — its effect expiry (display only).

The News page used to count only what the RSS feeds still carried; feeds keep
their newest ~20-50 items, so on 11 Oct 120 Claude-read stories since Friday's
close had rolled off — the Hormuz tanker mine (impact 85) among them — and the
bullish/bearish counts kept falling though nothing had changed.

Now every stored story has an effect life in trading sessions:

  * Claude's horizon: INTRADAY / NEXT_OPEN = 1 session, DAYS = 3, WEEKS = 10;
    unread stories use the code heuristic (news_horizon.CATEGORY_HORIZON_DAYS).
  * Impact sets the bounds: < 25 → 1 session (noise fades), 25-59 → at most 3,
    >= 60 → at least 2, >= 80 → at least 3 (a Hormuz mine moves markets for days).
  * Sessions are trading days: a Friday-night story starts counting at Monday's
    session, so a weekend does not use it up.

A story counts (and is listed) until its last session closes, whether or not a
feed still carries it. Trading engines are untouched — they read the raw bundle.
"""
from __future__ import annotations

import datetime as _dt
import logging
import math

from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

HORIZON_SESSIONS = {"INTRADAY": 1, "NEXT_OPEN": 1, "DAYS": 3, "WEEKS": 10}
IMPACT_FLOOR = ((80, 3), (60, 2))
SESSION_CLOSE = _dt.time(15, 30)
LOOKBACK_DAYS = 21
CACHE_TTL = 120


def _ist():
    from marketdata.overnight_monitor import IST

    return IST


CODE_MAX_SESSIONS = 2     # unread stories: the code's impact is not trusted for long lives


def effect_sessions(horizon="", impact=0, code_horizon_days=None):
    base = HORIZON_SESSIONS.get((horizon or "").upper())
    if base is None:
        # Not read by Claude yet: category heuristic only, no impact boost, capped
        return min(CODE_MAX_SESSIONS, max(1, math.ceil(float(code_horizon_days or 1.0))))
    imp = impact or 0
    # Small stories fade fast whatever their theme; only big ones keep long lives
    if imp < 25:
        return 1
    if imp < 60:
        return min(base, 3)
    for floor_impact, sessions in IMPACT_FLOOR:
        if imp >= floor_impact:
            base = max(base, sessions)
            break
    return base


def expires_at(published_at, sessions):
    """Close (15:30 IST) of the ``sessions``-th trading session the story lives in."""
    from marketdata.holidays import is_trading_day

    ist = _ist()
    p = published_at.astimezone(ist)
    day = p.date()
    # Published after that day's close (or on a closed day) → its first session is the next one
    if not is_trading_day(day) or p.time() >= SESSION_CLOSE:
        day += _dt.timedelta(days=1)
    left = max(1, int(sessions))
    for _ in range(400):
        if is_trading_day(day):
            left -= 1
            if left == 0:
                break
        day += _dt.timedelta(days=1)
    return ist.localize(_dt.datetime.combine(day, SESSION_CLOSE))


def describe(exp, now=None):
    """'today 15:30' / 'Tue 13 Oct 15:30' + sessions-left-style label."""
    ist = _ist()
    now = (now or timezone.now()).astimezone(ist)
    e = exp.astimezone(ist)
    if e.date() == now.date():
        return "until today's close"
    if (e.date() - now.date()).days == 1:
        return "until tomorrow's close"
    return f"until {e:%a %d %b} close"


def _story_from_item(item, verdict=None):
    """Stored row → page article dict: Claude's read when done, otherwise the
    code score saved when the story arrived (no re-scoring — this runs over
    thousands of rows)."""
    from marketdata.news_verdict import _apply

    base = {"title": item.title, "url": item.url, "source": item.source, "summary": (item.excerpt or "")[:400],
            "published_at": item.published_at or item.first_seen, "sentiment": item.sentiment or "NEUTRAL",
            "score": float(item.score or 0), "impact": int(item.impact or 0), "categories": list(item.categories or []),
            "sectors": [], "is_market_relevant": bool(item.is_market_relevant), "reason": "", "weight": 1.0}
    if item.llm_relevant is False:
        base["is_market_relevant"] = False
    a = _apply(base, verdict)
    a["is_high_impact"] = a.get("is_high_impact") or (a.get("impact") or 0) >= 60
    a["from_store"] = True
    return a


def annotate(a, item_horizon_days=None, now=None):
    """Add effect expiry fields to an article dict (in place)."""
    pub = a.get("published_at")
    if not pub:
        a["in_effect"] = True
        return a
    sessions = effect_sessions(a.get("claude_horizon_code") or "", a.get("impact") or 0,
                               item_horizon_days if item_horizon_days is not None else a.get("horizon_days"))
    exp = expires_at(pub, sessions)
    now = now or timezone.now()
    a.update(effect_sessions=sessions, effect_expires=exp, in_effect=now < exp,
             effect_label=describe(exp, now))
    return a


def display_feed(bundle_articles, now=None):
    """(articles, in-effect articles) for the News page: the live feed with
    Claude's reads, plus stored stories still in effect that feeds dropped."""
    from marketdata.models import NewsFlowItem
    from marketdata.news_flow import article_key
    from marketdata.news_verdict import generation, overlay

    now = now or timezone.now()
    over = overlay(bundle_articles or [])
    keys = {}
    for a in over:
        if a.get("title"):
            keys[article_key(a)] = a
    ck = f"news_effect:v3:{generation()}:{now:%Y%m%d%H%M}"[:-1] + f":{len(keys)}"
    extra = cache.get(ck)
    items = {}
    if extra is None:
        extra = []
        since = now - _dt.timedelta(days=LOOKBACK_DAYS)
        rows = (NewsFlowItem.objects.filter(published_at__gte=since).select_related("verdict")
                .order_by("-published_at"))
        seen_titles = {" ".join((a.get("title") or "").lower().split()) for a in over}
        for it in rows.iterator():
            items[it.key] = it
            if it.key in keys:
                continue
            try:
                v = it.verdict
            except Exception:
                v = None
            if v is not None and v.status == "SKIPPED":
                continue
            if (v is None or v.status != "CLAUDE_DONE") and not it.is_market_relevant:
                continue
            t = " ".join((it.title or "").lower().split())
            if t in seen_titles:
                continue
            try:
                a = _story_from_item(it, v)
            except Exception:
                continue
            if not a.get("is_market_relevant"):
                continue
            a["horizon_days"] = it.llm_horizon_days or it.horizon_days
            annotate(a, now=now)
            if a["in_effect"]:
                seen_titles.add(t)
                extra.append(a)
        cache.set(ck, extra, CACHE_TTL)
    else:
        items = {it.key: it for it in NewsFlowItem.objects.filter(key__in=list(keys))}
    # Effect expiry for live-feed stories too
    for k, a in keys.items():
        it = items.get(k)
        annotate(a, item_horizon_days=(it.llm_horizon_days or it.horizon_days) if it else None, now=now)
    merged = over + extra
    merged.sort(key=lambda a: a.get("published_at") or timezone.now(), reverse=True)
    active = [a for a in merged if a.get("in_effect", True)]
    return merged, active
