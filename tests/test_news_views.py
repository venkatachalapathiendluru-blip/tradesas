"""Phase 2 endpoint/view contract tests for the News surface.

These pin the CURRENT endpoint contracts: which endpoints require auth, which
write, what they return on failure, and that no raw exception text ever reaches
a client.
"""

from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from marketdata import news_engine


def make_article(**overrides):
    art = {
        "title": "Nifty slips as crude spikes",
        "url": "https://example.test/x/1",
        "source": "Test Feed",
        "summary": "Crude up, Nifty down.",
        "published_at": timezone.now() - timedelta(minutes=30),
        "sentiment": "BEARISH",
        "score": -3.0,
        "reason": "bearish keywords",
        "categories": {"CRUDE_OIL"},
        "sectors": {"OIL_GAS"},
        "is_market_relevant": True,
        "relevance": 80,
        "weight": 1.0,
    }
    art.update(overrides)
    art["impact"] = news_engine._impact_article(art)
    art["is_high_impact"] = art["impact"] >= news_engine.IMPACT_HIGH_THRESHOLD
    return art


@pytest.fixture
def user(db):
    return User.objects.create_user("news_tester", password="pw12345!")


@pytest.fixture
def auth_client(user):
    c = Client()
    c.force_login(user)
    return c


# ── Filter + sort + dom_key helpers ──────────────────────────────────────────


def test_filter_by_sentiment():
    from marketdata.views import _news_filter_articles

    arts = [make_article(sentiment="BULLISH"), make_article(sentiment="BEARISH")]
    out = _news_filter_articles(arts, "BULLISH", "", "", impact_filter=False)
    assert [a["sentiment"] for a in out] == ["BULLISH"]


def test_filter_ignores_unknown_sentiment_value():
    from marketdata.views import _news_filter_articles

    arts = [make_article(sentiment="BULLISH"), make_article(sentiment="BEARISH")]
    out = _news_filter_articles(arts, "SIDEWAYS", "", "", impact_filter=False)
    assert len(out) == 2


def test_filter_by_category():
    from marketdata.views import _news_filter_articles

    arts = [
        make_article(categories={"FED_POLICY"}),
        make_article(categories={"CRUDE_OIL"}),
    ]
    out = _news_filter_articles(arts, "", "FED_POLICY", "", impact_filter=False)
    assert len(out) == 1
    assert out[0]["categories"] == {"FED_POLICY"}


def test_filter_by_keyword_matches_title_and_summary():
    from marketdata.views import _news_filter_articles

    arts = [
        make_article(title="Crude spikes", summary="Oil jumps"),
        make_article(title="Sensex rises", summary="Index gains"),
    ]
    assert len(_news_filter_articles(arts, "", "", "crude", False)) == 1
    assert len(_news_filter_articles(arts, "", "", "jumps", False)) == 1
    assert len(_news_filter_articles(arts, "", "", "nothinghere", False)) == 0


def test_impact_filter_requires_both_flags():
    from marketdata.views import _news_filter_articles

    high = make_article(is_market_relevant=True)
    high["impact"] = 90
    high["is_high_impact"] = True
    low = make_article(is_market_relevant=True)
    low["impact"] = 5
    low["is_high_impact"] = False
    out = _news_filter_articles([high, low], "", "", "", impact_filter=True)
    assert [a["impact"] for a in out] == [90]


def test_sort_by_impact_puts_highest_first():
    from marketdata.views import _news_sort_articles

    a = make_article()
    a["impact"] = 10
    a["is_high_impact"] = False
    b = make_article(url="https://example.test/x/2")
    b["impact"] = 95
    b["is_high_impact"] = True
    out = _news_sort_articles([a, b], "impact")
    assert [x["impact"] for x in out] == [95, 10]


def test_dom_keys_are_stable_for_same_url():
    from marketdata.views import _news_dom_keys

    a = _news_dom_keys([make_article(url="https://example.test/x/1")])[0]
    b = _news_dom_keys([make_article(url="https://example.test/x/1", title="different")])[0]
    assert a["dom_key"] == b["dom_key"]


def test_dom_keys_differ_for_different_articles():
    from marketdata.views import _news_dom_keys

    rows = _news_dom_keys(
        [make_article(url="https://example.test/x/1"), make_article(url="https://example.test/x/2")]
    )
    assert rows[0]["dom_key"] != rows[1]["dom_key"]


def test_dom_key_ignores_url_fragment():
    from marketdata.views import _news_dom_keys

    a = _news_dom_keys([make_article(url="https://example.test/x/1#top")])[0]
    b = _news_dom_keys([make_article(url="https://example.test/x/1")])[0]
    assert a["dom_key"] == b["dom_key"]


def test_dom_key_falls_back_to_title_when_url_missing():
    from marketdata.views import _news_dom_keys

    rows = _news_dom_keys(
        [
            make_article(url="", title="Same Title"),
            make_article(url="", title="Same Title"),
            make_article(url="", title="Other Title"),
        ]
    )
    assert rows[0]["dom_key"] == rows[1]["dom_key"]
    assert rows[0]["dom_key"] != rows[2]["dom_key"]


# ── Auth contracts on the News endpoints ─────────────────────────────────────


def test_news_api_requires_login():
    c = Client()
    resp = c.get(reverse("news_api"))
    assert resp.status_code in (302, 401, 403)


def test_news_page_is_publicly_reachable_currently():
    """CURRENT behaviour, pinned deliberately — not an endorsement.

    `news_page` and `news_board_ajax` carry no auth decorator, while
    `news_api`/`update_news` are `@login_required` and sibling app pages use
    `@preview_for_non_pro`. Changing this is a product decision about whether
    the news board is a public surface, so it is NOT changed here. See the
    completion report, "Product decisions still blocked".
    """
    c = Client()
    assert c.get(reverse("news_page")).status_code == 200
    assert c.get(reverse("news_board_ajax")).status_code in (200, 503)


def test_news_board_ajax_requires_get_method():
    c = Client()
    assert c.post(reverse("news_board_ajax")).status_code == 405


def test_shadow_v2_api_requires_login():
    c = Client()
    resp = c.get(reverse("news_analysis_v2_api"))
    assert resp.status_code in (302, 401, 403)


def test_update_news_requires_login():
    c = Client()
    resp = c.post(reverse("update_news"))
    assert resp.status_code in (302, 401, 403)


def test_update_news_rejects_get(auth_client):
    assert auth_client.get(reverse("update_news")).status_code == 405


def test_update_news_is_post_and_writes_only_when_asked(auth_client, monkeypatch):
    calls = {"force": None, "saved": 0}

    def fake_intel(force=False):
        calls["force"] = force
        return {"articles": [make_article()]}

    def fake_save(articles):
        calls["saved"] += 1

    monkeypatch.setattr(news_engine, "get_news_intelligence", fake_intel)
    monkeypatch.setattr(news_engine, "save_articles_to_db", fake_save)
    resp = auth_client.post(reverse("update_news"))
    assert resp.status_code == 302
    assert calls["force"] is True
    assert calls["saved"] == 1


# ── Exception disclosure ─────────────────────────────────────────────────────


def test_news_board_ajax_does_not_leak_exception_text(auth_client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("SECRET-INTERNAL-PATH /etc/private/key.pem")

    monkeypatch.setattr(news_engine, "get_news_intelligence", boom)
    resp = auth_client.get(reverse("news_board_ajax"))
    assert resp.status_code == 503
    body = resp.content.decode()
    assert "SECRET-INTERNAL-PATH" not in body
    assert "key.pem" not in body


def test_news_api_does_not_leak_exception_text(auth_client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("SECRET provider token abc123")

    monkeypatch.setattr(news_engine, "get_news_intelligence", boom)
    resp = auth_client.get(reverse("news_api"))
    assert resp.status_code == 503
    body = resp.content.decode()
    assert "SECRET" not in body
    assert "abc123" not in body


# ── Board AJAX payload contract ──────────────────────────────────────────────


def test_news_board_ajax_returns_separate_denominators(auth_client, monkeypatch):
    import marketdata.news_engine as ne

    arts = [make_article(), make_article(url="https://example.test/x/2")]
    arts[0]["is_high_impact"] = True
    arts[1]["is_high_impact"] = False
    bundle = {
        "articles": arts,
        "sentiment": {
            "score": 45, "label": "NEUTRAL", "bull_count": 0,
            "bear_count": 2, "neutral_count": 0, "market_relevant_total": 2,
        },
        "high_impact_alert": None,
        "last_updated": "29 Sep 10:00 IST",
        "news_sentiment_score": 45,
        "state": "NEWS AVAILABLE",
        "source_health": {
            "sources_total": 10, "sources_ok": 10, "sources_failed": 0,
            "version": news_engine.NEWS_STATE_VERSION,
        },
        "version": news_engine.NEWS_STATE_VERSION,
    }
    monkeypatch.setattr(news_engine, "get_news_intelligence", lambda force=False: bundle)
    monkeypatch.setattr(
        news_engine, "classify_news_state", lambda *a, **k: "NEWS AVAILABLE"
    )
    monkeypatch.setattr(news_engine, "get_source_health", lambda: bundle["source_health"])
    monkeypatch.setattr(
        news_engine, "compute_option_verdict", lambda *a, **k: {"option": "WAIT"}
    )

    resp = auth_client.get(reverse("news_board_ajax"))
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["market_total"] == 2
    assert data["high_impact_total"] == 1
    assert data["all_total"] == 2
    assert data["state"] == "NEWS AVAILABLE"
    assert data["state_version"] == news_engine.NEWS_STATE_VERSION


def test_news_board_ajax_rejects_bad_sort_mode(auth_client, monkeypatch):
    import marketdata.news_engine as ne

    bundle = {
        "articles": [],
        "sentiment": {"score": 50, "label": "NEUTRAL", "bull_count": 0,
                      "bear_count": 0, "neutral_count": 0, "market_relevant_total": 0},
        "high_impact_alert": None,
        "last_updated": "—",
        "news_sentiment_score": 50,
    }
    monkeypatch.setattr(
        news_engine, "get_news_intelligence", lambda force=False: bundle
    )
    monkeypatch.setattr(
        news_engine,
        "get_source_health",
        lambda: {"sources_total": 0, "sources_ok": 0, "sources_failed": 0,
                 "rows": [], "version": "v"},
    )
    monkeypatch.setattr(
        news_engine, "compute_option_verdict", lambda *a, **k: {"option": "WAIT"}
    )
    resp = auth_client.get(reverse("news_board_ajax"), {"sort": "DROP TABLE"})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_news_board_ajax_clamps_out_of_range_page(auth_client, monkeypatch):
    bundle = {
        "articles": [],
        "sentiment": {"score": 50, "label": "NEUTRAL", "bull_count": 0,
                      "bear_count": 0, "neutral_count": 0, "market_relevant_total": 0},
        "high_impact_alert": None,
        "last_updated": "—",
        "news_sentiment_score": 50,
    }
    monkeypatch.setattr(news_engine, "get_news_intelligence", lambda force=False: bundle)
    monkeypatch.setattr(
        news_engine,
        "get_source_health",
        lambda: {"sources_total": 0, "sources_ok": 0, "sources_failed": 0,
                 "rows": [], "version": "v"},
    )
    monkeypatch.setattr(
        news_engine, "compute_option_verdict", lambda *a, **k: {"option": "WAIT"}
    )
    resp = auth_client.get(reverse("news_board_ajax"), {"page": "99999"})
    assert resp.status_code == 200


# ── Shadow v2 API: GET must not write ────────────────────────────────────────


def test_shadow_v2_get_does_not_ingest(auth_client, monkeypatch):
    import marketdata.news_analysis.api as api
    import marketdata.news_analysis.ingestion as ingestion

    called = {"ingest": False, "force": False}

    def fake_ingest(_bundle):
        called["ingest"] = True
        return {"articles_accepted": 0, "shadow_failures": 0, "articles_deduplicated": 0}

    def fake_intel(force=False):
        called["force"] = force
        return {"articles": [], "sentiment": {}}

    monkeypatch.setattr(ingestion, "ingest_news_bundle", fake_ingest)
    monkeypatch.setattr(news_engine, "get_news_intelligence", fake_intel)

    resp = auth_client.get(reverse("news_analysis_v2_api"))
    assert resp.status_code == 200
    assert called["ingest"] is False
    assert called["force"] is False
    assert resp.json()["read_only"] is True


def test_shadow_v2_explicit_refresh_does_ingest(auth_client, monkeypatch):
    import marketdata.news_analysis.ingestion as ingestion

    called = {"ingest": False, "force": False}

    def fake_ingest(_bundle):
        called["ingest"] = True
        return {"articles_accepted": 3, "shadow_failures": 0, "articles_deduplicated": 1}

    def fake_intel(force=False):
        called["force"] = force
        return {"articles": [], "sentiment": {}}

    monkeypatch.setattr(ingestion, "ingest_news_bundle", fake_ingest)
    monkeypatch.setattr(news_engine, "get_news_intelligence", fake_intel)

    resp = auth_client.get(reverse("news_analysis_v2_api"), {"refresh": "1"})
    assert resp.status_code == 200
    assert called["ingest"] is True
    assert called["force"] is True
    body = resp.json()
    assert body["read_only"] is False
    assert body["run"]["processed"] == 3


def test_shadow_v2_response_is_marked_shadow_not_for_trading(auth_client):
    body = auth_client.get(reverse("news_analysis_v2_api")).json()
    assert body["status"] == "SHADOW"
    assert "NOT USED FOR TRADING" in body["notice"]
    assert body["scoring_version"]
    # Historical validation must stay explicitly unvalidated, never implied good.
    assert body["historical_validation"]["status"] == "NOT_VALIDATED"
    assert body["comparison_statistics"]["label_data"] == "LABEL_DATA_REQUIRED"


def test_shadow_v2_failure_does_not_leak_exception_text(auth_client, monkeypatch):
    import marketdata.news_analysis.api as api

    monkeypatch.setattr(
        api, "_comparison_stats",
        lambda: (_ for _ in ()).throw(RuntimeError("SECRET sqlite path /var/db/news.sqlite3")),
    )
    resp = auth_client.get(reverse("news_analysis_v2_api"))
    assert resp.status_code == 503
    body = resp.content.decode()
    assert "SECRET" not in body
    assert "news.sqlite3" not in body
    assert resp.json()["error"] == "SHADOW_ANALYSIS_UNAVAILABLE"


# ── AI analyze endpoint is non-authoritative ─────────────────────────────────


def test_ai_analyze_response_is_labelled_advisory(auth_client, monkeypatch):
    import marketdata.ai_studio_views as ai

    class _Prov:
        def analyze(self, system, user, max_tokens):
            return {
                "provider": "openai",
                "model": "gpt-test",
                "text": '{"score": 2.0, "sentiment": "BULLISH", "bias": "CE-friendly", '
                        '"keyTakeaway": "Positive.", "affectedSectors": ["IT"]}',
            }

    monkeypatch.setattr(
        "marketdata.services.ai_provider.analyze_with_fallback",
        lambda system, user, max_tokens=1024: _Prov().analyze(system, user, max_tokens),
    )
    resp = auth_client.post(
        reverse("ai_analyze_news"),
        data='{"headline": "Nifty rallies", "summary": "Broad buying."}',
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["scope"] == "ARTICLE ADVISORY"
    assert data["authoritative_for_trading"] is False
    assert data["provenance"]["method"] == "LLM"
    assert data["provenance"]["model"] == "gpt-test"
    assert data["provenance"]["fallback"] is False


def test_ai_analyze_fallback_is_provenance_marked(auth_client, monkeypatch):
    monkeypatch.setattr(
        "marketdata.services.ai_provider.analyze_with_fallback",
        lambda system, user, max_tokens=1024: {"provider": "rules", "text": ""},
    )
    resp = auth_client.post(
        reverse("ai_analyze_news"),
        data='{"headline": "Nifty falls", "summary": "Selloff."}',
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["fallback"] is True
    assert data["provenance"]["method"] == "RULE_WATCHDOG"
    assert data["authoritative_for_trading"] is False


def test_ai_analyze_allows_anonymous_rule_only(client):
    """Guests on the public news page must get rule-based analysis, never a redirect."""
    resp = client.post(
        reverse("ai_analyze_news"),
        data='{"headline": "Nifty rallies", "summary": "Broad buying."}',
        content_type="application/json",
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["fallback"] is True
    assert data["provenance"]["method"] == "RULE_WATCHDOG"
    assert data["authoritative_for_trading"] is False
    assert data["scope"] == "ARTICLE ADVISORY"


def test_ai_analyze_requires_headline(auth_client):
    resp = auth_client.post(
        reverse("ai_analyze_news"),
        data='{"summary": "no headline"}',
        content_type="application/json",
    )
    assert resp.status_code == 400


def test_ai_analyze_rejects_invalid_json(auth_client):
    resp = auth_client.post(
        reverse("ai_analyze_news"), data="not json", content_type="application/json"
    )
    assert resp.status_code == 400


# ── after-market-close visibility (time-aware feed default) ─────────────────


def test_news_impact_default_is_all_news_after_hours(monkeypatch):
    """With no ?impact= param after the close, the full feed (not high-impact
    only) must be the default so evening/overnight stories are never hidden."""
    from django.test import RequestFactory

    from marketdata import views

    monkeypatch.setattr(views, "_is_market_open_ist", lambda: False)
    req = RequestFactory().get("/marketdata/news/")
    assert views._news_impact_from_request(req) is False
    assert views._news_default_high_impact() is False


def test_news_impact_default_is_high_impact_during_hours(monkeypatch):
    from django.test import RequestFactory

    from marketdata import views

    monkeypatch.setattr(views, "_is_market_open_ist", lambda: True)
    req = RequestFactory().get("/marketdata/news/")
    assert views._news_impact_from_request(req) is True
    assert views._news_default_high_impact() is True


def test_news_explicit_impact_param_overrides_time_default(monkeypatch):
    from django.test import RequestFactory

    from marketdata import views

    monkeypatch.setattr(views, "_is_market_open_ist", lambda: True)
    assert views._news_impact_from_request(
        RequestFactory().get("/marketdata/news/?impact=0")
    ) is False
    monkeypatch.setattr(views, "_is_market_open_ist", lambda: False)
    assert views._news_impact_from_request(
        RequestFactory().get("/marketdata/news/?impact=1")
    ) is True


# ── option-buyer trade plan (verdict → concrete strike/premium/SL/T1/T2) ────


class _PlanRec:
    close = 22776.10


class _PlanQuery:
    def filter(self, *a, **k):
        return self

    def order_by(self, *a, **k):
        return self

    def first(self):
        return _PlanRec()


class _PlanEmpty:
    def first(self):
        return None


class _PlanMarketRecord:
    def __init__(self, q):
        self.objects = q


def test_trade_plan_none_for_wait_or_no_spot(monkeypatch):
    """WAIT verdicts and missing spot must yield no plan — nothing to act on."""
    from marketdata import models
    from marketdata.news_engine import build_option_trade_plan

    assert build_option_trade_plan({"action": "WAIT"}, None, "NIFTY") is None

    monkeypatch.setattr(
        models, "MarketRecord", _PlanMarketRecord(_PlanEmpty())
    )
    assert build_option_trade_plan({"action": "BUY_CE"}, None, "NIFTY") is None


def test_trade_plan_estimated_off_hours_uses_last_close(monkeypatch):
    """Cold chain cache → last stored NIFTY daily close + BS estimate, with the
    plan clearly marked ESTIMATED so nobody mistakes it for a live quote."""
    from marketdata import models
    from marketdata.news_engine import build_option_trade_plan

    monkeypatch.setattr(models, "MarketRecord", _PlanMarketRecord(_PlanQuery()))

    plan = build_option_trade_plan({"action": "BUY_CE"}, None, "NIFTY")

    assert plan is not None
    assert plan["source"] == "estimated"
    assert plan["side"] == "CE"
    assert plan["spot"] == 22776.10
    assert plan["atm"] > 0 and plan["atm"] % 50 == 0  # NIFTY 50-step
    assert plan["premium"] >= 30.0
    # Same conventions as the daily-setup page.
    assert plan["stop_loss"] == round(plan["premium"] * 0.75, 1)
    assert plan["target1"] == round(plan["premium"] * 1.35, 1)
    assert plan["target2"] == round(plan["premium"] * 1.65, 1)
    assert plan["risk_lot"] > 0
    assert plan["t1_gain_lot"] > 0
    assert plan["rr"] == 1.4


def test_trade_plan_live_uses_chain_snapshot():
    """Warm chain cache → live spot/vix drive the premium, tagged LIVE."""
    from marketdata.news_engine import build_option_trade_plan

    plan = build_option_trade_plan(
        {"action": "BUY_PE", "action_label": "BUY PUT · PE"},
        {"spot": 22790.5, "vix": 13.8},
        "NIFTY",
    )
    assert plan is not None
    assert plan["source"] == "live"
    assert plan["side"] == "PE"
    assert plan["spot"] == 22790.5
    assert plan["vix_used"] == 13.8


# ── Live header count + in-place filters (2026-10-09 redesign) ───────────────


def test_news_counts_api_returns_header_counts(auth_client, monkeypatch):
    bundle = {
        "articles": [],
        "sentiment": {"bull_count": 3, "bear_count": 5, "neutral_count": 40},
        "total_count": 48,
    }
    monkeypatch.setattr(news_engine, "get_news_intelligence", lambda force=False: bundle)
    resp = auth_client.get(reverse("news_counts_api"))
    assert resp.status_code == 200
    assert resp.json() == {"bull": 3, "bear": 5, "neutral": 40, "total": 48}


def test_news_counts_api_is_public_like_the_board(db, monkeypatch):
    # The news page and board are public; a login redirect here made the header
    # poll silently fail for signed-out viewers (2026-10-09 browser check).
    bundle = {"articles": [], "sentiment": {"bull_count": 1, "bear_count": 2, "neutral_count": 3}, "total_count": 6}
    monkeypatch.setattr(news_engine, "get_news_intelligence", lambda force=False: bundle)
    resp = Client().get(reverse("news_counts_api"))
    assert resp.status_code == 200 and resp.json()["bear"] == 2
    # Cached read only: a refresh param must never force an RSS fetch.
    calls = []
    monkeypatch.setattr(news_engine, "get_news_intelligence", lambda force=False: calls.append(force) or bundle)
    Client().get(reverse("news_counts_api") + "?refresh=1")
    assert calls == [False]


def test_news_page_feed_and_header_hooks_present(auth_client):
    html = auth_client.get(reverse("news_page")).content.decode()
    # Header chip carries ids so the 60s poll can update it without a reload.
    for hook in ('id="tkNewsBull"', 'id="tkNewsBear"', 'id="mtNewsBull"', 'id="mtNewsBear"'):
        assert hook in html
    # The filter bar lives inside the swappable feed card (in-place filters).
    feed_at = html.find('id="nwFeed"')
    assert feed_at != -1
    assert html.find('class="nw-filterbar"', feed_at) != -1
    assert html.find('class="nw-search"', feed_at) != -1


def test_header_counts_only_market_moving_news(db, monkeypatch):
    """Impact < 30 (recaps, op-eds, stock-pick lists) stays in the feed but not the header tally."""
    from django.core.cache import cache

    from marketdata import context_processors as cp
    from marketdata import news_effect

    def art(sent, impact, relevant=True):
        return {"title": f"{sent} {impact}", "sentiment": sent, "score": 1.0 if sent == "BULLISH" else -1.0,
                "impact": impact, "is_market_relevant": relevant}

    active = [art("BULLISH", 60), art("BEARISH", 55), art("BEARISH", 30), art("BULLISH", 20),
              art("BEARISH", 25), art("NEUTRAL", 10), art("BEARISH", 70, relevant=False)]
    bundle = {"articles": [{"title": "x"}], "sentiment": {}, "total_count": 154, "last_updated": "t-hdr"}
    monkeypatch.setattr(news_engine, "get_news_intelligence", lambda force=False: bundle)
    monkeypatch.setattr(news_effect, "display_feed", lambda arts, now=None: (active, active))
    cache.clear()
    assert cp.news_counts(None)["news_counts"] == {"bull": 1, "bear": 2, "neutral": 0, "total": 3}
