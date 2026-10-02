"""News page vs War Room consistency (2026-09-30).

The news page issued a standalone BUY PUT (79/100) while the War Room hero
showed BUY CALL. News is context only: it must be cross-checked against the
War Room, and its confidence must come from the net edge, not one side's count.
"""

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from marketdata.news_engine import compute_option_verdict
from marketdata.views import (
    WAR_ROOM_HERO_CACHE_KEY,
    _news_vs_war_room,
    _publish_war_room_hero,
)


def _art(sentiment, title="NIFTY headline"):
    return {
        "title": title,
        "summary": "",
        "sentiment": sentiment,
        "is_market_relevant": True,
        "published_at": timezone.now() - timedelta(minutes=10),
    }


def test_verdict_confidence_uses_net_edge_not_raw_count():
    arts = [_art("BULLISH")] * 3 + [_art("BEARISH")] * 6 + [_art("NEUTRAL")] * 26
    v = compute_option_verdict(arts, {"score": 40})
    assert v["action"] == "BUY_PE"
    assert v["conf_pct"] == 55 + 3 * 4  # edge 3 → 67, previously 79 (count 6)


def test_count_edge_on_neutral_score_is_wait_with_lean():
    """2026-09-30: 4.0 vs 7.5 headlines with score 45 showed BUY PUT all day."""
    arts = [_art("BULLISH")] * 4 + [_art("BEARISH")] * 8 + [_art("NEUTRAL")] * 40
    v = compute_option_verdict(arts, {"score": 45})
    assert v["action"] == "WAIT"
    assert v["bias"] == "Bearish lean"


@pytest.fixture
def clean_cache():
    key = WAR_ROOM_HERO_CACHE_KEY.format(index="NIFTY")
    cache.delete(key)
    yield
    cache.delete(key)


def _publish(side, **st):
    trade = dict({"side": side, "strike": 22700}, **st) if side else None
    _publish_war_room_hero(
        "NIFTY",
        {"action_code": "WAIT", "conf_pct": 23, "short_term_trade": trade},
        {"identity": {"option_side": side}},
    )


@pytest.mark.parametrize(
    "wr_side,news_action,state",
    [
        ("CE", "BUY_PE", "CONFLICT"),
        ("PE", "BUY_PE", "ALIGNED"),
        ("PE", "WAIT", "NEWS_NEUTRAL"),
        (None, "BUY_PE", "WR_WAIT"),
    ],
)
def test_news_vs_war_room_states(clean_cache, wr_side, news_action, state):
    _publish(wr_side)
    assert _news_vs_war_room({"action": news_action})["state"] == state


def test_replayed_db_signal_is_not_todays_call(clean_cache):
    _publish("PE", from_db=True)
    assert _news_vs_war_room({"action": "BUY_PE"})["state"] == "WR_WAIT"


def test_no_war_room_snapshot_returns_none(clean_cache):
    assert _news_vs_war_room({"action": "BUY_PE"}) is None
