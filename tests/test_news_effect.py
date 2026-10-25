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
    # Next-open / intraday reads are priced in by their session (2026-10-16)
    assert effect_sessions("NEXT_OPEN", 85) == 1
    assert effect_sessions("INTRADAY", 65) == 1
    assert effect_sessions("WEEKS", 55) == 3           # mid-big impact capped at 3
    assert effect_sessions("WEEKS", 40) == 1           # under 50: priced in by its first session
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


def test_affects_today_needs_effect_relevance_and_impact():
    from marketdata.news_effect import affects_today

    assert affects_today({"in_effect": True, "is_market_relevant": True, "impact": 30})
    assert not affects_today({"in_effect": False, "is_market_relevant": True, "impact": 80})   # priced in
    assert not affects_today({"in_effect": True, "is_market_relevant": False, "impact": 80})   # not market news
    assert not affects_today({"in_effect": True, "is_market_relevant": True, "impact": 15})    # recap / no effect


def test_yesterdays_next_open_story_stops_counting_after_its_session():
    from marketdata.news_effect import affects_today, annotate

    # Wed 14 Oct 20:17 IST US CPI read (NEXT_OPEN, impact 75): counts for Thu 15 Oct only
    a = {"published_at": _t(14, 20, 17), "impact": 75, "claude_horizon_code": "NEXT_OPEN",
         "is_market_relevant": True}
    annotate(a, now=_t(15, 10, 0))
    assert affects_today(a)
    annotate(a, now=_t(16, 6, 0))
    assert not affects_today(a)


def test_page_default_hides_stories_not_affecting_today():
    from marketdata.views import _news_filter_articles

    arts = [{"title": "a", "sentiment": "BEARISH", "affects_today": True, "is_market_relevant": True},
            {"title": "b", "sentiment": "BEARISH", "affects_today": False, "is_market_relevant": True},
            {"title": "c", "sentiment": "NEUTRAL", "affects_today": False, "is_market_relevant": False}]
    shown = _news_filter_articles(arts, impact_filter=False, market_only=True)
    assert [a["title"] for a in shown] == ["a"]
    assert len(_news_filter_articles(arts, impact_filter=False, market_only=False)) == 3   # ?all=1


def test_today_alert_uses_reads_since_last_close():
    from marketdata.views import _news_today_alert

    now = _t(16, 6, 0)   # Fri 16 Oct before the open; last close Thu 15 Oct 15:30
    active = [
        {"title": "Germany aid for Ukraine", "sentiment": "NEUTRAL", "impact": 80, "published_at": _t(16, 4, 53)},
        {"title": "Dow jumps 550", "sentiment": "BULLISH", "impact": 65, "published_at": _t(16, 5, 3)},
        {"title": "US CPI 3.7%", "sentiment": "BEARISH", "impact": 75, "published_at": _t(14, 20, 17)},
    ]
    active.sort(key=lambda a: a["published_at"], reverse=True)
    assert _news_today_alert(active, now=now)["title"] == "Dow jumps 550"
    assert _news_today_alert(active[2:], now=now) is None


@pytest.mark.django_db
def test_reserved_old_story_keeps_its_first_seen_date():
    """16 Oct: a feed re-served the 4 Oct "RBI may hike in October" poll as 3 hours old."""
    from django.utils import timezone

    from marketdata.models import NewsFlowItem
    from marketdata.news_effect import display_feed
    from marketdata.news_flow import article_key

    title, url = "Experts' poll: RBI may hike rates by 0.25% in October policy", "https://x.test/rbi-poll"
    old = timezone.now() - dt.timedelta(days=12)
    NewsFlowItem.objects.create(key=article_key({"title": title, "url": url}), title=title, url=url, source="T",
                                published_at=old, first_seen=old, sentiment="BEARISH", score=-3.5, impact=72,
                                is_market_relevant=True)
    live = [{"title": title, "url": url, "source": "T", "sentiment": "BEARISH", "score": -3.5, "impact": 72,
             "is_market_relevant": True, "is_high_impact": True, "categories": [],
             "published_at": timezone.now() - dt.timedelta(hours=3)}]
    merged, active = display_feed(live)
    row = next(a for a in merged if a["title"] == title)
    assert row["republished"] and row["published_at"] < timezone.now() - dt.timedelta(days=10)
    assert not row["affects_today"] and row not in active


def test_bottom_line_headline_is_the_news_read_and_trade_call_is_separate():
    from marketdata.views import _news_bottom_line

    sc = {"mode": "OVERNIGHT", "lean": "BEARISH", "gap_pct": 0.44,
          "read": {"direction": "MIXED", "text": "Conflict — news leans bearish but global markets imply +0.44%."}}
    b = _news_bottom_line({"phase": "PRE_OPEN"}, sc, {"action": "WAIT"}, {}, {"action_code": "BUY_CE", "side": "CE"})
    assert b["word"] == "MIXED" and b["k"] == "What the news means for the open"
    assert b["trade"].startswith("War Room called BUY CALL")
    assert [c["k"] for c in b["chips"]][:2] == ["Implied open", "War Room call"]
    assert not any(c["k"] in ("Overnight news", "News decision") for c in b["chips"])

    b = _news_bottom_line({"phase": "LIVE"}, {"lean": "BEARISH", "read": {"direction": "BEARISH", "text": "x"}},
                          {}, {}, {})
    assert b["word"] == "BEARISH" and "No engine has called a trade" in b["trade"]
