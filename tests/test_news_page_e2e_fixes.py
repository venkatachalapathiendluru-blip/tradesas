"""
/marketdata/news/ end-to-end audit fixes (2026-10-02).

  * source health is shared through Redis — the page (Daphne) never fetches
    RSS itself, so a process-local dict made it show NEWS AVAILABLE while
    half the feeds were failing;
  * anonymous ?refresh=1 on the page no longer forces an RSS fan-out (the
    board endpoint already had this guard);
  * dead / bot-blocked feeds removed, CNBC moved to /commonfeeds/, honest
    feedparser user-agent;
  * fetch_market_news reuses the bundle instead of a second forced fetch.
"""
from unittest.mock import patch

import pytest


def _fake_intel():
    return {
        "articles": [],
        "sentiment": {"score": 50, "label": "NEUTRAL", "bull_count": 0,
                      "bear_count": 0, "neutral_count": 0},
        "high_impact_alert": None,
        "last_updated": "—",
    }


def test_source_health_visible_to_a_process_that_never_fetched():
    from django.core.cache import cache

    from marketdata import news_engine as ne

    cache.delete(ne.SOURCE_HEALTH_CACHE_KEY)
    rows = [{"source": "A", "status": "OK", "detail": "", "article_count": 3},
            {"source": "B", "status": "FAILED", "detail": "unparseable response",
             "article_count": 0}]
    saved = dict(ne.SOURCE_HEALTH)
    try:
        ne._set_source_health(rows)  # "Celery" fetch
        # "Daphne": its own dict never observed anything
        ne.SOURCE_HEALTH.update(rows=[], checked_at=None, sources_ok=0, sources_failed=0)
        h = ne.get_source_health()
        assert (h["sources_ok"], h["sources_failed"]) == (1, 1)
        assert ne.classify_news_state([{"is_market_relevant": True}], h) == ne.NEWS_STATE_PARTIAL
    finally:
        ne.SOURCE_HEALTH.clear()
        ne.SOURCE_HEALTH.update(saved)
        cache.delete(ne.SOURCE_HEALTH_CACHE_KEY)


def test_no_observation_is_not_reported_as_failure():
    from django.core.cache import cache

    from marketdata import news_engine as ne

    cache.delete(ne.SOURCE_HEALTH_CACHE_KEY)
    saved = dict(ne.SOURCE_HEALTH)
    try:
        ne.SOURCE_HEALTH.update(rows=[], checked_at=None, sources_ok=0, sources_failed=0)
        h = ne.get_source_health()
        assert ne.classify_news_state([{"is_market_relevant": True}], h) == ne.NEWS_STATE_AVAILABLE
    finally:
        ne.SOURCE_HEALTH.clear()
        ne.SOURCE_HEALTH.update(saved)


@pytest.mark.django_db
@pytest.mark.parametrize("signed_in,expected_force", [(False, False), (True, True)])
def test_page_refresh_forces_fetch_only_when_signed_in(client, signed_in, expected_force):
    from django.contrib.auth.models import User

    if signed_in:
        client.force_login(User.objects.create_user("newsreader", password="pw123456"))
    with patch("marketdata.news_engine.get_news_intelligence",
               return_value=_fake_intel()) as gni:
        r = client.get("/marketdata/news/?refresh=1")
    assert r.status_code == 200
    forced = [c.kwargs["force"] for c in gni.call_args_list if "force" in c.kwargs]
    assert forced and all(f is expected_force for f in forced)


def test_feed_list_and_user_agent():
    import feedparser

    from marketdata import news_engine as ne

    urls = {f["name"]: f["url"] for f in ne.RSS_FEEDS}
    assert "Business Standard" not in urls and "Financial Express" not in urls
    assert urls["CNBC TV18"].endswith("/commonfeeds/v1/cne/rss/market.xml")
    assert urls["CNBC TV18 Economy"].endswith("/commonfeeds/v1/cne/rss/economy.xml")
    with patch.object(ne.feedparser, "parse") as parse:
        parse.return_value = type("F", (), {"bozo": 0, "entries": [1]})()
        ne._fetch_feed(ne.RSS_FEEDS[0])
    assert parse.call_args.kwargs["request_headers"]["User-Agent"] == feedparser.USER_AGENT


def test_fetch_market_news_reuses_bundle():
    from accounts.tasks import fetch_market_news

    bundle = dict(_fake_intel(), total_count=0, news_sentiment_score=50)
    with patch("marketdata.news_engine.get_news_intelligence", return_value=bundle) as gni, \
            patch("marketdata.news_engine.save_articles_to_db", return_value=0):
        fetch_market_news.run()
    assert gni.call_args.kwargs["force"] is False
