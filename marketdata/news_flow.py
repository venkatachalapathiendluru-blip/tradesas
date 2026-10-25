"""Persist classified news once and summarise it over stable time windows.

Fixes "the count changes on every refresh": the RSS bundle is a rolling window,
so counts are computed from stored ``NewsFlowItem`` rows instead.  Display and
analysis only — no signal/execution consumer imports this module.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import timedelta

from django.utils import timezone

from marketdata.models import NewsFlowItem
from marketdata.news_engine import OPTION_VERDICT_EDGE_THRESHOLD
from marketdata.news_horizon import (
    WINDOWS, effective_direction, effective_relevant, heuristic_horizon_days,
    horizon_label, remaining_fraction, age_hours,
)

logger = logging.getLogger(__name__)

# The absolute edge threshold was sized for a handful of headlines; with 100+
# active stories a 52.7 vs 47.6 split cleared it and read "BULLISH". A lean
# also needs the edge to be at least this share of the total weight.
FLOW_MIN_EDGE_SHARE = 0.20


def _key(a: dict) -> str:
    basis = (a.get("url") or "").strip() or f"{(a.get('title') or '').strip().lower()}|{a.get('source') or ''}"
    return hashlib.sha1(basis.encode("utf-8", "ignore")).hexdigest()


# Public alias — the News AI Intelligence layer needs the same article identity
# as this table without reaching into the private helper.
article_key = _key


def persist_articles(articles: list) -> int:
    """Upsert the bundle's articles; returns the number of NEW rows."""
    rows = {}
    for a in articles or []:
        if a.get("title"):
            rows[_key(a)] = a
    if not rows:
        return 0
    existing = set(NewsFlowItem.objects.filter(key__in=rows).values_list("key", flat=True))
    new = []
    for k, a in rows.items():
        if k in existing:
            continue
        cats = list(a.get("categories") or [])
        new.append(NewsFlowItem(
            key=k, title=a["title"][:500], source=(a.get("source") or "")[:200],
            url=(a.get("url") or "")[:1000], published_at=a.get("published_at"),
            sentiment=a.get("sentiment") or "NEUTRAL", score=float(a.get("score") or 0),
            impact=int(a.get("impact") or 0),
            is_market_relevant=bool(a.get("is_market_relevant", False)),
            categories=cats, horizon_days=heuristic_horizon_days(cats),
            # Original English article text, kept verbatim for the read-only
            # News AI Intelligence layer. Never contains AI output.
            excerpt=str(a.get("summary") or "")[:4000],
        ))
    if new:
        NewsFlowItem.objects.bulk_create(new, ignore_conflicts=True)
    return len(new)


def summarize(now=None) -> dict:
    """Stable windowed counts + active (still-effective) market drivers."""
    now = now or timezone.now()
    cutoff = now - timedelta(hours=WINDOWS[-1][1])
    # excerpt (up to 4 kB of article text per row) is never read here.
    items = list(NewsFlowItem.objects.filter(first_seen__gte=cutoff - timedelta(days=1)).defer("excerpt"))
    items = [i for i in items if (i.published_at or i.first_seen) >= cutoff]
    # One vote per headline: the same story syndicated under different URLs is
    # stored as separate rows and was counted/weighted twice. Exact normalised
    # title identity only — never title similarity.
    _seen = set()
    _unique = []
    for i in sorted(items, key=lambda x: (x.first_seen, x.pk or 0)):
        t = " ".join((i.title or "").lower().split())
        if t in _seen:
            continue
        _seen.add(t)
        _unique.append(i)
    items = _unique

    windows = []
    for label, hours in WINDOWS:
        lim = now - timedelta(hours=hours)
        w = [i for i in items if (i.published_at or i.first_seen) >= lim]
        rel = [i for i in w if effective_relevant(i)]
        windows.append({
            "label": label, "total": len(w), "relevant": len(rel),
            "unrelated": len(w) - len(rel),
            "bull": sum(1 for i in rel if effective_direction(i) == "BULLISH"),
            "bear": sum(1 for i in rel if effective_direction(i) == "BEARISH"),
            "neutral": sum(1 for i in rel if effective_direction(i) not in ("BULLISH", "BEARISH")),
            "high_impact": sum(1 for i in rel if i.impact >= 60),
        })

    active, expired = [], 0
    bull_w = bear_w = 0.0
    for i in items:
        if not effective_relevant(i):
            continue
        frac = remaining_fraction(i, now)
        if frac <= 0:
            expired += 1
            continue
        d = effective_direction(i)
        weight = frac * max(abs(i.score), 1.0)
        if d == "BULLISH":
            bull_w += weight
        elif d == "BEARISH":
            bear_w += weight
        h = (i.llm_horizon_days or i.horizon_days)
        active.append({
            "title": i.title, "source": i.source, "url": i.url, "direction": d,
            "impact": i.impact, "categories": i.categories,
            "age_h": round(age_hours(i, now), 1), "horizon": horizon_label(h),
            "days_left": round(max(h - age_hours(i, now) / 24.0, 0), 1),
            "fade_pct": int(round(frac * 100)), "llm": i.llm_at is not None,
            "llm_reason": i.llm_reason, "basis": "AI" if i.llm_horizon_days else "rule",
        })
    active.sort(key=lambda r: (-r["fade_pct"] * max(r["impact"], 1)))

    edge = round(bull_w - bear_w, 1)
    if bull_w + bear_w == 0:
        bias, why = "NO ACTIVE NEWS", "No market-relevant story is still inside its effect window."
    elif (abs(edge) < OPTION_VERDICT_EDGE_THRESHOLD
          or abs(edge) < FLOW_MIN_EDGE_SHARE * (bull_w + bear_w)):
        bias, why = "MIXED / NO EDGE", "Bullish and bearish stories roughly cancel — news gives no directional edge."
    elif edge > 0:
        bias, why = "BULLISH", "Active, not-yet-faded stories lean bullish."
    else:
        bias, why = "BEARISH", "Active, not-yet-faded stories lean bearish."
    return {
        "windows": windows, "active": active[:12], "active_count": len(active),
        "expired_count": expired, "bull_weight": round(bull_w, 1),
        "bear_weight": round(bear_w, 1), "edge": edge, "bias": bias, "why": why,
        "stored_total": NewsFlowItem.objects.count(),
        "llm_done": sum(1 for i in items if i.llm_at), "generated_at": now,
    }


def backfill_from_archive(days: int = 7) -> int:
    """Seed history from the shadow ``NewsArticle`` archive by re-scoring titles
    with the existing rule engine (same functions the live feed uses)."""
    from marketdata.models import NewsArticle
    from marketdata.news_engine import (
        IMPACT_HIGH_THRESHOLD, _categories, _impact_article, _relevance, _score, _sectors,
    )

    since = timezone.now() - timedelta(days=days)
    arts = []
    for r in NewsArticle.objects.filter(published_at__gte=since).order_by("-published_at").iterator():
        title, summ = r.title or "", r.summary or ""
        sentiment, score, reason = _score(title, summ)
        cats, secs = _categories(title, summ), _sectors(title, summ)
        ok, rel = _relevance(title, summ, tuple(cats), tuple(secs))
        if not ok:
            sentiment, score = "NEUTRAL", 0.0
        a = {"title": title, "url": r.url, "source": r.source, "summary": summ,
             "published_at": r.published_at, "sentiment": sentiment, "score": score,
             "categories": cats, "sectors": secs, "is_market_relevant": ok,
             "relevance": rel, "weight": 1.0}
        a["impact"] = _impact_article(a)
        arts.append(a)
    return persist_articles(arts)
