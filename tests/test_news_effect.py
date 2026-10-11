"""Story effect expiry (marketdata/news_effect.py)."""
import datetime as dt

import pytest
import pytz

IST = pytz.timezone("Asia/Kolkata")
pytestmark = pytest.mark.real_calendar


def _t(d, h, m=0):
    return IST.localize(dt.datetime(2026, 10, d, h, m))


def test_effect_sessions_rules():
    from marketdata.news_effect import effect_sessions

    assert effect_sessions("DAYS", 85) == 3            # big story, days
    assert effect_sessions("NEXT_OPEN", 85) == 3       # impact >= 80 lasts at least 3
    assert effect_sessions("NEXT_OPEN", 65) == 2       # impact >= 60 at least 2
    assert effect_sessions("WEEKS", 40) == 3           # mid impact capped at 3
    assert effect_sessions("WEEKS", 20) == 1           # small story fades in one session
    assert effect_sessions("WEEKS", 70) == 10
    assert effect_sessions("", 95, code_horizon_days=3.0) == 2   # unread: no boost, max 2


def test_expiry_counts_trading_sessions_not_weekend():
    from marketdata.news_effect import expires_at

    # Saturday night story, 3 sessions → Mon, Tue, Wed 14 Oct close
    assert expires_at(_t(10, 22, 55), 3) == _t(14, 15, 30)
    # Friday during the session → Friday is session 1
    assert expires_at(_t(9, 12, 12), 3) == _t(13, 15, 30)
    # Friday after the close → Monday is session 1
    assert expires_at(_t(9, 18, 0), 1) == _t(12, 15, 30)


def test_annotate_marks_in_effect():
    from marketdata.news_effect import annotate

    a = {"published_at": _t(10, 22, 55), "impact": 85, "claude_horizon_code": "DAYS"}
    annotate(a, now=_t(11, 20, 0))
    assert a["in_effect"] and a["effect_sessions"] == 3 and "Wed 14 Oct" in a["effect_label"]
    annotate(a, now=_t(14, 16, 0))
    assert a["in_effect"] is False


@pytest.mark.django_db
def test_display_feed_keeps_stored_story_after_feed_drops_it():
    from django.utils import timezone

    from marketdata.models import NewsFlowItem
    from marketdata.news_effect import display_feed
    from marketdata.news_flow import article_key
    from marketdata import news_verdict as nv

    title, url = "Tanker hits mine in Strait of Hormuz", "https://x.test/hormuz"
    it = NewsFlowItem.objects.create(key=article_key({"title": title, "url": url}), title=title, url=url, source="T",
                                     published_at=timezone.now() - dt.timedelta(hours=3), sentiment="NEUTRAL",
                                     impact=10, is_market_relevant=False)
    nv.enqueue()
    nv.submit([{"id": it.id, "sentiment": "BEARISH", "score": -4, "impact": 85, "horizon": "DAYS"}])
    merged, active = display_feed([])               # the live feed no longer carries it
    hit = [a for a in active if a["title"] == title]
    assert hit and hit[0]["sentiment"] == "BEARISH" and hit[0]["from_store"] and hit[0]["in_effect"]
