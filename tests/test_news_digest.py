"""Telugu market digest (marketdata/news_ai/digest.py): English digest from
NVIDIA, then field-by-field Telugu translation. NVIDIA + translator mocked."""
import datetime
import json
from unittest.mock import patch

import pytest
from django.core.cache import cache

from marketdata.news_ai import digest

D = datetime.date(2026, 10, 7)
EN = json.dumps({
    "headline": "RBI raised the repo rate by 25 bps; the market may fall",
    "bias": "BEARISH",
    "overall": "The RBI rate hike puts pressure on bank shares. FII selling continues.",
    "themes": [{"title": "RBI rate hike", "what": "Repo rate raised to 5.5%", "effect": "Pressure on bank shares", "direction": "BEARISH"}],
    "watch": ["FII flows"],
})
ADVICE = EN.replace("FII flows", "Buy CE on NIFTY")
TE = "RBI రెపో రేటు 25 బేసిస్ పాయింట్లు పెంచింది — మార్కెట్ పడే అవకాశం ఉంది"
ARTS = [{"title": f"Headline {i}", "is_market_relevant": True, "published_at": None, "source": "X",
         "sentiment": "BEARISH", "score": -2, "categories": ["RBI_POLICY"]} for i in range(5)]


@pytest.fixture(autouse=True)
def _env(db, settings):
    cache.clear()
    settings.NEWS_AI_ENABLED = True     # these tests describe the AI-on page; .env has it off since 21 Oct
    with patch.object(digest, "_articles", return_value=ARTS):
        yield


def _gen(*outputs):
    seq = iter(outputs)
    return patch.object(digest.provider, "generate", side_effect=lambda *a, **k: (next(seq), "nvidia", "nemotron"))


def _tr(value):
    return patch("marketdata.news_ai.service._translate", side_effect=lambda text, code, max_chars=None: value)


def test_digest_is_generated_once_in_telugu():
    with _gen(EN) as g, _tr(TE):
        row = digest.build(D, "POST_MARKET")
        again = digest.build(D, "POST_MARKET")
    assert row.status == again.status == "COMPLETED" and g.call_count == 1
    assert row.content["headline"] == TE and row.content["bias"] == "BEARISH"
    assert row.content["en"]["headline"].startswith("RBI raised") and row.content["english_fields"] == 0


def test_bad_translation_falls_back_to_english_per_field():
    bad = "RBI अपनायా Hälfte"                      # wrong script + foreign word
    with _gen(EN), _tr(bad):
        row = digest.build(D, "MIDDAY")
    assert row.status == "FAILED" and row.last_error == "translation_failed"   # mostly English → retry later


def test_trading_instructions_are_rejected():
    with _gen(ADVICE, ADVICE), _tr(TE):
        row = digest.build(D, "MIDDAY")
    assert row.status == "FAILED" and row.last_error == "trading_instruction"


def test_failed_forced_rebuild_keeps_the_good_digest():
    with _gen(EN), _tr(TE):
        digest.build(D, "POST_MARKET")
    with _gen(ADVICE, ADVICE), _tr(TE):
        row = digest.build(D, "POST_MARKET", force=True)
    row.refresh_from_db()
    assert row.status == "COMPLETED" and row.content["headline"] == TE


@pytest.mark.parametrize("hm,slot", [((8, 0), None), ((8, 50), "PRE_MARKET"), ((13, 0), "MIDDAY"), ((17, 0), "POST_MARKET")])
def test_due_slot(hm, slot):
    now = digest.IST.localize(datetime.datetime(2026, 10, 8, *hm))   # a Thursday
    due = digest.due_slot(now)
    assert (due[1] if due else None) == slot


def test_page_only_queues_never_generates(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("dg_u", password="x", is_staff=True))
    with patch.object(digest, "due_slot", return_value=(datetime.date(2026, 10, 8), "MIDDAY")), \
            patch("marketdata.tasks.generate_news_digest.delay") as delay, \
            patch.object(digest.provider, "generate") as gen:
        html = client.get("/marketdata/news/").content.decode()
    assert delay.called and not gen.called
    assert "తెలుగు మార్కెట్ సారాంశం" in html


def _done(lang, when, bias="BEARISH"):
    from marketdata.models import NewsDigest

    return NewsDigest.objects.create(date=D, slot=when, lang=lang, status="COMPLETED", article_count=40,
                                     completed_at=datetime.datetime(2026, 10, 7, 17, 0, tzinfo=datetime.timezone.utc),
                                     content={"headline": TE, "overall": TE, "bias": bias, "themes": [], "watch": [],
                                              "en": json.loads(EN)})


def test_reader_language_falls_back_to_telugu_while_preparing():
    from marketdata.views import _news_digest

    _done("te", "POST_MARKET")
    with patch.object(digest, "ensure_due") as due, \
            patch("marketdata.tasks.generate_news_digest.delay") as delay:
        dg = _news_digest("ta")
    assert dg["lang"] == "te" and "being prepared" in dg["note"]
    assert {c.args[0] for c in due.call_args_list} == {"te", "ta"}
    delay.assert_called_once_with("ta", D.isoformat(), "POST_MARKET")   # same digest, in Tamil
    assert dg["en"]["headline"].startswith("RBI raised")                # English toggle available


def test_english_reader_gets_telugu_with_english_toggle():
    from marketdata.views import _news_digest

    _done("te", "POST_MARKET")
    with patch.object(digest, "ensure_due"):
        dg = _news_digest("en")
    assert dg["lang"] == "te" and dg["title"] == digest.LABELS["te"]["title"] and dg["en_bias"] == "Bearish"


@pytest.mark.parametrize("text,ok", [
    ("RBI ரீபோ வீதத்தை 25 bps அதிகரித்தது", True),
    ("பிப்ரவரி 2023 மாதத்த以来 முதல் உயர்வு", False),      # CJK leaked in
    ("RBI ரீபோ Hälfte வீதம்", False),                    # accented Latin
])
def test_clean_local_rejects_foreign_scripts(text, ok):
    assert digest._clean_local(text, "ta") is ok


def test_stale_summary_is_hidden_when_news_ai_is_off(settings):
    """21 Oct 2026: NVIDIA removed → news AI off → 20 Oct's summary would sit on
    the page for days; nothing replaces it. Hidden instead (also no endless
    'being prepared')."""
    import datetime as dt
    from types import SimpleNamespace
    from unittest.mock import patch as _p

    from django.utils import timezone

    from marketdata import views

    old = SimpleNamespace(completed_at=timezone.now() - dt.timedelta(hours=33), content={"bias": "BEARISH"},
                          slot="pre_market", date=dt.date(2026, 10, 20), article_count=40, model_name="m")
    settings.NEWS_AI_ENABLED = False
    with _p("marketdata.news_ai.digest.ensure_due"), _p("marketdata.news_ai.digest.latest", return_value=old):
        assert views._news_digest("en") is None
    with _p("marketdata.news_ai.digest.ensure_due"), _p("marketdata.news_ai.digest.latest", return_value=None):
        assert views._news_digest("en") is None
    settings.NEWS_AI_ENABLED = True                     # AI on: still shown, labelled stale
    with _p("marketdata.news_ai.digest.ensure_due"), _p("marketdata.news_ai.digest.latest", return_value=old):
        assert views._news_digest("en")["stale"] is True
