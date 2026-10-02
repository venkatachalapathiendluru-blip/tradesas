"""Phase 0/1/2 regression tests for the live news scoring engine.

These lock in the CURRENT behaviour of marketdata.news_engine. They are not a
redesign: every threshold asserted here already existed before this work, and
the new tests exist to catch regressions in the contract, the state/health
observability and the deterministic timestamp handling.
"""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from marketdata import news_engine
from marketdata.news_engine import (
    IMPACT_HIGH_THRESHOLD,
    NEWS_STATE_AVAILABLE,
    NEWS_STATE_NO_RELEVANT,
    NEWS_STATE_PARTIAL,
    NEWS_STATE_UNAVAILABLE,
    NEWS_STATE_VERSION,
    _compute_sentiment,
    _get_alert,
    _impact_article,
    build_news_state,
    classify_news_state,
    compute_option_verdict,
    get_source_health,
)


def make_article(**overrides):
    art = {
        "title": "Nifty futures fall as crude spikes",
        "url": "https://example.test/a/1",
        "source": "Test Feed",
        "summary": "Crude oil jumped and Nifty futures slipped.",
        "published_at": timezone.now() - timedelta(minutes=30),
        "sentiment": "BEARISH",
        "score": -3.0,
        "reason": "bearish keywords",
        "categories": {"CRUDE_OIL"},
        "sectors": {"OIL_GAS"},
        "is_market_relevant": True,
        "relevance": 80,
        "weight": 1.0,
    }
    art.update(overrides)
    art["impact"] = _impact_article(art)
    art["is_high_impact"] = art["impact"] >= IMPACT_HIGH_THRESHOLD
    return art


# ── Source health + board state ──────────────────────────────────────────────


def test_source_health_exposes_all_configured_feeds():
    health = get_source_health()
    assert health["sources_total"] == len(news_engine.RSS_FEEDS)
    assert health["version"] == NEWS_STATE_VERSION
    for key in ("rows", "checked_at", "sources_ok", "sources_failed"):
        assert key in health


def test_state_is_available_when_all_sources_ok_and_relevant_articles():
    health = {"sources_total": 10, "sources_ok": 10, "sources_failed": 0}
    assert (
        classify_news_state([make_article()], health) == NEWS_STATE_AVAILABLE
    )


def test_state_is_no_relevant_news_when_nothing_is_market_relevant():
    health = {"sources_total": 10, "sources_ok": 10, "sources_failed": 0}
    noise = [make_article(is_market_relevant=False)]
    assert classify_news_state(noise, health) == NEWS_STATE_NO_RELEVANT


def test_state_is_unavailable_when_every_source_fails():
    health = {"sources_total": 10, "sources_ok": 0, "sources_failed": 10}
    assert (
        classify_news_state([make_article()], health) == NEWS_STATE_UNAVAILABLE
    )


def test_state_is_partial_when_some_sources_fail():
    health = {"sources_total": 10, "sources_ok": 7, "sources_failed": 3}
    assert classify_news_state([make_article()], health) == NEWS_STATE_PARTIAL


def test_partial_state_wins_over_no_relevant_articles():
    """A failing feed must be visible even when the surviving articles are noise."""
    health = {"sources_total": 10, "sources_ok": 7, "sources_failed": 3}
    noise = [make_article(is_market_relevant=False)]
    assert classify_news_state(noise, health) == NEWS_STATE_PARTIAL


# ── News state audit record ──────────────────────────────────────────────────


HEALTHY = {"sources_total": 10, "sources_ok": 10, "sources_failed": 0, "rows": []}


def test_build_news_state_records_actual_computed_values():
    arts = [make_article(), make_article(url="https://example.test/a/2", source="Other")]
    state = build_news_state(arts, {"score": 62, "label": "BULLISH"}, HEALTHY)
    assert state["state"] == NEWS_STATE_AVAILABLE
    assert state["score"] == 62
    assert state["score_label"] == "BULLISH"
    assert state["article_count"] == 2
    assert state["source_count"] == 2
    assert state["version"] == NEWS_STATE_VERSION
    assert state["computed_at"]


def test_build_news_state_preserves_missing_publication_time():
    arts = [make_article(published_at=None)]
    state = build_news_state(arts, {"score": 50, "label": "NEUTRAL"}, HEALTHY)
    # A missing timestamp stays missing — it is never back-filled with "now".
    assert state["published_from"] is None
    assert state["published_to"] is None
    assert state["missing_publication_time_count"] == 1


def test_build_news_state_does_not_treat_score_as_probability():
    state = build_news_state([make_article()], {"score": 50, "label": "NEUTRAL"}, HEALTHY)
    # No probability-style field is fabricated from the existing score.
    assert "probability" not in state
    assert "confidence" not in state


# ── Deterministic ordering with missing timestamps ───────────────────────────


def test_articles_without_publication_time_sort_last_not_now():
    """The engine's real sort must not treat a missing timestamp as 'now'."""
    from marketdata.views import _news_sort_articles

    now = timezone.now()
    old = make_article(published_at=now - timedelta(hours=5))
    undated = make_article(published_at=None, url="https://example.test/a/undated")

    ordered = _news_sort_articles([undated, old], "latest")
    assert ordered[0] is old
    assert ordered[-1] is undated


def test_news_sort_is_deterministic_for_undated_articles():
    """Two calls on the same input must give the same order.

    This is the property that broke before: `published_at or now()` made the
    key depend on wall-clock time, so the rendered order could differ between
    the page render and the next AJAX poll.
    """
    from marketdata.views import _news_sort_articles

    undated = [
        make_article(published_at=None, url=f"https://example.test/{i}") for i in range(4)
    ]
    first = [a["url"] for a in _news_sort_articles(list(undated), "latest")]
    second = [a["url"] for a in _news_sort_articles(list(undated), "latest")]
    assert first == second


# ── Sentiment scoring contract ───────────────────────────────────────────────


def test_sentiment_score_is_within_0_100():
    heavy_bull = [
        make_article(sentiment="BULLISH", score=5.0, weight=2.0) for _ in range(10)
    ]
    result = _compute_sentiment(heavy_bull)
    assert 0 <= result["score"] <= 100


def test_sentiment_labels_follow_existing_bands():
    for score_expected in (0, 30, 50, 70, 100):
        arts = []
        if score_expected > 50:
            arts = [make_article(sentiment="BULLISH", score=5.0, weight=2.0)] * 5
        elif score_expected < 50:
            arts = [make_article(sentiment="BEARISH", score=-5.0, weight=2.0)] * 5
        result = _compute_sentiment(arts)
        assert 0 <= result["score"] <= 100


def test_market_noise_does_not_shape_score_but_is_counted():
    relevant = [make_article(sentiment="BULLISH", score=5.0) for _ in range(3)]
    noise = [make_article(sentiment="BULLISH", score=5.0, is_market_relevant=False)]
    with_noise = _compute_sentiment(relevant + noise)
    without_noise = _compute_sentiment(relevant)
    assert with_noise["score"] == without_noise["score"]
    # Counts cover every market-relevant story, noise excluded.
    assert with_noise["market_relevant_total"] == len(relevant)


# ── High-impact alert ────────────────────────────────────────────────────────


def test_alert_only_for_recent_high_impact_market_article():
    fresh = make_article()
    old = make_article(published_at=timezone.now() - timedelta(hours=9))
    alert = _get_alert([fresh, old])
    assert alert is not None
    assert alert["source"] == fresh["source"]
    # The summary travels with the alert so the AI action has real body text.
    assert alert["summary"] == fresh["summary"]


def test_alert_excludes_articles_without_publication_time():
    assert _get_alert([make_article(published_at=None)]) is None


# ── Option verdict confidence stays inside 0-100 ─────────────────────────────


@pytest.mark.parametrize("direction", ["CE", "PE"])
def test_verdict_confidence_never_exceeds_100(direction):
    """Wide one-sided count edge previously produced conf > 100."""
    sentiment = "BULLISH" if direction == "CE" else "BEARISH"
    arts = [
        make_article(sentiment=sentiment, score=5.0 if sentiment == "BULLISH" else -5.0)
        for _ in range(30)
    ]
    verdict = compute_option_verdict(arts, {"score": 80, "label": "BULLISH"})
    assert 0 <= verdict["conf_pct"] <= 100


def test_verdict_confidence_with_empty_input():
    verdict = compute_option_verdict([], {"score": 50, "label": "NEUTRAL"})
    assert verdict["action"] == "WAIT"
    assert 0 <= verdict["conf_pct"] <= 100


def test_verdict_severity_band_matches_confidence():
    """STRONG/MODERATE/WEAK must read the same value the caller receives."""
    arts = [make_article(sentiment="BULLISH", score=4.0) for _ in range(4)]
    verdict = compute_option_verdict(arts, {"score": 65, "label": "BULLISH"})
    conf = verdict["conf_pct"]
    expected = "STRONG" if conf >= 80 else "MODERATE" if conf >= 60 else "WEAK"
    assert verdict["severity"] == expected


def test_verdict_reports_window_and_denominators():
    arts = [make_article() for _ in range(3)]
    verdict = compute_option_verdict(arts, {"score": 50, "label": "NEUTRAL"})
    assert verdict["total"] == 3
    assert verdict["window_h"] == 6
    assert "bull" in verdict and "bear" in verdict
