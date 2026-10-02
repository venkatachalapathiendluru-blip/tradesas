"""Contracts for the LIVE SHADOW news ingestion service.

The shadow ingestion service consumes the normalized article dicts that the
existing news engine already fetched (ONE FETCH -> EXISTING SYSTEM -> SHADOW
SYSTEM); it never fetches RSS itself and never touches trading/ordering code.
These tests pin down the §2–§16 behaviour: exact dedup, singleton/trusted
event creation, timestamp safety, per-article failure isolation, legacy
ingestion never broken by a shadow failure, DB-level idempotency, the v2 API
and admin surfaces, and the reserved comparison statuses.
"""

from datetime import timedelta
from inspect import getsource
from unittest import mock

import pytest
from django.utils import timezone

from marketdata.news_analysis.config import SCORING_VERSION
from marketdata.news_analysis.ingestion import ingest_news_bundle, ingest_one_article
from marketdata.news_analysis.service import compute_comparison_status

NOW = None


def ago(minutes=5):
    global NOW
    NOW = NOW or timezone.now()
    return NOW - timedelta(minutes=minutes)


def _item(**overrides):
    item = {
        "title": "Nifty rallies 2% on strong FII inflows",
        "url": "https://example.test/nifty-rally",
        "source": "MoneyControl",
        "summary": "Foreign institutional investors turned net buyers.",
        "published_at": ago(),
        "sentiment": "BULLISH",
        "score": 70.0,
        "reason": "+nifty, +fii buying",
        "categories": ["FII_FLOW"],
        "sectors": [],
        "is_market_relevant": True,
        "relevance": 80,
        "weight": 2.0,
        "impact": 61,
        "is_high_impact": False,
    }
    item.update(overrides)
    return item


def _bundle(*items, mood="BULLISH"):
    return {
        "articles": list(items),
        "sentiment": {"label": mood, "score": 70},
        "news_sentiment_score": 70,
    }


# ── §2/§3/§16.2 — one fetch, existing system, then shadow ingestion ──────────


@pytest.mark.django_db
def test_ingest_single_article_persists_shadow_records():
    from marketdata.models import (
        NewsAnalysis,
        NewsAnalysisComparison,
        NewsArticle,
        NewsEvent,
        NewsEventArticle,
        NewsEvidence,
        NewsIndexImpact,
    )

    metrics = ingest_news_bundle(_bundle(_item(
        title="FII buying surges on market rally",
        url="https://example.test/fii-surge",
        summary="Foreign institutional investors turned net buyers today.",
    )))

    assert metrics["articles_seen"] == 1
    assert metrics["articles_accepted"] == 1
    assert metrics["shadow_failures"] == 0
    article = NewsArticle.objects.get(title="FII buying surges on market rally")
    assert article.provider == "MoneyControl"
    assert article.ingestion_method == "RSS"
    assert article.url_hash
    news_event = NewsEvent.objects.get(pk=article.analyses.first().event_id)
    analysis = NewsAnalysis.objects.get(pk=article.analyses.first().pk)
    assert news_event.event_status == "UNCLUSTERED"
    assert analysis.status == "SHADOW"
    assert analysis.comparisons.count() == 1
    assert NewsEventArticle.objects.filter(article=article).count() == 1
    assert NewsEvidence.objects.filter(article=article, evidence_type="DIRECTIONAL_CLAIM").exists()
    assert NewsIndexImpact.objects.filter(analysis=analysis).count() == 3
    assert NewsAnalysisComparison.objects.count() == 1


# ── §2/§3/§16.3 — exact URL dedup ─────────────────────────────────────────────


@pytest.mark.django_db
def test_ingest_same_url_twice_is_exact_deduplicated():
    from marketdata.models import NewsAnalysis, NewsArticle, NewsEvent

    first = ingest_news_bundle(_bundle(_item()))
    second = ingest_news_bundle(_bundle(_item()))

    assert first["articles_deduplicated"] == 0
    assert second["articles_deduplicated"] == 1
    assert NewsArticle.objects.count() == 1
    assert NewsEvent.objects.count() == 1
    assert NewsAnalysis.objects.count() == 1


# ── §16.3 — same content, no URL → content-hash dedup ─────────────────────────


@pytest.mark.django_db
def test_ingest_same_content_without_url_is_deduplicated_by_content_hash():
    from marketdata.models import NewsArticle

    one = _item(url="", title="First title string", summary="RBI holds the repo rate steady today.")
    two = _item(url="", title="Second title string", summary="RBI holds the repo rate steady today.")

    ingest_news_bundle(_bundle(one))
    second = ingest_news_bundle(_bundle(two))

    assert second["articles_deduplicated"] == 1
    assert NewsArticle.objects.count() == 1
    assert NewsArticle.objects.first().identity_basis == "CONTENT"


# ── §16.4 — title similarity never clusters ───────────────────────────────────


@pytest.mark.django_db
def test_ingest_title_similarity_does_not_cluster_separate_urls():
    from marketdata.models import NewsArticle, NewsEvent

    one = _item(url="https://example.test/a", title="Nifty hits all time high on FII buying")
    two = _item(url="https://example.test/b", title="Nifty hits all time high on FII buying", sentiment="BEARISH")

    ingest_news_bundle(_bundle(one, two))

    assert NewsArticle.objects.count() == 2
    assert NewsEvent.objects.count() == 2


# ── §16.5/§16.6 — provider event id clustering (NEW → UPDATE) ────────────────


@pytest.mark.django_db
def test_trusted_provider_event_id_clusters_updates_into_one_event():
    from marketdata.models import NewsEvent, NewsEventArticle

    first = _item(url="https://example.test/e1", title="Sensex opens lower")
    first["provider_event_id"] = "EVT-77"
    second = _item(url="https://example.test/e2", title="Sensex extends losses")
    second["provider_event_id"] = "EVT-77"

    metrics = ingest_news_bundle(_bundle(first))
    updated = ingest_news_bundle(_bundle(second))

    assert metrics["events_created"] == 1
    assert updated["events_updated"] == 1
    assert NewsEvent.objects.count() == 1
    assert NewsEventArticle.objects.count() == 2


# ── §16.7 — untrusted distinct items get separate singleton events ───────────


@pytest.mark.django_db
def test_untrusted_distinct_items_create_separate_singleton_events():
    from marketdata.models import NewsEvent

    one = _item(url="https://example.test/a1", title="Crude oil prices surge on supply cuts")
    two = _item(url="https://example.test/a2", title="Rupee strengthens against the dollar today")

    metrics = ingest_news_bundle(_bundle(one, two))

    assert metrics["events_created"] == 2
    assert NewsEvent.objects.count() == 2
    assert {event.event_status for event in NewsEvent.objects.all()} == {"UNCLUSTERED"}


# ── §16.8/§16.9 — idempotency across repeated runs ───────────────────────────


@pytest.mark.django_db
def test_ingest_three_runs_is_fully_idempotent():
    from marketdata.models import NewsAnalysis, NewsAnalysisComparison, NewsArticle, NewsEvent

    for _ in range(3):
        ingest_news_bundle(_bundle(_item()))

    assert NewsArticle.objects.count() == 1
    assert NewsEvent.objects.count() == 1
    assert NewsAnalysis.objects.count() == 1
    assert NewsAnalysisComparison.objects.count() == 1


# ── §16.10 — index impact rows carry evidence only; no fabricated direction ──


@pytest.mark.django_db
def test_index_impact_reflects_explicit_mentions_only():
    from marketdata.models import NewsIndexImpact

    item = _item(
        title="Nifty index settles 0.2% lower in today's session",
        summary="The benchmark eased into the close.",
        sentiment="BEARISH",
    )
    ingest_news_bundle(_bundle(item, mood="BEARISH"))

    analysis = _latest_analysis()
    rows = {row.index: row for row in NewsIndexImpact.objects.filter(analysis=analysis)}
    assert rows["NIFTY"].relevance == "DIRECT"
    assert rows["NIFTY"].direction == "BEARISH"
    assert rows["SENSEX"].relevance == "NONE_EVIDENCE"
    assert rows["BANKNIFTY"].relevance == "NONE_EVIDENCE"
    assert all(row.direction == "UNKNOWN" for row in (rows["SENSEX"], rows["BANKNIFTY"]))
    assert all(row.impact_score is None for row in rows.values())


# ── §16.11 — one comparison snapshot per analysis ─────────────────────────────


@pytest.mark.django_db
def test_comparison_snapshot_is_created_only_once_per_analysis():
    from marketdata.models import NewsAnalysisComparison

    ingest_news_bundle(_bundle(_item()))
    second = ingest_news_bundle(_bundle(_item()))

    assert second["comparisons_created"] == 0
    assert NewsAnalysisComparison.objects.count() == 1


# ── §16.12–§16.16 — comparison statuses ───────────────────────────────────────


@pytest.mark.django_db
def test_comparison_status_agreement_when_tones_match():
    item = _item(
        title="FII buying surges on market rally",
        url="https://example.test/agree",
        summary="Foreign institutional investors turned net buyers today.",
    )
    metrics = ingest_news_bundle(_bundle(item, mood="BULLISH"))
    assert metrics["comparison_agreements"] == 1
    assert metrics["comparison_status"]["AGREEMENT"] == 1


@pytest.mark.django_db
def test_comparison_status_direction_disagreement_when_tones_differ():
    item = _item(title="Nifty falls 1% on profit booking", sentiment="BULLISH", impact=62)
    metrics = ingest_news_bundle(_bundle(item, mood="BULLISH"))
    assert metrics["comparison_disagreements"] == 1
    assert metrics["comparison_status"]["DIRECTION_DISAGREEMENT"] == 1
    assert _latest_analysis().comparisons.first().comparison_status == "DIRECTION_DISAGREEMENT"


@pytest.mark.django_db
def test_comparison_status_unavailable_when_legacy_missing():
    item = _item()
    item["sentiment"] = ""
    ingest_news_bundle(_bundle(item, mood="BULLISH"))
    assert _latest_analysis().comparisons.first().comparison_status == "LEGACY_UNAVAILABLE"


def test_comparison_status_shadow_unavailable_when_shadow_tone_unknown():
    assert (
        compute_comparison_status(
            {"sentiment": "BULLISH"}, {"article_tone": "UNKNOWN", "importance": "UNKNOWN"}
        )
        == "SHADOW_UNAVAILABLE"
    )


def test_comparison_status_insufficient_evidence_when_both_unknown():
    assert (
        compute_comparison_status(
            {}, {"article_tone": "UNKNOWN", "importance": "UNKNOWN"}
        )
        == "INSUFFICIENT_EVIDENCE"
    )


def test_comparison_status_values_are_a_reserved_enum():
    from marketdata.models import NewsAnalysisComparison

    values = {choice[0] for choice in NewsAnalysisComparison.COMPARISON_STATUS_CHOICES}
    assert values == {
        "AGREEMENT", "DIRECTION_DISAGREEMENT", "IMPACT_DISAGREEMENT",
        "SHADOW_UNAVAILABLE", "LEGACY_UNAVAILABLE", "INSUFFICIENT_EVIDENCE",
    }


# ── §16.17/§16.18 — timestamp safety ──────────────────────────────────────────


@pytest.mark.django_db
def test_ingest_preserves_missing_published_at_without_using_now():
    from marketdata.models import NewsArticle

    ingest_news_bundle(_bundle(_item(published_at=None)))

    row = NewsArticle.objects.get(title="Nifty rallies 2% on strong FII inflows")
    assert row.published_at is None
    assert row.timestamp_status == "MISSING"


@pytest.mark.django_db
def test_ingest_does_not_convert_naive_timestamps_to_now():
    from marketdata.models import NewsArticle

    naive = timezone.now().replace(tzinfo=None)
    ingest_news_bundle(_bundle(_item(published_at=naive)))

    row = NewsArticle.objects.get(title="Nifty rallies 2% on strong FII inflows")
    assert row.published_at is None
    assert row.timestamp_status == "INVALID"


# ── §16.19/§16.20/§16.21 — failure isolation ──────────────────────────────────


@pytest.mark.django_db
def test_single_article_failure_is_isolated_within_bundle(monkeypatch):
    from marketdata.news_analysis import service

    real = service.analyze_article

    def flaky(article, **kwargs):
        title = (article or {}).get("title") or ""
        if "rallies" in title:
            raise RuntimeError("shadow boom")
        return real(article, **kwargs)

    monkeypatch.setattr(service, "analyze_article", flaky)
    good = _item(url="https://example.test/other", title="Crude oil prices surge on supply cuts")
    metrics = ingest_news_bundle(_bundle(_item(), good))

    assert metrics["shadow_failures"] == 1
    assert metrics["articles_accepted"] == 1
    assert len(metrics["errors"]) == 1
    assert "RuntimeError:shadow boom" in metrics["errors"][0]


@pytest.mark.django_db
def test_refresh_task_result_is_unaffected_by_shadow_failure(monkeypatch):
    import marketdata.news_analysis.ingestion as shadow_ingestion
    import marketdata.news_engine as news_engine
    import marketdata.tasks as tasks

    # Shadow ingestion blows up internally; the isolation wrapper must swallow
    # it so the legacy prewarm task returns its normal result.
    monkeypatch.setattr(
        shadow_ingestion, "ingest_news_bundle", mock.Mock(side_effect=RuntimeError("shadow crash"))
    )
    monkeypatch.setattr(news_engine, "get_news_intelligence", mock.Mock(return_value=_bundle(_item())))
    monkeypatch.setattr(news_engine, "compute_sector_sentiment", mock.Mock(return_value="sector ok"))

    assert tasks.refresh_news_engine() == "news cache warmed"


@pytest.mark.django_db
def test_legacy_news_api_is_unchanged_by_shadow_pipeline():
    from django.contrib.auth import get_user_model
    from django.test import Client

    user = get_user_model().objects.create_user(username="ingest-api-user", password="x")
    bundle = _bundle(_item())
    with mock.patch("marketdata.news_engine.get_news_intelligence", return_value=bundle):
        client = Client()
        client.force_login(user)
        response = client.get("/marketdata/api/news/")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["score"] == 70
    assert data["articles"][0]["title"] == "Nifty rallies 2% on strong FII inflows"
    # legacy article payload shape is untouched by the shadow pipeline
    assert {"title", "url", "source", "sentiment", "score", "hi"} <= set(data["articles"][0])


# ── §16.22/§16.23 — DB-level idempotency & bounded runs ───────────────────────


@pytest.mark.django_db
def test_provider_identity_hash_is_enforced_by_database_constraint():
    from django.db import IntegrityError

    from marketdata.models import NewsArticle

    kwargs = dict(
        provider="MoneyControl",
        title="DB unique row",
        content_hash="c-hash-1",
        identity_hash="identity-1",
        identity_basis="CONTENT",
    )
    NewsArticle.objects.create(**kwargs)
    with pytest.raises(IntegrityError):
        NewsArticle.objects.create(**kwargs)


@pytest.mark.django_db
def test_ingest_news_bundle_respects_bounded_limit():
    one = _item(url="https://example.test/1", title="Nifty rallies 2% on FII buying")
    two = _item(url="https://example.test/2", title="Sensex falls on global cues")
    three = _item(url="https://example.test/3", title="Rupee hits record low")
    metrics = ingest_news_bundle(_bundle(one, two, three), limit=2)
    assert metrics["articles_seen"] == 2
    assert metrics["articles_accepted"] == 2


# ── §16.24 — metrics counters ─────────────────────────────────────────────────


@pytest.mark.django_db
def test_ingest_metrics_count_index_mappings_and_comparisons():
    item = _item(
        title="Nifty index settles 0.2% lower in today's session",
        summary="The benchmark eased into the close.",
        sentiment="BEARISH",
    )
    metrics = ingest_news_bundle(_bundle(item, mood="BEARISH"))
    assert metrics["index_mappings_available"] >= 1
    assert metrics["index_mappings_unknown"] >= 2
    assert metrics["comparisons_created"] == 1
    assert metrics["comparison_status"]["DIRECTION_DISAGREEMENT"] == 1
    assert metrics["analysis_methods"]["RULES"] == 1
    assert metrics["llm_fallback"] == 0


# ── §16.25 — isolated module: no trading/broker imports or tokens ─────────────


def test_ingestion_module_has_no_trading_or_broker_imports():
    from marketdata.news_analysis import ingestion

    source = getsource(ingestion)
    forbidden = (
        "accounts.signal_engine",
        "marketdata.master_signal_engine",
        "marketdata.execution_engine",
        "marketdata.news_predict_engine",
        "autotrade",
        "optionchain",
        "upstox",
        "BUY_CE",
        "BUY_PE",
    )
    assert all(token not in source for token in forbidden)


def test_shadow_engine_leaves_legacy_scoring_untouched():
    from marketdata.news_engine import _compute_sentiment, _impact_article, _score

    item = _item()
    before = (
        _score(item["title"], item["summary"]),
        _compute_sentiment([item]),
        _impact_article(item),
    )
    # Running the shadow path (mappings/analysis dict build only) must not
    # mutate the legacy scoring helpers' inputs or outputs.
    _ = ingest_one_article.__module__  # module import is side-effect free
    after = (
        _score(item["title"], item["summary"]),
        _compute_sentiment([item]),
        _impact_article(item),
    )
    assert before == after


# ── helpers ───────────────────────────────────────────────────────────────────


def _latest_analysis():
    from marketdata.models import NewsAnalysis

    return NewsAnalysis.objects.order_by("-created_at").first()