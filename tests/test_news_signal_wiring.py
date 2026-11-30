"""Phase 0.1 / 0.2 regression tests for the live news wiring.

These pin two specific contract repairs:

  * `_build_macro_news_signal()` must read the canonical bundle keys and stay
    silent when the canonical score is absent (it previously read keys the
    bundle never had, so a weight-8 signal could never fire).
  * The legacy `_compute_signal()` must not treat opposing news sentiment as an
    absolute veto, while keeping the existing bounded `news_adj` penalty.
"""

import logging

import pytest


# ── 0.1 macro news signal ────────────────────────────────────────────────────


def _bundle(score, cats, **extra):
    arts = [{"categories": list(c)} for c in cats]
    b = {"news_sentiment_score": score, "articles": arts, "sentiment": {"score": score}}
    b.update(extra)
    return b


@pytest.fixture
def macro(monkeypatch):
    from marketdata import master_signal_engine as mse

    def run(bundle):
        monkeypatch.setattr(
            "marketdata.news_engine.get_news_intelligence", lambda *a, **k: bundle
        )
        return mse._build_macro_news_signal()

    return run


def test_macro_fires_bearish_at_two_categories_and_minus_ten(macro):
    sig = macro(_bundle(35, [{"FED_POLICY"}, {"CRUDE_OIL"}]))
    assert sig is not None
    assert sig["key"] == "macro_news"
    assert sig["bias"] == "BEARISH"
    assert sig["weight"] == 8
    assert sig["score"] == -8


def test_macro_fires_bullish_at_two_categories_and_plus_ten(macro):
    sig = macro(_bundle(65, [{"FED_POLICY"}, {"US_MARKETS"}]))
    assert sig is not None
    assert sig["bias"] == "BULLISH"
    assert sig["score"] == 8


def test_macro_stays_silent_with_one_category(macro):
    assert macro(_bundle(20, [{"FED_POLICY"}])) is None


def test_macro_stays_silent_with_two_categories_but_small_deviation(macro):
    assert macro(_bundle(55, [{"FED_POLICY"}, {"CRUDE_OIL"}])) is None


def test_macro_exactly_at_deviation_boundary_fires(macro):
    assert macro(_bundle(40, [{"FED_POLICY"}, {"CRUDE_OIL"}])) is not None
    assert macro(_bundle(60, [{"FED_POLICY"}, {"CRUDE_OIL"}])) is not None


def test_macro_ignores_non_macro_categories(macro):
    assert macro(_bundle(20, [{"IT_SECTOR"}, {"BANKING"}])) is None


def test_macro_stays_silent_when_canonical_score_missing(macro):
    bundle = _bundle(50, [{"FED_POLICY"}, {"CRUDE_OIL"}])
    bundle.pop("news_sentiment_score")
    assert macro(bundle) is None


def test_macro_stays_silent_on_malformed_score(macro):
    assert macro(_bundle("not-a-number", [{"FED_POLICY"}, {"CRUDE_OIL"}])) is None


def test_macro_stays_silent_with_no_articles(macro):
    assert macro(_bundle(20, [])) is None


def test_macro_uses_six_known_macro_categories(macro):
    from marketdata.master_signal_engine import _W

    assert _W["macro_news"] == 8
    macro_cats = ("FED_POLICY", "US_MARKETS", "RBI_POLICY", "CRUDE_OIL",
                  "TRADE_WAR", "GEOPOLITICAL")
    for i, cat in enumerate(macro_cats):
        other = macro_cats[(i + 1) % len(macro_cats)]
        sig = macro(_bundle(20, [{cat}, {other}]))
        assert sig is not None, f"{cat} + {other} must activate two macro categories"
        assert cat in sig["reason"] and other in sig["reason"]


def test_macro_stays_silent_when_news_intelligence_raises(monkeypatch):
    from marketdata import master_signal_engine as mse

    def boom(*a, **k):
        raise RuntimeError("feed down")

    monkeypatch.setattr("marketdata.news_engine.get_news_intelligence", boom)
    assert mse._build_macro_news_signal() is None


def test_macro_counts_category_occurrences_across_articles(macro):
    """Same category in two articles is still ONE active macro category."""
    assert macro(_bundle(20, [{"FED_POLICY"}, {"FED_POLICY"}])) is None


# ── 0.2 news disagreement is advisory, not a veto ────────────────────────────
#
# `_news_adjustment()` is the single place the news branch decides anything.
# It must return a bounded penalty for opposing news and NEVER a suppression
# signal. There is deliberately no return path that can cancel a signal.


def _adj(direction, score):
    from accounts.signal_engine import _news_adjustment

    return _news_adjustment(direction, score)


def test_adj_alignment_is_unchanged():
    # int((100-50)/7) = 7 for CE, int((50-0)/7) = 7 for PE.
    assert _adj("CE", 100) == (7, False)
    assert _adj("PE", 0) == (7, False)


def test_adj_penalty_is_unchanged():
    # int((10-50)/7) = -5 for CE, int((50-90)/7) = -5 for PE.
    assert _adj("CE", 10) == (-5, True)
    assert _adj("PE", 90) == (-5, True)


def test_adj_extremes_stay_inside_the_pre_existing_bound():
    for direction, score in (("CE", 0), ("CE", 100), ("PE", 0), ("PE", 100)):
        points, _ = _adj(direction, score)
        assert -8 <= points <= 8
        assert points == max(-8, min(8, points))


def test_adj_neutral_direction_is_never_penalised():
    assert _adj("WAIT", 0) == (0, False)
    assert _adj("WAIT", 100) == (0, False)


def test_adj_neutral_news_is_zero():
    assert _adj("CE", 50) == (0, False)
    assert _adj("PE", 50) == (0, False)


def test_adj_disagreement_boundary_is_exclusive():
    """CE at exactly 25 and PE at exactly 75 are NOT 'strong opposition'."""
    from accounts.signal_engine import (
        NEWS_OPPOSES_CE_MAX,
        NEWS_OPPOSES_PE_MIN,
    )

    assert _adj("CE", NEWS_OPPOSES_CE_MAX) == (-3, False)
    assert _adj("CE", NEWS_OPPOSES_CE_MAX - 1)[1] is True
    # int() truncates toward zero, so the pre-existing arithmetic gives -3 here.
    assert _adj("PE", NEWS_OPPOSES_PE_MIN) == (-3, False)
    assert _adj("PE", NEWS_OPPOSES_PE_MIN + 1)[1] is True


def test_adj_is_advisory_only_under_extreme_opposition():
    """The exact conditions that used to return None must still score."""
    for direction, score in (("CE", 0), ("CE", 24), ("PE", 76), ("PE", 100)):
        points, opposes = _adj(direction, score)
        assert opposes is True
        assert points < 0, "opposition must still cost points"
        assert points >= -8


def test_adj_never_returns_none():
    """A suppression sentinel would reintroduce the veto. Guard the shape."""
    for direction in ("CE", "PE", "WAIT"):
        for score in (0, 24, 25, 50, 75, 76, 100):
            result = _adj(direction, score)
            assert isinstance(result, tuple)
            assert len(result) == 2
            assert isinstance(result[0], int)
            assert isinstance(result[1], bool)


def test_adj_tolerates_malformed_score():
    assert _adj("CE", None) == (0, False)
    assert _adj("CE", "nope") == (0, False)


def test_compute_signal_has_no_news_return_none_branch():
    """Static guard: the two removed veto branches must stay removed."""
    import inspect

    from accounts import signal_engine as se

    src = inspect.getsource(se._compute_signal)
    news_at = src.index("get_news_sentiment_score")
    tail = src[news_at:]
    # No `return` may appear between the news fetch and the OI-wall block.
    oi_at = tail.index("OI Wall proximity penalty")
    assert "return None" not in tail[:oi_at], (
        "a `return None` between the news fetch and the OI-wall block would "
        "reintroduce the absolute news veto"
    )
