"""Contracts for the additive shadow news analysis pipeline (calibration stage).

The pipeline is SHADOW-only: status=SHADOW, importance uncailbrated,
market reaction UNKNOWN, option support analytical-only, confidence a
qualitative evidence grade. Nothing here feeds trading/execution code.
"""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from marketdata.news_analysis.config import (
    CLUSTER_VERSION,
    CONFIG_VERSION,
    EXTRACTION_SCHEMA_VERSION,
    MAPPING_VERSION,
    OPTION_SUPPORT,
    SCORING_VERSION,
    configuration_template,
)
from marketdata.news_analysis.schemas import ExtractionValidationError, validate_extraction
from marketdata.news_analysis.service import (
    analyze_article,
    build_shadow_comparison,
    calculate_confidence,
    calculate_freshness,
    calculate_importance,
    classify_event,
    classify_source,
    determine_market_reaction,
    determine_option_support,
    exact_sha256,
    map_event_to_indices,
    persist_shadow_comparison,
)


def article_data(**overrides):
    data = {
        "provider": "test-rss",
        "source": "Test Publisher",
        "url": "https://example.test/story/1",
        "title": "RBI policy statement released",
        "summary": "The RBI published its policy statement today.",
        "content": "Full source text: RBI policy statement released.",
        "published_at": timezone.now() - timedelta(minutes=5),
        "ingestion_method": "RSS",
        "raw_tags": ["test"],
    }
    data.update(overrides)
    return data


def valid_extraction(**overrides):
    result = {
        "event_type": "RBI",
        "entities": ["RBI"],
        "article_tone": "UNKNOWN",
        "affected_sectors": ["BANKING"],
        "affected_indices": ["NIFTY", "SENSEX", "BANKNIFTY"],
        "severity": "UNKNOWN",
        "novelty": "UNIQUE_ARTICLE",
        "duration": "UNKNOWN",
        "evidence": [{
            "source_field": "TITLE",
            "evidence_type": "EVENT_FACT",
            "text": "RBI policy statement released",
        }],
        "model_confidence": 0.73,
    }
    result.update(overrides)
    return result


@pytest.mark.django_db
def test_shadow_analysis_persists_article_event_analysis_and_index_slots():
    from marketdata.models import (
        NewsAnalysis,
        NewsAnalysisConfiguration,
        NewsArticle,
        NewsEvent,
        NewsEventArticle,
        NewsEvidence,
        NewsIndexImpact,
    )

    result = analyze_article(article_data(), persist=True)

    stored_article = NewsArticle.objects.get(pk=result["article_id"])
    event = NewsEvent.objects.get(pk=result["event_id"])
    analysis = NewsAnalysis.objects.get(pk=result["analysis_id"])
    assert result["persisted"] and result["status"] == "SHADOW"
    assert stored_article.provider == "test-rss"
    assert stored_article.url_hash == exact_sha256(stored_article.url)
    assert stored_article.content_hash == exact_sha256(stored_article.content)
    assert stored_article.ingestion_method == "RSS"
    assert stored_article.published_at.tzinfo is not None
    assert event.event_status == "UNCLUSTERED"
    assert event.event_timestamp_quality == "UNKNOWN"
    assert NewsEventArticle.objects.filter(event=event, article=stored_article).count() == 1
    assert analysis.configuration.status == "TBD"
    assert analysis.status == "SHADOW"
    assert analysis.analysis_method == "RULES"
    assert analysis.article_tone == "NEUTRAL"
    assert analysis.event_classification_basis == ["LEGACY_CATEGORY_PATTERN:RBI_POLICY"]
    assert analysis.confidence is None
    assert analysis.confidence_level == "LOW"
    assert analysis.importance_status == "UNCALIBRATED"
    assert analysis.importance_score is None
    assert analysis.freshness_status == "VERY_FRESH"
    assert analysis.option_support == "HIGH_UNCERTAINTY"
    assert analysis.market_reaction == "UNKNOWN"
    assert analysis.scoring_version == SCORING_VERSION
    assert analysis.mapping_version == MAPPING_VERSION
    assert analysis.cluster_version == CLUSTER_VERSION
    assert analysis.extraction_schema_version == EXTRACTION_SCHEMA_VERSION
    assert analysis.config_version == CONFIG_VERSION
    assert {row.index for row in NewsIndexImpact.objects.filter(analysis=analysis)} == {
        "NIFTY", "SENSEX", "BANKNIFTY"
    }
    assert all(
        row.direction == "UNKNOWN" and row.impact_score is None
        and row.relevance == "INDIRECT_CANDIDATE"
        for row in NewsIndexImpact.objects.filter(analysis=analysis)
    )
    assert not NewsEvidence.objects.filter(analysis=analysis).exists()
    assert NewsAnalysisConfiguration.objects.filter(config_version=CONFIG_VERSION).exists()


@pytest.mark.django_db
def test_exact_duplicate_article_reuses_analysis_without_duplicate_event():
    from marketdata.models import NewsAnalysis, NewsArticle, NewsEvent

    first = analyze_article(article_data(), persist=True)
    second = analyze_article(article_data(), persist=True)

    assert first["article_id"] == second["article_id"]
    assert first["event_id"] == second["event_id"]
    assert first["analysis_id"] == second["analysis_id"]
    assert second["deduplicated"] is True
    assert NewsArticle.objects.count() == 1
    assert NewsEvent.objects.count() == 1
    assert NewsAnalysis.objects.count() == 1


@pytest.mark.django_db
def test_valid_llm_extraction_is_provenanced_but_model_confidence_is_not_trusted():
    from marketdata.models import NewsAnalysis, NewsEvidence, NewsIndexImpact

    result = analyze_article(
        article_data(),
        extraction=valid_extraction(),
        model_metadata={
            "provider": "provider-x",
            "model": "model-y",
            "model_version": "2026-09",
            "prompt_version": "prompt-v1",
        },
        persist=True,
    )
    analysis = NewsAnalysis.objects.get(pk=result["analysis_id"])

    assert analysis.status == "SHADOW"
    assert analysis.analysis_method == "LLM"
    assert analysis.provider == "provider-x"
    assert analysis.model == "model-y"
    assert analysis.prompt_version == "prompt-v1"
    assert analysis.raw_extraction["event_type"] == "RBI"
    assert analysis.confidence is None
    assert result["model_confidence_unvalidated"] == "0.73"
    assert NewsEvidence.objects.filter(analysis=analysis, evidence_text="RBI policy statement released").count() == 1
    assert NewsIndexImpact.objects.filter(analysis=analysis).count() == 3


@pytest.mark.django_db
def test_malformed_llm_payload_falls_back_to_rules_and_never_fabricates_direction():
    from marketdata.models import NewsAnalysis

    result = analyze_article(
        article_data(),
        extraction=valid_extraction(article_tone="BUY_CE", model_confidence=1.5),
        persist=True,
    )
    analysis = NewsAnalysis.objects.get(pk=result["analysis_id"])

    assert result["status"] == "SHADOW"
    assert analysis.status == "SHADOW"
    assert analysis.analysis_method == "RULES_FALLBACK"
    assert analysis.article_tone == "NEUTRAL"
    assert analysis.confidence is None
    assert analysis.raw_extraction is None
    assert analysis.failure_code == "MALFORMED_EXTRACTION"


def test_extraction_schema_rejects_missing_bad_enum_range_and_hallucinated_evidence():
    source = article_data()
    with pytest.raises(ExtractionValidationError, match="missing fields"):
        validate_extraction({"event_type": "RBI"}, source)
    with pytest.raises(ExtractionValidationError, match="article_tone"):
        validate_extraction(valid_extraction(article_tone="BUY_PE"), source)
    with pytest.raises(ExtractionValidationError, match="model_confidence"):
        validate_extraction(valid_extraction(model_confidence=1.01), source)
    with pytest.raises(ExtractionValidationError, match="exact source-article"):
        validate_extraction(
            valid_extraction(evidence=[{
                "source_field": "TITLE", "evidence_type": "EVENT_FACT", "text": "invented quote"
            }]),
            source,
        )


def test_freshness_uses_legacy_age_bands_and_keeps_unknown_states():
    now = timezone.now()
    very_fresh = calculate_freshness(now - timedelta(minutes=5), now=now)
    assert very_fresh["status"] == "VERY_FRESH" and very_fresh["age_seconds"] == 300
    fresh = calculate_freshness(now - timedelta(hours=5), now=now)
    assert fresh["status"] == "FRESH" and fresh["age_seconds"] == 5 * 3600
    aging = calculate_freshness(now - timedelta(hours=12), now=now)
    assert aging["status"] == "AGING"
    stale = calculate_freshness(now - timedelta(hours=25), now=now)
    assert stale["status"] == "STALE"
    assert very_fresh["reason"] == "LEGACY_NEWS_ENGINE_AGE_BANDS; DISPLAY_ONLY_NO_DECAY"
    assert calculate_freshness(None, now=now)["reason"] == "TIMESTAMP_MISSING"
    assert calculate_freshness("not-a-date", now=now)["status"] == "UNKNOWN"
    assert calculate_freshness(now.replace(tzinfo=None), now=now)["reason"] == "TIMEZONE_UNRESOLVED"
    future = calculate_freshness(now + timedelta(seconds=1), now=now)
    assert future["reason"] == "PUBLISHED_IN_FUTURE" and future["age_seconds"] is None


def test_unknown_calculations_return_explicit_tbd_not_numeric_defaults():
    importance = calculate_importance()
    assert importance["status"] == "UNCALIBRATED"
    assert importance["score"] is None and importance["label"] == "UNKNOWN"
    confidence = calculate_confidence()
    assert confidence["status"] == "AVAILABLE"  # qualifies the evidence, never invents a number
    assert confidence["value"] is None and confidence["level"] == "UNKNOWN"
    assert "QUALITATIVE_EVIDENCE_GRADE" in confidence["interpretation"]
    assert determine_market_reaction()["state"] == "UNKNOWN"
    assert determine_option_support()["value"] == "NO_ACTIONABLE_IMPACT"
    mapped = map_event_to_indices(event_category="RBI")
    assert set(mapped) == {"NIFTY", "SENSEX", "BANKNIFTY"}
    assert all(item["status"] == "UNKNOWN" for item in mapped.values())
    assert all(item["relevance"] == "NONE_EVIDENCE" for item in mapped.values())
    assert all(item["impact_score"] is None for item in mapped.values())
    assert all(item["confidence_basis"] == ["INDEX_MAPPING_TBD"] for item in mapped.values())


def test_shadow_configuration_keeps_unvalidated_thresholds_tbd():
    config = configuration_template()
    assert config["status"] == "TBD"
    assert config["index_mappings"] is None
    assert config["decay"] is None
    assert config["source_reliability_values"] is None
    assert config["clustering_thresholds"] is None
    assert "confidence_calibration" in config["unresolved"]


def test_event_classification_keeps_ambiguity_and_records_the_basis():
    event_type, candidates, sectors, basis = classify_event(
        "10-year treasury bond yields spike", ""
    )
    assert event_type == "BOND_YIELD" and candidates == ["BOND_YIELD"]

    event_type, candidates, _, _ = classify_event("Crude oil prices surge on supply fears", "")
    assert event_type == "CRUDE_OIL" and candidates == ["CRUDE_OIL"]

    event_type, candidates, _, basis = classify_event("Nifty rallies 2% on strong FII inflows", "")
    assert event_type == "FII" and "FII" in candidates

    event_type, candidates, _, basis = classify_event(
        "US slaps fresh tariffs on Chinese goods", ""
    )
    assert event_type == "UNKNOWN"
    assert "TARIFF" in candidates and "TARIFFS_TRADE_POLICY" in candidates
    assert any("MULTIPLE_EVENT_CATEGORIES_AMBIGUOUS" in item for item in basis)

    event_type, candidates, _, basis = classify_event("RBI cuts repo rate by 25 bps", "")
    assert event_type == "UNKNOWN" and "INTEREST_RATE" in candidates

    event_type, candidates, _, basis = classify_event(
        "US retail inflation CPI data comes in hot", ""
    )
    assert event_type == "UNKNOWN"
    assert any("NO_SUPPORTED_EVENT_CATEGORY_MATCH" in item for item in basis)


def test_index_mapping_uses_explicit_mention_and_move_language_only():
    nifty_rally = analyze_article_short({
        "title": "Nifty rallies 2% on strong FII inflows",
        "summary": "Foreign investors turn net buyers.",
    })
    rows = nifty_rally["indices"]
    assert rows["NIFTY"]["relevance"] == "DIRECT"
    assert rows["NIFTY"]["status"] == "AVAILABLE"
    assert rows["NIFTY"]["direction"] == "BULLISH"
    assert rows["NIFTY"]["impact"] == "UNKNOWN" and rows["NIFTY"]["impact_score"] is None
    assert "EXPLICIT_INDEX_MENTION:NIFTY" in rows["NIFTY"]["evidence"]

    sparse = analyze_article_short({
        "title": "Nifty moved both ways in today's trade",
        "summary": "The index swung on both sides.",
    })
    assert sparse["indices"]["NIFTY"]["relevance"] == "DIRECT"
    assert sparse["indices"]["NIFTY"]["direction"] == "UNKNOWN"

    mixed = analyze_article_short({
        "title": "Nifty rallies then falls sharply",
        "summary": "Volatile session for the index.",
    })
    assert mixed["indices"]["NIFTY"]["direction"] == "MIXED"

    sensex = analyze_article_short({
        "title": "Sensex falls 1% on weak global cues",
        "summary": "Global sell-off drags Indian equities lower.",
    })
    assert sensex["indices"]["SENSEX"]["relevance"] == "DIRECT"
    assert sensex["indices"]["SENSEX"]["direction"] == "BEARISH"


def analyze_article_short(overrides):
    """Convenience: run a shadow analysis without persisting or requiring a DB."""
    data = article_data(url="https://example.test/short/" + str(hash(overrides["title"])),
                        title=overrides["title"], summary=overrides["summary"],
                        content=overrides.get("content", ""))
    return analyze_article(data, persist=False)


def test_importance_components_recorded_but_never_scored():
    result = analyze_article_short({
        "title": "Nifty rallies 2% on strong FII inflows",
        "summary": "Foreign investors turn net buyers.",
    })
    components = result["importance_components"]
    assert result["importance_status"] == "UNCALIBRATED"
    assert result["importance_score"] is None and result["importance"] == "UNKNOWN"
    assert {"event_type", "event_type_candidates", "explicit_index_mentions",
            "explicit_magnitude_phrases", "novelty", "ongoing_state"} <= set(components)
    assert any("2%" in phrase for phrase in components["explicit_magnitude_phrases"])
    for key in ("novelty", "ongoing_state", "scheduled_or_high_profile"):
        assert components[key] == "UNKNOWN"


def test_transmission_mechanisms_attach_only_to_relevant_candidates():
    crude = analyze_article_short({
        "title": "Crude oil prices surge on supply fears",
        "summary": "Oil jumps after OPEC signals cuts.",
    })
    assert any("Crude" in text for text in crude["transmission_mechanisms"])

    noise = analyze_article_short({
        "title": "Cricket match result updates",
        "summary": "The home team won the series final.",
    })
    assert noise["transmission_mechanisms"] == []
    assert all(row["relevance"] == "NONE_EVIDENCE" for row in noise["indices"].values())


def test_confidence_is_a_qualitative_source_and_freshness_grade():
    strong = calculate_confidence(evidence={
        "event_clear": True,
        "source_class": "ESTABLISHED_FINANCIAL",
        "freshness": "FRESH",
        "basis": ["MATCHED_EXISTING_RSS_PROVIDER_REGISTRY"],
    })
    assert strong["value"] is None and strong["level"] == "MEDIUM"
    assert "QUALITATIVE_EVIDENCE_GRADE_NOT_STATISTICAL_PROBABILITY" == strong["interpretation"]

    unknown_source = calculate_confidence(evidence={
        "event_clear": True, "source_class": "UNKNOWN", "freshness": "FRESH",
        "basis": ["SOURCE_NOT_IN_EXPLICIT_REGISTRY"],
    })
    assert unknown_source["level"] == "LOW"

    ambiguous = calculate_confidence(evidence={
        "event_clear": False, "source_class": "UNKNOWN", "freshness": "UNKNOWN", "basis": [],
    })
    assert ambiguous["level"] == "UNKNOWN"

    # Pipeline output can never reach HIGH: it never produces the independent-
    # source and market-confirmation evidence the HIGH branch requires.
    high = calculate_confidence(evidence={
        "event_clear": True, "source_class": "PRIMARY", "freshness": "VERY_FRESH",
        "basis": ["OFFICIAL_DOMAIN_MATCH"], "independent_sources": True, "market_confirmation": True,
    })
    assert high["level"] == "HIGH"


def test_option_support_stays_analytical_and_never_emits_trade_levels():
    crude = analyze_article_short({
        "title": "Crude oil prices surge on supply fears",
        "summary": "Oil jumps after OPEC signals cuts.",
    })
    assert crude["option_support"] == "HIGH_UNCERTAINTY"
    assert crude["option_support_result"]["allowed_values"] == list(OPTION_SUPPORT)
    assert any("CALIBRATED_IMPORTANCE_AND_MARKET_REACTION" in b
               for b in crude["option_support_result"]["basis"])

    noise = analyze_article_short({
        "title": "Cricket match result updates",
        "summary": "The home team won.",
    })
    assert noise["option_support"] == "NO_ACTIONABLE_IMPACT"

    for present in ("strike", "entry", "target", "stop_loss", "win_probability"):
        assert present not in crude
        assert present not in noise


def test_market_reaction_stays_unknown_without_timestamp_aligned_data():
    result = analyze_article_short({
        "title": "RBI policy statement released",
        "summary": "The RBI published its policy statement today.",
    })
    assert result["market_reaction"] == "UNKNOWN"
    assert result["market_reaction_result"]["status"] == "UNAVAILABLE"
    assert result["market_reaction_result"]["basis"] == ["TIMESTAMP_ALIGNED_MARKET_OBSERVATIONS_UNAVAILABLE"]


def test_source_classification_is_categorical_without_reliability_weights():
    primary, basis = classify_source({"url": "https://www.rbi.org.in/press/1"})
    assert primary == "PRIMARY" and any("OFFICIAL_DOMAIN_MATCH" in b for b in basis)
    financial, _ = classify_source({"source": "moneycontrol", "url": "https://mc.test/x"})
    assert financial == "ESTABLISHED_FINANCIAL"
    news, _ = classify_source({"source": "the hindu"})
    assert news == "ESTABLISHED_NEWS"
    unknown, _ = classify_source({"source": "random-personal-blog"})
    assert unknown == "UNKNOWN"

    result = analyze_article_short({
        "title": "Cricket match result updates",
        "summary": "No relation to markets.",
    })
    assert result["source_class"] in {"PRIMARY", "ESTABLISHED_FINANCIAL", "ESTABLISHED_NEWS", "SECONDARY", "OPINION", "SOCIAL", "UNKNOWN"}
    assert "source_reliability" not in result


@pytest.mark.django_db
def test_title_similarity_never_clusters_distinct_articles():
    from marketdata.models import NewsArticle, NewsEvent, NewsEventArticle

    first = analyze_article(article_data(
        url="https://example.test/a1", title="Fed signals a pause",
        summary="Fed officials signaled a pause in hikes.", content="AAA",
    ), persist=True)
    second = analyze_article(article_data(
        url="https://example.test/a2", title="Fed signals a pause",
        summary="Fed officials signaled a pause in hikes.", content="BBB",
    ), persist=True)

    assert first["article_id"] != second["article_id"]
    assert first["event_id"] != second["event_id"]
    assert NewsArticle.objects.count() == 2
    assert NewsEvent.objects.count() == 2
    assert set(NewsEventArticle.objects.values_list("membership_method", flat=True)) == {"UNCLUSTERED_SINGLETON"}
    assert not NewsEventArticle.objects.filter(membership_method__in={"LLM_CANDIDATE", "RULES_CANDIDATE"}).exists()


@pytest.mark.django_db
def test_trusted_provider_event_id_clusters_updates_into_one_event():
    from marketdata.models import NewsArticle, NewsEvent, NewsEventArticle

    base = dict(
        provider="et-rss", source="economic times markets",
        ingestion_method="RSS", trusted_provider_event_id=True,
        provider_event_id="EVT-2026-099",
    )
    created = analyze_article(article_data(
        **base, url="https://et.test/minutes-1",
        title="Fed releases minutes", summary="Policy debate detailed.",
    ), persist=True)
    updated = analyze_article(article_data(
        **base, url="https://et.test/minutes-2",
        title="Fed minutes spark market focus",
        summary="Markets parse the latest minutes.",
    ), persist=True)

    assert created["event_id"] == updated["event_id"]
    assert created["novelty"] == "NEW_EVENT"
    assert updated["novelty"] == "UPDATE_TO_EXISTING_EVENT"
    assert NewsEvent.objects.count() == 1
    assert NewsArticle.objects.count() == 2
    assert NewsEventArticle.objects.filter(
        event_id=updated["event_id"], membership_method="PROVIDER_EVENT_ID"
    ).count() == 2


@pytest.mark.django_db
def test_content_hash_deduplicates_when_no_url():
    from marketdata.models import NewsArticle

    payload = {
        "provider": "test-rss", "source": "Test Publisher", "url": "",
        "title": "No URL item", "summary": "", "content": "identical body text",
        "published_at": timezone.now() - timedelta(minutes=3), "ingestion_method": "API",
    }
    first = analyze_article(payload, persist=True)
    second = analyze_article(payload, persist=True)

    assert second["deduplicated"] is True
    assert first["article_id"] == second["article_id"]
    assert NewsArticle.objects.count() == 1


def test_comparison_shows_old_and_new_without_equating_impact_to_importance():
    comparison = build_shadow_comparison(
        {"sentiment": "BEARISH", "impact": 61, "option_verdict": "BUY_PE"},
        {"article_tone": "BULLISH", "importance": "UNKNOWN", "indices": {}, "option_support": {}},
    )
    assert comparison["legacy"]["impact"] == 61
    assert comparison["shadow"]["importance"] == "UNKNOWN"
    assert comparison["disagreements"] == ["ARTICLE_TONE_DISAGREEMENT"]


@pytest.mark.django_db
def test_comparison_snapshot_is_persisted_with_original_values():
    from marketdata.models import NewsAnalysis, NewsAnalysisComparison

    result = analyze_article(article_data(), persist=True)
    analysis = NewsAnalysis.objects.get(pk=result["analysis_id"])
    comparison = persist_shadow_comparison(
        article_id=result["article_id"],
        event_id=result["event_id"],
        analysis_id=result["analysis_id"],
        old_snapshot={"sentiment": "BEARISH", "impact": 61, "option_verdict": "BUY_PE"},
        new_result={"article_tone": "UNKNOWN", "importance": "UNKNOWN", "indices": {}, "option_support": {}},
    )
    row = NewsAnalysisComparison.objects.get(pk=comparison["comparison_id"])

    assert row.analysis == analysis
    assert row.legacy_impact == 61
    assert row.legacy_option_verdict == "BUY_PE"
    assert row.shadow_article_tone == "UNKNOWN"
    assert row.disagreements == []


@pytest.mark.django_db
def test_shadow_path_does_not_mutate_existing_news_scoring_outputs():
    """Regression contract: shadow calls cannot alter old calculation results."""
    from marketdata.news_engine import _compute_sentiment, _impact_article, _score, compute_option_verdict

    item = {
        "title": "Crude oil prices surge",
        "summary": "Oil prices rise amid supply concerns.",
        "sentiment": "BEARISH",
        "score": -5.0,
        "categories": ["CRUDE_OIL"],
        "sectors": ["OIL_GAS"],
        "is_market_relevant": True,
        "relevance": 80,
        "weight": 1.5,
        "published_at": timezone.now(),
    }

    def old_outputs():
        item["impact"] = _impact_article(item)
        articles = [dict(item)]
        mood = _compute_sentiment(articles)
        verdict = compute_option_verdict(articles, mood)
        return _score(item["title"], item["summary"]), mood, verdict

    before = old_outputs()
    shadow = analyze_article(article_data(), persist=False)
    after = old_outputs()

    assert shadow["status"] == "SHADOW"
    assert shadow["confidence_result"]["value"] is None
    assert before == after


def test_shadow_service_has_no_legacy_trading_or_broker_imports():
    import inspect

    from marketdata.news_analysis import service

    source = inspect.getsource(service)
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


@pytest.mark.django_db
def test_shadow_api_groups_conflicting_drivers_without_netting_and_stays_shadow_only():
    from django.contrib.auth import get_user_model
    from django.test import Client
    from marketdata.models import NewsAnalysis

    now = timezone.now()
    bundle = {
        "articles": [
            {
                "source": "moneycontrol", "url": "https://et.test/nifty-rally",
                "title": "Nifty rallies 2% on strong FII inflows",
                "summary": "Foreign institutional investors turned net buyers.",
                "published_at": now - timedelta(minutes=12),
                "sentiment": {"label": "BULLISH", "score": 70},
                "impact": 61, "categories": ["FII_FLOW"], "sectors": [],
            },
            {
                "source": "moneycontrol", "url": "https://et.test/nifty-fall",
                "title": "Nifty falls 1% on profit booking",
                "summary": "Sellers pressed index heavyweights into the close.",
                "published_at": now - timedelta(minutes=8),
                "sentiment": {"label": "BEARISH", "score": 30},
                "impact": 70, "categories": [], "sectors": [],
            },
            {
                "source": "moneycontrol", "url": "https://et.test/sensex-fall",
                "title": "Sensex falls 1% on weak global cues",
                "summary": "Global sell-off dragged Indian benchmarks lower.",
                "published_at": now - timedelta(minutes=5),
                "sentiment": {"label": "BEARISH", "score": 28},
                "impact": 66, "categories": ["GLOBAL_CUES"], "sectors": [],
            },
        ],
        "sentiment": {"label": "BEARISH", "score": 33},
    }
    user = get_user_model().objects.create_user(username="shadow-user", password="x")
    client = Client()
    client.force_login(user)

    # A plain GET is read-only: it must NOT fetch RSS and must NOT ingest.
    # Ingestion happens only on the explicit `refresh=1` request.
    with mock.patch("marketdata.news_engine.get_news_intelligence", return_value=bundle) as mocked:
        read_only = client.get("/marketdata/api/news/v2/")
    assert mocked.call_count == 0
    assert read_only.json()["read_only"] is True
    assert NewsAnalysis.objects.count() == 0

    with mock.patch("marketdata.news_engine.get_news_intelligence", return_value=bundle) as mocked:
        response = client.get("/marketdata/api/news/v2/?refresh=1")
    assert mocked.call_count == 1
    assert response.status_code == 200
    data = response.json()

    assert data["status"] == "SHADOW"
    assert "NOT USED FOR TRADING" in data["notice"]
    assert data["read_only"] is False
    assert data["run"]["processed"] == 3
    assert data["scoring_version"] == SCORING_VERSION

    nifty = data["indices"]["NIFTY"]
    assert nifty["status"] == "CONFLICTING_DRIVERS"
    assert len(nifty["bullish_drivers"]) == 1
    assert len(nifty["bearish_drivers"]) == 1
    sensex = data["indices"]["SENSEX"]
    assert sensex["status"] == "SHADOW_UNCALIBRATED"
    assert len(sensex["bearish_drivers"]) == 1
    assert data["indices"]["BANKNIFTY"]["bullish_drivers"] == []
    assert data["indices"]["BANKNIFTY"]["bearish_drivers"] == []

    assert len(data["events"]) == 3
    assert data["comparison_statistics"]["label_data"] == "LABEL_DATA_REQUIRED"
    assert data["historical_validation"]["status"] == "NOT_VALIDATED"
    assert data["historical_validation"]["label_data"] == "LABEL_DATA_REQUIRED"
    assert all(value is None for value in data["historical_validation"]["metrics"].values())
    assert NewsAnalysis.objects.count() == 3