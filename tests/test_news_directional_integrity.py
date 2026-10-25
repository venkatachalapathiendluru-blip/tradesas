"""News directional-integrity regressions (Bull/Bear must be target evidence).

The row score / BULLISH-BEARISH label is DIRECTIONAL EVIDENCE FOR INDIAN
INDICES. These pin the defects found on the live 2026-09-30 feed: entity names
("gift nifty", "sbi") carried a sign, generic move words scored moves in gold /
crude / euro as NIFTY direction, "pre-war" matched "war", and the title fused
with the summary into one clause. Headlines/summaries below are verbatim from
that feed; point values are the existing lexicon values, not new ones.
"""

from datetime import timedelta

import pytest
from django.utils import timezone as dj_timezone

from marketdata import news_engine
from marketdata.news_engine import (
    _compute_sentiment,
    _impact_article,
    _score,
    compute_option_verdict,
)

GIFT_WEAK_TITLE = (
    "Stock Market Today Live: GIFT Nifty Signals Weak Opening For Sensex, "
    "Nifty After Record High Bond Yields"
)
GIFT_WEAK_SUMMARY = (
    "Stock Market Today Live Updates: The Indian stock market is likely to remain "
    "volatile after renewed geopolitical tensions between the US and Iran and rise "
    "in crude oil prices. The trends on Gift Nifty also signal a weak start for the "
    "Indian benchmark indices, Nifty 50 and Sensex, today."
)
MIDEAST_TITLE = "Mideast Crude Oil Flows Hit 98% of Pre-War Level, JPMorgan Says"
MIDEAST_SUMMARY = (
    "Crude oil flows from the Middle East are almost back to pre-war levels despite "
    "continued risks to shipping, according to JPMorgan Chase & Co."
)
GOLD_TITLE = "Gold heads for monthly decline, US inflation data looms"
GOLD_SUMMARY = (
    "On Wednesday, gold prices remained stable, although they are poised for a "
    "monthly decline. Market participants are scrutinizing US inflation metrics to "
    "gauge the Federal Reserve's upcoming policies."
)
DOLLAR_TITLE = "Dollar set for September rise, mainly at euro's expense"
DOLLAR_SUMMARY = (
    "The dollar is close to a yearly high against the euro, driven by strong US "
    "economic growth. Concerns around energy supplies and debt in Europe have added "
    "pressure on the euro. Important US economic data is expected to influence "
    "interest rate expectations in the near future."
)
OIL_TITLE = "Oil climbs after Trump denies he is willing to ease sanctions on Iran"
OIL_SUMMARY = (
    "Oil prices surged following US President Donald Trump's clear stance of not "
    "easing sanctions on Iran. In the US, crude and gasoline inventories increased "
    "last week, while distillate stocks fell."
)


def art(**over):
    base = {
        "title": "Headline", "url": "https://example.test/a/1", "source": "S",
        "summary": "", "published_at": dj_timezone.now() - timedelta(minutes=10),
        "sentiment": "NEUTRAL", "score": 0.0, "reason": "", "categories": [],
        "sectors": [], "is_market_relevant": True, "relevance": 70, "weight": 1.0,
    }
    base.update(over)
    base["impact"] = _impact_article(base)
    base["is_high_impact"] = base["impact"] >= news_engine.IMPACT_HIGH_THRESHOLD
    return base


# ── 1/2. wording polarity ≠ target direction ─────────────────────────────────


def test_positive_wording_with_bearish_target_implication():
    # "climbs"/"surged" are positive words about OIL; the documented crude
    # cost-spike transmission makes it bearish for Indian indices.
    sent, pts, reason = _score(OIL_TITLE, OIL_SUMMARY)
    assert sent == "BEARISH" and pts < 0
    assert "cost spike" in reason


def test_negative_wording_with_bullish_target_implication():
    # "weakens" is negative wording; a weaker dollar is the existing bullish
    # mechanism term for Indian indices.
    assert _score("Dollar weakens")[1] == news_engine.BULLISH_KW["dollar weakens"]


# ── 3/4/10/11. neutral / unknown → zero points ───────────────────────────────


def test_neutral_article_scores_zero():
    assert _score(
        "SP Group to raise $125 million via tap issue, Rs 3,250 crore in rupee bonds"
    ) == ("NEUTRAL", 0.0, "")


@pytest.mark.parametrize(
    "ai_label,title,summary",
    [
        ("UNKNOWN", MIDEAST_TITLE, MIDEAST_SUMMARY),
        ("NEUTRAL", "D-Street set for a cautious opening as GIFT Nifty signals muted start", ""),
    ],
)
def test_ai_unknown_or_neutral_without_target_evidence_scores_zero(ai_label, title, summary):
    # The AI read is informational and never consulted here; with no
    # independent target evidence the deterministic score is 0 as well.
    assert _score(title, summary) == ("NEUTRAL", 0.0, "")


def test_pre_war_is_not_war():
    assert news_engine._find_occurrences("back to pre-war levels", "war") == []
    assert news_engine._find_occurrences("post-war recovery", "war") == []
    assert news_engine._find_occurrences("war escalates", "war") == [0]


# ── 5/6/7/19. asset direction ≠ NIFTY direction ─────────────────────────────


@pytest.mark.parametrize(
    "title,summary",
    [
        (GOLD_TITLE, GOLD_SUMMARY),
        ("Gold's Record Rally, High Taxes Fuel India's Under-The-Counter Cash Market", ""),
    ],
)
def test_gold_article_is_not_nifty_direction(title, summary):
    assert _score(title, summary)[:2] == ("NEUTRAL", 0.0)


@pytest.mark.parametrize(
    "title",
    [
        MIDEAST_TITLE,
        "Brent Crude Near $103 As Strait Of Hormuz Uncertainty Offsets Saudi Supply Recovery",
        "Oil climbs",
    ],
)
def test_crude_article_is_not_automatically_nifty_direction(title):
    assert _score(title)[:2] == ("NEUTRAL", 0.0)


@pytest.mark.parametrize(
    "title,summary",
    [
        (DOLLAR_TITLE, DOLLAR_SUMMARY),
        ("Euro Falls to 16-Month Low as Hawkish Fed Bets Boost Dollar", ""),
    ],
)
def test_usd_article_is_not_automatically_nifty_direction(title, summary):
    assert _score(title, summary)[:2] == ("NEUTRAL", 0.0)


def test_documented_usd_mechanism_still_counts_once():
    # "rupee falls" is an explicit mechanism term; the generic "falls" in the
    # same rupee clause must not add a second bearish vote (was −4).
    assert _score("Rupee falls")[1] == -news_engine.BEARISH_KW["rupee falls"]


def test_foreign_equity_move_is_not_direct_nifty_evidence():
    title = "US stocks: US market ends slightly lower as bond yields hold near multi-decade highs"
    assert _score(title)[:2] == ("NEUTRAL", 0.0)


def test_inventory_stocks_are_not_equities():
    assert _score("In the US, distillate stocks fell")[:2] == ("NEUTRAL", 0.0)


# ── 8/9. GIFT Nifty opening semantics ────────────────────────────────────────


def test_weak_gift_nifty_opening_is_not_bull():
    sent, pts, _ = _score(GIFT_WEAK_TITLE, GIFT_WEAK_SUMMARY)
    assert sent == "BEARISH" and pts < 0


def test_gift_nifty_name_alone_carries_no_direction():
    assert "gift nifty" not in news_engine.BULLISH_KW
    assert _score("Sensex Today | Nifty 50 | Stock Market Live Updates: GIFT Nifty signals a muted start")[:2] == (
        "NEUTRAL", 0.0,
    )


def test_explicit_gift_nifty_up_still_counts():
    assert _score("GIFT Nifty up")[1] == news_engine.BULLISH_KW["gift nifty up"]


def test_cautious_opening_is_not_bull():
    assert _score("D-Street set for a cautious opening as GIFT Nifty signals muted start")[0] != "BULLISH"


def test_entity_names_carry_no_direction():
    for kw in ("sbi", "prab", "retail investor", "domestic institutional"):
        assert kw not in news_engine.BULLISH_KW and kw not in news_engine.BEARISH_KW
    assert _score("SBI board meets on Friday")[:2] == ("NEUTRAL", 0.0)


# ── 12. conflicting evidence ─────────────────────────────────────────────────


def test_conflicting_target_evidence_does_not_manufacture_direction():
    sent, pts, _ = _score("Nifty gains while Sensex falls")
    assert sent == "NEUTRAL" and pts == 0.0


def test_gold_pair_no_longer_contradicts():
    for kw in ("gold rally", "gold surge", "gold price rises"):
        assert kw not in news_engine.BULLISH_KW and kw not in news_engine.BEARISH_KW


# ── 13. duplicates ───────────────────────────────────────────────────────────


def test_duplicate_headline_across_feeds_counts_once(monkeypatch):
    feeds_cfg = [
        {"name": "Dup A", "url": "https://example.test/a", "weight": 1.0},
        {"name": "Dup B", "url": "https://example.test/b", "weight": 1.0},
    ]

    class _Entry:
        title = "Nifty falls as FII selling continues"
        link = "https://example.test/1"
        summary = ""
        published = None

    class _Feed:
        bozo = False
        entries = [_Entry()]

    monkeypatch.setattr(news_engine, "RSS_FEEDS", feeds_cfg)
    monkeypatch.setattr(
        news_engine, "_fetch_feed",
        lambda cfg: (cfg, _Feed(), {"source": cfg["name"], "status": "OK", "detail": "", "article_count": 1}),
    )
    arts = news_engine.fetch_articles()
    assert len(arts) == 1
    assert _compute_sentiment(arts)["bear_count"] == 1


# ── 14–18. impact / recency / source weight / relevance ≠ direction ─────────


def _neutral_heavy():
    return art(
        title="Nifty, Sensex await RBI policy outcome", sentiment="NEUTRAL", score=0.0,
        categories=["RBI_POLICY"], weight=3.0, relevance=95,
        published_at=dj_timezone.now() - timedelta(minutes=1),
    )


def test_impact_recency_weight_relevance_do_not_create_direction():
    a = _neutral_heavy()
    assert a["impact"] > 0 and a["is_market_relevant"]
    s = _compute_sentiment([a] * 5)
    assert s["bull_count"] == s["bear_count"] == 0
    assert s["score"] == 50
    v = compute_option_verdict([a] * 5, s)
    assert v["bull"] == v["bear"] == 0
    assert v["action"] == "WAIT"


def test_high_impact_is_not_bullish_or_bearish():
    a = _neutral_heavy()
    a["is_high_impact"] = True
    v = compute_option_verdict([a, a, a], _compute_sentiment([a, a, a]))
    assert (v["bull"], v["bear"], v["action"]) == (0, 0, "WAIT")


# ── 20/21. valid evidence keeps its existing contribution ────────────────────


def test_valid_bullish_article_keeps_existing_points():
    expected = news_engine.BULLISH_KW["surge"] + news_engine.BULLISH_KW["record high"]
    assert _score("Sensex, Nifty surge to record high") == (
        "BULLISH", expected, "+record high, +surge",
    )


def test_valid_bearish_article_keeps_existing_points():
    expected = -(news_engine.BEARISH_KW["falls"] + news_engine.BEARISH_KW["fii selling"])
    sent, pts, _ = _score("Nifty falls as FII selling continues")
    assert (sent, pts) == ("BEARISH", expected)


# ── 22. conservative option decision preserved ───────────────────────────────


def test_news_decision_waits_on_sparse_or_ambiguous_news():
    assert compute_option_verdict([], None)["action"] == "WAIT"
    arts = [
        art(title=t, sentiment=s, score=p)
        for t, (s, p, _) in (
            (MIDEAST_TITLE, _score(MIDEAST_TITLE, MIDEAST_SUMMARY)),
            (GOLD_TITLE, _score(GOLD_TITLE, GOLD_SUMMARY)),
            (DOLLAR_TITLE, _score(DOLLAR_TITLE, DOLLAR_SUMMARY)),
        )
    ]
    assert compute_option_verdict(arts, _compute_sentiment(arts))["action"] == "WAIT"


# ── sentence-level foreign venue / relief negator ────────────────────────────


def test_foreign_venue_applies_to_whole_sentence():
    title = "Global Market: European stocks edge higher, tech shares lead gains"
    assert _score(title)[:2] == ("NEUTRAL", 0.0)


def test_indian_index_in_sentence_still_counts_with_global_cue():
    assert _score("Nifty gains as Asian stocks rally")[0] == "BULLISH"


def test_tariff_exemption_is_not_bearish():
    title = "Sun Pharma, Aurobindo Pharma, other stocks in focus as Trump exempts India from tariffs"
    assert _score(title)[0] != "BEARISH"


# ── flow aggregation: syndicated duplicate counts once ───────────────────────


@pytest.mark.django_db
def test_flow_summary_counts_syndicated_duplicate_once():
    from marketdata.models import NewsFlowItem
    from marketdata.news_flow import summarize

    now = dj_timezone.now()
    for n, url in enumerate(("https://a.test/1", "https://b.test/2")):
        NewsFlowItem.objects.create(
            key=f"dup{n}", title="Nifty falls as FII selling continues", source=f"S{n}",
            url=url, published_at=now - timedelta(minutes=30), sentiment="BEARISH",
            score=-4.5, impact=70, is_market_relevant=True, categories=["FII_FLOW"],
            horizon_days=2.0,
        )
    w6 = next(w for w in summarize(now)["windows"] if w["label"] == "6h")
    assert (w6["bear"], w6["total"]) == (1, 1)


# ── Geopolitical topic words need Indian-equity context (audit 2026-09-30) ───
# 34/37 geopolitical-only Bear rows in the 7-day store had no Indian-equity
# link. The first seven headlines are verbatim from that store.

_BSE_VALUATION_TITLE = "202 BSE 500 stocks trade below five-year average valuations"
_BSE_VALUATION_SUMMARY = (
    "An analysis indicates that more than 50% of companies within the BSE 500 are "
    "trading below their five-year average valuations. Furthermore, close to "
    "two-thirds of these organizations have not provided any returns in the past two "
    "years. Geopolitical tensions have resulted in marked volatility in energy prices, "
    "impacting logistics and commodity costs on a global scale."
)


@pytest.mark.parametrize(
    "title,summary",
    [
        ("God of War Laufey Pre-Orders Begin: Price, Editions, Release Date And Where To Buy", ""),
        ("Costco's Quarterly Profit Beats Estimates On Tariff Refunds", ""),
        ("US, China Reach Tariff Cuts Covering $60 Billion In Goods, Agriculture Included", ""),
        (
            "Oil Price Today (September 30): Crude oil at $104 as Trump rejects easing Iran "
            "sanctions. What are experts saying?",
            "",
        ),
        ("No hostels and poor PGs: inside India’s student housing crisis", ""),
        (_BSE_VALUATION_TITLE, _BSE_VALUATION_SUMMARY),
        ("Iran sanctions intensify", ""),
        ("Iranian Rial hits record low amid sanctions", ""),
        ("Bond crisis worsens as US Treasury yields rise", ""),
        ("Iran threatens wider war", ""),
        ("US-China trade war escalates", ""),
    ],
)
def test_geopolitical_event_without_indian_equity_evidence_scores_zero(title, summary):
    assert _score(title, summary)[:2] == ("NEUTRAL", 0.0)


def test_crude_falling_headline_is_bullish_mechanism():
    # Falling crude is a transmission to Indian indices (India imports ~85 %),
    # the mirror of the cost-spike rule — the war words beside it don't count.
    assert _score("Oil prices edge lower as Iran says it is open to diplomacy to end the war")[:2] == ("BULLISH", 2.0)


@pytest.mark.parametrize("index", ["Sensex", "Nifty"])
def test_indian_index_falls_with_geopolitical_event_keeps_existing_bear(index):
    # "falls" is in the index clause; the event clause names no Indian equity.
    assert _score(f"{index} falls as geopolitical tensions escalate") == (
        "BEARISH", -news_engine.BEARISH_KW["falls"], "-falls",
    )


def test_geopolitical_word_linked_to_indian_equities_stays_directional():
    expected = -(news_engine.BEARISH_KW["falls"] + news_engine.BEARISH_KW["sanctions"])
    sent, pts, _ = _score("Nifty falls as Iran sanctions raise risks for Indian equities")
    assert (sent, pts) == ("BEARISH", expected)


def test_indian_index_rise_despite_geopolitical_tension_keeps_its_evidence():
    assert _score("Sensex rises despite geopolitical tensions")[1] == news_engine.BULLISH_KW["rises"]


# ── Foreign equity moves are not NIFTY direction ─────────────────────────────


@pytest.mark.parametrize(
    "title,summary",
    [
        ("China stocks rise", ""),
        ("China stocks rally", ""),
        ("Hong Kong shares fall", ""),
        ("US semiconductor shares rise", ""),
        ("US semiconductor shares surge", ""),
        ("US semiconductor stocks rally", ""),
        ("American stocks rally", ""),
        ("US stocks rally", ""),
        ("US shares fall", ""),
        ("Asian shares rise, tech shares lead gains", ""),
        ("China, Hong Kong stocks decline as Trump-Xi talks face investor scepticism", ""),
        (
            "Global Market Today: Asian shares rise as tech stocks lead, bonds in focus",
            "The moves came after gains for a key gauge of US semiconductor shares, while "
            "President Donald Trump rejected regulations on artificial intelligence.",
        ),
    ],
)
def test_foreign_equity_move_is_not_indian_evidence(title, summary):
    assert _score(title, summary)[:2] == ("NEUTRAL", 0.0)


# ── Indian-equity and mechanism guards (existing values unchanged) ───────────


def test_sensex_rises_keeps_existing_bull_points():
    assert _score("Sensex rises")[1] == news_engine.BULLISH_KW["rises"]


def test_nifty_falls_keeps_existing_bear_points():
    assert _score("Nifty falls") == ("BEARISH", -news_engine.BEARISH_KW["falls"], "-falls")


def test_nifty_rises_after_fii_buying_keeps_existing_bull_points():
    expected = news_engine.BULLISH_KW["rises"] + news_engine.BULLISH_KW["fii buying"]
    assert _score("Nifty rises after FII buying")[:2] == ("BULLISH", expected)


def test_repo_rate_cut_mechanism_unchanged():
    assert _score("RBI cuts repo rate")[:2] == ("BULLISH", news_engine.BULLISH_KW["cuts repo rate"])


def test_crude_cost_spike_rule_unchanged():
    # Existing 2026-09-22 rule: net = min(directional − 3.0, −2.0); here the
    # generic "surge" is about crude, so directional is 0.
    assert _score("Crude oil prices surge") == ("BEARISH", -3.0, "-cost spike")


def test_gift_nifty_weak_opening_bear_rests_on_index_evidence():
    sent, pts, reason = _score(GIFT_WEAK_TITLE, GIFT_WEAK_SUMMARY)
    assert sent == "BEARISH"
    # "weak opening" (title) + "weak start" (summary): pre-open gap calls on Sensex/Nifty
    assert pts == -(news_engine.BEARISH_KW["weak opening"] + news_engine.BEARISH_KW["weak start"])
    assert "geopolitical" not in reason


def test_d_street_summary_evidence_still_scores():
    summary = (
        "Nifty fell significantly, closing at 22,716 after hitting a six-month low "
        "during the trading session."
    )
    title = "D-Street set for a cautious opening as GIFT Nifty signals muted start"
    assert _score(title, summary) == ("BEARISH", -news_engine.BEARISH_KW["fell"], "-fell")


# ── pre-open gap calls (2026-10-09 audit) ────────────────────────────────────


def test_positive_start_headline_not_flipped_by_summary_crude_recap():
    # Title calls the open higher; the summary recaps yesterday's crude jump.
    # The summary-only cost spike must not overturn the title (was −2.5 BEARISH).
    sent, pts, reason = _score(
        "D-Street poised for positive start as GIFT Nifty signals gains",
        "Benchmark indices encountered significant pressure as both US bond yields "
        "and crude oil prices climbed above $104 per barrel.",
    )
    assert sent == "BULLISH" and pts > 0
    assert "cost spike" not in reason


def test_gap_call_phrases_are_symmetric():
    assert _score("Nifty set for positive start")[0] == "BULLISH"
    assert _score("Nifty set for negative start")[0] == "BEARISH"
    assert (news_engine.BULLISH_KW["gap-up"] == news_engine.BEARISH_KW["gap-down"])


def test_title_cost_spike_still_bearish_despite_gap_call_elsewhere():
    # The override relaxation applies only to a summary-only spike.
    assert _score("Crude oil prices surge, GIFT Nifty signals positive start")[0] != "BULLISH"


def test_open_in_green_counts_only_for_indian_equity():
    assert _score("Nifty, Sensex set to open in green")[1] > 0
    assert _score("Sensex, Nifty likely to open lower")[0] == "BEARISH"
    assert _score("Gold opens higher on Fed bets")[1] == 0     # not NIFTY evidence


def test_asian_stocks_open_lower_is_bearish_cue():
    assert _score("Asian stocks open lower as AI spending doubts hit Wall Street")[0] == "BEARISH"


def test_crude_spikes_without_oil_word_is_cost_spike():
    # `crude oil?` only matched "crude oi…"; "crude spikes" scored 0 (2026-10-09).
    sent, _, reason = _score("Wall St turns lower as crude spikes, chip stocks weigh")
    assert sent == "BEARISH" and "cost spike" in reason


def test_figurative_deal_drought_is_not_rainfall_risk():
    assert _score("Japan Deal Drought Cuts IPO Fundraising to Lowest in 14 Years")[1] == 0
    assert "MONSOON" not in news_engine._categories("Japan Deal Drought Cuts IPO Fundraising")
    assert _score("Monsoon drought hits kharif sowing")[0] == "BEARISH"
