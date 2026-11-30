"""War Room bull/bear /10 scores (2026-10-11: 11 bullish of 17 showed bull 1.1 vs bear 2.0)."""
from marketdata.views import _side_scores10


def test_master_engine_counts_become_share_of_signals():
    sig = {"bull_score": 11, "bear_score": 2, "score_scale": "count", "signals_total": 17}
    assert _side_scores10(sig) == (6.5, 1.2)


def test_counts_without_total_are_zero_not_inverted():
    assert _side_scores10({"bull_score": 11, "bear_score": 2, "score_scale": "count"}) == (0.0, 0.0)


def test_legacy_0_100_scores_unchanged():
    assert _side_scores10({"bull_score": 72, "bear_score": 18}) == (7.2, 1.8)
    assert _side_scores10({"bull_score": 2.2, "bear_score": 3.6}) == (2.2, 3.6)
