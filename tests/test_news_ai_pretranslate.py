"""
Translate-on-arrival + translated site-wide alert.

  * a market-relevant story is queued for translation as soon as its AI
    briefing completes; a non-relevant one is not (unless forced),
  * stored translations are never regenerated,
  * localize_summary stores summary + "why it matters", and rejects
    wrong-script / looping output,
  * the alert endpoint carries the stored Telugu summary for a Telugu reader
    and queues a translation (once) when it is missing.

No network: the provider and the Celery dispatch are patched.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import Client

from marketdata.models import NewsAIBriefing
from marketdata.news_ai import service
from tests.test_news_ai_intelligence import _brief, _one


@pytest.fixture(autouse=True)
def _news_ai_on(settings):
    """Pin News AI ON for the layer under test, independent of .env
    (switched off there on 21 Oct 2026 when NVIDIA was removed)."""
    settings.NEWS_AI_ENABLED = True
    settings.NEWS_AI_PROVIDER = "nvidia"

TE_SUMMARY = "భారత మార్కెట్లు ఈ రోజు పడిపోయాయి ఎందుకంటే బాండ్ రాబడులు పెరిగాయి"
TE_WHY = "వడ్డీ రేట్లు పెరిగితే షేర్ల విలువలు తగ్గుతాయి"


def _done(item, relevance="HIGH", **kw):
    return _brief(
        item,
        status=NewsAIBriefing.STATUS_COMPLETED,
        summary_en="Indian markets fell as bond yields rose.",
        why_it_matters="Higher rates weigh on equity valuations.",
        market_relevance=relevance,
        **kw,
    )


@pytest.fixture
def dispatched():
    # Background pre-translation has its own task (own rate bucket) since
    # 2026-10-08 so it never queues ahead of a reader's language switch.
    with patch("marketdata.tasks.pretranslate_news_ai.delay") as d:
        yield d


@pytest.mark.django_db
def test_relevant_story_is_translated_on_arrival(dispatched, settings):
    settings.NEWS_AI_PRETRANSLATE_LANGS = ["te"]
    b = _done(_one("Bond yields jump"), relevance="HIGH")
    assert service.pretranslate(b.item) == 1
    dispatched.assert_called_once_with(b.pk, "te")


@pytest.mark.django_db
def test_irrelevant_story_is_not_translated_unless_forced(dispatched, settings):
    settings.NEWS_AI_PRETRANSLATE_LANGS = ["te"]
    item = _one("Local football final")
    item.is_market_relevant = False
    item.save()
    _done(item, relevance="NONE")
    assert service.pretranslate(item) == 0
    assert service.pretranslate(item, force=True) == 1


@pytest.mark.django_db
def test_stored_translation_is_not_regenerated(dispatched, settings):
    settings.NEWS_AI_PRETRANSLATE_LANGS = ["te"]
    b = _done(_one("Already translated"), localized={"te": TE_SUMMARY, "te:why": TE_WHY})
    assert service.pretranslate(b.item) == 0
    dispatched.assert_not_called()


@pytest.mark.django_db
def test_pretranslate_can_be_switched_off(dispatched, settings):
    settings.NEWS_AI_PRETRANSLATE_LANGS = []
    b = _done(_one("Switched off"))
    assert service.pretranslate(b.item) == 0


@pytest.mark.django_db
def test_localize_stores_summary_and_why():
    b = _done(_one("Translate both parts"))
    replies = iter([(TE_SUMMARY, "nvidia", "m"), (TE_WHY, "nvidia", "m")])
    with patch("marketdata.news_ai.service.generate", side_effect=lambda *a, **k: next(replies)):
        assert service.localize_summary(b.pk, "te") is True
    b.refresh_from_db()
    assert b.localized["te"] == TE_SUMMARY
    assert b.localized["te:why"] == TE_WHY
    payload = service._ui_payload(b, "te")
    assert payload["summary"] == TE_SUMMARY and payload["why_it_matters"] == TE_WHY
    assert payload["is_localized"] and not payload["translating"]


@pytest.mark.django_db
def test_localize_rejects_mixed_script_and_loops():
    b = _done(_one("Bad model output"))
    bad = ["తెలుగు मत మిశ్రమం", "అడ్డంగా అడ్డంగా అడ్డంగా అడ్డంగా అడ్డంగా అడ్డంగా"]
    replies = iter([(t, "nvidia", "m") for t in bad * 3])
    with patch("marketdata.news_ai.service.generate", side_effect=lambda *a, **k: next(replies)):
        assert service.localize_summary(b.pk, "te") is False
    b.refresh_from_db()
    assert "te" not in (b.localized or {})


@pytest.mark.django_db
def test_permanent_failure_is_parked_after_max_failures():
    """A story the provider cannot translate must stop being re-queued."""
    from marketdata.news_ai import config

    b = _done(_one("Untranslatable"))
    bad = "అడ్డంగా " * 8
    for _ in range(config.LOCALIZE_MAX_FAILURES):
        replies = iter([(bad, "nvidia", "m")] * 6)
        with patch("marketdata.news_ai.service.generate", side_effect=lambda *a, **k: next(replies)):
            assert service.localize_summary(b.pk, "te") is False

    b.refresh_from_db()
    assert b.localized[service._fail_key("te")]["n"] == config.LOCALIZE_MAX_FAILURES
    # Parked: the sweep no longer sees it as missing work.
    assert service.needs_localization(b, "te") is False


@pytest.mark.django_db
def test_failure_cooldown_expires_so_the_sweep_retries():
    """After the cooldown the pair is retried again (never permanently lost)."""
    import datetime

    from django.utils import timezone

    from marketdata.news_ai import config

    b = _done(_one("Cooldown expiry"))
    stale = (timezone.now() - datetime.timedelta(
        minutes=config.LOCALIZE_RETRY_COOLDOWN_MIN + 10)).isoformat()
    b.localized = {service._fail_key("te"): {"n": config.LOCALIZE_MAX_FAILURES, "at": stale}}
    b.save(update_fields=["localized"])
    b.refresh_from_db()
    assert service.needs_localization(b, "te") is True


@pytest.mark.django_db
def test_pair_is_given_up_after_hard_failure_cap():
    """Past the give-up cap the cooldown no longer re-opens the pair."""
    import datetime

    from django.utils import timezone

    from marketdata.news_ai import config

    b = _done(_one("Given up"))
    stale = (timezone.now() - datetime.timedelta(
        minutes=config.LOCALIZE_RETRY_COOLDOWN_MIN + 10)).isoformat()
    b.localized = {service._fail_key("te"): {"n": config.LOCALIZE_GIVE_UP_FAILURES, "at": stale}}
    b.save(update_fields=["localized"])
    b.refresh_from_db()
    assert service.needs_localization(b, "te") is False


@pytest.mark.django_db
def test_successful_translation_clears_the_failure_counter():
    from marketdata.news_ai import config

    b = _done(_one("Recovers"))
    b.localized = {service._fail_key("te"): {"n": 2, "at": "2026-01-01T00:00:00+00:00"}}
    b.save(update_fields=["localized"])
    replies = iter([(TE_SUMMARY, "nvidia", "m"), (TE_WHY, "nvidia", "m")])
    with patch("marketdata.news_ai.service.generate", side_effect=lambda *a, **k: next(replies)):
        assert service.localize_summary(b.pk, "te") is True
    b.refresh_from_db()
    assert b.localized["te"] == TE_SUMMARY
    assert service._fail_key("te") not in b.localized


def _alert_bundle(item):
    from django.utils import timezone

    return {
        "articles": [{
            "key": item.key, "title": item.title, "url": "https://x", "source": "ET",
            "sentiment": "BEARISH", "is_high_impact": True, "score": -5, "impact": 70,
            "published_at": timezone.now(),
        }]
    }


@pytest.mark.django_db
def test_alert_carries_stored_telugu_for_telugu_reader(dispatched):
    from marketdata.news_engine import CACHE_KEY_BUNDLE

    b = _done(_one("Alert story translated"), localized={"te": TE_SUMMARY})
    c = Client()
    session = c.session
    session["language"] = "te"
    session.save()
    with patch("django.core.cache.cache.get", side_effect=lambda k, *a, **kw: _alert_bundle(b.item) if k == CACHE_KEY_BUNDLE else None):
        alert = c.get("/marketdata/news/ai/latest-alert/").json()["alert"]
    assert alert["summary_local"] == TE_SUMMARY and alert["lang"] == "te"


@pytest.fixture
def reader_dispatched():
    with patch("marketdata.tasks.localize_news_ai.delay") as d:
        yield d


@pytest.mark.django_db
def test_alert_queues_missing_translation_and_english_reader_unaffected(reader_dispatched):
    dispatched = reader_dispatched   # a reader polling the alert → fast reader task
    from django.core.cache import cache
    from marketdata.news_engine import CACHE_KEY_BUNDLE

    b = _done(_one("Alert story not yet translated"))
    cache.delete(f"news_ai:alert_tx:{b.pk}:te")
    real_get = cache.get

    def fake_get(k, *a, **kw):
        return _alert_bundle(b.item) if k == CACHE_KEY_BUNDLE else real_get(k, *a, **kw)

    en = Client()
    with patch.object(cache, "get", side_effect=fake_get):
        alert = en.get("/marketdata/news/ai/latest-alert/").json()["alert"]
    assert "summary_local" not in alert
    dispatched.assert_not_called()

    te = Client()
    s = te.session
    s["language"] = "te"
    s.save()
    with patch.object(cache, "get", side_effect=fake_get):
        a1 = te.get("/marketdata/news/ai/latest-alert/").json()["alert"]
        te.get("/marketdata/news/ai/latest-alert/")   # second poll: no second dispatch
    assert "summary_local" not in a1
    dispatched.assert_called_once_with(b.pk, "te")
    cache.delete(f"news_ai:alert_tx:{b.pk}:te")


@pytest.mark.django_db
def test_sweep_queues_only_missing_relevant_recent(dispatched, settings):
    settings.NEWS_AI_PRETRANSLATE_LANGS = ["te"]
    missing = _done(_one("Sweep missing"))
    _done(_one("Sweep done"), localized={"te": TE_SUMMARY, "te:why": TE_WHY})
    other = _one("Sweep not relevant")
    other.is_market_relevant = False
    other.save()
    _done(other, relevance="LOW")
    assert service.pretranslate_sweep() == 1
    dispatched.assert_called_once_with(missing.pk, "te")


def test_rate_limit_backs_off_before_retry():
    from marketdata.news_ai.provider import NewsAIUnavailable

    calls = iter([NewsAIUnavailable("rate_limit"), (TE_SUMMARY, "nvidia", "m")])

    def gen(*a, **k):
        r = next(calls)
        if isinstance(r, Exception):
            raise r
        return r

    with patch("marketdata.news_ai.service.generate", side_effect=gen), \
            patch("time.sleep") as slept:
        assert service._translate("Markets fell.", "te") == TE_SUMMARY
    slept.assert_called_once_with(8)


def test_timed_out_provider_is_not_retried_within_the_task():
    """Three ~90 s timeouts overran the 150 s hard limit and got the worker killed."""
    from marketdata.news_ai.provider import NewsAIUnavailable

    with patch("marketdata.news_ai.service.generate", side_effect=NewsAIUnavailable("timeout")) as gen:
        assert service._translate("Markets fell.", "te") == ""
    assert gen.call_count == 1


def test_stray_sibling_script_letters_are_repaired():
    """16 Oct: Bengali প inside Telugu "పরికరిస్తోంది" failed the whole translation."""
    bad = "బొన్ఫిగ్లీోలి ట్రాన్స్‌మిషన్స్ ₹2,534 కోట్లు సేకరించడానికి পరికరిస్తోంది, ఇది ప్రోమోటర్ వాటాను తగ్గిస్తుంది."
    fixed = service._repair_script(bad, "te")
    assert "పరికరిస్తోంది" in fixed and service._script_ok(fixed, "te")
    with patch("marketdata.news_ai.service.generate", return_value=(bad, "nvidia", "m")):
        assert service._translate("Bonfiglioli plans to raise Rs 2,534 crore.", "te") == fixed


def test_mostly_wrong_script_is_not_repaired():
    bengali = "বাজার আজ নিচে খুলতে পারে কারণ বিশ্ব বাজার দুর্বল"
    assert service._repair_script(bengali, "te") == bengali and not service._script_ok(bengali, "te")
