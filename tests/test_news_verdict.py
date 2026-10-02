"""Phase 0 regression tests for the predictive news engine.

Focus: the confluence gates, the friction gate and the confidence arithmetic.
All threshold values asserted here are the pre-existing ones; these tests exist
to pin the corrected behaviour and prevent regression.
"""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from marketdata import news_predict_engine as npe


def article(**overrides):
    a = {
        "title": "Headline",
        "source": "Feed",
        "summary": "",
        "sentiment": "NEUTRAL",
        "score": 0.0,
        "impact": 0.0,
        "is_market_relevant": True,
        "published_at": timezone.now() - timedelta(minutes=20),
    }
    a.update(overrides)
    return a


def _gift_ctx(gift):
    """_futures_context() returns (global_markets, gift_nifty_or_None)."""
    if gift is None:
        return None
    pct, is_estimate, source = gift
    return {"pct": pct, "is_estimate": is_estimate, "source": source}


def run_predict(articles, **overrides):
    """Run predict_signal with news and futures inputs fully controlled."""
    cfg = {
        "sentiment_score": 70.0,
        "edge": 3,
        "futures_delta": 0.4,
        "gift": (0.3, True, "test"),
        "mkt_open": True,
    }
    cfg.update(overrides)

    verdict = {
        "edge": cfg["edge"],
        "bull": 4,
        "bear": 1,
        "window_h": 6,
    }
    gm = {
        "global_bias_pct": cfg["futures_delta"],
        "global_bias": "RISK_ON",
        "dow": None, "sp500": None, "nasdaq": None,
    }
    with mock.patch.object(npe, "get_news_intelligence", return_value={
            "articles": articles,
            "sentiment": {"score": cfg["sentiment_score"], "label": "BULLISH"},
        }), \
         mock.patch.object(npe, "compute_option_verdict", return_value=verdict), \
         mock.patch.object(npe, "_market_open", return_value=cfg["mkt_open"]), \
         mock.patch.object(
             npe, "_futures_context",
             return_value=(gm, _gift_ctx(cfg["gift"])),
         ), \
         mock.patch.object(npe.cache, "get", return_value=None), \
         mock.patch.object(npe.cache, "set", return_value=None):
        return npe.predict_signal(force=True)


# ── _top_headlines contract ──────────────────────────────────────────────────


def test_top_headlines_separates_and_sorts_bull_and_bear():
    bulls, bears = npe._top_headlines(
        [
            article(sentiment="BULLISH", score=1.0),
            article(sentiment="BULLISH", score=9.0),
            article(sentiment="BEARISH", score=4.0),
        ]
    )
    assert [b["score"] for b in bulls] == [9.0, 1.0]
    assert [b["score"] for b in bears] == [4.0]


def test_top_headlines_excludes_non_market_noise():
    bulls, bears = npe._top_headlines(
        [article(sentiment="BULLISH", score=9.0, is_market_relevant=False)]
    )
    assert bulls == [] and bears == []


def test_top_headlines_caps_at_three_each_side():
    bulls, bears = npe._top_headlines(
        [article(sentiment="BULLISH", score=float(i)) for i in range(6)]
    )
    assert len(bulls) == 3


# ── Friction gate: strongest opposing magnitude ───────────────────────────────


def test_friction_blocks_buy_ce_on_strong_bearish_headline():
    """A real opposing headline (9.0) must block. Previously the weakest row won."""
    result = run_predict([article(sentiment="BEARISH", score=9.0)])
    assert result["option"] == "BUY_CE"
    assert result["gate_vals"]["friction"] is False
    assert result["friction"] is not None
    assert result["friction"]["score"] == 9.0


def test_friction_ignores_zero_score_row_in_opposing_pool():
    """A 0.0 row must not be selected as 'the strongest opposing headline'."""
    result = run_predict(
        [article(sentiment="BEARISH", score=0.0), article(sentiment="BEARISH", score=6.0)]
    )
    assert result["gate_vals"]["friction"] is False
    assert result["friction"]["score"] == 6.0


def test_friction_allows_buy_ce_below_threshold():
    """2.0 is below the 2.5 threshold, so the gate stays open."""
    result = run_predict([article(sentiment="BEARISH", score=2.0)])
    assert result["gate_vals"]["friction"] is True
    assert result["friction"] is None


def test_friction_threshold_boundary_is_inclusive_at_2_5():
    result = run_predict([article(sentiment="BEARISH", score=2.5)])
    assert result["gate_vals"]["friction"] is False


def test_friction_works_for_buy_pe_path():
    """A bullish headline must be able to block BUY_PE.

    The old code took max(bulls, key=score) on 0+ magnitudes, which selected
    the LEAST bullish bull, so this gate could never fire for BUY_PE.
    """
    result = run_predict(
        [article(sentiment="BULLISH", score=8.0)],
        sentiment_score=30.0, edge=-3, futures_delta=-0.4, gift=(-0.3, True, "test"),
    )
    assert result["option"] == "BUY_PE"
    assert result["gate_vals"]["friction"] is False
    assert result["friction"]["score"] == 8.0


def test_friction_picks_strongest_of_several_opposing_headlines():
    result = run_predict(
        [
            article(sentiment="BEARISH", score=3.0),
            article(sentiment="BEARISH", score=11.0),
            article(sentiment="BEARISH", score=5.0),
        ]
    )
    assert result["friction"]["score"] == 11.0


def test_friction_open_when_no_opposing_headlines():
    result = run_predict([article(sentiment="BULLISH", score=5.0)])
    assert result["gate_vals"]["friction"] is True
    assert result["friction"] is None


def test_straddle_treats_friction_as_non_blocking():
    """STRADDLE is event-driven either way, so it has no directional opposition.

    STRADDLE needs a neutral score band (42-58) and |pmove| >= 1.0, so this
    uses a flat news edge with a large predicted move.
    """
    result = run_predict(
        [article(sentiment="BEARISH", score=9.9)],
        sentiment_score=50.0, edge=-4, futures_delta=0.0, gift=(1.5, True, "test"),
    )
    assert result["option"] == "STRADDLE"
    assert result["gate_vals"]["friction"] is True
    assert result["friction"] is None


# ── Confidence bounds ────────────────────────────────────────────────────────


def test_confidence_stays_within_clamp():
    result = run_predict([article(sentiment="BULLISH", score=5.0)])
    assert 25 <= result["conf_pct"] <= 92


def test_confidence_penalised_when_friction_blocks():
    with_block = run_predict([article(sentiment="BEARISH", score=9.0)])
    without_block = run_predict([article(sentiment="BULLISH", score=5.0)])
    assert with_block["conf_pct"] < without_block["conf_pct"]


@pytest.mark.parametrize("score", [-1, 0, 1, 5])
def test_confidence_bounded_for_extreme_opposing_scores(score):
    result = run_predict([article(sentiment="BEARISH", score=score)])
    assert 25 <= result["conf_pct"] <= 92


# ── Option / direction mapping ───────────────────────────────────────────────


def test_strong_bullish_reads_buy_ce():
    result = run_predict([article(sentiment="BULLISH", score=4.0)])
    assert result["option"] == "BUY_CE"
    assert result["direction"] == "UP"


def test_strong_bearish_reads_buy_pe():
    result = run_predict(
        [article(sentiment="BEARISH", score=-4.0)],
        sentiment_score=30.0, edge=-3, futures_delta=-0.4, gift=(-0.3, True, "test"),
    )
    assert result["option"] == "BUY_PE"
    assert result["direction"] == "DOWN"
