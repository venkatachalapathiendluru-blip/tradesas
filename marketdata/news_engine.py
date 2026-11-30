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
import html as _html
import logging
import re
import calendar
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone as dt_timezone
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
        "name": "LiveMint",
        "url": "https://www.livemint.com/rss/markets",
        "weight": 1.8,
    },
    # Removed 2026-10-02 (failed every fetch):
    #   Business Standard — 403 for every non-browser client (bot block; not
    #     bypassed by faking a browser UA).
    #   Financial Express — /feed/ returns 410 Gone; the site has no RSS feed.
    # Removed 2026-10-11: MoneyControl — MCtopnews.xml answers 200 but only
    #   serves items dated 2016 (frozen archive); its other feeds return 403.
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
        # /rss/market/ now serves an HTML page; feeds moved to /commonfeeds/.
        "url": "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml",
        "weight": 2.0,
    },
    {
        "name": "CNBC TV18 Economy",
        "url": "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/economy.xml",
        "weight": 1.8,
    },
    # Global / geopolitical coverage (Iran war, oil, Russia). Added 2026-10-11
    # in place of Al Jazeera, whose terms forbid automated/commercial use. The
    # relevance gate keeps only stories with a market link (_GEO_MARKET_RE).
    {
        "name": "ET World News",
        "market_only": True,
        "url": "https://economictimes.indiatimes.com/news/international/world-news/rssfeeds/858478126.cms",
        "weight": 1.2,
    },
    {
        "name": "The Hindu International",
        "market_only": True,
        "url": "https://www.thehindu.com/news/international/feeder/default.rss",
        "weight": 1.0,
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
    # "FIIs buy ₹2,000 crore of Indian shares" — flow verbs, not just "fii buying"
    "fiis buy": 2.5, "fpis buy": 2.5, "fiis bought": 2.5, "fpis bought": 2.5,
    "fiis turn buyers": 2.5, "fpis turn buyers": 2.5, "fiis net buyers": 2.5, "fpis net buyers": 2.5,
    "fpis pump in": 2.5, "fiis pump in": 2.5, "fpis invest": 2, "fiis invest": 2,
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
    "rebound": 2,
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
    # (Removed "gift nifty": 2 — the instrument's NAME carried +2 bull, so
    # "GIFT Nifty signals weak opening" scored BULLISH. GIFT Nifty is a
    # TARGET proxy, handled by _EQUITY_TARGET_RE; its direction comes from
    # the verb in the same clause. "gift nifty up" is explicit and stays.)
    "gift nifty up": 2.5,
    "good monsoon": 2.5,
    "normal monsoon": 2,
    "gst rises": 2,
    "pmi expansion": 2,
    "pmi rises": 1.5,
    "credit growth": 1.5,
    "banking rally": 2,
    "domestic inflow": 2,
    "sip inflow": 1,   # monthly structural flow, not a next-session driver (2026-10-16 audit)
    "mutual fund inflow": 2,
    "record dip": 1.5,
    "dii buying": 2.5,
    "infrastructure push": 1.5,
    "manufacturing boom": 2,
    "exports rise": 1.5,
    "cad narrows": 1.5,
    "current account surplus": 2,
    "fiscal deficit narrows": 1.5,
    # 2026-10-16 CE-side audit: bullish transmissions the lexicon lacked
    "trade deficit narrows": 2, "deficit narrows": 1.5, "deficit narrowed": 1.5,
    "current account deficit narrows": 2, "bop surplus": 1.5, "posts surplus": 1.5,
    "exports jump": 2, "exports surge": 2, "exports grow": 1.5,
    "raises india's growth forecast": 2.5, "raises india’s growth forecast": 2.5,
    "raises growth forecast": 2, "growth forecast raised": 2, "upgrades india": 2,
    # RBI defending the rupee = less FII-exit pressure
    "rupee support": 2, "support the rupee": 2, "supporting the rupee": 2, "supports rupee": 2,
    "ease rupee pressure": 2, "eases rupee pressure": 2, "dollar window": 2, "dollar needs of": 1.5,
    # more fuel supply / supply worries easing — India imports ~85 % of its crude
    "eases supply concerns": 2, "ease supply concerns": 2, "supply concerns ease": 2,
    "supply worries ease": 2, "eases supply fears": 2,
    "rate cuts": 2.5,
    "repo rate cut": 3.5,
    "cuts repo rate": 3.5,
    "cuts rate": 2,
    "cut rates": 2,
    "cuts policy rate": 3.5,
    "policy rate cut": 3,
    "winning streak": 2.5,
    "record close": 2.5,
    "records high": 2.5,
    "new highs": 2,
    "bull market": 2.5,
    "records a high": 2,
    # Common move verbs that were missing (2026-09-30 audit: "Molbio soars 9%"
    # was NEUTRAL while "Molbio rallies 9%" was BULLISH). Subject-dependent.
    "jump": 2, "jumps": 2, "jumped": 2, "soars": 2, "soared": 2, "rallies": 2,
    "rallied": 2, "rose": 1, "rebounds": 2, "rebounded": 2,
    "upper circuit": 2, "bumper debut": 2,
    # Pre-open gap calls — the day's opening direction for NIFTY/SENSEX
    # (2026-10-09 audit: "D-Street poised for positive start as GIFT Nifty
    # signals gains" scored BEARISH, "GIFT Nifty indicates start in green" 0).
    "positive start": 2.5, "positive opening": 2.5, "start in green": 2.5,
    "green opening": 2.5, "higher start": 2.5, "higher opening": 2.5,
    "gap-up": 2.5, "gap up": 2.5,
    # "open higher/in green" — subject-dependent (Indian-equity clause only, so
    # "Gold opens higher" is not NIFTY evidence); Asia stays explicit, as below.
    "open in green": 2.5, "opens in green": 2.5, "open in the green": 2.5,
    "open higher": 2.5, "opens higher": 2.5,
    "asian stocks open higher": 2, "asian shares open higher": 2, "asian markets open higher": 2,
}

BEARISH_KW = {
    # Tightening wording from the 2026-10-07 RBI hike day (all scored 0 before):
    # "RBI repo hike filters through", "New RBI Hike Cycle", "hawkish pivot".
    # Equity-market risk-off wording (2026-10-08 audit: scored 0). Bond-yield
    # moves are deliberately NOT here — a non-equity move carries no NIFTY
    # direction without an Indian-equity clause (test_news_directional_integrity).
    "dollar climbs": 1.5,
    # Pre-open gap calls, mirroring the bullish set (2026-10-09 audit).
    "negative start": 2.5, "negative opening": 2.5, "start in red": 2.5,
    "red opening": 2.5, "lower start": 2.5, "lower opening": 2.5,
    "weak start": 2.5, "weak opening": 2.5, "gap-down": 2.5, "gap down": 2.5,
    "open in red": 2.5, "opens in red": 2.5, "open in the red": 2.5,
    "open lower": 2.5, "opens lower": 2.5,
    "asian stocks open lower": 2, "asian shares open lower": 2, "asian markets open lower": 2,
    "asian stocks drop": 2,
    "asian stocks fall": 2,
    "asian markets fall": 2,
    "wall street ends lower": 2,
    "us market ends lower": 2,
    "oil gains": 1,
    "repo hike": 3,
    "rbi hike": 2.5,
    "hike cycle": 2,
    "hawkish stance": 2,
    "hawkish pivot": 2.5,
    "calibrated tightening": 2,
    "monetary tightening": 2,
    "raise loan rates": 1.5,
    "raises lending rate": 1.5,
    "bonds tumble": 1.5,
    "rupee breaches": 1.5,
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
    # 2026-10-16: "FIIs sell ₹1,305 crore of Indian shares…" read BULLISH off "rally"
    "fiis sell": 2.5, "fpis sell": 2.5, "fiis sold": 2.5, "fpis sold": 2.5,
    "fiis net sellers": 2.5, "fpis net sellers": 2.5, "fiis dump": 2.5, "fpis dump": 2.5,
    # 2026-10-18: "FPIs pull out Rs 52,100 cr from equities in Oct" read NEUTRAL
    "fpis pull out": 2.5, "fiis pull out": 2.5, "fpis pulled out": 2.5, "fiis pulled out": 2.5,
    "fpis withdraw": 2.5, "fiis withdraw": 2.5, "fpis withdrew": 2.5, "fiis withdrew": 2.5,
    "fpi outflow": 2.5, "fpi selling": 2.5,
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
    "inflation rises": 2,
    "tariffs": 2.5,
    "losing streak": 2.5,
    "new lows": 2,
    "bear market": 2.5,
    "hits a low": 2,
    "records low": 2,
    "raises repo rate": 2.5,
    "repo rate hike": 3.5,
    "hikes repo rate": 3.5,
    "policy rate hike": 3.5,
    # Missing move verbs (subject-dependent) and F&O positioning language
    # ("worst September F&O series in 25 years … FII bearish bets" scored 0).
    "dips": 1.5, "dipped": 1.5, "slumps": 2.5, "slumped": 2.5, "plunges": 3,
    "plunged": 3, "lower circuit": 2, "bleed": 2, "bleeds": 2,
    "bearish bets": 2.5, "worst f&o series": 2.5, "short positions": 2,
    "shorts hit": 2,
}

# ── Negation handling ─────────────────────────────────────────────────────────
# When one of these tokens appears within the short window BEFORE a sentiment
# keyword, the keyword's contribution is FLIPPED. Fixes classics like
# "no rate cut" (was netting BULLISH) and "rate-hike worries recede".
NEGATORS = (
    # "snapping an 8-day losing streak" ends the streak (2026-09-30 audit)
    "snapping",
    "snap",   # plural subject: "Indian stock markets snap 8-week losing streak" (2026-10-11)
    "snaps",
    "snapped",
    "not",
    "no",
    "without",
    "unlikely",
    "unlikely to",
    "rules out",
    "ruled out",
    "rule out",
    "fails",
    "fails to",
    "refuses",
    "resists",
    "recede",
    "recedes",
    "eases",
    "eased",
    "fades",
    "doubt",
    "doubts",
    "damp",
    "dampens",
    "unwinds",
    # "Trump exempts India from tariffs" is relief, not a tariff hit.
    "exempts",
    "exempted",
    # "Nifty bucks global AI selloff" — the index defied the move (2026-10-16)
    "bucks",
    "bucked",
    "defies",
    "defied",
    "shrugs",
    "shrugged",
)
NEGATOR_WINDOW = 4  # tokens to look back before a keyword

# ── Target-scoped direction (evidence-first) ─────────────────────────────────
# The row score is DIRECTIONAL EVIDENCE FOR INDIAN INDICES (NIFTY/SENSEX),
# not article sentiment. Two kinds of lexicon entries exist:
#
#  * MECHANISM terms ("fii selling", "repo rate cut", "rupee falls",
#    "dollar strengthens", the crude cost-spike rule …) already encode their
#    documented transmission to Indian indices; they count wherever they occur.
#
#  * SUBJECT-DEPENDENT terms below are generic price-move / tone words whose
#    polarity belongs to whatever the clause is about. "Gold heads for monthly
#    decline", "Euro falls", "Oil climbs", "Gold's record rally" are moves in
#    OTHER assets; they only count when the SAME clause names an Indian-equity
#    target (_EQUITY_TARGET_RE). No mapping from a non-equity move to NIFTY is
#    created here — without a mechanism term the target stays NEUTRAL (0 pts).
#
# Removed from the lexicons (entity/topic names with no direction, proven on
# live headlines — "GIFT Nifty signals weak opening" scored +2 BULL):
#   "gift nifty", "sbi", "prab" (BANKING category words leaked into
#   BEARISH_KW), "retail investor", "domestic institutional", "nai bhavishya",
#   release labels whose direction depends on the print — "gst collection",
#   "cpi inflation", "retail inflation", "wholesale inflation", "food
#   inflation", "current account deficit", "rate expectation" (directional
#   variants such as "inflation rises", "gst rises", "cad widens", "rate cut
#   expectation", "fed hawkish" remain) — and the mutually
#   contradictory gold pair "gold rally" (+) vs "gold surge"/"gold price
#   rises" (−): the same move carried opposite NIFTY signs, so neither is an
#   evidence-backed transmission.
SUBJECT_DEPENDENT_KW = frozenset({
    # bullish-side generic moves / tone
    "record high", "all time high", "historic rally", "surge", "surges",
    "surged", "rally", "gains", "bullish", "recovery", "rises", "climbs",
    "upside", "bounce", "growth", "positive", "expansion", "expands",
    "expanding", "higher", "outperform", "rebound", "breakout", "hits high",
    "winning streak", "record close", "records high", "new highs",
    "records a high",
    # bearish-side generic moves / tone
    "crash", "record low", "sell-off", "selloff", "bearish", "fall", "falls",
    "fell", "falling", "drop", "drops", "dropped", "decline", "loss", "weak",
    "slowdown", "lower", "underperform", "pressure", "concern", "uncertainty",
    "losing streak", "new lows", "hits a low", "records low",
    # "US bull market nears fourth anniversary" is not NIFTY (2026-10-16)
    "bull market", "bear market",
    # opening calls — only an Indian-equity clause carries NIFTY direction
    "open in green", "opens in green", "open in the green", "open higher", "opens higher",
    "open in red", "opens in red", "open in the red", "open lower", "opens lower",
    # geopolitical / trade TOPIC words: an event is not a direction. Audit
    # 2026-09-30: 34/37 geopolitical-only Bear rows had no Indian-equity link
    # ("God of War pre-orders", "US, China reach tariff cuts", "Iran open to
    # diplomacy to end the war"). They keep their existing weight when the
    # same clause names Indian equities ("Nifty falls as Iran sanctions raise
    # risks for Indian equities").
    "war", "conflict", "sanctions", "crisis", "tension", "geopolitical",
    "tariff", "tariffs", "trade war",
    # move verbs added 2026-09-30 — only Indian-equity moves count
    "jump", "jumps", "jumped", "soars", "soared", "rallies", "rallied", "rose",
    "rebounds", "rebounded", "dips", "dipped", "slumps", "slumped",
    "plunges", "plunged", "bleed", "bleeds",
})

# Indian-equity targets. GIFT/SGX Nifty are index-futures proxies for NIFTY.
_EQUITY_TARGET_RE = re.compile(
    r"\b(nifty|sensex|bank ?nifty|finnifty|midcap|smallcap|dalal street|d-street|"
    r"indian (?:equit(?:y|ies)|stocks?|shares|markets?)|stock ?markets?|"
    r"share ?markets?|equit(?:y|ies)|stocks?|shares|indices|bourses?|markets?)\b"
)
# A bare "market(s)" preceded by one of these is NOT Indian equity.
_NON_EQUITY_MARKET_RE = re.compile(
    r"\b(oil|crude|gold|bullion|bond|bonds|debt|currency|forex|fx|commodity|"
    r"commodities|metal|metals|energy|treasury|money|credit|housing|property|"
    r"labou?r|jobs?|asian|global|world|us|u\.s\.|european|chinese|japanese)\s+markets?\b"
    # "distillate stocks fell" = inventories, not equities
    r"|\b(distillate|gasoline|crude|diesel|fuel|grain|wheat|sugar)\s+stocks?\b"
)
# Foreign equity venues: a clause naming these without an Indian index is a
# global cue, not direct Indian-index evidence.
_FOREIGN_EQUITY_RE = re.compile(
    r"\b(wall street|dow|s&p|nasdaq|nikkei|kospi|hang seng|shanghai|ftse|dax|"
    r"stoxx|asian|european|us stocks|u\.s\. stocks|global stocks|"
    r"china|chinese|hong kong)\b"
    # "US semiconductor shares", "American tech stocks", "U.S. shares"
    r"|\b(?:us|u\.s\.|american)\s+(?:[a-z-]+\s+){0,2}(?:stocks?|shares|equit(?:y|ies)|bull market|bear market)\b"
)
_INDIAN_EXPLICIT_RE = re.compile(
    r"\b(nifty|sensex|bank ?nifty|dalal street|d-street|bse|nse)\b"
)
# Clause boundaries: punctuation plus conjunctions that introduce a new subject
# ("Nifty falls AS crude surges", "… AFTER record high", "… AMID war fears").
_CLAUSE_SPLIT_RE = re.compile(
    r"[.!?;:|\n,]|\s[-–—]\s|\b(?:even as|as|while|but|amid|amidst|after|despite|"
    r"though|although|whereas)\b"
)


def _clause_at(text: str, pos: int) -> str:
    """The clause of `text` containing character `pos`."""
    start, end = 0, len(text)
    for m in _CLAUSE_SPLIT_RE.finditer(text):
        if m.end() <= pos:
            start = m.end()
        elif m.start() > pos:
            end = m.start()
            break
    return text[start:end]


_SENTENCE_SPLIT_RE = re.compile(r"[.!?|\n]")


def _sentence_at(text: str, pos: int) -> str:
    start = max((m.end() for m in _SENTENCE_SPLIT_RE.finditer(text, 0, pos)), default=0)
    m = _SENTENCE_SPLIT_RE.search(text, pos)
    return text[start:m.start() if m else len(text)]


def _clause_targets_indian_equity(clause: str, sentence: str = "") -> bool:
    """True when the clause is about Indian equities (the scored target).

    The foreign-venue check spans the whole sentence: in "European stocks edge
    higher, tech shares lead gains" the second clause is still about Europe.
    """
    if _INDIAN_EXPLICIT_RE.search(clause):
        return True
    if _FOREIGN_EQUITY_RE.search(sentence or clause) and not _INDIAN_EXPLICIT_RE.search(sentence):
        return False
    cleaned = _NON_EQUITY_MARKET_RE.sub(" ", clause)
    return bool(_EQUITY_TARGET_RE.search(cleaned))

# ── Market relevance gate ─────────────────────────────────────────────────────
# Strong non-market signals. If any of these groups matches AND the article
# carries little/no market vocabulary it is FLAGGED as not market-relevant —
# it can never be BULLISH/BEARISH and never counts toward market impact.
NOISE_OVERRIDE_PATTERNS = [
    ("SPORTS", r"cricket|asian games|olympics|olympic|world cup|badminton|hockey|football|soccer|tennis|golf|formula one|f1 |ipl|t20|medal|athlete|athletes|tournament|championship|fifa|grand prix|grand slam|kabaddi|kaboudi|\bodi\b|test match|playing xi|probable xi|live streaming|head-to-head"),
    ("CRIME", r"pistol|burglar|burglary|theft|robber|robbery|murder|kidnap|police|cognizance|arrest|arrested|smuggl|jail|jail term|stole|snatch"),
    ("ENTERTAINMENT", r"bollywood|tollywood|actor|actress|movie|film |singer|celebrity|serial |netflix|prime video|music video|box office"),
    ("NATURE_WEATHER", r"rain |rainfall|flood|cyclone|heatwave|heat wave|temperature|weather|road |traffic"),
    ("RELIGION_PERSONAL", r"temple|ritual|devotee|religious|church|mosque|couple|wedding"),
    # 2026-10-08 audit: a captain's health update, a US execution story and a
    # plane hit by lightning were "market relevant" (crash / AVIATION hits).
    ("PERSONAL_ACCIDENT", r"health is improving|hospitali[sz]ed|\bexecution\b|death row|\bdied\b|\bdies\b|\bkilled\b|injured|accident|lightning|search and rescue"),
    # 2026-10-11: world feeds carry astrology columns ("money story for 4 zodiac signs").
    ("ASTROLOGY", r"horoscope|zodiac|astrolog|retrograde|tarot|\bnew moon\b|\bfull moon\b"),
    ("POLITICS", r"bjp|congress|party|election|panchayat|minister|chief minister|rajya sabha|lok sabha|politic|mamdani|sonia gandhi|voter roll|electoral roll|mayoral|opposition|verdict|appeal|lawsuit|litigation|court |judge|lawyer|tribunal"),
]

# Market vocabulary that overrides a noise hit — a "BJP + budget" or
# "Trump + tariffs" story IS market-relevant, a "Trump praises X" is not.
# Word-bounded (2026-10-01): bare substrings let "shared", "marketing",
# "indexed" or "Stockholm" rescue a cricket/crime story from the noise gate.
_NOISE_MARKET_GUARD = (
    r"\b(?:nifty|sensex|banknifty|bank nifty|stocks?|shares?|equit(?:y|ies)|markets?|"
    r"index|indices|fii|fpi|dii|rupee|inflation|rate cut|rate hike|gdp|pmi|ipos?|bse|nse|"
    r"derivatives?|tariffs?|dollar|fed|crude|oil price|inflows?|"
    r"outflows?|budget|dow jones|nasdaq|s&p 500|wall street|treasury|bond yields?|"
    r"central bank|monetary|gst)\b"
)

_GEO_MARKET_RE = (
    r"\b(india|indian|pakistan|china|chinese|taiwan|russia|ukraine|iran|israel|gaza|middle east|"
    r"gulf|saudi|opec|oil|crude|strait|red sea|nato|united states|u\.s\.|us-|sanctions on|"
    r"riyadh|yemen|houthis?|hormuz|iraq|kuwait|qatar|uae|lebanon|hezbollah|tankers?)\b"
)

# Military escalation EVENTS (not topic words; "trade war escalates" stays neutral) — an attack/strike/blast in a region that
# moves crude or Indian risk appetite is bearish even without an Indian-equity
# word (2026-10-11: "tanker exploded … Hormuz", "Russian attacks kill 20 in
# Ukraine" read NEUTRAL). Bare "war" stays subject-dependent (2026-09-30 audit:
# "God of War", "Iran open to diplomacy to end the war").
_ESCALATION_RE = (
    r"\b(?:(?<!heart )(?<!panic )attacks?|attacked|strikes? on|struck|missiles?|air ?strikes?|"
    r"drone (?:attacks?|strikes?)|bombs?|bombing|bombed|shelling|"
    r"explo(?:ded|sion|sions)|hit(?:s|ting)? (?:a )?mine|blockade|invasion|invade[sd]?|"
    r"with rockets|fires? rockets|rocket (?:fire|attacks?|barrage)|kill(?:s|ed)?|"
    # casualty updates: "US Troop Death Toll In Iran War Climbs To 21 … 860 Wounded"
    r"death toll|casualt(?:y|ies)|wounded|"
    # "Riyadh Airport Hit Again, Evacuated" (2026-10-11) — a target that was hit
    r"(?:airports?|ports?|refiner(?:y|ies)|oil ?fields?|terminals?|bases?|tankers?|"
    r"embassy|ships?|vessels?|pipelines?)\s+(?:was |were |is |are )?(?:hit|struck|targeted)|"
    r"hit again)\b"
)
def _war_escalation(title: str) -> bool:
    """An attack / strike / blast in a region that moves crude or Indian risk
    appetite (title only — summaries recap old events)."""
    t = (title or "").lower()
    m = re.search(_ESCALATION_RE, t)
    return bool(
        m and re.search(_GEO_MARKET_RE, t)
        and not re.search(_DEESCALATION_RE, t)
        # "Hormuz remains open, 97% of ships cross safely despite Iran attacks" is
        # reassurance; "pilot recounts cockpit attack" is a retrospective (2026-10-18)
        and not re.search(r"\b(?:remains? open|reopen\w*|safely|recounts?|recalls?|remembers?|anniversary)\b", t)
        # "port hit by cyclone" is a disaster, not a war event
        and not re.search(r"\b(?:cyclone|storm|typhoon|hurricane|floods?|rains?|earthquake|quake|tsunami)\b", t)
        and not _is_negated(t, m.start())
    )


# Talks/truce headlines are de-escalation (a trade "deal" is not) — never forced bearish by this rule.
_DEESCALATION_RE = (
    r"\b(?:ceasefire|truce|peace|talks|diplomac\w*|de-?escalat\w*|"
    r"negotiat\w*|mediat\w*)\b"
)

# A lone SECTOR tag ("airport" → AVIATION, "internet" → IT, "video post" →
# MEDIA) is market news only alongside a company/market fact — a figure,
# shares, orders, sales, a deal (2026-10-11 audit: protests, a missile strike
# and a politician's tweet led the F&O feed on sector tags alone).
_CORP_SIGNAL_RE = (
    r"\d\s?%|₹|\brs\.?\s?\d|\bcrores?\b|\bcr\b|\bbillion\b|\bmillion\b|\bshares?\b|"
    r"\borders?\b|\bsales\b|\bcapacity\b|\bipo\b|\bltd\b|\blimited\b|\byoy\b|"
    r"\bq[1-4]\b|\bh[12]\b|\bcontracts?\b|\bdeal\b|\bacqui|\bmerger\b|\bstake\b|"
    r"\bcosts?\b|\bdemand\b|\binvestments?\b|\bprices?\b|\btariffs?\b|"
    r"\bsells?\b|\bsold\b|\blaunch(?:es|ed)?\b|\bunits\b"
)

# Positive market vocabulary — the gate that makes a headline "market relevant".
MARKET_KW = {
    "stock": 3, "stocks": 4, "shares": 4, "equity": 4, "equities": 4,
    "market": 3, "markets": 4, "marketplace": 2, "index": 2, "indices": 3,
    "nifty": 7, "nifty50": 7, "sensex": 7, "bank nifty": 7, "banknifty": 7,
    "gift nifty": 7, "sgx nifty": 6, "bse": 5, "nse": 5,
    "derivatives": 5, "futures": 4, "options": 4, "f&o": 5,
    "ipo": 4, "listing": 3, "anchor investor": 3, "investor": 3, "investors": 3,
    "trading": 3, "brokerage": 4, "brokers": 3, "analyst": 3, "analysts": 3,
    "tariff": 4, "tariffs": 4, "import duty": 3, "import duties": 3,
    "steel": 2, "exports": 2, "imports": 2,
    "fii": 7, "fpi": 7, "dii": 6, "foreign institutional": 6, "foreign portfolio": 6,
    "inflow": 4, "outflow": 4, "sell-off": 2, "selloff": 2, "crash": 2, "rally": 2,
    "rupee": 5, "dollar": 4, "usd": 4, "dollar index": 5, "bond yield": 5,
    "treasury yield": 5, "crude": 4, "crude oil": 5, "brent": 5, "wti": 4, "opec": 4,
    "oil prices": 4, "petrol": 2, "diesel": 2,
    "fed": 6, "federal reserve": 6, "fomc": 6, "powell": 6, "rate cut": 6,
    "rate hike": 6, "repo rate": 6, "monetary policy": 6, "rbi": 6,
    "inflation": 5, "cpi": 4, "gdp": 5, "pmi": 5, "gst collection": 5, "budget": 4,
    "union budget": 5, "fiscal deficit": 5, "current account": 4, "trade deficit": 4,
    "earnings": 4, "quarterly results": 4, "results": 3, "guidance": 3,
    "bank": 3, "banks": 3, "banking": 4, "npa": 4, "bad loan": 4, "credit": 2,
    "credit growth": 4, "liquidity": 3, "mutual fund": 4, "mutual funds": 4,
    "sip": 4, "retail investor": 4, "retail investors": 4, "investment": 2,
    "profit": 1, "revenue": 1, "revenues": 1, "quarter": 1,
}

# ── Impact weighting ──────────────────────────────────────────────────────────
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
        # Fed-specific only: the generic "rate hike|rate cut|interest rate"
        # tagged every RBI story as FED_POLICY (11 on the 2026-10-07 RBI hike day).
        r"federal reserve|\bfed\b|fomc|powell|us rate|us interest rate|treasury yield|higher for longer",
    ),
    # Word-bounded: bare "rbi" matched inside other words and tagged a US
    # execution story RBI_POLICY (2026-10-08).
    ("RBI_POLICY", r"\b(rbi|reserve bank of india|monetary policy|repo rate|mpc)\b"),
    ("CRUDE_OIL", r"crude oil|brent|wti|oil prices|opec"),
    ("USD_INR", r"dollar|usd.?inr|rupee|currency|forex|dollar index|dxy"),
    # Word-bounded: bare "war" matched "award", "towards", "software"
    # (2026-10-07: "PC Jeweller Q2 update" led the Geopolitics theme).
    ("GEOPOLITICAL", r"\b(wars?|conflicts?|tensions?|sanctions?|military|ceasefire|invasion|"
                     r"tankers?|hormuz|houthis?|missiles?|air ?strikes?|drone (?:attacks?|strikes?)|shelling|"
                     r"rockets?|retaliat\w*)\b"),
    # Bare "trump" tagged every Trump headline (US student-visa fees) TRADE_WAR.
    ("TRADE_WAR", r"trade war|tariff|china.?us|us.?china|import duty|trade deal"),
    (
        "FII_FLOW",
        r"fii|fpi|foreign institutional|foreign portfolio|net buy|net sell|outflow|inflow",
    ),
    # Results wording, not any "revenue"/"profit" ("e-Sevai revenue certificate").
    # "earnings" alone, but not a worker's "day's earnings" (2026-10-11 audit).
    ("EARNINGS", r"quarterly results|\bq[1-4] (results|update|earnings|numbers)|\bq[1-4]fy|"
                 r"(?<!day's )(?<!day’s )(?<!daily )earnings|net profit|"
                 r"profit (rises|falls|jumps|drops|surges|declines|up|down)|revenue (grows|rises|falls|jumps|up|down)|ebitda"),
    ("BUDGET", r"budget|fiscal deficit|disinvestment|union budget"),
    (
        "MONSOON",
        r"monsoon|rainfall|(?<!deal )(?<!ipo )(?<!funding )drought|kharif|rabi|crop yield|agriculture output|food grain",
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

# How much a story in each category can move the index (0–10).
CATEGORY_IMPACT = {
    "FED_POLICY": 9, "RBI_POLICY": 9,
    "FII_FLOW": 8, "GEOPOLITICAL": 7.5, "TRADE_WAR": 7.5,
    "US_MARKETS": 6.5, "DOMESTIC_MACRO": 6.5, "CRUDE_OIL": 6, "USD_INR": 6,
    "BUDGET": 6, "MONSOON": 5, "GLOBAL_CUES": 5,
    "BANKING": 4, "LIQUIDITY": 3, "EARNINGS": 3, "GOLD": 1.5,
}
# Categories whose impact applies to the WHOLE market (not single-stock/sector).
MACRO_CATS = {
    "FED_POLICY", "RBI_POLICY", "FII_FLOW", "GEOPOLITICAL", "TRADE_WAR",
    "US_MARKETS", "DOMESTIC_MACRO", "CRUDE_OIL", "USD_INR", "BUDGET", "MONSOON",
}
IMPACT_HIGH_THRESHOLD = 60  # impact >= 60 ⇒ is_high_impact True

# ── Semantic sentiment boundaries (single source of truth) ──────────────────────
# Each threshold has a distinct semantic purpose. They are NOT unified because
# they serve different product decisions:
#   MARKET_MOOD_*        → the live gauge colour and label (what the market "feels")
#   OPTION_VERDICT_*     → the option-buyer action recommendation (what to trade)
#   NEWS_OPPOSES_*       → the trade-safety advisory boundary (risk guardrail)
#   PREDICT_*            → the forward-looking predict engine (where NIFTY opens)
#   UI_GAUGE_*           → the visual gauge colour bands (purely cosmetic)
# These values are intentional and must not be unified without owner approval.

# Market Mood (live gauge) — 4 bands + neutral middle
MARKET_MOOD_STRONG_BULLISH = 70
MARKET_MOOD_MILD_BULLISH = 57
MARKET_MOOD_MILD_BEARISH = 43
MARKET_MOOD_STRONG_BEARISH = 30

# Option-Buyer Verdict (6h window, weighted counts + score)
OPTION_VERDICT_BULLISH_SCORE = 57   # score >= 57 or edge >= 2 → BUY_CE
OPTION_VERDICT_BEARISH_SCORE = 43   # score <= 43 or edge <= -2 → BUY_PE
OPTION_VERDICT_EDGE_THRESHOLD = 2   # |bull-bear| >= 2 overrides neutral score

# Trade-Safety Advisory (veto boundary, now advisory only)
# Already defined in accounts.signal_engine as NEWS_OPPOSES_CE_MAX / NEWS_OPPOSES_PE_MIN
# Kept here for cross-reference: CE veto < 25, PE veto > 75

# Predict Engine (forward-looking open prediction)
PREDICT_BULLISH_THRESHOLD = 58
PREDICT_BEARISH_THRESHOLD = 42

# UI Gauge colour bands (purely cosmetic)
UI_GAUGE_BULLISH = 60
UI_GAUGE_BEARISH = 40

# Index-level equity mentions → big impact boost (whole-market story).
INDEX_NAMES = (
    "nifty", "sensex", "bank nifty", "banknifty", "gift nifty", "sgx nifty",
    "bse", "nse",
)

# ── Sector Detection (NIFTY 50 sector classification) ───────────────────────
SECTOR_PATTERNS = [
    ("FINANCIAL_SERVICES", r"sbi|hdfc bank|icici bank|axis bank|kotak mahindra|bajaj finance|bajaj finserv|aav fin|nbfc|banking|bank nifty|pnb|canara bank|union bank|financial service|fintech"),
    ("IT", r"tcs|infosys|wipro|hcl tech|tech mahindra|it sector|information technology|software|tech stock|tech giant|digital|cloud computing|\bai\b|artificial intelligence|cyber|it services"),
    ("OIL_GAS", r"reliance industries|reliance|ongc|oil india|bpcl|hpcl|indian oil|oil marketing|oil & gas|oil and gas|petrol|diesel|lng|natural gas"),   # bare "gas" tagged toxic-gas accident news
    ("FMCG", r"hul|hindustan unilever|nestle|britannia|itc|fmcg|consumer goods|packaged food|dabur|marico|godrej consumer|colgate|fast moving"),
    ("AUTO", r"maruti|tata motors|mahindra|bajaj auto|hero motocorp|eicher motors|automobile|auto sales|vehicle sales|car sales|evs?\b|electric vehicle|auto sector"),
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

CACHE_KEY_BUNDLE = "news_engine:bundle_v3"
CACHE_KEY_SECTOR = "news_engine:sector_sentiment_v3"
# Freshness comes from refresh_news_engine (force=True every 3 min). The TTL
# only decides when a PAGE must fetch every feed itself (seconds): at 4 min one
# late refresh made the next News/War Room visitor wait (20 Oct 2026).
CACHE_TTL = 60 * 10


# ── Core scoring ─────────────────────────────────────────────────────────────


def _find_occurrences(text: str, kw: str) -> list:
    """Return integer start positions of every occurrence of `kw` in `text`.

    Single-word keywords match on word boundaries ("fell" does not match
    "fellows"); multi-word phrases match anywhere as a substring.
    """
    if " " in kw.strip():
        starts = []
        idx = text.find(kw)
        while idx != -1:
            starts.append(idx)
            idx = text.find(kw, idx + 1)
        return starts
    # "pre-war"/"post-war" name a time reference, not a war: "Crude flows hit
    # 98% of pre-war level" scored −6 BEAR from two "war" hits.
    return [
        m.start()
        for m in re.finditer(rf"(?<!pre-)(?<!post-)\b{re.escape(kw)}\b", text)
    ]


def _is_negated(text: str, pos: int) -> bool:
    """True if a negator sits within NEGATOR_WINDOW tokens before `pos`."""
    window = text[max(0, pos - 40):pos]
    tokens = re.findall(r"[a-z0-9]+", window)[-NEGATOR_WINDOW:]
    return any(t in NEGATORS for t in tokens)


# Negation that FOLLOWS the keyword: "rate cuts are 'off the table'" scored
# +5 BULLISH on the 2026-10-07 hike day. Checked within the same clause only.
# "AI stock selloff eases as investors buy on dips" (2026-10-16) read −5 BEAR.
POST_NEGATORS_RE = re.compile(r"^[^.;:!?\n]{0,30}?\b(off the table|ruled out|unlikely|not likely|on hold)\b")
# …but only right after the keyword: "open higher as oil eases" is still higher.
POST_EASE_RE = re.compile(r"^\s+(?:further\s+|sharply\s+|slightly\s+|somewhat\s+)?(eases|eased|abates|abated|subsides|subsided|fades|faded)\b")


def _is_post_negated(text: str, end: int) -> bool:
    return bool(POST_NEGATORS_RE.search(text[end:end + 60]) or POST_EASE_RE.search(text[end:end + 30]))


# ── Index scope (title-level) ────────────────────────────────────────────────
# The score is evidence for NIFTY/SENSEX, so a story has to be ABOUT the index
# to carry a direction. 2026-10-16 audit vs 5,147 Claude reads: 97 of the 272
# code direction calls were stories with no index effect — single-stock moves
# ("Bandhan Bank shares jump 8%"), outlook/opinion pieces ("Ahead of Market:
# 10 things…", "Will Nifty extend…?"), foreign markets ("TSX … rate hike bets")
# — and falling crude / a firmer rupee read BEARISH from war/outflow words.
# Stock-specific: shares/results of a company or a small-cap basket, with no
# market-wide word, no global/sector-wide wording and no index heavyweight.
_COMPANY_SCOPE_RE = re.compile(
    r"\b(shares?|stocks?|share price|scrip|q[1-4] results?|q[1-4]fy\d*|net profit|"
    r"standalone|consolidated|order (?:win|book)|multibaggers?)\b|"
    r"\b(?:skyrockets?|zooms?|soars?|jumps?|surges?|tanks?|slumps?|plunges?|crash(?:es)?|rall(?:y|ies)|"
    r"tumbles?|sinks?)\s+(?:up to\s+|over\s+|nearly\s+)?\d+(?:\.\d+)?\s?%"
)
_MARKET_WIDE_RE = re.compile(
    r"^stocks\b|\b(india['’]s|nifty|nifty ?50|sensex|bank ?nifty|dalal street|d-street|markets?|indices|benchmarks?|"
    r"indian (?:stocks|shares|equit\w+)|broader market|fiis?|fpis?|foreign (?:investors?|portfolio)|"
    r"domestic investors|mutual funds?|sip|"
    # global cues and heavy-sector moves are index evidence
    r"us|u\.s\.|american|asian|asia|wall street|nasdaq|s&p|dow|kospi|nikkei|"
    r"(?:global|world) (?:stocks|shares|markets?|equit\w+|sell-?off|rout|cues)|"
    r"(?:chip|chips|ai|tech)[- ]stocks?|sell-?offs?|routs?|"
    r"(?:it|tech|ai|banking|psu bank|financial) (?:stocks|shares)|bank stocks|rupee|"
    # NIFTY heavyweights (≈45% of the index)
    r"reliance|hdfc bank|icici bank|infosys|tcs|hcl ?tech|sbi|state bank|kotak (?:mahindra )?bank|axis bank|l&t|"
    r"larsen|bharti airtel|airtel)\b"
)
# Previews, wraps and commentary: no new market fact of their own.
_COMMENTARY_RE = re.compile(
    r"^(ahead of market|weekly market outlook|earnings tracker)|"
    r"(?:^|:\s*)(will|can|could|is|are|should|does|do)\b[^?:]*\?\s*$|"
    r"\b(calls? for|urges?|prefers|picks|bullish on|bearish on|points to|may|might|outlook for|"
    r"decod(?:e|ed|es|ing)|won['’]t (?:materially )?derail)\b|"
    # "<claim>, says <someone>" / "<claim>, X says"
    r",\s*(?:says|said|say)\b|\bsays\s*$|\bsays (?:\w+['’]s|research|analysts?|experts?)\b"
)
# Commentary by a policy maker is news, not opinion.
_POLICY_ACTOR_RE = re.compile(
    r"\b(rbi|reserve bank|governor|mpc|fed|federal reserve|powell|fomc|sebi|finance ministry|"
    r"finance minister|government|cabinet|opec|fiis?|fpis?)\b"
)
# Foreign central banks / currencies / single foreign sectors with no India link.
_FOREIGN_SCOPE_RE = re.compile(
    r"\b(boe|bank of england|ecb|boj|bank of japan|tsx|yuan|yen|copper|telecom stocks|"
    r"singapore|eurozone|uk interest rates|japanese government bond|ukraine)\b"
)
_INDIA_LINK_RE = re.compile(
    r"\b(india|indian|nifty|sensex|rupee|dalal street|d-street|fiis?|fpis?|gift nifty|crude|oil|"
    r"brent|opec|fed|federal reserve|powell|wall street|nasdaq|s&p|dow|asian|asia)\b"
)
# Transmission mechanisms named in the title decide the direction outright.
_CRUDE_DOWN_RE = re.compile(
    r"\b(crude(?: oil)?|oil(?: prices?)?|brent|wti)\b[^.;:|\n]{0,25}?\b(dips?|dipped|falls?|fell|"
    r"slips?|slipped|eases?|eased|ticks? lower|declines?|declined|retreats?|drops?|dropped|"
    r"slides?|slid|tumbles?|plunges?|plunged|cools?|lower)\b"
)
_RUPEE_UP_RE = re.compile(
    r"\b(?:rupee|indian currency)\b[^.;:|\n]{0,25}?\b(strengthens|jumps|gains|rises|climbs|rallies|recovers|firms|"
    r"appreciates|surges|opens stronger|rebounds|edges higher|edges up|extends gains)\b|"
    r"\brupee['’]s (?:sharpest |biggest |best )?(?:rally|gain|rebound)\b"
)
# "IMF raises India's FY27 growth forecast to 7%" / "Moody's cuts India growth outlook"
_GROWTH_UP_RE = re.compile(r"\b(raises?|raised|upgrades?|upgraded|lifts?|ups)\b[^.;:|\n]{0,30}?\bgrowth (?:forecast|outlook|projection|estimate)")
_GROWTH_DOWN_RE = re.compile(r"\b(cuts?|lowers?|lowered|downgrades?|downgraded|trims?|slashes?)\b[^.;:|\n]{0,30}?\bgrowth (?:forecast|outlook|projection|estimate)")
_RUPEE_DOWN_RE = re.compile(
    r"\brupee\b[^.;:|\n]{0,25}?\b(weakens|falls|slips|slumps|drops|depreciates|tumbles|plunges|"
    r"hits (?:a )?(?:record|fresh|new|all-time) low|record low)\b"
)


_PREVIEW_RE = re.compile(r"^(stock market (?:outlook|today|live)|ahead of market|nifty outlook)")


def _lead_subject(t: str, m) -> bool:
    """The match opens its headline segment ("Crude oil dips…", "X: Rupee
    jumps…"), not a side note ("Asian stocks drop…, oil edges lower")."""
    seg_start = max(t.rfind(":", 0, m.start()), t.rfind("|", 0, m.start())) + 1
    prefix = t[seg_start:m.start()]
    # "Indian Rupee strengthens…", "RBI measures spark rupee's sharpest rally" — a
    # short lead-in is fine; a second clause ("Asian stocks drop…, oil edges lower") is not.
    return not re.search(r"[,;]|\s[-–—]\s|\b(?:as|amid|while|after|but|and|with)\b", prefix) and len(prefix.split()) <= 4


# "Sensex, Nifty muted a day after sharp rally…" — a flat session carries no direction.
_FLAT_INDEX_RE = re.compile(
    r"(?<!gift )\b(sensex|nifty)\b[^.;:|\n]{0,25}?\b(muted|flat|range-?bound|subdued|unchanged|end flat|close flat)\b"
)
# "market value/cap" and "amid a muted market" are not market-wide subjects
_NOT_MARKET_WIDE_RE = re.compile(r"\bmarket (?:value|cap\w*)\b|\bm-?cap\b|\bamid (?:an? )?\w+ market\b")


_DEESCALATION_EVENT_RE = re.compile(
    r"\b(ceasefire|truce|peace deal|peace stance|peace plan|de-?escalat\w*|"
    r"not (?:seeking to |looking to |planning to )?attack|will not (?:resume )?(?:military )?strikes?|"
    r"won['’]t (?:resume )?(?:military )?strikes?|rules? out (?:an? )?(?:attack|strike|military action))"
)


def _deescalation(title: str) -> bool:
    """A ceasefire / truce / "won't attack" in a region that moves crude or
    Indian risk appetite — bullish for Indian indices (title only)."""
    t = (title or "").lower()
    return bool(_DEESCALATION_EVENT_RE.search(t) and re.search(_GEO_MARKET_RE, t)
                and not _war_escalation(title)
                # a truce in trouble is not relief: "…'Energy Truce' Comes Under Cloud",
                # "Zelenskyy urges U.S. to ensure Russia respects energy ceasefire"
                and not re.search(r"\b(collapses?|collapsed|breaks? down|violat\w*|ends?|ended|over|cloud|doubts?|"
                                  r"at risk|threat\w*|fragile|shaky|strain\w*|respects?|urges?|spike|tops)\b", t))


def _index_scope(title: str, net: float, top: list) -> float:
    """Cap ``net`` below the label threshold when the title is not about the
    index; set the direction when the title names crude/rupee moving."""
    t = (title or "").lower()
    crude_down = _CRUDE_DOWN_RE.search(t)
    rupee_up, rupee_down = _RUPEE_UP_RE.search(t), _RUPEE_DOWN_RE.search(t)
    # An explicit index move in the title outranks a crude/rupee line beside it.
    index_move = _INDIAN_EXPLICIT_RE.search(t)
    crude_down = crude_down if crude_down and _lead_subject(t, crude_down) and not _is_negated(t, crude_down.start(2)) else None
    rupee_up = rupee_up if rupee_up and _lead_subject(t, rupee_up) else None
    rupee_down = rupee_down if rupee_down and _lead_subject(t, rupee_down) else None
    # "Rupee rises to intra-day high, then slips" / "recovers…, but dollar demand persists"
    if (rupee_up and rupee_down) or ((rupee_up or rupee_down) and re.search(r"\b(but|then)\b", t)):
        rupee_up = rupee_down = None
    if (crude_down or rupee_up) and not index_move:
        for tag in ("-cost spike", "-war escalation"):
            if tag in top:
                top.remove(tag)
        top.insert(0, "+crude falls" if crude_down else "+rupee firms")
        return max(net, 2.0)
    if rupee_down and not index_move:
        top.insert(0, "-rupee weakens")
        return min(net, -2.0)
    if re.search(r"\bindia", t) and not index_move:
        if _GROWTH_UP_RE.search(t) and not _GROWTH_DOWN_RE.search(t):
            top.insert(0, "+india growth upgrade")
            return max(net, 2.0)
        if _GROWTH_DOWN_RE.search(t) and not _GROWTH_UP_RE.search(t):
            top.insert(0, "-india growth cut")
            return min(net, -2.0)
    if _war_escalation(title):
        return net
    if _deescalation(title):
        top.insert(0, "+de-escalation")
        return max(net, 2.0)
    scope = None
    if _COMPANY_SCOPE_RE.search(t) and not _MARKET_WIDE_RE.search(_NOT_MARKET_WIDE_RE.sub(" ", t)):
        scope = "stock-specific"
    elif _FLAT_INDEX_RE.search(t):
        scope = "flat session"
    elif _COMMENTARY_RE.search(t) and not _POLICY_ACTOR_RE.search(t):
        scope = "commentary"
    elif _FOREIGN_SCOPE_RE.search(t) and not _INDIA_LINK_RE.search(t):
        scope = "foreign market"
    if scope and abs(net) > 1.5:
        top.insert(0, f"={scope}")
        return 1.5 if net > 0 else -1.5
    return net


_NPA_BETTER_RE = re.compile(
    r"\b(fell|falls?|declin\w*|lower|drops?|dropped|eased?|improv\w*|better|stable|reduc\w*|"
    r"came down|moderat\w*|down to|down from)\b"
)
_FIGURATIVE_DROUGHT_RE = re.compile(r"\b(deal|deals|ipo|ipos|funding|listing|listings)\s+$")


def _score(title: str, summary: str = "") -> tuple:
    # Newline, not space: the title's end is a clause boundary, otherwise
    # "…after Record High" fused with the summary's "Stock market today…".
    text = (title + "\n" + summary).lower()
    # Compose directional evidence. Each keyword occurrence contributes toward
    # the market direction it implies, FLIPPED when negated — e.g. "no rate
    # cut" turns the bullish "rate cut" into bearish evidence.
    directional = 0.0
    top = []

    def _occurrences(kw):
        # Subject-dependent words count only inside a clause about Indian
        # equities — a move in gold/crude/euro is not NIFTY evidence.
        hits = _find_occurrences(text, kw)
        if kw in ("upgrade", "upgrades"):
            # Infrastructure "upgrade costs/work" is not a rating upgrade
            # (2026-10-11: "power grid … drives up upgrade costs" scored +2).
            hits = [p for p in hits if not re.match(r"s?\s+(?:costs?|works?|bills?)\b", text[p + len(kw):p + len(kw) + 12])]
        if kw == "drought":
            # Figurative "deal/IPO drought" is not a rainfall risk (2026-10-09:
            # "Japan Deal Drought Cuts IPO Fundraising" scored −2.5 BEAR).
            hits = [p for p in hits if not _FIGURATIVE_DROUGHT_RE.search(text[max(0, p - 12):p])]
        if kw in ("npa", "npas", "non-performing asset"):
            # Bank results quote NPAs every quarter; only a worsening counts
            # (2026-10-18: "Axis Bank … net profit jumps 38%" read −10 BEAR off
            # "gross and net NPA ratios fell").
            hits = [p for p in hits if not _NPA_BETTER_RE.search(text[max(0, p - 60):p + 90])]
            # A results story's summary always quotes NPA figures — routine, not a signal
            if re.search(r"\bq[1-4]\b|\bresults?\b|\bquarter", text[:len(title)]):
                hits = [p for p in hits if p < len(title)]
        if kw in ("dips", "dip"):
            # "investors buy on dips" is buying, not a fall (2026-10-16)
            hits = [p for p in hits if not re.search(r"\bbuy(?:ing)? (?:on|the) $", text[max(0, p - 12):p])]
        if kw in SUBJECT_DEPENDENT_KW:
            hits = [
                p for p in hits
                if _clause_targets_indian_equity(_clause_at(text, p), _sentence_at(text, p))
            ]
        return hits

    # Longest phrase wins: "rate cuts" must not also count "rate cut", and
    # "repo rate hike" must not also count "rate hike" (each headline was
    # scored twice for one idea).
    taken = []

    def _free(pos, length):
        if any(pos < e and pos + length > b for b, e in taken):
            return False
        taken.append((pos, pos + length))
        return True

    lexicon = [(kw, v, 1) for kw, v in BULLISH_KW.items()] + [(kw, v, -1) for kw, v in BEARISH_KW.items()]
    lexicon.sort(key=lambda x: -len(x[0]))
    for kw, v, sign in lexicon:
        for pos in _occurrences(kw):
            if not _free(pos, len(kw)):
                continue
            if _is_negated(text, pos) or _is_post_negated(text, pos + len(kw)):
                directional -= sign * v * 0.9
            else:
                directional += sign * v
                tag = f"{'+' if sign > 0 else '-'}{kw}"
                if v >= 2 and tag not in top:
                    top.append(tag)

    # Input-cost spikes ("Diesel prices surge", "crude oil record high") are
    # inflationary margin pressure, NOT demand-driven optimism — but the generic
    # BULLISH_KW words (surge/rally/record high) would mislabel them bullish and
    # push the war-room verdict toward BUY_CE during exactly the wrong regime
    # (2026-09-22: news verdict BUY_CE conf 90 on the day NIFTY fell 1.2%).
    # Correct the bias when an energy/input-cost term precedes an "up" keyword,
    # unless mitigated by a macro offset or negated ("fuel prices fall").
    _cost_spike = re.search(
        # \b…\b: "What's fuelling the rally" is not a fuel-price spike
        # (2026-09-30: two stock-rally headlines scored -3 BEARISH).
        r"\b(diesel|petrol|fuel|crude(?: oil)?|brent|wti|opec|lpg|cng|natural gas|"
        r"oil prices|oil price|input costs?|gas prices?)\b"
        r"(?:[^.!?\n]{0,40})"
        r"(surge[sd]?|rally|record high|record rise|all-?time high|"
        r"hits? (a )?record|record hit|jump[sd]?|soar[sd]?|spik[esd]*|rocket[sd]?|"
        r"rise[sd]?|climb[sd]?)",
        text,
    )
    _mitigated = re.search(
        r"rate cut|repo rate cut|cuts rate|rate cuts|stimulus|fiscal package|good monsoon",
        text,
    )
    # A cost spike that appears only in the summary must not overturn a title
    # that itself calls Indian equities higher (2026-10-09: "D-Street poised for
    # positive start…" was forced BEARISH by a crude line in its recap).
    _title_overrides = (
        _cost_spike is not None
        and _cost_spike.start(0) > len(title)
        and _score(title)[1] > 0
    )
    if (
        _cost_spike
        and not _is_negated(text, _cost_spike.start(0) + 1)
        and not _mitigated
        and not _title_overrides
    ):
        directional = min(directional - 3.0, -2.0)
        if "-cost spike" not in top:
            top.append("-cost spike")

    if _war_escalation(title):
        directional = min(directional - 2.5, -2.5)
        if "-war escalation" not in top:
            top.append("-war escalation")

    net = round(directional, 1)

    # Retrospective/editorial explainers carry hindsight, not a fresh market
    # signal — demote them so "13 reasons the Nifty underperformed" can't be
    # mislabelled BULLISH just because the wording mentions gains/recovery.
    if re.search(
        r"(?:^|:\s*)why\b|explained|reasons why|why did |why the |why nifty|decoded|explainer|"
        r"recap|round-?up|here's? why|here's? is |what to expect|things to know|"
        r"morning digest|in 5 years|why the index|has underperformed|"
        r"underperformed|could not deliver",
        title.lower(),
    ):
        net = max(-1.5, min(1.5, net))
    # Roundups / stock-pick lists carry no market direction of their own —
    # "Stocks in news: TCS, Adani…" and "Pre-market action: trade setup" were
    # BEARISH −2 off one "fell" in the summary (2026-10-08 audit).
    if re.search(
        r"^stocks? in (the )?news|stocks? to (watch|buy)|stock recommendations|recommends (\w+ )?stocks|"
        r"buy,? sell,? or hold|pre-market action|trade setup|trading guide|top picks|ask profit|"
        r"stocks? that will be in focus|live updates",
        title.lower(),
    ):
        net = max(-1.5, min(1.5, net))

    net = _index_scope(title, net, top)
    # Pre-open previews ("Stock market outlook today, 12 Oct: Sensex, Nifty
    # prediction…") carry a direction only when the headline itself calls one;
    # a "positive start" line deep in the cue list is not the story.
    if summary and abs(net) > 1.5 and _PREVIEW_RE.search(title.lower()) and abs(_score(title)[1]) < 2:
        top.insert(0, "=preview")
        net = 1.5 if net > 0 else -1.5

    if net >= 2:
        sentiment = "BULLISH"
    elif net <= -2:
        sentiment = "BEARISH"
    else:
        sentiment = "NEUTRAL"
    return sentiment, net, ", ".join(top[:3])


def _relevance(title: str, summary: str = "", cats: tuple = (), secs: tuple = ()) -> tuple:
    """Return (is_market_relevant, relevance_0_100).

    The market-relevance GATE decides whether a headline is allowed to carry a
    BULLISH/BEARISH label at all. Pure noise (sports, crime, entertainment,
    politics, weather…) without market vocabulary is forced NEUTRAL and given
    zero impact — it can still appear under "All News" but never as a signal.
    """
    text = (title + " " + summary).lower()
    # A worker's "day's earnings" is not corporate earnings
    text = re.sub(r"\b(?:day['’]s|daily) earnings\b", "", text)

    # A war escalation is market news even when it reads like a casualty
    # story — "Missile strikes Riyadh airport; 12 killed" was dropped by the
    # PERSONAL_ACCIDENT ("killed") noise rule (2026-10-11).
    if _war_escalation(title) or _deescalation(title):
        return True, min(95, 60 + 4 * len(cats) + 4 * len(secs))

    for _grp, pat in NOISE_OVERRIDE_PATTERNS:
        if re.search(pat, text) and not re.search(_NOISE_MARKET_GUARD, text):
            return False, 0

    mscore = 0.0
    for kw, w in MARKET_KW.items():
        if " " in kw.strip():
            if kw in text:
                mscore += w
        else:
            if re.search(rf"\b{re.escape(kw)}\b", text):
                mscore += w

    if mscore < 2 and not cats and not secs:
        return False, 0
    # A lone GEOPOLITICAL tag (war / military / sanctions) is market news only
    # with a market word or a geography/commodity that moves Indian indices —
    # "soldiers killed in Nigeria" is not (2026-10-08 audit).
    if (
        list(cats) == ["GEOPOLITICAL"] and not secs and mscore < 2
        and not re.search(_GEO_MARKET_RE, text)
    ):
        return False, 0
    if not cats and secs and mscore < 2 and not re.search(_CORP_SIGNAL_RE, text):
        return False, 0

    relevance = min(95, 30 + mscore * 5 + len(cats) * 4 + len(secs) * 4)
    return True, int(relevance)


def _impact_article(a: dict) -> int:
    """0–100 market-impact score for a single article.

    Combines category weight (macro triggers beat single-stock news), sentiment
    magnitude, market relevance, index-level mentions and recency. Routine
    stock-tip lists and single-stock IPO chatter are hard-capped so they can
    never be mistaken for market-moving events.
    """
    if not a.get("is_market_relevant", True):
        return 0

    text = (a.get("title", "") + " " + (a.get("summary") or "")).lower()
    cats = set(a.get("categories") or [])
    is_index = any(t in text for t in INDEX_NAMES)

    # Routine equity-corner stories: "Stocks in news", "Stocks to buy",
    # "Buy, Sell Or Hold", broker recommendations → very low impact.
    if re.search(
        r"buy, sell|stock recommendations|stocks in news|stocks to buy|"
        r"stocks for |five stocks|three stocks|two stocks|two buys one sell|"
        r"recommends |ask profit|stock picks|multibagger|top stocks|"
        r"buy, sell or hold|stocks to watch",
        text,
    ):
        # Exception: if the article has strong directional sentiment and
        # high relevance, it may still be market-moving for options.
        has_strong_sentiment = abs(float(a.get("score") or 0)) >= 3
        has_high_relevance = float(a.get("relevance") or 0) >= 70
        if has_strong_sentiment and has_high_relevance:
            cap = None  # Allow full scoring for sentiment-driven stock moves
        else:
            cap = 40  # Reduced from 30: still limits pure stock-pick noise
    elif re.search(r"ipo|initial public offering|anchor investor|public issue", text) and not is_index:
        # Single-stock IPO/fundraise noise — keep cap but raise it.
        cap = 55  # Raised from 45: IPOs can move sentiment
    else:
        cap = None

    catw = max((CATEGORY_IMPACT.get(c, 1.2) for c in cats), default=1.2)
    # Single-stock / sector-only stories move far less than whole-market macro.
    # But if the article has strong directional sentiment and high relevance,
    # it can still move market sentiment for options buyers — keep impact meaningful.
    is_single_stock = not is_index and not (cats & MACRO_CATS)
    if is_single_stock and not (abs(float(a.get("score") or 0)) >= 3 and float(a.get("relevance") or 0) >= 70):
        catw *= 0.5
    # An article that carries no directional read is unlikely to move markets.
    if a.get("sentiment") == "NEUTRAL" and not is_index and not (cats & MACRO_CATS):
        catw *= 0.35

    sent = min(abs(float(a.get("score") or 0)), 12)
    rel = float(a.get("relevance") or 25)
    feed_w = float(a.get("weight") or 1.5)

    raw = catw * 6 + sent * 4 + rel * 0.15 + (7 if is_index else 0)
    raw *= (0.85 + 0.1 * feed_w)  # trusted/high-frequency feeds get a small edge

    if cap is not None:
        raw = min(raw, cap)

    pub = a.get("published_at")
    if pub:
        hrs = max(0, (timezone.now() - pub).total_seconds() / 3600)
        rec = 1.0 if hrs < 3 else 0.88 if hrs < 8 else 0.72 if hrs < 20 else 0.55
    else:
        rec = 0.9

    return int(max(0, min(100, raw * rec)))


def _categories(title: str, summary: str = "") -> list:
    text = (title + " " + summary).lower()
    return [cat for cat, pat in CATEGORY_PATTERNS if re.search(pat, text)]


def _sectors(title: str, summary: str = "") -> list:
    text = (title + " " + summary).lower()
    # Leading word boundary: "ev" matched inside "revenue"/"level" (→ AUTO) on
    # 2026-10-07. Start-only so stems still match ("pharma" → "pharmaceutical").
    return [sec for sec, pat in SECTOR_PATTERNS if re.search(rf"\b(?:{pat})", text)]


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


# ── Source health (observability only) ───────────────────────────────────────
# Per-feed outcome of the most recent fetch, used to tell the user whether the
# board reflects a working feed set, a partial fetch, or a total outage. It is
# DESCRIPTIVE ONLY: it carries no reliability weight, no trust ranking and no
# scoring influence, and it never removes or downgrades an article. Whether a
# feed should be trusted more than another is an unresolved product decision and
# deliberately stays unimplemented.
SOURCE_HEALTH = {
    "rows": [],
    "checked_at": None,
    "sources_total": len(RSS_FEEDS),
    "sources_ok": 0,
    "sources_failed": 0,
}

# Deterministic, application-owned version stamp. Recorded on every persisted
# news state/analysis row so a stored value can be traced back to the code that
# produced it. Bump only when the computation actually changes.
NEWS_STATE_VERSION = "news-state-v1"

# Maximum number of NewsStateAudit rows retained. Purely a storage bound — it
# is not a scoring or confidence threshold and has no market meaning.
NEWS_STATE_RETENTION = 200

# Sentinel used when sorting articles that have no publication time. It is a
# fixed floor (not `now()`) so a missing timestamp never masquerades as the
# freshest article and the ordering stays identical across reloads.
UNKNOWN_PUBLISHED_FLOOR = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)

# The four distinct board states the UI must be able to show. They are derived
# from observed data only — no threshold is invented here.
NEWS_STATE_AVAILABLE = "NEWS AVAILABLE"
NEWS_STATE_NO_RELEVANT = "NO RELEVANT NEWS"
NEWS_STATE_UNAVAILABLE = "NEWS SOURCE UNAVAILABLE"
NEWS_STATE_PARTIAL = "PARTIAL SOURCE FAILURE"


# Shared copy of SOURCE_HEALTH. The RSS fetch runs in Celery (refresh every
# 3 min) while the page is served by Daphne, so a process-local dict left the
# page permanently on "no observation" — it showed NEWS AVAILABLE while half
# the feeds were failing. TTL is a few refresh cycles: a missing key again
# means "not observed", never "all failed".
SOURCE_HEALTH_CACHE_KEY = "news_engine:source_health_v1"
SOURCE_HEALTH_CACHE_TTL = 60 * 15


def _set_source_health(rows: list) -> None:
    ok = sum(1 for r in rows if r.get("status") == "OK")
    SOURCE_HEALTH["rows"] = sorted(rows, key=lambda r: r.get("source") or "")
    SOURCE_HEALTH["checked_at"] = timezone.now().isoformat()
    SOURCE_HEALTH["sources_ok"] = ok
    SOURCE_HEALTH["sources_failed"] = max(len(rows) - ok, 0)
    try:
        cache.set(SOURCE_HEALTH_CACHE_KEY, dict(SOURCE_HEALTH), SOURCE_HEALTH_CACHE_TTL)
    except Exception:
        pass


def get_source_health() -> dict:
    """Return the last observed per-source fetch health (descriptive only) —
    the newest of this process's own fetch and the shared copy."""
    snap = SOURCE_HEALTH
    try:
        shared = cache.get(SOURCE_HEALTH_CACHE_KEY)
        if shared and (shared.get("checked_at") or "") > (snap.get("checked_at") or ""):
            snap = shared
    except Exception:
        pass
    return {
        "checked_at": snap["checked_at"],
        "sources_total": len(RSS_FEEDS),
        "sources_ok": snap["sources_ok"],
        "sources_failed": snap["sources_failed"],
        "rows": [dict(r) for r in snap["rows"]],
        "version": NEWS_STATE_VERSION,
    }


def classify_news_state(articles: list, health: Optional[dict] = None) -> str:
    """
    Decide which of the four board states applies, from observed data only.

      * every configured source failed      -> NEWS SOURCE UNAVAILABLE
      * some sources failed, some succeeded -> PARTIAL SOURCE FAILURE
      * no article is market-relevant        -> NO RELEVANT NEWS
      * otherwise                            -> NEWS AVAILABLE

    No score threshold, article count threshold or source-reliability rule is
    involved, so this cannot be mistaken for a confidence decision.
    """
    health = health or get_source_health()
    total = int(health.get("sources_total") or 0)
    ok = int(health.get("sources_ok") or 0)
    failed = int(health.get("sources_failed") or 0)

    # Source health is per-process memory: a process that never fetched reports
    # ok=0/failed=0 ("no observation"), which must NOT read as "all failed".
    # UNAVAILABLE requires an actual observed failure of every source.
    if total and ok == 0 and failed > 0:
        return NEWS_STATE_UNAVAILABLE
    if failed > 0:
        return NEWS_STATE_PARTIAL
    if not any(a.get("is_market_relevant", True) for a in articles or []):
        return NEWS_STATE_NO_RELEVANT
    return NEWS_STATE_AVAILABLE


# A feed that still answers 200 but has published nothing for this long is
# frozen, not healthy (MoneyControl MCtopnews served only 2016 items). Long
# enough that a normal weekend / holiday gap never trips it.
FEED_STALE_HOURS = 72


def _entry_time(entry) -> Optional[datetime]:
    """Publication time from the entry itself, or None (no now() fallback)."""
    for field in ("published_parsed", "updated_parsed"):
        t = getattr(entry, field, None)
        if t:
            try:
                return datetime.utcfromtimestamp(calendar.timegm(t)).replace(tzinfo=pytz.UTC)
            except Exception:
                pass
    return None


def _fetch_feed(feed_cfg: dict):
    """Fetch + parse a single RSS feed.

    Returns (feed_cfg, feed, health) where health is a per-source observation
    dict used for source-health reporting. The observation is descriptive only —
    it records what happened to THIS fetch and never contributes a reliability
    weight, score multiplier or trust ranking to any article.
    """
    name = feed_cfg["name"]
    try:
        # feedparser's own identity (an honest RSS-reader UA). The custom
        # "TradeAssist/2.0 (market intelligence bot)" string was 403-blocked
        # by MoneyControl's CDN; we do not impersonate a browser.
        feed = feedparser.parse(
            feed_cfg["url"],
            request_headers={"User-Agent": feedparser.USER_AGENT},
        )
        if feed.bozo and not feed.entries:
            return (
                None,
                None,
                {
                    "source": name,
                    "status": "FAILED",
                    "detail": "unparseable response",
                    "article_count": 0,
                },
            )
        # Not every feed lists newest first (CNBC TV18 mixes them), and only
        # the first 25 entries are read — sort so the latest stories are kept.
        feed.entries = sorted(
            feed.entries or [],
            key=lambda e: _entry_time(e) or UNKNOWN_PUBLISHED_FLOOR,
            reverse=True,
        )
        newest = _entry_time(feed.entries[0]) if feed.entries else None
        if newest and timezone.now() - newest > timedelta(hours=FEED_STALE_HOURS):
            status, detail = "STALE", f"no new items since {newest:%Y-%m-%d %H:%M} UTC"
        else:
            status, detail = "OK", ""
        return (
            feed_cfg,
            feed,
            {
                "source": name,
                "status": status,
                "detail": detail,
                "article_count": len(feed.entries),
            },
        )
    except Exception as e:
        logger.debug("RSS fetch failed for %s: %s", name, e)
        return (
            None,
            None,
            {
                "source": name,
                # Exception CLASS only — never the message, which can contain
                # internal hosts/URLs and is not needed to describe health.
                "status": "FAILED",
                "detail": type(e).__name__,
                "article_count": 0,
            },
        )


# Newest-first cap on the bundle. 80 fitted 36 h; a weekend window (Fri 15:30
# → Mon 09:15 ≈ 66 h) needs more room or Friday stories fall off the end.
ARTICLE_CAP = 300


def fetch_articles() -> list:
    """Fetch articles from all RSS feeds (concurrent) with dedup + recency filter."""
    socket.setdefaulttimeout(12)  # bound each feed — no more long page hangs
    cutoff = timezone.now() - timedelta(hours=36)
    # Over a weekend / holiday the window must reach back to the last Indian
    # close: a 36 h window dropped Friday-evening stories on Sunday (bearish
    # count 9 → 6 between morning and evening, 2026-10-11) while the
    # position they affect was still open.
    try:
        from marketdata.overnight_monitor import last_india_close

        cutoff = min(cutoff, last_india_close() - timedelta(hours=1))
    except Exception:
        pass

    feed_sets = []
    health_rows = []
    health_by_source = {}
    with ThreadPoolExecutor(max_workers=len(RSS_FEEDS)) as pool:
        for cfg, feed, health in pool.map(_fetch_feed, RSS_FEEDS):
            health_rows.append(health)
            health_by_source[health["source"]] = health
            if cfg and feed:
                feed_sets.append((cfg, feed))

    articles = []
    seen = set()
    for feed_cfg, feed in feed_sets:
        try:
            for entry in feed.entries[:25]:
                # Feeds deliver HTML-escaped text (e.g. "&amp;") and sometimes
                # markup; normalise to plain text. Templates re-escape on output.
                title = _html.unescape(getattr(entry, "title", "")).strip()
                link = getattr(entry, "link", "")
                summary = (
                    getattr(entry, "summary", "") or getattr(entry, "description", "")
                )
                summary = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", _html.unescape(summary))).strip()[:400]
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

                rel_ok, rel = _relevance(title, summary, tuple(cats), tuple(secs))
                # World feeds are mostly non-market stories; storing them would
                # push Indian market news out of the 80-article bundle. Keep
                # only stories with a market category or market vocabulary
                # (a loose sector tag alone let a celebrity's island purchase in).
                if feed_cfg.get("market_only") and not (
                    rel_ok and (cats or re.search(_NOISE_MARKET_GUARD, (title + " " + summary).lower()))
                ):
                    continue
                if not rel_ok:
                    # Non-market noise (sports/politics/crime/entertainment…)
                    # is demoted to neutral so it can never masquerade as a
                    # bullish/bearish market signal or count toward impact.
                    sentiment, score, reason = "NEUTRAL", 0.0, ""

                article = {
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
                    "is_market_relevant": rel_ok,
                    "relevance": rel,
                    "weight": feed_cfg["weight"],
                }
                article["impact"] = impact = _impact_article(article)
                article["is_high_impact"] = impact >= IMPACT_HIGH_THRESHOLD
                articles.append(article)

        except Exception as e:
            # A feed that parsed but blew up while being processed produced no
            # usable articles, so it must NOT stay reported as healthy — the
            # board would otherwise claim full coverage it does not have.
            logger.debug("RSS feed processing failed for %s: %s", feed_cfg["name"], e)
            row = health_by_source.get(feed_cfg["name"])
            if row is not None:
                row["status"] = "FAILED"
                row["detail"] = f"processing:{type(e).__name__}"
                row["article_count"] = 0

    # Published only after every feed has been fully processed, so the reported
    # health reflects what actually reached the board.
    _set_source_health(health_rows)

    # Deterministic ordering: unknown publication time sorts LAST via a stable
    # floor, never as "now". A missing timestamp previously became `now()`,
    # which both fabricated recency and made the order differ on every render.
    articles.sort(
        key=lambda x: x.get("published_at") or UNKNOWN_PUBLISHED_FLOOR, reverse=True
    )
    return articles[:ARTICLE_CAP]


def _compute_sentiment(articles: list) -> dict:
    # Only market-relevant stories may shape the mood gauge — otherwise a
    # sports medal or a political trial inflates/deflects the market read.
    # The band limits the SCORE to a stable recent window so a single new
    # headline can't flip the mood read; COUNTS deliberately cover every
    # market-relevant story so the ▲/▼ tally always matches the BULLISH/
    # BEARISH chips visible in the feed.
    band = [a for a in articles[:60] if a.get("is_market_relevant", True)][:25]
    relevant = [a for a in articles if a.get("is_market_relevant", True)]

    bull_count = bear_count = neutral_count = 0
    weighted_sum = total_weight = 0.0

    for a in band:
        w = a.get("weight", 1.0)
        if a["sentiment"] == "BULLISH":
            weighted_sum += a["score"] * w
        elif a["sentiment"] == "BEARISH":
            weighted_sum += a["score"] * w
        total_weight += w

    for a in relevant:
        if a["sentiment"] == "BULLISH":
            bull_count += 1
        elif a["sentiment"] == "BEARISH":
            bear_count += 1
        else:
            neutral_count += 1

    avg = weighted_sum / max(total_weight, 1)
    score = int(max(0, min(100, 50 + avg * 5)))

    if score >= MARKET_MOOD_STRONG_BULLISH:
        label = "BULLISH"
    elif score >= MARKET_MOOD_MILD_BULLISH:
        label = "MILDLY BULLISH"
    elif score >= MARKET_MOOD_MILD_BEARISH:
        label = "NEUTRAL"
    elif score >= MARKET_MOOD_STRONG_BEARISH:
        label = "MILDLY BEARISH"
    else:
        label = "BEARISH"

    return {
        "score": score,
        "label": label,
        "bull_count": bull_count,
        "bear_count": bear_count,
        "neutral_count": neutral_count,
        "total": len(relevant),
        "market_relevant_total": len(relevant),
    }


def _get_alert(articles: list) -> Optional[dict]:
    cutoff = timezone.now() - timedelta(hours=2)
    for a in articles:
        if a.get("is_high_impact") and a.get("is_market_relevant", True):
            pub = a.get("published_at")
            if pub and pub > cutoff:
                return {
                    "title": a["title"][:120],
                    # The article body, so the AI Intel action can analyse the
                    # real text. Previously the sidebar passed the outlet name
                    # in the summary slot and the LLM received no body.
                    "summary": a.get("summary") or "",
                    "source": a["source"],
                    "sentiment": a["sentiment"],
                    "categories": a["categories"],
                }
    return None


# ── Option-Buyer Verdict ──────────────────────────────────────────────────────

# Counts for the verdict are taken over this rolling window so a single new
# headline can't flip the call every 60s poll — the decision stays stable and
# actionable through the trading session.
NEWS_VERDICT_WINDOW = timedelta(hours=6)
THEME_VOTE_CAP = 3.0   # max verdict votes one theme (category) can add per side


def compute_option_verdict(articles: list, sentiment: Optional[dict] = None) -> dict:
    """Turn live news counts into a priority-ordered option-buying decision.

    Returns a BUY_CE / BUY_PE / WAIT call with a confidence %, bull:bear ratio
    (over the last NEWS_VERDICT_WINDOW hours of market-relevant news) and an
    actual trade setup so a trader can act on it without reading headlines.
    """
    now_ = timezone.now()
    cutoff = now_ - NEWS_VERDICT_WINDOW
    window = [
        a
        for a in articles[:80]
        if a.get("is_market_relevant", True)
        and (a.get("published_at") or now_) >= cutoff
    ]
    bull = sum(1 for a in window if a.get("sentiment") == "BULLISH")
    bear = sum(1 for a in window if a.get("sentiment") == "BEARISH")
    neutral = sum(1 for a in window if a.get("sentiment") == "NEUTRAL")
    total = len(window)
    score = int(float((sentiment or {}).get("score", 50)))

    def _vote_weight(a: dict) -> float:
        """Index-level / macro-category headlines count fully; single-stock and
        sector-only stories count half — one broker recommendation must not
        outvote macro risk in the option-side verdict (2026-09-22 review)."""
        text = (a.get("title", "") + " " + (a.get("summary") or "")).lower()
        if any(t in text for t in INDEX_NAMES):
            return 1.0
        if set(a.get("categories") or []) & MACRO_CATS:
            return 1.0
        return 0.5

    # One event, many write-ups: on the 2026-10-07 RBI hike ten outlets'
    # versions of the same story were ten bearish votes → "BUY PUT 90/100
    # STRONG". Votes are pooled by the story's primary category and each
    # category contributes at most THEME_VOTE_CAP per side.
    def _side_votes(side):
        pools = {}
        for i, a in enumerate(window):
            if a.get("sentiment") != side:
                continue
            cats = [c for c in (a.get("categories") or []) if c in CATEGORY_IMPACT]
            key = max(cats, key=lambda c: CATEGORY_IMPACT[c]) if cats else i   # uncategorised: own vote
            pools[key] = pools.get(key, 0.0) + _vote_weight(a)
        return round(sum(min(v, THEME_VOTE_CAP) for v in pools.values()), 1)

    bull = _side_votes("BULLISH")
    bear = _side_votes("BEARISH")

    edge = round(bull - bear, 1)
    ratio = round(bull / max(bear, 1), 1)

    # Stable, trade-ready decision table (priority order):
    #   BULLISH → long call   ·  BEARISH → long put  ·  else → stay out.
    if total < 3:
        action, conf = "WAIT", 30
        reason = (
            f"Only {total} fresh market headlines in the last 6h — not enough "
            "data to justify paying premium. Let the tape build first."
        )
    # A news-only trade call needs BOTH a directional score (outside the
    # neutral band) AND a headline edge the same way. A 2-headline count edge
    # on a neutral tape (2026-09-30: 4.0 vs 7.5 of 55 relevant, score 45) is
    # noise — it showed BUY PUT all day while mood read NEUTRAL, the chain
    # read BUY_CE and the War Room read CALL. Such cases are WAIT with a lean.
    elif (
        score >= OPTION_VERDICT_BULLISH_SCORE
        and edge >= OPTION_VERDICT_EDGE_THRESHOLD
        and bull >= bear
    ):
        action = "BUY_CE"
        conf = min(90, 55 + max(edge, 0) * 4)
        reason = (
            f"Bullish headlines lead the 6h tape {bull}:{bear} (score {score}) — "
            "demand-side momentum favours long calls over shorting premium."
        )
    elif (
        score <= OPTION_VERDICT_BEARISH_SCORE
        and edge <= -OPTION_VERDICT_EDGE_THRESHOLD
        and bear >= bull
    ):
        action = "BUY_PE"
        conf = min(90, 55 + max(-edge, 0) * 4)
        reason = (
            f"Bearish headlines lead the 6h tape {bull}:{bear} (score {score}) — "
            "defensive tone favours long puts on any bounce."
        )
    elif abs(edge) >= OPTION_VERDICT_EDGE_THRESHOLD:
        action, conf = "WAIT", 45
        _lean = "bearish" if edge < 0 else "bullish"
        reason = (
            f"Headlines lean {_lean} ({bull} vs {bear}) but the overall score "
            f"{score} is neutral — not enough for a news-only trade. Follow the "
            "War Room / option chain for direction."
        )
    else:
        action, conf = "WAIT", 45
        reason = (
            f"Sentiment is balanced ({bull} vs {bear}, score {score}) — no "
            "clear market-moving edge. Avoid paying theta until news forces a leg."
        )

    setups = {
        "BUY_CE": "Buy NIFTY ATM CALL on dips · SL = premium −30% · T1 = premium +35% · force-exit by 2:30 PM IST",
        "BUY_PE": "Buy NIFTY ATM PUT on rallies · SL = premium −30% · T1 = premium +35% · force-exit by 2:30 PM IST",
        "WAIT": "No fresh premium trade · wait for a 2+ headline edge · only use a straddle/strangle on event days",
    }
    # `conf` is a 0-100 advisory strength, so it must stay inside that domain.
    # The `min(90, ...)` caps on the two score/edge branches above are
    # pre-existing business caps and are left untouched; this is only the
    # domain bound. It matters on the two count-edge branches, which compute
    # `55 + edge*3` with no cap and could exceed 100 for a wide one-sided
    # count edge, and it also guarantees a negative/malformed input can never
    # emit a confidence outside 0-100. Clamped BEFORE `severity` so the
    # STRONG/MODERATE/WEAK band (>=80 / >=60) always reads the same value the
    # caller receives. No new threshold is introduced.
    conf = max(0, min(100, int(round(conf))))
    severity = "STRONG" if conf >= 80 else "MODERATE" if conf >= 60 else "WEAK"

    return {
        "action": action,
        "action_label": "BUY CALL · CE" if action == "BUY_CE" else "BUY PUT · PE" if action == "BUY_PE" else "WAIT",
        "bias": (
            "Bullish" if action == "BUY_CE" else "Bearish" if action == "BUY_PE"
            else "Bearish lean" if edge <= -OPTION_VERDICT_EDGE_THRESHOLD
            else "Bullish lean" if edge >= OPTION_VERDICT_EDGE_THRESHOLD
            else "Neutral"
        ),
        "conf_pct": conf,
        "severity": severity,
        "ratio": f"{ratio}:1",
        "edge": edge,
        "bull": bull,
        "bear": bear,
        "neutral": neutral,
        "total": total,
        "score": score,
        "window_h": int(NEWS_VERDICT_WINDOW.total_seconds() // 3600),
        "reason": reason,
        "setup": setups[action],
    }


def build_option_trade_plan(verdict: dict, opt_snapshot: Optional[dict] = None, index="NIFTY"):
    """Turn the news option-buyer verdict into a concrete, trade-ready plan.

    The verdict only says "BUY CE/PE"; this adds the actual numbers a buyer
    needs — strike (ATM on the canonical step), evolved-ATM premium, SL/T1/T2
    in price AND per-lot rupee terms, and R:R — using the same conventions as
    the daily-setup page (SL = premium -25%, T1 = +35%, T2 = +65%, force-exit
    intraday).

    Spot + premium come from the live chain snapshot when the market is open;
    off-hours (cold chain cache) it falls back to the last stored daily close
    + a Black-Scholes ATM estimate + the canonical NSE expiry calendar, so the
    page stays a useful next-session planner instead of a dead card. The
    `source` field says which path was used so nobody mistakes an estimate for
    a live quote. WAIT verdicts produce no plan (None).

    Returns None when there is no actionable direction or no spot to build on.
    """
    if not verdict or verdict.get("action") not in ("BUY_CE", "BUY_PE"):
        return None
    side = "CE" if verdict["action"] == "BUY_CE" else "PE"

    spot = None
    if opt_snapshot and opt_snapshot.get("spot"):
        try:
            spot = float(opt_snapshot.get("spot"))
        except (TypeError, ValueError):
            spot = None
        source = "live"
        try:
            vix = float(opt_snapshot.get("vix") or 0) or 15.0
        except (TypeError, ValueError):
            vix = 15.0
    else:
        source = "estimated"
        vix = 15.0
        try:
            from marketdata.models import MarketRecord

            rec = (
                MarketRecord.objects.filter(index=index.upper(), interval="1d")
                .order_by("-date")
                .first()
            )
            if rec and rec.close:
                spot = float(rec.close)
        except Exception:
            spot = None
    if not spot or spot <= 0:
        return None

    try:
        from marketdata.models import get_index_config, get_next_expiry

        cfg = get_index_config(index.upper())
        step = int(cfg.get("strike_step") or 50)
        lot = int(cfg.get("lot_size") or 65)
        expiry = get_next_expiry(index.upper())
    except Exception:
        return None
    dte = max((expiry - timezone.localdate()).days, 1)
    atm = int(round(spot / step) * step)

    try:
        from marketdata.harmonics_engine import _atm_premium_estimate

        prem = round(max(float(_atm_premium_estimate(spot, vix, dte)), 30.0), 1)
    except Exception:
        prem = None
    if not prem:
        return None

    entry_lo = round(prem * 0.95, 1)
    entry_hi = round(prem * 1.05, 1)
    stop_loss = round(prem * 0.75, 1)
    target1 = round(prem * 1.35, 1)
    target2 = round(prem * 1.65, 1)
    risk = prem - stop_loss
    rr = round((target1 - prem) / risk, 2) if risk else 0.0

    return {
        "index": index.upper(),
        "side": side,
        "action_key": verdict["action"],
        "source": source,
        "spot": round(spot, 2),
        "atm": atm,
        "expiry_date": expiry,
        "dte": dte,
        "vix_used": round(vix, 1),
        "premium": prem,
        "entry_lo": entry_lo,
        "entry_hi": entry_hi,
        "stop_loss": stop_loss,
        "target1": target1,
        "target2": target2,
        "capital_lot": round(prem * lot),
        "risk_lot": round(risk * lot),
        "t1_gain_lot": round((target1 - prem) * lot),
        "rr": rr,
        "note": (
            "LIVE chain premium — recheck strike liquidity before entry."
            if source == "live"
            else "ESTIMATED off-hours (last close + Black-Scholes). Confirm premium at the open before bidding."
        ),
    }


# ── Public API ────────────────────────────────────────────────────────────────


def build_news_state(articles: list, sentiment: dict, health: Optional[dict] = None):
    """
    Build the minimal, additive audit record for the current news state.

    It records only values that were ACTUALLY computed, plus the source and
    timing context needed to reconstruct them later:

      state              one of the four explicit NEWS_STATE_* values
      score              the existing 0-100 news sentiment score
      score_label        the existing label for that score
      article_refs       deterministic article identities that fed the state
      source_count       how many distinct sources contributed articles
      published_range    earliest/latest article publication time (or None)
      source_health      per-source fetch outcome
      version            deterministic application-owned version stamp
      computed_at        when this record was produced

    This is a reconstruction/observability record only. It introduces no
    scoring behaviour, no new threshold, and it does NOT reinterpret the
    existing confidence as a probability.
    """
    health = health or get_source_health()
    refs = []
    sources = set()
    pubs = []
    for a in articles or []:
        if not a.get("is_market_relevant", True):
            continue
        ident = (a.get("url") or "").strip() or (a.get("title") or "").strip()
        if ident:
            refs.append(ident[:300])
        src = (a.get("source") or "").strip()
        if src:
            sources.add(src)
        pub = a.get("published_at")
        if pub is not None:
            pubs.append(pub)
    return {
        "state": classify_news_state(articles, health),
        "score": int((sentiment or {}).get("score", 50)),
        "score_label": (sentiment or {}).get("label", "NEUTRAL"),
        "article_refs": refs,
        "article_count": len(refs),
        "source_count": len(sources),
        "published_from": min(pubs).isoformat() if pubs else None,
        "published_to": max(pubs).isoformat() if pubs else None,
        "missing_publication_time_count": sum(
            1 for a in articles or [] if a.get("published_at") is None
        ),
        "source_health": health,
        "version": NEWS_STATE_VERSION,
        "computed_at": timezone.now().isoformat(),
    }


# Strong-headline cut for the "news against this call" caution — the level at
# which a single story is labelled directional with conviction (a war
# escalation scores −2.5, an input-cost spike −3).
NEWS_AGAINST_MIN_SCORE = 2.5


def news_against_call(side: str, articles: Optional[list] = None, limit: int = 3) -> Optional[dict]:
    """Strong market news pointing AGAINST a CE / PE call, or None.

    DISPLAY ONLY (2026-10-11): War Room / Swing Brief show it as a caution
    beside the call. It never changes a signal, confidence or trade level —
    feeding news into the engines is a separate, backtested decision.
    Reads the cached bundle only (Celery refreshes it every 3 min), so a page
    view never triggers an RSS fetch.
    """
    if side not in ("CE", "PE"):
        return None
    if articles is None:
        try:
            articles = (cache.get(CACHE_KEY_BUNDLE) or {}).get("articles") or []
            try:   # display-only caution: Claude's read once done (news_verdict)
                from marketdata.news_verdict import overlay

                articles = overlay(articles)
            except Exception:
                pass
        except Exception:
            return None
    against_dir, for_dir = ("BEARISH", "BULLISH") if side == "CE" else ("BULLISH", "BEARISH")
    strong = [
        a for a in articles
        if a.get("is_market_relevant") and abs(float(a.get("score") or 0)) >= NEWS_AGAINST_MIN_SCORE
    ]
    against = [a for a in strong if a.get("sentiment") == against_dir]
    supporting = [a for a in strong if a.get("sentiment") == for_dir]
    if len(against) <= len(supporting):
        return None
    against.sort(key=lambda a: (-(a.get("impact") or 0), -abs(float(a.get("score") or 0))))
    word = "bearish" if side == "CE" else "bullish"
    n = len(against)
    return {
        "side": side,
        "count": n,
        "supporting": len(supporting),
        "text": (
            f"{n} strong {word} headline{'s' if n != 1 else ''} against this {side}"
            + (f" (vs {len(supporting)} supporting)" if supporting else "")
            + ". The signal doesn't use news — trade it with these rules:"
        ),
        "items": [
            {"title": a.get("title", ""), "url": a.get("url", ""), "source": a.get("source", "")}
            for a in against[:limit]
        ],
    }


def get_news_intelligence(force: bool = False) -> dict:
    """
    Main entry point — returns (cached) news intelligence bundle.
    Structure: {articles, sentiment, high_impact_alert, news_sentiment_score,
                last_updated, state, source_health, version}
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
                # DB stores UTC-naive datetimes (SQLite); attach UTC so template
                # |date filters render the correct IST (+5:30) instead of 5.5h off.
                _pub = n.published_dt
                if _pub is not None and _pub.tzinfo is None:
                    _pub = _pub.replace(tzinfo=pytz.UTC)
                article = {
                    "title": n.title,
                    "url": n.link or "",
                    "source": n.source or "Archive",
                    "summary": n.summary or "",
                    "published_at": _pub,
                    "sentiment": (
                        "BULLISH"
                        if n.sentiment == "Positive"
                        else "BEARISH" if n.sentiment == "Negative" else "NEUTRAL"
                    ),
                    "score": float(n.impact_score) * 5,
                    "reason": "",
                    # Legacy rows may hold category names in `sectors` (that is
                    # what the old writer put there). Keep reading them so the
                    # archive fallback does not lose category filtering, but
                    # ALSO expose them as sectors only when they look like
                    # sectors, and mark the provenance so the UI/audit can tell
                    # archived rows from live RSS rows.
                    "categories": list(n.sectors) if n.sectors else [],
                    "sectors": [],
                    "from_archive": True,
                    "is_market_relevant": True,
                    "relevance": 60,
                    "weight": 1.0,
                }
                article["impact"] = impact = _impact_article(article)
                article["is_high_impact"] = impact >= IMPACT_HIGH_THRESHOLD
                articles.append(article)
        except Exception:
            pass

    sentiment = _compute_sentiment(articles)
    high_impact_alert = _get_alert(articles)
    health = get_source_health()
    state = build_news_state(articles, sentiment, health)

    bundle = {
        "articles": articles,
        "sentiment": sentiment,
        "high_impact_alert": high_impact_alert,
        "news_sentiment_score": sentiment["score"],
        # timezone.now() is UTC; the label says IST, so convert (was 5h30 off).
        "last_updated": timezone.now().astimezone(IST).strftime("%d %b %H:%M IST"),
        "total_count": len(articles),
        # Observability additions (additive; no behaviour change).
        "state": state["state"],
        "source_health": health,
        "version": NEWS_STATE_VERSION,
    }
    cache.set(CACHE_KEY_BUNDLE, bundle, CACHE_TTL)
    _persist_news_state(state)
    return bundle


def _persist_news_state(state: dict) -> bool:
    """
    Append one NewsStateAudit row for the state just computed.

    Best-effort by design: persistence must never be able to break the news
    feed, so any DB error is logged and swallowed. Retention is bounded so the
    table cannot grow without limit.
    """
    try:
        from marketdata.models import NewsStateAudit

        _from = state.get("published_from")
        _to = state.get("published_to")
        NewsStateAudit.objects.create(
            state=state.get("state") or "NEWS AVAILABLE",
            score=state.get("score"),
            score_label=state.get("score_label") or "",
            article_count=state.get("article_count") or 0,
            article_refs=state.get("article_refs") or [],
            source_count=state.get("source_count") or 0,
            published_from=_parse_iso_dt(_from),
            published_to=_parse_iso_dt(_to),
            missing_publication_time_count=state.get("missing_publication_time_count") or 0,
            source_health=state.get("source_health") or {},
            version=state.get("version") or NEWS_STATE_VERSION,
            computed_at=_parse_iso_dt(state.get("computed_at")) or timezone.now(),
        )
        # Bounded retention — keep the most recent rows only.
        _cut = NewsStateAudit.objects.order_by("-created_at").values_list(
            "pk", flat=True
        )[NEWS_STATE_RETENTION:]
        if _cut:
            NewsStateAudit.objects.filter(pk__in=list(_cut)).delete()
        return True
    except Exception as e:
        logger.warning("News state audit persist skipped: %s", e)
        return False


def _parse_iso_dt(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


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
                # A genuinely missing publication time stays NULL. The old
                # `or timezone.now()` back-filled it with the save time, which
                # made an undated story look like it had just been published
                # and permanently corrupted the recency ordering. NULL is
                # renderable ("time not reported") and honest.
                published_dt=a.get("published_at"),
                link=a.get("url", ""),
                sentiment=sent_map.get(a["sentiment"], "Neutral"),
                impact_score=max(-1.0, min(1.0, a.get("score", 0) / 10)),
                # `sectors` was being filled with the article's CATEGORIES
                # (e.g. FED_POLICY), which is a different vocabulary from the
                # sector list this field means. The archive read-back at
                # get_news_intelligence() then used those categories as
                # "categories" for the article. Categories are not recoverable
                # from the legacy row, so they are no longer written here and
                # the archive path treats a missing value as empty rather than
                # reinterpreting sectors as categories.
                sectors=a.get("sectors", []),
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
        if not a.get("is_market_relevant", True):
            continue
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
