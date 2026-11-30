"""News AI Intelligence — NVIDIA plain-language briefings for stored news.

INFORMATIONAL ONLY.  These tests pin the two things that matter most:
  1. the layer is idempotent, asynchronous and non-blocking for the news feed
  2. it is structurally incapable of producing a TradeSignal or an order

No real NVIDIA call and no real broker call is made anywhere here.
"""
import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from marketdata import news_flow
from marketdata.models import NewsAIBriefing, NewsFlowItem
from marketdata.news_ai import config, prompts, schemas
from marketdata.news_ai.provider import NewsAIUnavailable
from marketdata.news_ai.service import (
    analyse_pending, analyze_item, attach_briefings, localize_summary,
    pending_items, queue_localizations,
)

MARKET_JSON = (
    '{"summary": "Trump warned Iran over possible military action.", '
    '"category": "GEOPOLITICAL", "market_relevance": "HIGH", '
    '"market_impact": "BEARISH", '
    '"affected_assets": ["CRUDE_OIL", "GOLD", "EQUITIES"], '
    '"why_it_matters": "Escalation may lift the geopolitical risk premium.", '
    '"confidence": "MEDIUM"}'
)

POLITICAL_JSON = (
    '{"summary": "Rahul Gandhi travels to Kolkata for a political meeting.", '
    '"category": "POLITICAL", "market_relevance": "NONE", '
    '"market_impact": "NEUTRAL", "affected_assets": [], '
    '"why_it_matters": "No information indicating a direct Indian market impact.", '
    '"confidence": "HIGH"}'
)


def _art(title, url=None, summary="Full article body text.", rel=True):
    return {
        "title": title, "url": url or f"http://x/{title}", "source": "Reuters",
        "summary": summary, "published_at": timezone.now(),
        "sentiment": "NEUTRAL", "score": 1.0, "impact": 50,
        "categories": ["US_MARKETS"], "is_market_relevant": rel,
        # the News page defaults to the high-impact view
        "is_high_impact": True, "relevance": 70,
    }


def _store(articles):
    """Persist through the real news pipeline so identity/dedup are exercised."""
    return news_flow.persist_articles(articles)


def _one(title="Trump warns Iran", **kw):
    _store([_art(title, **kw)])
    return NewsFlowItem.objects.get(key=news_flow.article_key(_art(title, **kw)))


def _provider(text, provider="nvidia", model="nvidia/nemotron-3-super"):
    return patch(
        "marketdata.news_ai.service.generate",
        return_value=(text, provider, model),
    )


def _unavailable(reason="timeout"):
    return patch(
        "marketdata.news_ai.service.generate",
        side_effect=NewsAIUnavailable(reason),
    )


# ── 3/6/11. Successful NVIDIA response is stored (English) ───────────────────

@pytest.mark.django_db
def test_successful_response_is_stored_with_controlled_enums():
    item = _one()
    with _provider(MARKET_JSON):
        assert analyze_item(item) == NewsAIBriefing.STATUS_COMPLETED

    b = NewsAIBriefing.objects.get(item=item)
    assert b.status == "COMPLETED"
    assert b.category == "GEOPOLITICAL"
    assert b.market_relevance == "HIGH"
    assert b.market_impact == "BEARISH"
    assert b.confidence == "MEDIUM"
    assert b.affected_assets == ["CRUDE_OIL", "GOLD", "EQUITIES"]
    assert "Trump warned Iran" in b.summary_en
    assert b.why_it_matters
    assert b.model_name == "nvidia/nemotron-3-super"
    assert b.prompt_version == config.NEWS_AI_PROMPT_VERSION
    assert b.analyzed_at is not None
    # the original English article is preserved, not overwritten
    item.refresh_from_db()
    assert item.title == "Trump warns Iran"
    assert item.excerpt == "Full article body text."


@pytest.mark.django_db
def test_default_language_is_english():
    item = _one()
    with _provider(MARKET_JSON):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)
    assert b.summary_for("en") == b.summary_en
    assert b.has_language("en") is True


# ── 10. Political / non-market article ───────────────────────────────────────

@pytest.mark.django_db
def test_political_article_can_be_classified_as_not_market_relevant():
    item = _one("Rahul Gandhi to Kolkata", rel=False)
    with _provider(POLITICAL_JSON):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)
    assert b.category == "POLITICAL"
    assert b.market_relevance == "NONE"
    assert b.market_impact == "NEUTRAL"
    assert b.affected_assets == []


@pytest.mark.django_db
def test_directional_impact_is_forced_away_when_relevance_is_low():
    """A hostile/over-eager answer cannot show BEARISH next to an irrelevant story."""
    item = _one("Local rally", rel=False)
    hostile = (
        '{"summary": "A local political meeting was held.", "category": "POLITICAL", '
        '"market_relevance": "LOW", "market_impact": "BEARISH", "confidence": "HIGH"}'
    )
    with _provider(hostile):
        analyze_item(item)
    assert NewsAIBriefing.objects.get(item=item).market_impact == "NEUTRAL"


# ── 4/5/6. Telugu / Tamil / English summaries ────────────────────────────────

@pytest.mark.django_db
@pytest.mark.parametrize(
    "lang,translated",
    [
        ("te", "ట్రంప్ ఇరాన్‌పై సైనిక చర్యకు హెచ్చరిక చేశారు."),
        ("ta", "டிரம்ப் ஈரானுக்கு எதிராக ராணுவ நடவடிக்கை எடுக்கலாம் என்று எச்சரித்துள்ளார்."),
        ("en", "Trump warned Iran over possible military action."),
    ],
)
def test_summary_is_stored_and_returned_in_the_selected_language(lang, translated):
    item = _one()
    with _provider(MARKET_JSON):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)

    with _provider(translated):
        assert localize_summary(b.pk, lang) is (lang != "en")

    b.refresh_from_db()
    assert b.summary_for(lang) == translated
    assert b.has_language(lang) is True
    # the English/internal interpretation is kept separately
    assert "Trump warned Iran" in b.summary_en
    if lang == "en":
        assert (b.localized or {}) == {}


@pytest.mark.django_db
def test_unknown_language_falls_back_to_english():
    item = _one()
    with _provider(MARKET_JSON):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)
    assert b.summary_for("xx") == b.summary_en
    assert config.normalise_language("xx") == "en"
    assert config.normalise_language("TE") == "te"
    assert config.normalise_language(None) == "en"


@pytest.mark.django_db
def test_localization_is_idempotent_and_never_overwrites_english():
    item = _one()
    with _provider(MARKET_JSON):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)
    with _provider("ఇది తెలుగు అనువాదం."):
        assert localize_summary(b.pk, "te") is True
    # second call: already cached -> no model call, no change
    with _provider("DIFFERENT"):
        assert localize_summary(b.pk, "te") is False
    b.refresh_from_db()
    assert b.summary_for("te") == "ఇది తెలుగు అనువాదం."


# ── 1/2. Queueing and idempotency ────────────────────────────────────────────

@pytest.mark.django_db
def test_new_article_is_picked_up_once_and_never_reanalysed():
    assert news_flow.persist_articles([_art("a"), _art("b")]) == 2
    assert news_flow.persist_articles([_art("a"), _art("b")]) == 0  # refresh, same feed

    assert len(pending_items(10)) == 2
    with _provider(MARKET_JSON):
        assert analyse_pending()["completed"] == 2

    assert pending_items(10) == []          # nothing left to analyse
    with _provider(MARKET_JSON) as gen:
        assert analyse_pending()["completed"] == 0
    gen.assert_not_called()                  # no repeat inference


@pytest.mark.django_db
def test_prompt_version_change_allows_a_single_reanalysis():
    item = _one()
    with _provider(MARKET_JSON):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)
    b.prompt_version = "news-ai-v0"
    b.save(update_fields=["prompt_version"])

    with _provider(POLITICAL_JSON) as gen:
        analyze_item(item)
    gen.assert_called_once()
    b.refresh_from_db()
    assert b.prompt_version == config.NEWS_AI_PROMPT_VERSION
    assert b.category == "POLITICAL"


@pytest.mark.django_db
def test_refresh_task_dispatches_the_ai_pass_without_blocking_on_it(settings):
    from marketdata import tasks

    settings.NEWS_LLM_ENABLED = True   # headline triage is off by default since 21 Oct 2026

    with (
        patch("marketdata.news_engine.get_news_intelligence", return_value={"articles": []}),
        patch("marketdata.news_engine.compute_sector_sentiment", return_value={}),
        patch("marketdata.news_flow.persist_articles", return_value=0),
        patch.object(tasks.classify_news_llm, "delay") as triage,
        patch.object(tasks.analyze_news_ai, "delay") as ai,
    ):
        tasks.refresh_news_engine()
    triage.assert_called_once()
    ai.assert_called_once()


def test_headline_triage_is_off_by_default(settings):
    """NVIDIA removed 21 Oct 2026: the refresh no longer queues the NVIDIA
    headline triage, and the task itself is a no-op while disabled."""
    from marketdata import tasks

    settings.NEWS_LLM_ENABLED = False
    with (
        patch("marketdata.news_engine.get_news_intelligence", return_value={"articles": []}),
        patch("marketdata.news_engine.compute_sector_sentiment", return_value={}),
        patch("marketdata.news_flow.persist_articles", return_value=0),
        patch.object(tasks.classify_news_llm, "delay") as triage,
        patch.object(tasks.analyze_news_ai, "delay"),
    ):
        tasks.refresh_news_engine()
    triage.assert_not_called()
    with patch("marketdata.news_llm.classify_pending") as cp:
        assert tasks.classify_news_llm() == "news_llm disabled"
    cp.assert_not_called()


@pytest.mark.django_db
def test_refresh_survives_a_failing_ai_dispatch():
    from marketdata import tasks

    with (
        patch("marketdata.news_engine.get_news_intelligence", return_value={"articles": []}),
        patch("marketdata.news_engine.compute_sector_sentiment", return_value={}),
        patch("marketdata.news_flow.persist_articles", return_value=0),
        patch.object(tasks.classify_news_llm, "delay"),
        patch.object(tasks.analyze_news_ai, "delay", side_effect=RuntimeError("broker down")),
    ):
        assert tasks.refresh_news_engine() == "news cache warmed"


@pytest.mark.django_db
def test_ai_task_returns_counters_and_never_raises():
    from marketdata import tasks

    _one()
    with _provider(MARKET_JSON):
        assert tasks.analyze_news_ai()["completed"] == 1
    with _unavailable("provider_unavailable"):
        _one("another")
        out = tasks.analyze_news_ai()
    assert out["completed"] == 0 and out["failed"] == 1


# ── 7/8/9. Failure handling — the news feed must keep working ────────────────

@pytest.mark.django_db
def test_malformed_model_json_is_rejected_and_nothing_is_persisted():
    item = _one()
    with _provider("I am afraid I cannot do that."):
        assert analyze_item(item) == NewsAIBriefing.STATUS_FAILED
    b = NewsAIBriefing.objects.get(item=item)
    assert b.summary_en == "" and b.category == "OTHER"
    assert b.status == NewsAIBriefing.STATUS_FAILED


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["timeout", "rate_limit", "auth", "invalid_response"])
def test_provider_failure_marks_failed_without_raising(reason):
    item = _one()
    with _unavailable(reason):
        assert analyze_item(item) == NewsAIBriefing.STATUS_FAILED
    b = NewsAIBriefing.objects.get(item=item)
    assert b.last_error == reason
    assert b.attempts == 1
    assert b.analyzed_at is None


@pytest.mark.django_db
def test_retries_are_bounded_then_the_article_is_parked():
    item = _one()
    for _ in range(config.MAX_ATTEMPTS - 1):
        with _unavailable("timeout"):
            assert analyze_item(item) == NewsAIBriefing.STATUS_FAILED
    with _unavailable("timeout"):
        assert analyze_item(item) == NewsAIBriefing.STATUS_SKIPPED
    b = NewsAIBriefing.objects.get(item=item)
    assert b.attempts == config.MAX_ATTEMPTS
    # no further attempts: no infinite retry loop
    with _provider(MARKET_JSON) as gen:
        assert analyze_item(item) == NewsAIBriefing.STATUS_SKIPPED
    gen.assert_not_called()


@pytest.mark.django_db
def test_unexpected_provider_exception_is_contained():
    item = _one()
    with patch("marketdata.news_ai.service.generate", side_effect=MemoryError("boom")):
        assert analyze_item(item) == NewsAIBriefing.STATUS_FAILED
    assert NewsAIBriefing.objects.get(item=item).last_error == "MemoryError"


@pytest.mark.django_db
def test_news_ingestion_and_listing_survive_provider_outage():
    """RSS storage, the flow summary and the page all work with NVIDIA down."""
    arts = [_art("alpha"), _art("beta", rel=False)]
    with _unavailable("provider_unavailable"):
        assert news_flow.persist_articles(arts) == 2
        analyse_pending()
    assert news_flow.summarize()["stored_total"] == 2

    client = Client()
    with (
        patch("marketdata.news_engine.get_news_intelligence", return_value={
            "articles": arts, "sentiment": {"score": 50, "label": "NEUTRAL",
                                            "bull_count": 0, "bear_count": 0, "neutral_count": 2},
            "last_updated": "now",
        }),
        _unavailable("provider_unavailable"),
    ):
        resp = client.get(reverse("news_page"))
    assert resp.status_code == 200
    assert b"alpha" in resp.content


@pytest.mark.django_db
def test_disabled_layer_is_a_complete_no_op():
    item = _one()
    with (
        patch("marketdata.news_ai.service.is_enabled", return_value=False),
        _provider(MARKET_JSON) as gen,
    ):
        assert analyze_item(item) == NewsAIBriefing.STATUS_SKIPPED
        assert analyse_pending() == {"pending": 0, "completed": 0, "failed": 0, "skipped": 0}
    gen.assert_not_called()
    assert NewsAIBriefing.objects.count() == 0


# ── 12/13. The safety boundary ───────────────────────────────────────────────

@pytest.mark.django_db
def test_ai_output_cannot_create_a_tradesignal():
    from accounts.models import TradeSignal

    before = TradeSignal.objects.count()
    item = _one()
    with _provider(MARKET_JSON):
        analyze_item(item)
    assert TradeSignal.objects.count() == before
    assert not TradeSignal.objects.filter(strategy_source="NEWS").exists()


@pytest.mark.django_db
def test_ai_output_cannot_trigger_execution():
    _one()
    with (
        patch("autotrade.tasks.execute_auto_trade") as autotrade_task,
        patch("autotrade.services.fast_orders.FastExecEngine.execute_for_user") as broker,
        patch("autotrade.tasks.monitor_positions") as monitor,
    ):
        with _provider(MARKET_JSON):
            analyse_pending()
        localize_summary(NewsAIBriefing.objects.first().pk, "te")
    autotrade_task.delay.assert_not_called()
    broker.assert_not_called()
    monitor.delay.assert_not_called()


@pytest.mark.django_db
def test_ai_task_never_reaches_a_broker_module():
    """Even a provider that raises must not fall through to an order path."""
    _one()
    with (
        patch("autotrade.services.upstox_orders.UpstoxOrderService.place_market_buy") as buy,
        patch("autotrade.services.upstox_orders.UpstoxOrderService.place_market_sell") as sell,
        patch("autotrade.services.upstox_orders.UpstoxOrderService.place_sl_sell") as sl,
        patch("autotrade.services.upstox_orders.UpstoxOrderService.cancel_order") as cancel,
        patch("autotrade.tasks.execute_auto_trade") as autotrade_task,
    ):
        with _unavailable("provider_unavailable"):
            analyse_pending()
    for call in (buy, sell, sl, cancel):
        call.assert_not_called()
    autotrade_task.delay.assert_not_called()


def test_news_ai_package_imports_no_execution_or_broker_module():
    """Structural guarantee: the layer cannot reach trading by import."""
    import ast
    import pathlib

    forbidden = (
        "autotrade", "accounts.tasks", "accounts.signal_engine", "execution_engine",
        "signal_engine_v2", "smart_alert_engine", "copytrade", "upstox_orders",
        "broker_adapter", "fast_orders", "master_signal_engine", "signal_quality_gate",
        "war_room", "portfolio", "rms",
    )
    root = pathlib.Path(__file__).resolve().parents[1] / "marketdata" / "news_ai"
    offenders = []
    for path in sorted(root.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [node.module or ""]
            for mod in mods:
                head = mod.split(".")[0]
                if any(mod.startswith(f) or head == f for f in forbidden):
                    offenders.append(f"{path.name}: {mod}")
    assert offenders == []


def test_briefing_model_has_no_foreign_key_into_the_trading_pipeline():
    """A TradeSignal / order link would make the boundary accidental, not designed."""
    relations = {f.name for f in NewsAIBriefing._meta.get_fields() if f.is_relation}
    assert relations == {"item"}


def test_prompt_contains_no_trade_instructions():
    text = prompts.SYSTEM_PROMPT
    for banned in ("BUY CE", "BUY PE", "ENTER TRADE", "stop-loss at", "target price"):
        assert banned not in text


# ── 16. UI / API states ─────────────────────────────────────────────────────

@pytest.mark.django_db
def test_attach_briefings_covers_all_four_states():
    done = _art("done")
    failed = _art("failed")
    fresh = _art("unanalysed")
    _store([done, failed, fresh])
    d = NewsFlowItem.objects.get(key=news_flow.article_key(done))
    f = NewsFlowItem.objects.get(key=news_flow.article_key(failed))
    with _provider(MARKET_JSON):
        analyze_item(d)
    with _unavailable("timeout"):
        analyze_item(f)

    arts = [dict(done), dict(failed), dict(fresh)]
    attach_briefings(arts, "en")
    assert [a["ai"]["status"] for a in arts] == ["COMPLETED", "FAILED", "PENDING"]

    done_ai = arts[0]["ai"]
    assert done_ai["category"] == "GEOPOLITICAL"
    assert done_ai["market_relevance"] == "HIGH"
    assert done_ai["market_impact"] == "BEARISH"
    assert done_ai["affected_assets"] == ["CRUDE_OIL", "GOLD", "EQUITIES"]
    # user-safe projection: no model name, no provider error text
    assert "model_name" not in done_ai and "last_error" not in done_ai
    assert arts[0].get("key") == news_flow.article_key(done)


@pytest.mark.django_db
def test_ui_renders_the_disclaimer_and_never_a_raw_error():
    item = _one()
    with _unavailable("nvapi-SECRETVALUE timed out"):
        analyze_item(item)
    client = Client()
    with (
        patch("marketdata.news_engine.get_news_intelligence", return_value={
            "articles": [_art("Trump warns Iran")],
            "sentiment": {"score": 50, "label": "NEUTRAL", "bull_count": 0,
                          "bear_count": 0, "neutral_count": 1},
            "last_updated": "now",
        }),
    ):
        resp = client.get(reverse("news_page"))
    body = resp.content.decode()
    assert resp.status_code == 200
    assert "not a trading signal" in body
    assert "nvapi-SECRETVALUE" not in body
    assert "Traceback" not in body


@pytest.mark.django_db
def test_api_exposes_only_user_safe_fields():
    from django.contrib.auth import get_user_model

    item = _one()
    with _provider(MARKET_JSON):
        analyze_item(item)
    user = get_user_model().objects.create_user(username="aiuser", password="pw12345!")
    client = Client()
    client.force_login(user)

    with patch("marketdata.tasks.localize_news_ai.delay"):
        resp = client.get(reverse("news_ai_api"), {"lang": "en"})

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["ok"] is True
    assert "not a trading signal" in payload["notice"]
    row = payload["articles"][0]
    assert row["ai_status"] == "COMPLETED"
    assert row["ai_category"] == "GEOPOLITICAL"
    assert row["ai_market_relevance"] == "HIGH"
    assert row["ai_market_impact"] == "BEARISH"
    assert row["ai_affected_assets"] == ["CRUDE_OIL", "GOLD", "EQUITIES"]
    assert row["ai_summary"]
    # credentials / internals are never exposed
    for leaked in ("nvapi-", "NVIDIA_API_KEY", "model_name", "ai_model", "last_error",
                   "system_instruction", "endpoint"):
        assert leaked not in resp.content.decode()


@pytest.mark.django_db
def test_api_requires_authentication():
    assert Client().get(reverse("news_ai_api")).status_code in (302, 403)


@pytest.mark.django_db
def test_api_get_never_triggers_inference():
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.create_user(username="aiguest", password="pw12345!")
    client = Client()
    client.force_login(user)
    with _provider(MARKET_JSON) as gen:
        client.get(reverse("news_ai_api"))
    gen.assert_not_called()


@pytest.mark.django_db
def test_language_selector_uses_the_existing_session_endpoint():
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.create_user(username="languser", password="pw12345!")
    client = Client()
    client.force_login(user)
    assert client.post(reverse("set_language"), {"language": "te"}).status_code == 302
    assert client.session["language"] == "te"
    # an unsupported value is normalised rather than echoed back
    client.post(reverse("set_language"), {"language": "<script>x</script>"})
    assert client.session["language"] == "en"


@pytest.mark.django_db
def test_language_switch_queues_a_translation_instead_of_blocking():
    item = _one()
    with _provider(MARKET_JSON):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)

    with patch("marketdata.tasks.localize_news_ai.delay") as delay:
        assert queue_localizations([b], "te") == 1
        delay.assert_called_once()
        assert queue_localizations([b], "en") == 0


# ── Trust boundary on model output ───────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "", "no json", "[1,2,3]", '{"category":"GEOPOLITICAL"}', "```json\n{}\n```",
    '{"summary": ""}', "null", "```\n<script>alert(1)</script>\n```",
])
def test_unusable_output_is_rejected(text):
    with pytest.raises(schemas.ModelOutputError):
        schemas.parse_briefing(text)


def test_model_output_is_clamped_and_sanitised():
    payload = schemas.parse_briefing(json.dumps({
        "summary": "word " * 400,
        "category": "not a category at all",
        "market_relevance": "sideways",
        "market_impact": "up and down",
        "confidence": 5,
        "affected_assets": [f"A{i}" for i in range(30)],
    }))
    assert len(payload["summary_en"]) <= config.SUMMARY_MAX_CHARS
    assert payload["category"] == "OTHER"
    assert payload["market_relevance"] == "UNKNOWN"
    assert payload["market_impact"] == "UNKNOWN"
    assert payload["confidence"] == "UNKNOWN"
    assert len(payload["affected_assets"]) <= config.MAX_AFFECTED_ASSETS


def test_brace_inside_a_string_does_not_truncate_the_object():
    out = schemas.parse_briefing(
        '{"summary": "RBI held rates at 5.5% } unchanged", "category": "CENTRAL_BANK", '
        '"market_relevance": "MEDIUM", "market_impact": "NEUTRAL", "confidence": "HIGH"}'
    )
    assert "unchanged" in out["summary_en"]
    assert out["category"] == "CENTRAL_BANK"


def test_prompt_built_from_article_is_bounded_and_labeled_untrusted():
    user = prompts.build_article_prompt("T" * 900, "B" * 5000, "Reuters")
    assert "untrusted" in user.lower()
    assert len(user) < 3000


@pytest.mark.django_db
def test_lookback_window_bounds_the_work_queue():
    old = _one("old article")
    NewsFlowItem.objects.filter(pk=old.pk).update(
        first_seen=timezone.now() - timedelta(days=7)
    )
    assert pending_items(10, lookback_h=72) == []


# ── Retry queue: which rows the background pass is allowed to pick up ─────────
# The cross-worker claim is a Redis SET-NX and the test cache is a real,
# persistent Redis (db 15). Clear the claim namespace per test so a previous
# run can never make these assertions order-dependent.


@pytest.fixture(autouse=True)
def _news_ai_on(settings):
    """These tests exercise the News AI layer itself, so pin it ON with its
    provider — independent of .env (switched off there on 21 Oct 2026)."""
    settings.NEWS_AI_ENABLED = True
    settings.NEWS_AI_PROVIDER = "nvidia"


@pytest.fixture(autouse=True)
def _clear_news_ai_claims():
    from django.core.cache import cache

    def _clear():
        try:
            cache.delete_pattern("news-ai:claim*")
        except Exception:
            pass

    _clear()
    yield
    _clear()


def _brief(item, **kw):
    """Create a briefing row in a chosen state without calling the provider."""
    briefing, _ = NewsAIBriefing.objects.get_or_create(item=item)
    for field, value in kw.items():
        setattr(briefing, field, value)
    briefing.save()
    return briefing


@pytest.mark.django_db
def test_never_analysed_article_is_queued():
    item = _one("never analysed")
    assert NewsAIBriefing.objects.filter(item=item).exists() is False
    assert list(pending_items(10)) == [item]


@pytest.mark.django_db
def test_successful_article_is_not_repeatedly_queued():
    item = _one("already done")
    with _provider(MARKET_JSON):
        analyze_item(item)
    _brief(item, status=NewsAIBriefing.STATUS_COMPLETED,
           prompt_version=config.NEWS_AI_PROMPT_VERSION)
    assert list(pending_items(10)) == []


@pytest.mark.django_db
def test_retryable_failure_is_queued_while_attempts_remain():
    item = _one("retryable failure")
    with _unavailable("timeout"):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)
    assert b.status == NewsAIBriefing.STATUS_FAILED
    assert b.attempts < config.MAX_ATTEMPTS
    assert list(pending_items(10)) == [item]

    # and the queued row really does recover on the next pass
    with _provider(MARKET_JSON):
        assert analyse_pending()["completed"] == 1
    b.refresh_from_db()
    assert b.status == NewsAIBriefing.STATUS_COMPLETED


@pytest.mark.django_db
def test_exhausted_failure_is_not_queued_again():
    item = _one("exhausted failure")
    with _unavailable("timeout"):
        analyse_pending()
    b = NewsAIBriefing.objects.get(item=item)
    assert b.attempts == 1
    assert list(pending_items(10)) == [item], "first failure must still be retried"

    while b.attempts < config.MAX_ATTEMPTS:
        with _unavailable("timeout"):
            analyse_pending()
        b.refresh_from_db()

    assert b.status == NewsAIBriefing.STATUS_SKIPPED
    assert b.attempts == config.MAX_ATTEMPTS
    assert list(pending_items(10)) == [], "parked row must not be re-queued"

    # a permanently parked row never reaches the model again
    with _provider(MARKET_JSON) as gen:
        analyse_pending()
    gen.assert_not_called()
    b.refresh_from_db()
    assert b.attempts == config.MAX_ATTEMPTS


@pytest.mark.django_db
def test_prompt_version_reanalysis_is_queued_once():
    item = _one("stale prompt")
    with _provider(MARKET_JSON):
        analyze_item(item)
    b = NewsAIBriefing.objects.get(item=item)
    b.prompt_version = "news-ai-v0"
    b.save(update_fields=["prompt_version"])

    assert list(pending_items(10)) == [item], "stale prompt version must re-queue"

    with _provider(POLITICAL_JSON) as gen:
        assert analyse_pending()["completed"] == 1
    gen.assert_called_once()
    b.refresh_from_db()
    assert b.prompt_version == config.NEWS_AI_PROMPT_VERSION
    assert list(pending_items(10)) == [], "reanalysis must not repeat"


@pytest.mark.django_db
def test_queued_row_is_claimed_once_per_pass():
    """Two passes over the same queue must not double-analyse an article."""
    item = _one("claimed once")
    with _provider(MARKET_JSON) as gen:
        assert analyse_pending()["completed"] == 1
        # queue is now empty, so a second pass has nothing to claim
        assert analyse_pending()["completed"] == 0
    gen.assert_called_once()


@pytest.mark.django_db
def test_claim_blocks_a_second_worker_on_the_same_item():
    from marketdata.news_ai import service

    item = _one("two workers")
    assert service._claim(item) is True
    assert service._claim(item) is False, "second worker must lose the claim"


@pytest.mark.django_db
def test_provider_failure_still_does_not_break_news_ingestion():
    """Retry bookkeeping must not couple the AI layer to the news pipeline."""
    arts = [_art("ingest alpha"), _art("ingest beta", rel=False)]
    with _unavailable("provider_unavailable"):
        assert news_flow.persist_articles(arts) == 2
        first = analyse_pending()
    assert first["failed"] == 2
    assert news_flow.summarize()["stored_total"] == 2

    # the failures are retried on the next pass, still without breaking ingest
    with _unavailable("provider_unavailable"):
        second = analyse_pending()
    assert second["failed"] == 2
    assert news_flow.summarize()["stored_total"] == 2
    assert NewsAIBriefing.objects.filter(
        status=NewsAIBriefing.STATUS_FAILED
    ).count() == 2
