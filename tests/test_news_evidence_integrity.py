"""NEWS gates: unknown/missing data is never positive evidence."""
from unittest.mock import patch

import datetime
import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

import marketdata.news_predict_engine as npe
from accounts.models import TradeSignal

BULL = {"title": "RBI cuts rates", "sentiment": "BULLISH", "score": 3.0,
        "source": "x", "is_market_relevant": True}


def _predict(articles, edge, news_score, gift, futures=1.0):
    gn = None if gift is None else {"pct": gift, "is_estimate": True, "source": "t"}
    with (
        patch.object(npe, "get_news_intelligence",
                     return_value={"articles": articles, "sentiment": {"score": news_score}}),
        patch.object(npe, "compute_option_verdict",
                     return_value={"edge": edge, "bull": max(edge, 0), "bear": 0, "window_h": 6}),
        patch.object(npe, "_futures_context",
                     return_value=({"global_bias_pct": futures, "global_bias": "BULLISH"}, gn)),
        patch.object(npe, "_market_open", return_value=True),
    ):
        return npe.predict_signal("NIFTY", force=True)


def test_zero_articles_is_not_news_evidence_and_friction_not_positive():
    r = _predict([], edge=0, news_score=50, gift=0.5)
    assert r["option"] == "BUY_CE"          # futures+gift alone still drive the score
    assert r["news_articles"] == 0
    assert r["news_evidence"] is False
    assert r["gate_vals"]["friction"] is False
    assert r["gate_vals"]["news"] is False and r["gate_vals"]["score"] is False


def test_single_article_is_below_minimum_news_evidence():
    r = _predict([BULL], edge=3, news_score=65, gift=0.5)
    assert r["news_articles"] == 1 and r["news_evidence"] is False


def test_opposing_headline_sets_conflict_and_voids_evidence():
    bear = {"title": "Crash", "sentiment": "BEARISH", "score": 4.0,
            "source": "x", "is_market_relevant": True}
    r = _predict([BULL, dict(BULL, title="b"), bear], edge=3, news_score=65, gift=0.5)
    assert r["news_conflict"] is True and r["news_evidence"] is False


def test_missing_gift_is_not_a_passing_gate():
    r = _predict([BULL], edge=3, news_score=65, gift=None)
    assert r["gate_vals"]["gift"] is False


def test_real_news_evidence_still_qualifies():
    r = _predict([BULL, dict(BULL, title="GDP beat")], edge=3, news_score=65, gift=0.5)
    assert r["option"] == "BUY_CE"
    assert r["news_articles"] == 2
    assert r["news_evidence"] is True
    assert r["gate_vals"]["gift"] is True
    assert r["gate_vals"]["friction"] is True   # headlines exist, none opposing


def test_opposing_headline_still_blocks_friction():
    bear = {"title": "Crash", "sentiment": "BEARISH", "score": 4.0,
            "source": "x", "is_market_relevant": True}
    r = _predict([BULL, bear], edge=3, news_score=65, gift=0.5)
    assert r["gate_vals"]["friction"] is False and r["friction"]["score"] == 4.0


# ── model contract ──────────────────────────────────────────────────────────

def test_news_signal_type_is_a_declared_choice():
    assert "NEWS" in dict(TradeSignal.SIGNAL_TYPE_CHOICES)
    TradeSignal._meta.get_field("signal_type").clean("NEWS", None)


# ── execution consumers cannot use arbitrary latest signal ─────────────────

def _sig(source, conf="HIGH", direction="CE"):
    return TradeSignal.objects.create(
        index="NIFTY", direction=direction, confidence=conf, confidence_score=80,
        spot=1.0, atm=1, strike=1, entry_lo=1, entry_hi=2, target1=3, target2=4,
        stop_loss=0.5, strategy_source=source,
        valid_until=timezone.now() + datetime.timedelta(hours=1),
    )


@pytest.mark.django_db
def test_algo_engine_signal_direction_ignores_secondary_sources():
    from strategy.algo_engine import _signal_direction

    _sig("NEWS", direction="PE")
    assert _signal_direction("NIFTY") is None
    _sig("TREND", direction="CE")
    _sig("NEWS", direction="PE")  # newer NEWS row must not override TREND
    assert _signal_direction("NIFTY") == "CE"


# ── Telegram provenance + delivery state ────────────────────────────────────

@pytest.fixture
def telegram_setup(db, monkeypatch):
    from accounts.models import Subscription, UserProfile

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    u = get_user_model().objects.create_user("tg", "tg@example.com", "pw")
    Subscription.objects.update_or_create(user=u, defaults={"plan": "monthly", "status": "active"})
    prof, _ = UserProfile.objects.get_or_create(user=u)
    prof.telegram_chat_id = "123"
    prof.save()
    return u


@pytest.mark.django_db
def test_telegram_message_names_source_and_marks_sent_on_success(telegram_setup):
    from accounts.tasks import send_telegram_alerts

    sig = _sig("SCALP")
    with patch("accounts.tasks.requests.post") as post:
        post.return_value.status_code = 200
        send_telegram_alerts()
    text = post.call_args.kwargs["json"]["text"]
    assert "Source:" in text and "SCALP" in text and f"#{sig.pk}" in text
    sig.refresh_from_db()
    assert sig.is_sent_telegram is True


@pytest.mark.django_db
def test_telegram_sends_only_official_calls(telegram_setup):
    """Shadow engines and a second signal on an index with an open call are
    not alerted (accounts.official_call)."""
    from accounts.tasks import send_telegram_alerts

    news = _sig("NEWS")                      # shadow engine: research only
    first = _sig("TREND")
    stacked = _sig("SCALP", direction="PE")  # NIFTY already has an open call
    with patch("accounts.tasks.requests.post") as post:
        post.return_value.status_code = 200
        send_telegram_alerts()
    texts = [c.kwargs["json"]["text"] for c in post.call_args_list]
    assert len(texts) == 1 and f"#{first.pk}" in texts[0]
    for s, sent in ((news, False), (first, True), (stacked, False)):
        s.refresh_from_db()
        assert s.is_sent_telegram is sent


@pytest.mark.django_db
def test_telegram_failure_does_not_mark_sent(telegram_setup):
    from accounts.tasks import send_telegram_alerts

    sig = _sig("SCALP")
    with patch("accounts.tasks.requests.post") as post:
        post.return_value.status_code = 401
        send_telegram_alerts()
    sig.refresh_from_db()
    assert sig.is_sent_telegram is False
    with patch("accounts.tasks.requests.post", side_effect=RuntimeError("net")):
        send_telegram_alerts()
    sig.refresh_from_db()
    assert sig.is_sent_telegram is False


# ── public API provenance / copy-trade activation guard ────────────────────

def _paid_user(name):
    import datetime as _d

    from accounts.models import Subscription
    from django.utils import timezone as _tz

    u = get_user_model().objects.create_user(name, f"{name}@example.com", "pw")
    Subscription.objects.update_or_create(
        user=u, defaults={"plan": "monthly", "status": "active", "active_until": _tz.now() + _d.timedelta(days=5)})
    return u


@pytest.mark.django_db
def test_public_api_exposes_provenance_and_keeps_all_sources():
    import json
    from django.test import RequestFactory

    from publicapi import views as pv

    news = _sig("NEWS")
    trend = _sig("TREND")
    req = RequestFactory().get("/api/v1/signals/", {"index": "NIFTY"})
    req.META["REMOTE_ADDR"] = "127.0.0.9"
    with patch.object(pv, "_authenticate", return_value=(_paid_user("api_src"), object(), None)):   # live feed is a paid feature
        rows = json.loads(pv.api_signals(req).content)["signals"]
    by_id = {r["id"]: r for r in rows}
    assert by_id[news.pk]["strategy_source"] == "NEWS"
    assert by_id[trend.pk]["strategy_source"] == "TREND"
    assert {"signal_type", "direction", "id"} <= set(by_id[news.pk])


def test_copy_trade_live_flag_is_off_and_source_declares_owner_approval():
    import inspect
    from copytrade import tasks

    assert tasks.COPY_LIVE_EXECUTION_ENABLED is False
    assert "or not COPY_LIVE_EXECUTION_ENABLED" in inspect.getsource(tasks.copy_trade_signal)


def test_news_persistence_thresholds_unchanged():
    # Evidence-integrity work must not move the NEWS persistence thresholds.
    import inspect
    from marketdata import secondary_signal_tasks as sst

    src = inspect.getsource(sst)
    for gate in ('and sig.get("news_evidence")', "and met >= 3", "and conf_pct >= 55",
                 'and not sig.get("friction")', '"HIGH" if conf_pct >= 75 else "MEDIUM"'):
        assert gate in src, gate


# ── owner-decision implementations ─────────────────────────────────────────

def test_independence_map_counts_shared_evidence_once():
    from marketdata.signal_independence import independent_evidence_groups, shared_dependencies

    assert shared_dependencies("SCALP", "OCCHAIN") >= {"CHAIN", "TAPE"}
    g = independent_evidence_groups(["SCALP", "VOLPROFILE", "OCCHAIN"])
    assert g == {"CHAIN", "TAPE"}   # three engines, two evidence groups


def test_gates_fail_closed_when_market_data_unavailable(monkeypatch):
    import marketdata.secondary_signal_tasks as sst
    from django.core.cache import cache

    cache.delete("mtf_tape:NIFTY")
    monkeypatch.setattr("marketdata.scalp_engine._trend_from_mtf",
                        lambda i: (_ for _ in ()).throw(RuntimeError("yf down")))
    assert sst._tape_alignment_ok("NIFTY", "CE") is False
    monkeypatch.setattr(sst, "_tape_alignment_ok", lambda *a: True)
    monkeypatch.setattr("marketdata.scalp_engine._short_term_pct",
                        lambda i: (_ for _ in ()).throw(RuntimeError("yf down")))
    assert sst.gate_allows_signal("NIFTY", "CE", "SCALP") is False
    assert sst.gate_allows_signal("NIFTY", "CE", "NIGHTPLAN") is True  # exempt from tide


@pytest.mark.django_db
def test_public_api_optional_source_filter_default_all():
    import json
    from django.test import RequestFactory
    from publicapi import views as pv

    n, t = _sig("NEWS"), _sig("TREND")
    def call(**q):
        req = RequestFactory().get("/api/v1/signals/", q)
        req.META["REMOTE_ADDR"] = "127.0.0.8"
        with patch.object(pv, "_authenticate", return_value=(_paid_user(f"api_src_f{len(q)}{id(q)}"), object(), None)):
            return {r["id"] for r in json.loads(pv.api_signals(req).content)["signals"]}
    assert {n.pk, t.pk} <= call()
    assert call(strategy_source="NEWS") == {n.pk}


@pytest.mark.django_db
def test_fund_authorization_requires_superuser_set_flag():
    from autotrade.models import FundManagerProfile
    from autotrade.services.fund_authorization import fund_live_execution_authorized as auth

    u = get_user_model().objects.create_user("fm1", "fm1@example.com", "pw")
    fm = FundManagerProfile.objects.create(user=u, display_name="F")
    assert fm.live_execution_approved is False and auth(u, fm)[0] is False
    fm.live_execution_approved = True
    assert auth(u, fm)[0] is True
    other = get_user_model().objects.create_user("fm2", "fm2@example.com", "pw")
    assert auth(other, fm)[0] is False       # not the profile's owner
    fm.is_active = False
    assert auth(u, fm)[0] is False
