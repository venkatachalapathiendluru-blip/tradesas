"""Regressions from the 2026-10-07 RBI hike day (news scoring, categories, themes, feed)."""
import datetime

import pytest
from django.utils import timezone

from marketdata.news_engine import _categories, _score
from marketdata.news_themes import build_themes


@pytest.mark.parametrize("title,summary,label", [
    ("'Calibrated' Turn Vs Off-Cycle Shocker: How The New RBI Hike Cycle Compares To 2022",
     'RBI Governor Sanjay Malhotra clarified that rate cuts are "off the table" for the near future.', "BEARISH"),
    ("More banks raise loan rates as RBI repo hike filters through", "", "BEARISH"),
    ("RBI shifts to calibrated tightening: What it means for repo rates, bonds and the rupee", "", "BEARISH"),
    ("Nifty Outlook for October 8: RBI rate hike, hawkish stance put focus on 22,500-22,800 range", "", "BEARISH"),
])
def test_rbi_hike_wording_scores_bearish(title, summary, label):
    assert _score(title, summary)[0] == label


def test_overlapping_keywords_count_once():
    # "rate cuts" used to also count "rate cut" → +5 for one idea
    assert _score("RBI signals rate cuts", "")[1] == 2.5


def test_post_negation_flips_rate_cut():
    assert _score("Rate cuts are off the table, says RBI governor", "")[1] < 0


@pytest.mark.parametrize("title,cat,expected", [
    ("RBI hikes repo rate by 25 bps", "FED_POLICY", False),
    ("Fed holds rates, Powell signals patience", "FED_POLICY", True),
    ("PC Jeweller receives award, software exports rise", "GEOPOLITICAL", False),
    ("Russia-Ukraine war escalates", "GEOPOLITICAL", True),
    ("Kanniyakumari tops State in e-Sevai revenue certificate applications", "EARNINGS", False),
    ("Jubilant Foodworks Q2 update: revenue grows in double digits", "EARNINGS", True),
])
def test_category_patterns(title, cat, expected):
    assert (cat in _categories(title)) is expected


def _art(title, cats, score, sentiment, relevant=True):
    return {"title": title, "categories": cats, "score": score, "sentiment": sentiment,
            "is_market_relevant": relevant, "published_at": timezone.now() - datetime.timedelta(hours=1)}


def test_themes_group_once_and_skip_non_market():
    arts = [
        _art("RBI hikes repo rate", ["RBI_POLICY", "BANKING"], -8, "BEARISH"),
        _art("Banks raise loan rates after RBI hike", ["RBI_POLICY", "BANKING"], -4.5, "BEARISH"),
        _art("Bonds tumble after RBI", ["RBI_POLICY"], -1.5, "NEUTRAL"),
        _art("Local civic story", ["EARNINGS"], 0, "NEUTRAL", relevant=False),
        _art("Another civic story", ["EARNINGS"], 0, "NEUTRAL", relevant=False),
    ]
    themes = build_themes(arts)
    assert [t["category"] for t in themes] == ["RBI_POLICY"]
    t = themes[0]
    assert t["count"] == 3 and t["direction"] == "BEARISH" and "BANKNIFTY" in t["note"]


@pytest.mark.django_db
def test_feed_hides_non_market_by_default(client):
    from django.contrib.auth.models import User
    from unittest.mock import patch

    arts = [dict(_art("RBI hikes repo rate", ["RBI_POLICY"], -8, "BEARISH"), url="https://x/1", source="X", summary="", impact=70, is_high_impact=True),
            dict(_art("Civic story", [], 0, "NEUTRAL", relevant=False), url="https://x/2", source="X", summary="", impact=0, is_high_impact=False)]
    client.force_login(User.objects.create_user("nw_user", password="x", is_staff=True))
    intel = {"articles": arts, "sentiment": {"score": 40, "label": "BEARISH", "bull_count": 0, "bear_count": 1, "neutral_count": 1}}
    with patch("marketdata.news_engine.get_news_intelligence", return_value=intel):
        page = client.get("/marketdata/news/?impact=0").content.decode()
        full = client.get("/marketdata/news/?impact=0&all=1").content.decode()
    assert "Civic story" not in page and "hidden — not market news" in page
    assert "Civic story" in full


def test_one_event_cannot_make_a_strong_verdict_by_repetition():
    from marketdata.news_engine import THEME_VOTE_CAP, compute_option_verdict

    rbi = [dict(_art(f"RBI hike write-up {i}", ["RBI_POLICY"], -4, "BEARISH"), summary="") for i in range(10)]
    other = [dict(_art(f"Market headline {i}", [], 0, "NEUTRAL"), summary="") for i in range(5)]
    v = compute_option_verdict(rbi + other, {"score": 40})
    assert v["bear"] == THEME_VOTE_CAP          # ten write-ups, one capped vote pool
    assert v["severity"] != "STRONG"


@pytest.mark.parametrize("title,sector,expected", [
    ("Kanniyakumari tops State in e-Sevai revenue certificate disposal", "AUTO", False),
    ("Maruti EV sales rise 12%", "AUTO", True),
    ("Four students die after inhaling toxic gas", "OIL_GAS", False),
    ("Sun Pharmaceutical board to consider NCD issue", "PHARMA", True),
    ("Metals rally as China stimulus lifts demand", "METALS", True),
])
def test_sector_patterns_are_word_bounded(title, sector, expected):
    from marketdata.news_engine import _sectors

    assert (sector in _sectors(title)) is expected
