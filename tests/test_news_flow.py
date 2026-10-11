"""Stored news flow: stable counts, effect horizons, NVIDIA triage, state fix."""
from datetime import timedelta

import pytest
from django.utils import timezone

from marketdata import news_flow, news_horizon, news_llm
from marketdata.models import NewsFlowItem
from marketdata.news_engine import (
    NEWS_STATE_AVAILABLE, NEWS_STATE_UNAVAILABLE, classify_news_state,
)


def _art(title, hours_ago=1, cats=("FED_POLICY",), sent="BEARISH", rel=True, url=None):
    return {
        "title": title, "url": url or f"http://x/{title}", "source": "T",
        "published_at": timezone.now() - timedelta(hours=hours_ago),
        "sentiment": sent, "score": -5.0 if sent == "BEARISH" else 5.0, "impact": 70,
        "categories": list(cats), "is_market_relevant": rel,
    }


def test_horizon_uses_longest_category_and_fades_linearly():
    assert news_horizon.heuristic_horizon_days(["US_MARKETS", "BUDGET"]) == 5.0
    assert news_horizon.heuristic_horizon_days([]) == news_horizon.DEFAULT_HORIZON_DAYS
    now = timezone.now()
    it = NewsFlowItem(title="t", published_at=now - timedelta(hours=12), horizon_days=1.0)
    assert news_horizon.remaining_fraction(it, now) == pytest.approx(0.5)
    it.published_at = now - timedelta(days=2)
    assert news_horizon.remaining_fraction(it, now) == 0.0


@pytest.mark.django_db
def test_persist_is_idempotent_so_counts_do_not_jump():
    arts = [_art("a"), _art("b", sent="BULLISH"), _art("c", rel=False)]
    assert news_flow.persist_articles(arts) == 3
    assert news_flow.persist_articles(arts) == 0          # refresh with same feed
    assert news_flow.persist_articles(arts + [_art("d")]) == 1
    w = {x["label"]: x for x in news_flow.summarize()["windows"]}
    assert w["6h"]["total"] == 4 and w["6h"]["relevant"] == 3 and w["6h"]["unrelated"] == 1
    assert w["6h"]["bull"] == 1 and w["6h"]["bear"] == 2


@pytest.mark.django_db
def test_faded_story_leaves_active_set_but_stays_in_window_counts():
    news_flow.persist_articles([_art("old", hours_ago=30, cats=("US_MARKETS",)),   # 1d horizon -> faded
                                _art("new", hours_ago=2, cats=("FED_POLICY",))])   # 3d horizon -> active
    s = news_flow.summarize()
    assert [a["title"] for a in s["active"]] == ["new"]
    assert s["expired_count"] == 1
    assert {x["label"]: x for x in s["windows"]}["3d"]["relevant"] == 2


@pytest.mark.django_db
def test_mixed_news_gives_no_edge():
    news_flow.persist_articles([_art("bull", sent="BULLISH"), _art("bear", sent="BEARISH")])
    assert news_flow.summarize()["bias"] == "MIXED / NO EDGE"


@pytest.mark.django_db
def test_near_even_split_across_many_stories_has_no_edge():
    # 6 vs 5: the absolute edge clears the threshold but is a ~50/50 split
    news_flow.persist_articles(
        [_art(f"bull{i}", sent="BULLISH") for i in range(6)]
        + [_art(f"bear{i}", sent="BEARISH") for i in range(5)]
    )
    assert news_flow.summarize()["bias"] == "MIXED / NO EDGE"


@pytest.mark.django_db
def test_clear_majority_still_leans():
    news_flow.persist_articles(
        [_art(f"bull{i}", sent="BULLISH") for i in range(4)] + [_art("bear0", sent="BEARISH")]
    )
    assert news_flow.summarize()["bias"] == "BULLISH"


def test_json_extraction_ignores_small_inner_arrays():
    txt = 'thinking ["NIFTY"] ... [{"i":1,"indices":["NIFTY"]},{"i":2}] done'
    assert news_llm._extract_json_array(txt) == [{"i": 1, "indices": ["NIFTY"]}, {"i": 2}]
    assert news_llm._extract_json_array("no json") is None


class _FakeProvider:
    def __init__(self, text): self.text, self.calls = text, 0
    def analyze(self, system, user, max_tokens=0):
        self.calls += 1
        return {"text": self.text, "model": "fake", "error": ""}


@pytest.mark.django_db
def test_llm_result_overrides_relevance_and_is_cached_per_article():
    news_flow.persist_articles([_art("Lula in Brazil", rel=True, sent="BEARISH")])
    reply = '[{"i":1,"relevant":false,"direction":"NEUTRAL","horizon_days":0.25,"indices":[],"reason":"no India link"}]'
    p = _FakeProvider(reply)
    assert news_llm.classify_pending(provider=p)["analysed"] == 1
    it = NewsFlowItem.objects.get()
    assert it.llm_relevant is False and it.horizon_basis == "LLM" and it.llm_model == "fake"
    w = {x["label"]: x for x in news_flow.summarize()["windows"]}["6h"]
    assert w["relevant"] == 0 and w["unrelated"] == 1     # AI verdict overrides keyword filter
    news_llm.classify_pending(provider=p)
    assert p.calls == 1                                    # never re-sent to the LLM


@pytest.mark.django_db
def test_invalid_llm_rows_are_ignored():
    news_flow.persist_articles([_art("x")])
    p = _FakeProvider('[{"i":1,"relevant":"yes","direction":"UP","horizon_days":"soon"}]')
    r = news_llm.classify_pending(provider=p)
    assert r["analysed"] == 0 and NewsFlowItem.objects.get().llm_at is None


def test_state_unavailable_only_on_observed_total_failure():
    live = [{"title": "x", "is_market_relevant": True}]
    unobserved = {"sources_total": 10, "sources_ok": 0, "sources_failed": 0, "checked_at": None}
    assert classify_news_state(live, unobserved) == NEWS_STATE_AVAILABLE     # was: "SOURCE UNAVAILABLE"
    all_failed = {"sources_total": 10, "sources_ok": 0, "sources_failed": 10, "checked_at": "t"}
    assert classify_news_state(live, all_failed) == NEWS_STATE_UNAVAILABLE
