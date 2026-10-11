"""Claude reads the news — queue, submit contract and precedence
(marketdata/news_verdict.py, manage.py news_review)."""
import json

import pytest
from django.core.management import call_command
from django.utils import timezone

pytestmark = pytest.mark.django_db


def _item(title="Missile strike on Riyadh airport", url="https://x.test/a", **kw):
    from marketdata.models import NewsFlowItem
    from marketdata.news_flow import article_key

    a = {"title": title, "url": url}
    base = dict(key=article_key(a), title=title, source="Test", url=url, published_at=timezone.now(),
                sentiment="NEUTRAL", score=0.0, impact=20, is_market_relevant=True, excerpt="")
    base.update(kw)
    return NewsFlowItem.objects.create(**base)


def _good(item_id, **kw):
    v = {"id": item_id, "sentiment": "BEARISH", "score": -3.0, "impact": 70, "confidence": "HIGH",
         "horizon": "NEXT_OPEN", "indices": ["NIFTY", "XX"], "sectors": ["Oil & Gas"],
         "option_note": "PE-supportive at the open", "reason": "Gulf escalation"}
    v.update(kw)
    return v


def test_enqueue_creates_pending_with_code_snapshot_once():
    from marketdata import news_verdict as nv
    from marketdata.models import NewsVerdict

    it = _item(sentiment="BULLISH", score=1.5, impact=33)
    assert nv.enqueue()["created"] == 1
    assert nv.enqueue()["created"] == 0
    v = NewsVerdict.objects.get(item=it)
    assert v.status == "PENDING" and v.code_sentiment == "BULLISH" and v.code_score == 1.5 and v.code_impact == 33
    assert nv.stats()["waiting"] == 1


def test_submit_saves_and_overlay_prefers_claude():
    from marketdata import news_verdict as nv
    from marketdata.models import NewsVerdict

    it = _item()
    nv.enqueue()
    res = nv.submit({"verdicts": [_good(it.id)]}, model_name="claude-test")
    assert res["done"] == 1
    v = NewsVerdict.objects.get(item=it)
    assert v.status == "CLAUDE_DONE" and v.score == -3.0 and v.indices == ["NIFTY"] and v.model_name == "claude-test"
    art = {"title": it.title, "url": it.url, "sentiment": "NEUTRAL", "score": 0.0, "impact": 20,
           "is_market_relevant": True}
    out = nv.overlay([art])[0]
    assert out["verdict_source"] == "claude" and out["sentiment"] == "BEARISH" and out["impact"] == 70
    assert out["code_sentiment"] == "NEUTRAL" and art["sentiment"] == "NEUTRAL"      # bundle copy untouched
    assert nv.stats()["done"] == 1 and nv.stats()["waiting"] == 0


def test_overlay_falls_back_to_code_until_read():
    from marketdata import news_verdict as nv

    it = _item()
    nv.enqueue()
    out = nv.overlay([{"title": it.title, "url": it.url, "sentiment": "BULLISH", "score": 2.0, "impact": 40}])[0]
    assert out["verdict_source"] == "code" and out["claude_status"] == "PENDING" and out["sentiment"] == "BULLISH"


@pytest.mark.parametrize("bad, msg", [
    ({"sentiment": "UP"}, "sentiment"),
    ({"score": 9}, "outside"),
    ({"impact": 140}, "outside"),
    ({"sentiment": "BULLISH", "score": -1}, "positive"),
    ({"sentiment": "NEUTRAL", "score": 0.8}, "within"),
    ({"horizon": "FOREVER"}, "horizon"),
])
def test_submit_rejects_bad_rows_and_saves_nothing(bad, msg):
    from marketdata import news_verdict as nv
    from marketdata.models import NewsVerdict

    a, b = _item(url="https://x.test/1"), _item(title="Second", url="https://x.test/2")
    nv.enqueue()
    with pytest.raises(nv.VerdictError, match=msg):
        nv.submit([_good(a.id), _good(b.id, **bad)])
    assert NewsVerdict.objects.filter(status="CLAUDE_DONE").count() == 0       # all-or-nothing


def test_submit_rejects_unknown_and_duplicate_ids():
    from marketdata import news_verdict as nv

    it = _item()
    nv.enqueue()
    with pytest.raises(nv.VerdictError, match="unknown"):
        nv.submit([_good(999999)])
    with pytest.raises(nv.VerdictError, match="twice"):
        nv.submit([_good(it.id), _good(it.id)])


def test_skip_marks_story_not_market():
    from marketdata import news_verdict as nv
    from marketdata.models import NewsVerdict

    it = _item(title="Local cricket result")
    nv.enqueue()
    assert nv.submit([{"id": it.id, "skip": True, "reason": "sport"}])["skipped"] == 1
    out = nv.overlay([{"title": it.title, "url": it.url, "sentiment": "BULLISH", "score": 2.0}])[0]
    assert NewsVerdict.objects.get(item=it).status == "SKIPPED" and out["is_market_relevant"] is False


def test_changed_story_goes_stale_and_back_in_the_queue():
    from marketdata import news_verdict as nv

    it = _item()
    nv.enqueue()
    nv.submit([_good(it.id)])
    it.excerpt = "Updated: airport hit again"
    it.save()
    assert nv.enqueue()["stale"] == 1
    assert [p["id"] for p in nv.pending()] == [it.id]


def test_since_close_uses_claude_read():
    from marketdata import news_verdict as nv

    it = _item(excerpt="")
    nv.enqueue()
    nv.submit([_good(it.id, score=-4.0, impact=85)])
    it.refresh_from_db()
    rescored = {"title": it.title, "sentiment": "NEUTRAL", "score": 0.0, "impact": 10, "is_market_relevant": False}
    out = nv.effective_for_item(it, rescored)
    assert out["sentiment"] == "BEARISH" and out["score"] == -4.0 and out["is_market_relevant"] is True


def test_cli_pending_and_submit_roundtrip(tmp_path, capsys):
    it = _item()
    call_command("news_review", "pending", "--limit", "5")
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 1 and data["stories"][0]["id"] == it.id and data["stories"][0]["code"]["impact"] == 20
    f = tmp_path / "v.json"
    f.write_text(json.dumps({"verdicts": [_good(it.id)]}))
    call_command("news_review", "submit", str(f), "--model", "claude-test")
    assert "Saved 1 read" in capsys.readouterr().out
    from django.core.management.base import CommandError

    f.write_text("{not json")
    with pytest.raises(CommandError, match="not valid JSON"):
        call_command("news_review", "submit", str(f))
