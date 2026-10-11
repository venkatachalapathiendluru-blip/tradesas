"""All-news simple bullets (marketdata/news_ai/bullets.py)."""
from unittest.mock import patch

import pytest
from django.utils import timezone

from marketdata.news_ai import bullets


def _art(key, title, cats, sentiment="BEARISH"):
    return {"key": key, "title": title, "categories": cats, "sentiment": sentiment, "source": "ET",
            "is_market_relevant": True, "published_at": timezone.now(), "url": "https://x/" + key}


ARTS = [_art("a", "RBI hikes repo", ["RBI_POLICY"]), _art("b", "Fed minutes hawkish", ["FED_POLICY"]),
        _art("c", "Senco Q2 revenue up", ["EARNINGS"], "NEUTRAL")]


def _attach(articles, lang):
    ai = {"a": {"status": "COMPLETED", "is_localized": True, "summary": "RBI రెపో రేటు 25 బేసిస్ పాయింట్లు పెంచింది. ఇంకా వివరాలు."},
          "b": {"status": "COMPLETED", "is_localized": False, "summary": "Fed signals another hike."},
          "c": {"status": "COMPLETED", "is_localized": True, "summary": "సెంకో రెవెన్యూ trésor పెరిగింది."}}
    for a in articles:
        a["ai"] = ai[a["key"]]
    return articles


@pytest.mark.django_db
def test_bullets_are_built_from_stored_summaries_without_the_model():
    with patch("marketdata.news_engine.get_news_intelligence", return_value={"articles": [dict(a) for a in ARTS]}), \
            patch("marketdata.news_ai.service.attach_briefings", side_effect=_attach), \
            patch("marketdata.news_ai.service.queue_localizations") as queue, \
            patch("marketdata.news_ai.provider.generate") as model:
        d = bullets.build("te")
    assert not model.called
    items = {i["text"]: i for g in d["groups"] for i in g["items"]}
    assert "RBI రెపో రేటు 25 బేసిస్ పాయింట్లు పెంచింది." in items          # first sentence, Telugu
    assert "Fed minutes hawkish" in items and not items["Fed minutes hawkish"]["translated"]   # queued
    assert "Senco Q2 revenue up" in items                                     # foreign word → English headline
    assert d["count"] == 3 and d["bear"] == 2 and "అనువాదం" in d["pending_note"]
    assert queue.called


def test_translator_rejects_foreign_words():
    from marketdata.news_ai import service

    outs = iter(["వాల్ స్ట్రీట్ trésorరీ రెండimientos", "సమーストోర్", "వాల్ స్ట్రీట్ తక్కువగా ముగిసింది"])
    with patch.object(service, "generate", side_effect=lambda *a, **k: (next(outs), "nvidia", "m")):
        assert service._translate("Wall Street ended lower", "te") == "వాల్ స్ట్రీట్ తక్కువగా ముగిసింది"


@pytest.mark.django_db
def test_bullets_endpoint_renders(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("nb_u", password="x"))
    with patch("marketdata.news_ai.bullets.build", return_value={
            "lang": "te", "ui": bullets.UI["te"], "groups": [{"key": "RBI_POLICY", "label": "RBI & వడ్డీ రేట్లు",
            "items": [{"dir": "BEARISH", "text": "RBI రేటు పెంచింది", "translated": True, "source": "ET", "time": "", "url": ""}]}],
            "count": 1, "bull": 0, "bear": 1, "pending_note": ""}):
        html = client.get("/marketdata/news/bullets/?lang=te").content.decode()
    assert "RBI రేటు పెంచింది" in html and "RBI &amp; వడ్డీ రేట్లు" in html and 'lang="te"' in html
