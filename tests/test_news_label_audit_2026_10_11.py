"""2026-10-11 news label audit: lone sector tags and wage "earnings" are not market news."""
import pytest

from marketdata.news_engine import _categories, _relevance, _sectors


def _rel(title, summary=""):
    return _relevance(title, summary, tuple(_categories(title, summary)), tuple(_sectors(title, summary)))[0]


@pytest.mark.parametrize("title,summary", [
    ("Ladakh activist Sonam Wangchuk warns of fresh protest if detained people not released in Delhi",
     "In a video post on social media, Mr. Wangchuk said he expected the biggest democracy to allow peaceful protests"),
    ("Iran MP Mocks Pakistan's America-Iran Mediation, Says Even Shehbaz Sharif's Tweet Was US-Written", ""),
    ("Microsoft's Satya Nadella Calls For AI Accountability, Timely Disclosure Of System Failures", ""),
    ("Locked out of central Delhi, daily-wage workers lose day’s earnings", ""),
])
def test_sector_tag_alone_is_not_market_news(title, summary):
    assert _rel(title, summary) is False


@pytest.mark.parametrize("title", [
    "AI data-centre boom puts India’s power grid under pressure, drives up upgrade costs",
    "BPTP sells 150 apartments in its new housing project at Faridabad",
    "IndiGo shares fall 4% after airline cuts guidance",
])
def test_company_news_with_sector_tag_stays(title):
    assert _rel(title) is True


def test_wage_earnings_is_not_earnings_category():
    assert "EARNINGS" not in _categories("Daily-wage workers lose day’s earnings")
    assert "EARNINGS" not in _categories("Daily-wage workers lose day's earnings")
    assert "EARNINGS" in _categories("Infosys earnings beat estimates")


def _rss(*items):
    body = "".join(f"<item><title>{t}</title><link>http://x/{t}</link><pubDate>{d}</pubDate></item>" for t, d in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>f</title>{body}</channel></rss>'


def _fetch(xml, monkeypatch):
    import feedparser
    from marketdata import news_engine
    real = feedparser.parse
    monkeypatch.setattr(news_engine.feedparser, "parse", lambda url, **kw: real(xml))
    return news_engine._fetch_feed({"name": "T", "url": "u", "weight": 1.0})


def test_unsorted_feed_is_read_newest_first(monkeypatch):
    from django.utils import timezone
    now = timezone.now()
    old, new = (now - timezone.timedelta(days=2)), (now - timezone.timedelta(hours=1))
    fmt = "%a, %d %b %Y %H:%M:%S +0000"
    _, feed, health = _fetch(_rss(("old", old.strftime(fmt)), ("new", new.strftime(fmt))), monkeypatch)
    assert [e.title for e in feed.entries] == ["new", "old"]
    assert health["status"] == "OK"


def test_frozen_feed_is_reported_stale_not_ok(monkeypatch):
    _, feed, health = _fetch(_rss(("x", "Sun, 05 Oct 2025 09:29:00 +0000")), monkeypatch)
    assert feed is not None and health["status"] == "STALE"
    assert "no new items since 2025-10-05" in health["detail"]


@pytest.mark.parametrize("title", [
    "Iran's Guards say tanker exploded after hitting mine in Strait of Hormuz",
    "Trump says US 'may' join Saudi strikes on Houthis",
])
def test_oil_route_attacks_are_market_news(title):
    assert _rel(title) is True


def test_astrology_column_is_not_market_news():
    assert _rel("New Moon on October 10 could change the money story for 4 Zodiac Signs",
                "The financial shift may not happen overnight; progress through a new contract.") is False


def test_world_feed_drops_non_market_stories(monkeypatch):
    import feedparser
    from django.utils import timezone

    from marketdata import news_engine
    d = timezone.now().strftime("%a, %d %b %Y %H:%M:%S +0000")
    xml = _rss(("Bear Grylls bought a 20-acre island and houseboat, cheaper than a flat", d),
               ("Nine killed in shooting in Pennsylvania", d),
               ("Iran's Guards say tanker exploded after hitting mine in Strait of Hormuz", d))
    real = feedparser.parse
    monkeypatch.setattr(news_engine.feedparser, "parse", lambda url, **kw: real(xml))
    monkeypatch.setattr(news_engine, "RSS_FEEDS", [{"name": "W", "url": "u", "weight": 1.0, "market_only": True}])
    monkeypatch.setattr(news_engine, "_set_source_health", lambda rows: None)
    assert [a["title"] for a in news_engine.fetch_articles()] == [
        "Iran's Guards say tanker exploded after hitting mine in Strait of Hormuz"]


@pytest.mark.parametrize("title", [
    "Missile strikes passenger terminal at Riyadh airport, many wounded",
    "Iran's Guards say tanker exploded after hitting mine in Strait of Hormuz",
    "Russian attacks kill 20 in Ukraine after Trump strikes diesel deal with Putin",
    "Israel strikes Lebanon, Hezbollah retaliates with rockets",
    "Trump says US 'may' join Saudi strikes on Houthis",
])
def test_war_escalation_is_bearish_market_news(title):
    from marketdata.news_engine import _score
    assert _rel(title) is True
    assert _score(title)[0] == "BEARISH"


@pytest.mark.parametrize("title", [
    "Iran agrees ceasefire after Saudi strikes",          # de-escalation
    "Putin relays Iran's peace stance to Trump: Kremlin",
    "Taiwan's leader says increasing defence spending to 'deter war'",
    "God of War pre-orders open",                         # 2026-09-30 audit stays fixed
    "Workers strike at Samsung India plant",
    "Heart attack cases rise in India",
])
def test_peace_and_non_war_headlines_not_forced_bearish(title):
    from marketdata.news_engine import _score
    assert _score(title)[0] != "BEARISH"


def test_snapping_a_losing_streak_is_not_bearish():
    from marketdata.news_engine import _score
    assert _score("Indian stock markets snap 8-week losing streak")[0] == "BULLISH"
    assert _score("Sensex snaps 3-day rally")[0] != "BULLISH"


def test_infrastructure_upgrade_costs_are_not_a_rating_upgrade():
    from marketdata.news_engine import _score
    assert _score("AI data-centre boom puts India's power grid under pressure, drives up upgrade costs")[0] != "BULLISH"
    assert _score("Moody's upgrade lifts India outlook; Nifty rallies")[0] == "BULLISH"


@pytest.mark.parametrize("title", [
    "Missile strikes passenger terminal at Riyadh airport; 12 killed, over 300 wounded",  # "killed" noise rule
    "Riyadh Airport Hit Again, Evacuated; Air Traffic Halted: Report",
    "Saudi oil field targeted by Houthi drones",
])
def test_airport_and_oil_target_attacks_are_bearish_market_news(title):
    from marketdata.news_engine import _score
    assert _rel(title) is True and _score(title)[0] == "BEARISH"


@pytest.mark.parametrize("title", [
    "Nine killed in shooting in US state of Pennsylvania",
    "India port hit by cyclone, operations halted",
])
def test_casualty_or_disaster_without_war_is_not_war_escalation(title):
    from marketdata.news_engine import _score
    assert "war escalation" not in _score(title)[2]
