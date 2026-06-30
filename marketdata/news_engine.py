"""
TradeAssist Market News Intelligence Engine v2.0
=================================================
Fetches live financial news from free RSS feeds and classifies each article
as BULLISH, BEARISH, or NEUTRAL using weighted keyword scoring.

Computes a composite Market Sentiment Score (0–100).
Detects high-impact events for the UI risk alert banner.
Integrates with signal engine via get_news_sentiment_score().

No API key needed — uses public RSS feeds only.
"""

import hashlib
import logging
import re
import calendar
from datetime import datetime, timedelta
from typing import Optional

import feedparser
import pytz
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")

# ── RSS Feed Sources ─────────────────────────────────────────────────────────
RSS_FEEDS = [
    {
        "name": "Economic Times Markets",
        "url": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
        "weight": 2.0,
    },
    {
        "name": "MoneyControl",
        "url": "https://www.moneycontrol.com/rss/MCtopnews.xml",
        "weight": 2.0,
    },
    {
        "name": "LiveMint",
        "url": "https://www.livemint.com/rss/markets",
        "weight": 1.8,
    },
    {
        "name": "Business Standard",
        "url": "https://www.business-standard.com/rss/markets-106.rss",
        "weight": 1.8,
    },
    {
        "name": "Financial Express",
        "url": "https://www.financialexpress.com/market/feed/",
        "weight": 1.5,
    },
    {
        "name": "NDTV Profit",
        "url": "https://feeds.feedburner.com/ndtvprofit-latest",
        "weight": 1.5,
    },
    {
        "name": "The Hindu Business",
        "url": "https://www.thehindu.com/business/feeder/default.rss",
        "weight": 1.5,
    },
    {
        "name": "The Hindu",
        "url": "https://www.thehindu.com/feeder/default.rss",
        "weight": 1.2,
    },
    {
        "name": "CNBC TV18",
        "url": "https://www.cnbctv18.com/rss/market/",
        "weight": 2.0,
    },
    {
        "name": "CNBC TV18 Economy",
        "url": "https://www.cnbctv18.com/rss/economy/",
        "weight": 1.8,
    },
]

# ── Sentiment Keywords ────────────────────────────────────────────────────────
BULLISH_KW = {
    "record high": 3,
    "all time high": 3,
    "historic rally": 3,
    "surge": 2.5,
    "surges": 2.5,
    "surged": 2.5,
    "rally": 2,
    "gains": 2,
    "bullish": 2,
    "fii buying": 2.5,
    "rate cut": 2.5,
    "gdp growth": 2,
    "beat estimates": 2,
    "upgrade": 2,
    "recovery": 1.5,
    "rises": 1,
    "climbs": 1,
    "upside": 1,
    "bounce": 1.5,
    "growth": 1,
    "positive": 1,
    "expansion": 1,
    "expands": 1,
    "expanding": 1,
    "higher": 1,
    "outperform": 1,
    "rebound": 1.5,
    "strong earnings": 2,
    "breakout": 2.5,
    "hits high": 1.5,
    # Fed/macro bullish signals
    "rate cut expectation": 3,
    "fed dovish": 2.5,
    "dollar weakens": 1.5,
    "rate pivot": 2.5,
    "soft landing": 2,
    "fed cuts": 2.5,
    "fed holds": 1,
    "fed holds steady": 1.5,
    # India macro bullish
    "gift nifty": 2,
    "gift nifty up": 2.5,
    "good monsoon": 2.5,
    "normal monsoon": 2,
    "gst collection": 1.5,
    "gst rises": 2,
    "pmi expansion": 2,
    "pmi rises": 1.5,
    "credit growth": 1.5,
    "banking rally": 2,
    "gold rally": 1.5,
    "domestic inflow": 2,
    "sip inflow": 2,
    "mutual fund inflow": 2,
    "retail investor": 1,
    "record dip": 1.5,
    "dii buying": 2.5,
    "domestic institutional": 1.5,
    "nai bhavishya": 1.5,
    "infrastructure push": 1.5,
    "manufacturing boom": 2,
    "exports rise": 1.5,
    "cad narrows": 1.5,
    "current account surplus": 2,
    "fiscal deficit narrows": 1.5,
}

BEARISH_KW = {
    "crash": 3,
    "market crash": 3,
    "bloodbath": 3,
    "record low": 3,
    "war": 3,
    "conflict": 3,
    "sanctions": 2.5,
    "default": 3,
    "crisis": 2.5,
    "sell-off": 2.5,
    "selloff": 2.5,
    "fii selling": 2.5,
    "recession": 2.5,
    "rate hike": 2,
    "inflation surge": 2,
    "miss estimates": 2,
    "downgrade": 2,
    "bearish": 2,
    "fall": 2,
    "falls": 2,
    "fell": 2,
    "falling": 2,
    "drop": 2,
    "drops": 2,
    "dropped": 2,
    "decline": 2,
    "loss": 1.5,
    "weak": 1.5,
    "slowdown": 2,
    "tension": 1.5,
    "lower": 1,
    "underperform": 1.5,
    "pressure": 1,
    "concern": 1,
    "uncertainty": 1,
    "tariff": 2,
    "trade war": 2.5,
    "geopolitical": 2,
    # Fed/macro bearish signals (US rate expectations → NIFTY headwinds)
    "rate expectation": 2,
    "dollar rises": 2,
    "dollar strengthens": 2,
    "us bond yield": 1.5,
    "fed hawkish": 2.5,
    "rate hold": 1.5,
    "higher for longer": 2,
    "no rate cut": 2.5,
    "fed pause": 1.5,
    "rupee falls": 2,
    "rupee slips": 1.5,
    "outflow": 2,
    "fii outflow": 2.5,
    # India macro bearish
    "bad loan": 2,
    "npa": 2.5,
    "non-performing asset": 2.5,
    "npas": 2.5,
    "monsoon deficit": 2,
    "poor monsoon": 2,
    "drought": 2.5,
    "gst collection falls": 2,
    "pmi contraction": 2,
    "pmi falls": 1.5,
    "credit slowdown": 1.5,
    "credit crunch": 2,
    "industrial production falls": 2,
    "iip falls": 1.5,
    "cad widens": 2,
    "current account deficit": 2,
    "fiscal deficit widens": 1.5,
    "gdp slowdown": 2.5,
    "gdp growth slows": 2,
    "manufacturing slowdown": 2,
    "services slowdown": 1.5,
    "exports fall": 1.5,
    "rupee crash": 2.5,
    "rupee weakens": 2,
    "dii selling": 2,
    "domestic outflow": 2,
    "mutual fund outflow": 2,
    "sip outflow": 1.5,
    "retail selling": 1.5,
    "gold surge": 1.5,
    "gold price rises": 1,
    "inflation rises": 2,
    "cpi inflation": 2,
    "food inflation": 2.5,
    "retail inflation": 2,
    "wholesale inflation": 1.5,
    "sbi": 1,
    "prab": 1,
}

HIGH_IMPACT_KW = [
    "rbi",
    "monetary policy",
    "fed",
    "federal reserve",
    "fomc",
    "rate decision",
    "inflation",
    "gdp",
    "budget",
    "crude oil",
    "usd",
    "dollar",
    "trump",
    "geopolitical",
    "war",
    "sanctions",
    "fii",
    "fpi",
    "circuit breaker",
    "trading halt",
    "market crash",
    "nifty 50",
    "sensex",
    "circuit",
    "repo rate",
    "rate cut",
    "rate hike",
    "rate expectation",
    "bond yield",
    "dollar index",
    "rupee",
    "outflow",
    "gift nifty",
    "monsoon",
    "drought",
    "npa",
    "bad loan",
    "pmi",
    "gst collection",
    "current account",
    "fiscal deficit",
    "dii",
    "sip inflow",
    "mutual fund",
    "ipo",
    "budget",
    "union budget",
]

CATEGORY_PATTERNS = [
    (
        "US_MARKETS",
        r"dow jones|nasdaq|s&p 500|s&p500|nyse|wall street|us market|us stock|american market|us futures",
    ),
    (
        "FED_POLICY",
        r"federal reserve|fed rate|fomc|powell|rate hike|rate cut|fed meeting|rate expectation|interest rate|fed pause|higher for longer",
    ),
    ("RBI_POLICY", r"rbi|reserve bank|monetary policy|repo rate|mpc"),
    ("CRUDE_OIL", r"crude oil|brent|wti|oil prices|opec"),
    ("USD_INR", r"dollar|usd.?inr|rupee|currency|forex|dollar index|dxy"),
    ("GEOPOLITICAL", r"war|conflict|tension|sanction|military|ceasefire|invasion"),
    ("TRADE_WAR", r"trade war|tariff|trump|china.?us|us.?china|import duty"),
    (
        "FII_FLOW",
        r"fii|fpi|foreign institutional|foreign portfolio|net buy|net sell|outflow|inflow",
    ),
    ("EARNINGS", r"quarterly results|q[1-4] results|earnings|profit|revenue|ebitda"),
    ("BUDGET", r"budget|fiscal deficit|disinvestment|union budget"),
    (
        "MONSOON",
        r"monsoon|rainfall|drought|kharif|rabi|crop yield|agriculture output|food grain",
    ),
    (
        "DOMESTIC_MACRO",
        r"gdp|iip|industrial production|cpi inflation|pmi|manufacturing pmi|services pmi|gst collection|current account|cad|fiscal deficit|economic growth",
    ),
    (
        "BANKING",
        r"npa|non.performing|bad loan|credit growth|banking|prab|sbi|hdfc bank|icici bank|axis bank|bank nifty|banknifty",
    ),
    (
        "GOLD",
        r"gold|silver|precious metal|bullion|gold price|gold surge|gold rally",
    ),
    (
        "GLOBAL_CUES",
        r"gift nifty|asian market|asian opens|global cues|global market|overnight|dow futures|sgx nifty|global sell.?off|global rally",
    ),
    (
        "LIQUIDITY",
        r"dii|domestic institutional|mutual fund|sip|retail investor|ipo|listing|retail inflow|retail outflow",
    ),
]

# ── Sector Detection (NIFTY 50 sector classification) ───────────────────────
SECTOR_PATTERNS = [
    ("FINANCIAL_SERVICES", r"sbi|hdfc bank|icici bank|axis bank|kotak mahindra|bajaj finance|bajaj finserv|aav fin|nbfc|banking|bank nifty|pnb|canara bank|union bank|financial service|fintech"),
    ("IT", r"tcs|infosys|wipro|hcl tech|tech mahindra|it sector|information technology|software|tech stock|tech giant|digital|cloud computing|ai|artificial intelligence|cyber|it services"),
    ("OIL_GAS", r"reliance industries|reliance|ongc|oil india|bpcl|hpcl|indian oil|oil marketing|oil & gas|oil and gas|petrol|diesel|gas|lng|natural gas"),
    ("FMCG", r"hul|hindustan unilever|nestle|britannia|itc|fmcg|consumer goods|packaged food|dabur|marico|godrej consumer|colgate|fast moving"),
    ("AUTO", r"maruti|tata motors|mahindra|bajaj auto|hero motocorp|eicher motors|automobile|auto sales|vehicle sales|car sales|ev|electric vehicle|auto sector"),
    ("PHARMA", r"sun pharma|dr reddy|cipla|divi lab|lupin|pharma|drug|medicine|clinical trial|healthcare|hospital|biotech"),
    ("METALS", r"tata steel|hindalco|jsw steel|jindal steel|vedanta|coal india|metal|steel|aluminum|copper|iron ore|mining"),
    ("POWER", r"ntpc|power grid|adani power|tata power|power|electricity|renewable|solar|wind energy|energy sector"),
    ("TELECOM", r"airtel|jio|vodafone idea|telecom|broadband|5g|mobile tariff"),
    ("REALTY", r"dlf|godicrej|oberoi realty|real estate|realty|property|housing|construction"),
    ("MEDIA", r"zee|sun tv|network18|tv18|media|entertainment|broadcast|news channel"),
    ("CONSUMER_DURABLES", r"voltas|havells|crompton|bajaj electrical|consumer durable|white good|home appliance|electronics"),
    ("AVIATION", r"indigo|air india|spicejet|aviation|airline|air travel|airport"),
]

SECTOR_WEIGHTS = {
    "FINANCIAL_SERVICES": 35,
    "IT": 15,
    "OIL_GAS": 14,
    "FMCG": 8,
    "AUTO": 7,
    "PHARMA": 4,
    "METALS": 4,
    "POWER": 3,
    "TELECOM": 2,
    "CONSUMER_DURABLES": 2,
    "MEDIA": 1,
    "REALTY": 1,
    "AVIATION": 1,
}

CACHE_KEY_BUNDLE = "news_engine:bundle_v2"
CACHE_KEY_SECTOR = "news_engine:sector_sentiment"
CACHE_TTL = 60 * 8  # 8 minutes


# ── Core scoring ─────────────────────────────────────────────────────────────


def _score(title: str, summary: str = "") -> tuple:
    text = (title + " " + summary).lower()
    bull = 0.0
    bear = 0.0
    for kw, v in BULLISH_KW.items():
        if " " in kw.strip():
            if kw in text:
                bull += v
        else:
            if re.search(rf"\b{re.escape(kw)}\b", text):
                bull += v
    for kw, v in BEARISH_KW.items():
        if " " in kw.strip():
            if kw in text:
                bear += v
        else:
            if re.search(rf"\b{re.escape(kw)}\b", text):
                bear += v
    net = bull - bear
    top = []
    for kw, v in BULLISH_KW.items():
        if v >= 2:
            if " " in kw.strip():
                if kw in text:
                    top.append(f"+{kw}")
            else:
                if re.search(rf"\b{re.escape(kw)}\b", text):
                    top.append(f"+{kw}")
    for kw, v in BEARISH_KW.items():
        if v >= 2:
            if " " in kw.strip():
                if kw in text:
                    top.append(f"-{kw}")
            else:
                if re.search(rf"\b{re.escape(kw)}\b", text):
                    top.append(f"-{kw}")
    if net >= 2:
        sentiment = "BULLISH"
    elif net <= -2:
        sentiment = "BEARISH"
    else:
        sentiment = "NEUTRAL"
    return sentiment, round(net, 1), ", ".join(top[:3])


def _categories(title: str, summary: str = "") -> list:
    text = (title + " " + summary).lower()
    return [cat for cat, pat in CATEGORY_PATTERNS if re.search(pat, text)]


def _sectors(title: str, summary: str = "") -> list:
    text = (title + " " + summary).lower()
    return [sec for sec, pat in SECTOR_PATTERNS if re.search(pat, text)]


def _high_impact(title: str, summary: str = "") -> bool:
    text = (title + " " + summary).lower()
    return any(kw in text for kw in HIGH_IMPACT_KW)


def _parse_dt(entry) -> Optional[datetime]:
    for field in ("published_parsed", "updated_parsed"):
        t = getattr(entry, field, None)
        if t:
            try:
                return datetime.utcfromtimestamp(calendar.timegm(t)).replace(
                    tzinfo=pytz.UTC
                )
            except Exception:
                pass
    return timezone.now()


# ── Main fetcher ──────────────────────────────────────────────────────────────


def fetch_articles() -> list:
    """Fetch articles from all RSS feeds with dedup and recency filtering."""
    articles = []
    seen = set()
    cutoff = timezone.now() - timedelta(hours=36)

    for feed_cfg in RSS_FEEDS:
        try:
            feed = feedparser.parse(
                feed_cfg["url"],
                request_headers={
                    "User-Agent": "TradeAssist/2.0 (market intelligence bot)"
                },
            )
            if feed.bozo and not feed.entries:
                continue

            for entry in feed.entries[:25]:
                title = getattr(entry, "title", "").strip()
                link = getattr(entry, "link", "")
                summary = (
                    getattr(entry, "summary", "") or getattr(entry, "description", "")
                )[:400]
                if not title:
                    continue

                pub_dt = _parse_dt(entry)
                if pub_dt and pub_dt < cutoff:
                    continue

                key = hashlib.md5(title[:80].encode()).hexdigest()
                if key in seen:
                    continue
                seen.add(key)

                sentiment, score, reason = _score(title, summary)
                cats = _categories(title, summary)
                secs = _sectors(title, summary)
                hi = _high_impact(title, summary)

                articles.append(
                    {
                        "title": title,
                        "url": link,
                        "source": feed_cfg["name"],
                        "summary": summary,
                        "published_at": pub_dt,
                        "sentiment": sentiment,
                        "score": score,
                        "reason": reason,
                        "categories": cats,
                        "sectors": secs,
                        "is_high_impact": hi,
                        "weight": feed_cfg["weight"],
                    }
                )

        except Exception as e:
            logger.debug("RSS fetch failed for %s: %s", feed_cfg["name"], e)

    articles.sort(key=lambda x: x.get("published_at") or timezone.now(), reverse=True)
    return articles[:80]


def _compute_sentiment(articles: list) -> dict:
    recent = articles[:25]
    bull_count = bear_count = neutral_count = 0
    weighted_sum = total_weight = 0.0

    for a in recent:
        w = a.get("weight", 1.0)
        if a["sentiment"] == "BULLISH":
            bull_count += 1
            weighted_sum += a["score"] * w
        elif a["sentiment"] == "BEARISH":
            bear_count += 1
            weighted_sum += a["score"] * w
        else:
            neutral_count += 1
        total_weight += w

    avg = weighted_sum / max(total_weight, 1)
    score = int(max(0, min(100, 50 + avg * 5)))

    if score >= 70:
        label = "BULLISH"
    elif score >= 57:
        label = "MILDLY BULLISH"
    elif score >= 43:
        label = "NEUTRAL"
    elif score >= 30:
        label = "MILDLY BEARISH"
    else:
        label = "BEARISH"

    return {
        "score": score,
        "label": label,
        "bull_count": bull_count,
        "bear_count": bear_count,
        "neutral_count": neutral_count,
        "total": len(recent),
    }


def _get_alert(articles: list) -> Optional[dict]:
    cutoff = timezone.now() - timedelta(hours=2)
    for a in articles:
        if a["is_high_impact"]:
            pub = a.get("published_at")
            if pub and pub > cutoff:
                return {
                    "title": a["title"][:120],
                    "source": a["source"],
                    "sentiment": a["sentiment"],
                    "categories": a["categories"],
                }
    return None


# ── Public API ────────────────────────────────────────────────────────────────


def get_news_intelligence(force: bool = False) -> dict:
    """
    Main entry point — returns (cached) news intelligence bundle.
    Structure: {articles, sentiment, high_impact_alert, news_sentiment_score, last_updated}
    """
    if not force:
        cached = cache.get(CACHE_KEY_BUNDLE)
        if cached:
            return cached

    articles = fetch_articles()

    # Fallback from DB if RSS completely fails
    if not articles:
        try:
            from marketdata.models import MarketNews

            for n in MarketNews.objects.filter(
                published_dt__gte=timezone.now() - timedelta(hours=24)
            ).order_by("-published_dt")[:30]:
                articles.append(
                    {
                        "title": n.title,
                        "url": n.link or "",
                        "source": n.source or "Archive",
                        "summary": n.summary or "",
                        "published_at": n.published_dt,
                        "sentiment": (
                            "BULLISH"
                            if n.sentiment == "Positive"
                            else "BEARISH" if n.sentiment == "Negative" else "NEUTRAL"
                        ),
                        "score": float(n.impact_score) * 5,
                        "reason": "",
                        "categories": list(n.sectors) if n.sectors else [],
                        "is_high_impact": abs(float(n.impact_score)) > 0.5,
                        "weight": 1.0,
                    }
                )
        except Exception:
            pass

    sentiment = _compute_sentiment(articles)
    high_impact_alert = _get_alert(articles)

    bundle = {
        "articles": articles,
        "sentiment": sentiment,
        "high_impact_alert": high_impact_alert,
        "news_sentiment_score": sentiment["score"],
        "last_updated": timezone.now().strftime("%H:%M IST"),
        "total_count": len(articles),
    }
    cache.set(CACHE_KEY_BUNDLE, bundle, CACHE_TTL)
    return bundle


def get_news_sentiment_score() -> int:
    """Quick accessor for the signal engine. Returns 0–100, 50 if unavailable."""
    try:
        cached = cache.get(CACHE_KEY_BUNDLE)
        if cached:
            return cached.get("news_sentiment_score", 50)
        return get_news_intelligence()["news_sentiment_score"]
    except Exception:
        return 50


def save_articles_to_db(articles: list) -> int:
    """Persist fetched articles to MarketNews model (dedup by title)."""
    try:
        from marketdata.models import MarketNews
    except ImportError:
        return 0

    saved = 0
    for a in articles:
        title = a["title"][:500]
        if MarketNews.objects.filter(title=title).exists():
            continue
        try:
            sent_map = {
                "BULLISH": "Positive",
                "BEARISH": "Negative",
                "NEUTRAL": "Neutral",
            }
            MarketNews.objects.create(
                title=title,
                content=a.get("summary", ""),
                source=a.get("source", ""),
                published_dt=a.get("published_at") or timezone.now(),
                link=a.get("url", ""),
                sentiment=sent_map.get(a["sentiment"], "Neutral"),
                impact_score=max(-1.0, min(1.0, a.get("score", 0) / 10)),
                sectors=a.get("categories", []),
                summary=a.get("reason", ""),
            )
            saved += 1
        except Exception as e:
            logger.debug("Failed to save news: %s", e)

    return saved


def compute_sector_sentiment(force: bool = False) -> dict:
    """
    Computes per-sector sentiment from articles.
    Returns dict: {sector_name: {score, label, count, recent_titles, ...}}
    Also includes overall composite score weighted by NIFTY sector weights.
    """
    cached = cache.get(CACHE_KEY_SECTOR)
    if cached and not force:
        return cached

    bundle = get_news_intelligence(force=force)
    articles = bundle.get("articles", [])

    sectors = {}
    for a in articles:
        for sec in a.get("sectors", []):
            if sec not in sectors:
                sectors[sec] = {"articles": [], "total_score": 0.0, "count": 0}
            sectors[sec]["articles"].append(a)
            sectors[sec]["total_score"] += a["score"]
            sectors[sec]["count"] += 1

    result = {}
    for sec, data in sectors.items():
        c = data["count"]
        avg = round(data["total_score"] / max(c, 1), 1)
        # Score 0-100 normalized
        score_0_100 = int(max(0, min(100, 50 + avg * 5)))

        if score_0_100 >= 70:
            label = "BULLISH"
        elif score_0_100 >= 57:
            label = "MILDLY BULLISH"
        elif score_0_100 >= 43:
            label = "NEUTRAL"
        elif score_0_100 >= 30:
            label = "MILDLY BEARISH"
        else:
            label = "BEARISH"

        result[sec] = {
            "score": score_0_100,
            "label": label,
            "count": c,
            "avg_raw": avg,
            "recent": [
                {
                    "title": x["title"][:100],
                    "sentiment": x["sentiment"],
                    "score": x["score"],
                    "source": x["source"],
                }
                for x in data["articles"][:5]
            ],
        }

    # Compute NIFTY-weighted composite
    weighted_sum = 0.0
    total_w = 0.0
    for sec, data in result.items():
        w = SECTOR_WEIGHTS.get(sec, 1)
        weighted_sum += data["score"] * w
        total_w += w

    composite = int(weighted_sum / max(total_w, 1))
    if composite >= 70:
        composite_label = "BULLISH"
    elif composite >= 57:
        composite_label = "MILDLY BULLISH"
    elif composite >= 43:
        composite_label = "NEUTRAL"
    elif composite >= 30:
        composite_label = "MILDLY BEARISH"
    else:
        composite_label = "BEARISH"

    output = {
        "sectors": result,
        "composite": composite,
        "composite_label": composite_label,
        "last_updated": bundle.get("last_updated"),
    }
    cache.set(CACHE_KEY_SECTOR, output, CACHE_TTL)
    return output
