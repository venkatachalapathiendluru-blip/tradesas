"""
"Today's themes" for the news page: the day's market-relevant headlines grouped
by the news engine's own categories (news_engine.CATEGORY_PATTERNS), so the one
story that moved the market (e.g. the 2026-10-07 RBI hike, ~20 articles) reads
as one theme instead of twenty scattered rows.

Each article counts once, under its highest-impact category
(news_engine.CATEGORY_IMPACT). Direction is the sum of the engine's own
per-article scores. The buyer note explains the usual transmission of that kind
of news; it is context, not a trade signal.
"""
from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

THEME_WINDOW = timedelta(hours=24)
MIN_STORIES = 2
NET_DIRECTION = 4.0      # |sum of scores| needed to call a theme BULLISH / BEARISH

LABELS = {
    "RBI_POLICY": "RBI & rates", "FED_POLICY": "US Fed", "USD_INR": "Rupee & FX",
    "CRUDE_OIL": "Crude oil", "FII_FLOW": "FII flows", "GEOPOLITICAL": "Geopolitics",
    "TRADE_WAR": "Tariffs & trade", "US_MARKETS": "US markets", "GLOBAL_CUES": "Global cues",
    "DOMESTIC_MACRO": "Indian economy", "EARNINGS": "Earnings", "BANKING": "Banks",
    "BUDGET": "Budget & fiscal", "MONSOON": "Monsoon", "LIQUIDITY": "Flows & IPOs", "GOLD": "Gold",
}

# (category, direction) → what it usually means for an index option buyer
NOTES = {
    ("RBI_POLICY", "BEARISH"): "Tighter policy hits rate-sensitive banks, NBFCs, autos and realty first — BANKNIFTY usually leads the move. Avoid fresh calls until banks stabilise.",
    ("RBI_POLICY", "BULLISH"): "Easier policy lifts banks, autos and realty — BANKNIFTY tends to lead; calls on dips are favoured.",
    ("FED_POLICY", "BEARISH"): "A hawkish Fed means FII outflow and rupee pressure — gap-down risk at the open.",
    ("FED_POLICY", "BULLISH"): "A dovish Fed supports FII inflows and IT stocks — supportive for the open.",
    ("USD_INR", "BEARISH"): "A weak rupee helps IT exporters but raises FII selling pressure on NIFTY and banks.",
    ("USD_INR", "BULLISH"): "A firmer rupee eases FII selling — supportive for banks and the index.",
    ("CRUDE_OIL", "BEARISH"): "Costlier crude hurts OMCs, paints, airlines and the rupee; adds inflation risk.",
    ("CRUDE_OIL", "BULLISH"): "Cheaper crude helps OMCs, paints, airlines and the rupee.",
    ("FII_FLOW", "BEARISH"): "Foreign selling drags heavyweights and banks — rallies tend to fade.",
    ("FII_FLOW", "BULLISH"): "Foreign buying supports dips in the index heavyweights.",
    ("GEOPOLITICAL", "BEARISH"): "Risk-off: VIX and premiums rise. Size down; sharp gaps both ways are possible.",
    ("TRADE_WAR", "BEARISH"): "Tariff risk weighs on exporters and sentiment; headline-driven gaps are common.",
    ("US_MARKETS", "BEARISH"): "Weak Wall Street usually sets a softer opening — check GIFT Nifty before 9:15.",
    ("US_MARKETS", "BULLISH"): "Strong Wall Street usually sets a firmer opening — check GIFT Nifty before 9:15.",
    ("GLOBAL_CUES", "BEARISH"): "Global cues point to a weaker open.",
    ("GLOBAL_CUES", "BULLISH"): "Global cues point to a firmer open.",
    ("EARNINGS", "BEARISH"): "Mostly stock-specific; moves the index only if heavyweights disappoint.",
    ("EARNINGS", "BULLISH"): "Mostly stock-specific; moves the index only if heavyweights beat.",
}
MIXED_NOTE = "No clear lean in these headlines — let the price reaction decide before acting."


def _primary_category(cats):
    from marketdata.news_engine import CATEGORY_IMPACT

    known = [c for c in cats or [] if c in CATEGORY_IMPACT]
    return max(known, key=lambda c: CATEGORY_IMPACT[c]) if known else None


def build_themes(articles, now=None, limit=5):
    """List of theme dicts, most important first (story count × category impact)."""
    from marketdata.news_engine import CATEGORY_IMPACT

    now = now or timezone.now()
    groups = {}
    for a in articles or []:
        if not a.get("is_market_relevant", True):
            continue
        pub = a.get("published_at")
        if pub is not None and pub < now - THEME_WINDOW:
            continue
        cat = _primary_category(a.get("categories"))
        if cat:
            groups.setdefault(cat, []).append(a)

    themes = []
    for cat, items in groups.items():
        if len(items) < MIN_STORIES:
            continue
        net = round(sum(float(a.get("score") or 0) for a in items), 1)
        bull = sum(1 for a in items if a.get("sentiment") == "BULLISH")
        bear = sum(1 for a in items if a.get("sentiment") == "BEARISH")
        direction = "BULLISH" if net >= NET_DIRECTION else "BEARISH" if net <= -NET_DIRECTION else "MIXED"
        lead = sorted(
            items,
            key=lambda a: (bool(a.get("is_high_impact")), abs(float(a.get("score") or 0)), float(a.get("impact") or 0)),
            reverse=True,
        )[:3]
        themes.append({
            "category": cat,
            "label": LABELS.get(cat, cat.replace("_", " ").title()),
            "count": len(items),
            "bull": bull,
            "bear": bear,
            "net": net,
            "direction": direction,
            "note": NOTES.get((cat, direction), MIXED_NOTE),
            "lead": [{"title": a["title"], "url": a.get("url"), "source": a.get("source"),
                      "sentiment": a.get("sentiment")} for a in lead],
            "_rank": len(items) * CATEGORY_IMPACT.get(cat, 1),
        })
    themes.sort(key=lambda t: t["_rank"], reverse=True)
    for t in themes:
        t.pop("_rank")
    return themes[:limit]
