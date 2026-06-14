"""
Live market news fetcher with sentiment scoring.
Uses free RSS feeds — no API key needed.
"""
import logging
import re
import datetime
from typing import Optional

logger = logging.getLogger(__name__)

_FEEDS = [
    "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "https://feeds.feedburner.com/ndtvprofit-latest",
]

# Keywords → sentiment
_BULL_KW = [
    "rally", "surge", "jump", "gain", "rise", "high", "bull", "growth",
    "buy", "upgrade", "positive", "strong", "record", "support", "recover",
    "nifty up", "sensex up", "rate cut", "rbi cut", "fii buying",
]
_BEAR_KW = [
    "fall", "drop", "crash", "slump", "decline", "sell", "weak", "cut",
    "loss", "bear", "negative", "risk", "fear", "war", "tension",
    "nifty down", "sensex down", "rate hike", "fii selling", "outflow",
]
_NIFTY_KW = [
    "nifty", "sensex", "market", "f&o", "option", "index", "rbi", "fed",
    "inflation", "gdp", "fii", "dii", "budget", "policy",
]

# Cache in process (5-min TTL)
_news_cache: dict = {}
_CACHE_TTL = 300  # seconds


def _score_title(title: str) -> tuple[str, float]:
    """Returns (sentiment, score). score in [-1, 1]."""
    t = title.lower()
    bull = sum(1 for kw in _BULL_KW if kw in t)
    bear = sum(1 for kw in _BEAR_KW if kw in t)
    net  = bull - bear
    if net >= 2:    return "BULLISH",  min(1.0, net * 0.3)
    if net <= -2:   return "BEARISH", -min(1.0, abs(net) * 0.3)
    if net == 1:    return "BULLISH",  0.2
    if net == -1:   return "BEARISH", -0.2
    return "NEUTRAL", 0.0


def _is_market_relevant(title: str) -> bool:
    t = title.lower()
    return any(kw in t for kw in _NIFTY_KW)


def fetch_news(max_items: int = 8, force: bool = False) -> list[dict]:
    """
    Return recent market news items with sentiment.
    Each item: {title, source, published, sentiment, score, url}
    Cached for 5 minutes.
    """
    global _news_cache
    now = datetime.datetime.now()
    cached_at = _news_cache.get("_ts")
    if not force and cached_at and (now - cached_at).seconds < _CACHE_TTL:
        return _news_cache.get("items", [])

    try:
        import feedparser
    except ImportError:
        return []

    items = []
    for feed_url in _FEEDS:
        try:
            feed = feedparser.parse(feed_url, request_headers={"User-Agent": "TradeAssist/1.0"})
            for e in feed.entries[:15]:
                title = e.get("title", "").strip()
                if not title or not _is_market_relevant(title):
                    continue
                pub = e.get("published", "")
                sentiment, score = _score_title(title)
                items.append({
                    "title":     title[:120],
                    "source":    feed.feed.get("title", feed_url.split("/")[2]),
                    "published": pub[:25],
                    "sentiment": sentiment,
                    "score":     round(score, 2),
                    "url":       e.get("link", ""),
                })
        except Exception as exc:
            logger.debug("RSS fetch failed [%s]: %s", feed_url, exc)

    # Deduplicate by title prefix
    seen = set()
    unique = []
    for it in items:
        key = it["title"][:40].lower()
        if key not in seen:
            seen.add(key)
            unique.append(it)

    unique = unique[:max_items]
    _news_cache = {"_ts": now, "items": unique}
    return unique


def news_sentiment_summary() -> dict:
    """
    Aggregate sentiment from latest news.
    Returns: {bias, score, bull, bear, neutral, items}
    """
    items = fetch_news()
    if not items:
        return {"bias": "NEUTRAL", "score": 0.0, "bull": 0, "bear": 0, "neutral": 0, "items": []}

    bull   = sum(1 for i in items if i["sentiment"] == "BULLISH")
    bear   = sum(1 for i in items if i["sentiment"] == "BEARISH")
    neutral= sum(1 for i in items if i["sentiment"] == "NEUTRAL")
    net    = sum(i["score"] for i in items)
    avg    = net / len(items) if items else 0

    if avg > 0.15:   bias = "BULLISH"
    elif avg < -0.15: bias = "BEARISH"
    else:             bias = "NEUTRAL"

    return {
        "bias":    bias,
        "score":   round(avg, 2),
        "bull":    bull,
        "bear":    bear,
        "neutral": neutral,
        "items":   items,
    }
