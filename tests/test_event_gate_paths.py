"""Shared event gate on every automated entry path (2026-10-14, P0).

buyer_protection.event_gate_status() has three outcomes — clear / blackout
(HIGH-impact day) / unavailable (calendar unreadable → fail closed). Every
automated entry path must refuse to open a position on blackout or
unavailable, before any record or broker call. All broker and provider calls
are mocked; nothing here can place an order.
"""
import datetime as dt
import json
import logging
from types import SimpleNamespace
from unittest import mock

import pytest

from autotrade.services import buyer_protection as bp

pytestmark = [pytest.mark.event_gate, pytest.mark.django_db]

UNAVAILABLE = (bp.EVENT_UNAVAILABLE, bp.EVENT_UNAVAILABLE_REASON)
BLACKOUT = (bp.EVENT_BLACKOUT, "event blackout: RBI policy today — no fresh auto entries on HIGH-impact event days")
CLEAR = (bp.EVENT_CLEAR, "")
BLOCKING = pytest.mark.parametrize("state", [UNAVAILABLE, BLACKOUT], ids=["unavailable", "blackout"])


def _gate(state):
    return mock.patch.object(bp, "event_gate_status", return_value=state)


def _no_broker():
    """Any broker client construction fails the test."""
    boom = mock.Mock(side_effect=AssertionError("broker touched while entry was blocked"))
    return mock.patch.multiple("autotrade.services.fast_orders", AsyncUpstoxClient=boom), \
        mock.patch("autotrade.services.broker_adapter.get_broker_adapter", boom)


@pytest.fixture
def profile(django_user_model):
    from autotrade.models import AutoTradeProfile

    u = django_user_model.objects.create_user("evgate", password="x")
    return AutoTradeProfile.objects.create(user=u, enabled=True, paper_mode=True, indices="NIFTY",
                                           max_open_trades=2, lots_per_trade=1)


# ── the gate itself ─────────────────────────────────────────────────────────

def test_status_clear_when_calendar_read_and_no_high_event():
    with mock.patch("accounts.market_events.get_today_event_risk", return_value={"has_event": False}):
        assert bp.event_gate_status() == CLEAR and bp.event_entry_gate() == (True, "")


@pytest.mark.parametrize("sev", ["MEDIUM", "LOW"])
def test_medium_and_low_do_not_block(sev):
    risk = {"has_event": True, "severity": sev, "title": "x", "label": "X"}
    with mock.patch("accounts.market_events.get_today_event_risk", return_value=risk):
        assert bp.event_entry_gate() == (True, "")


def test_high_event_is_a_blackout():
    risk = {"has_event": True, "severity": "HIGH", "title": "RBI policy", "label": "RBI_MPC"}
    with mock.patch("accounts.market_events.get_today_event_risk", return_value=risk):
        status, why = bp.event_gate_status()
    assert status == bp.EVENT_BLACKOUT and why.startswith("event blackout: RBI policy today")


def test_lookup_failure_fails_closed_and_logs_without_secrets(caplog):
    secret = "postgresql://tradeassist:S3cr3tPw@127.0.0.1:55434/tradeassist"
    with caplog.at_level(logging.ERROR, logger="autotrade.services.buyer_protection"), \
         mock.patch("accounts.market_events.get_today_event_risk", side_effect=RuntimeError(secret)):
        assert bp.event_entry_gate() == (False, bp.EVENT_UNAVAILABLE_REASON)
    assert "event calendar unavailable" in caplog.text and "RuntimeError" in caplog.text
    assert "S3cr3tPw" not in caplog.text and "postgresql://" not in caplog.text


def test_iv_event_entry_gate_uses_the_shared_gate():
    with mock.patch.object(bp, "_latest_vix", return_value=14.0), _gate(UNAVAILABLE):
        assert bp.iv_event_entry_gate() == (False, bp.EVENT_UNAVAILABLE_REASON)


# ── Celery: paper_trade_signal / execute_auto_trade ─────────────────────────

def _sig():
    from accounts.models import TradeSignal

    return TradeSignal.objects.create(
        index="NIFTY", direction="CE", strategy_source="TREND", confidence="HIGH", confidence_score=80,
        spot=24000, atm=24000, strike=24000, entry_lo=100, entry_hi=110, target1=135, target2=150,
        stop_loss=70, pcr=1.0, vix=14.0, outcome="PENDING")


@BLOCKING
def test_paper_trade_signal_blocked(profile, state):
    from autotrade.models import AutoTrade
    from autotrade.tasks import paper_trade_signal

    s = _sig()
    with _gate(state):
        out = paper_trade_signal(index="NIFTY", strike=24000, option_type="CE", entry_price=100, sl_price=70,
                                 target_price=150, signal_ref=f"TradeSignal:{s.pk}", expiry="2026-10-20",
                                 instrument_key="NSE_FO|1", lot_size=65)
    assert out == f"skipped: {state[1]}" and AutoTrade.objects.count() == 0


@BLOCKING
def test_execute_auto_trade_blocked_before_fast_or_legacy(profile, state):
    from autotrade.tasks import execute_auto_trade

    s = _sig()
    with _gate(state), mock.patch("autotrade.services.fast_orders.run_fast_execute") as fast, \
         mock.patch("autotrade.tasks._legacy_execute") as legacy:
        out = execute_auto_trade(index="NIFTY", strike=24000, option_type="CE", entry_price=100, sl_price=70,
                                 target_price=150, signal_ref=f"TradeSignal:{s.pk}", expiry="2026-10-20",
                                 instrument_key="NSE_FO|1", lot_size=65)
    assert out == 0 and not fast.called and not legacy.called


def test_execute_auto_trade_clear_reaches_execution(profile):
    from autotrade.tasks import execute_auto_trade

    s = _sig()
    with _gate(CLEAR), mock.patch("autotrade.services.fast_orders.run_fast_execute", return_value=[]) as fast, \
         mock.patch("autotrade.tasks._legacy_execute") as legacy:
        execute_auto_trade(index="NIFTY", strike=24000, option_type="CE", entry_price=100, sl_price=70,
                           target_price=150, signal_ref=f"TradeSignal:{s.pk}", expiry="2026-10-20",
                           instrument_key="NSE_FO|1", lot_size=65)
    assert fast.called and legacy.called


# ── per-user executors: legacy (Celery) and fast engine (WS trigger, bots, FastAPI) ──

@BLOCKING
def test_legacy_per_user_blocked_no_broker(profile, state):
    from autotrade.models import AutoTrade
    from autotrade.tasks import _execute_for_user

    p1, p2 = _no_broker()
    with _gate(state), p1, p2:
        _execute_for_user(profile, "NSE_FO|1", 65, "NIFTY", 24000, "CE", 100.0, 70.0, 150.0, "HIGH", "MANUAL")
    assert AutoTrade.objects.count() == 0


@BLOCKING
def test_fast_engine_per_user_blocked_no_broker(profile, state):
    from autotrade.models import AutoTrade
    from autotrade.services.fast_orders import FastExecEngine

    p1, p2 = _no_broker()
    with _gate(state), p1, p2:
        r = FastExecEngine()._execute_for_user_sync(profile, "NSE_FO|1", 65, "NIFTY", 24000, "CE",
                                                    100.0, 70.0, 150.0, confidence="HIGH")
    assert r.success is False and r.skip_reason == state[1] and AutoTrade.objects.count() == 0


def test_fast_engine_clear_is_not_blocked_by_the_event_gate(profile):
    from autotrade.services.fast_orders import FastExecEngine

    with _gate(CLEAR):
        r = FastExecEngine()._execute_for_user_sync(profile, "NSE_FO|1", 65, "NIFTY", 24000, "CE",
                                                    100.0, 70.0, 150.0, confidence="HIGH")
    assert "event" not in (r.skip_reason or "")


# ── War Room quick_execute ──────────────────────────────────────────────────

def _post(user, ref, paper=True):
    from django.test import RequestFactory

    from autotrade.api_views import quick_execute

    r = RequestFactory().post("/autotrade/api/quick-execute/", content_type="application/json",
                              data=json.dumps({"index": "NIFTY", "strike": 24000, "option_type": "CE",
                                               "entry_price": 105, "paper": paper, "lots": 1, "signal_ref": ref}))
    r.user = user
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")):
        return quick_execute(r)


@BLOCKING
def test_war_room_auto_entry_blocked(profile, state):
    from autotrade.models import AutoTrade

    s = _sig()
    with _gate(state):
        resp = _post(profile.user, f"WAR_ROOM_AUTO:TREND:{s.pk}")
    assert resp.status_code == 409 and json.loads(resp.content)["error"] == state[1]
    assert AutoTrade.objects.count() == 0


@BLOCKING
def test_war_room_live_order_blocked(profile, state):
    # A Live account — a Paper account's live request is refused earlier (H1).
    profile.paper_mode = False
    profile.save(update_fields=["paper_mode"])
    p1, p2 = _no_broker()
    with _gate(state), p1, p2:
        resp = _post(profile.user, "MANUAL", paper=False)
    assert resp.status_code == 409 and json.loads(resp.content)["error"] == state[1]


def test_war_room_manual_paper_is_not_event_gated(profile):
    with _gate(UNAVAILABLE):
        resp = _post(profile.user, "MANUAL", paper=True)
    # may still be refused for other reasons (quote, identity) — never by the event gate
    assert "event calendar" not in json.loads(resp.content).get("error", "")


# ── strategy bots, copy trading, webhook ────────────────

@BLOCKING
def test_deployment_engine_blocked_before_any_record(profile, state):
    from autotrade.models import AutoTrade
    from strategy import deployment_engine as de
    from strategy.models import AlgoTrade

    strat = SimpleNamespace(id=7, index_name="NIFTY", entry_conditions=[{"side": "ce"}], timeframe="5m",
                            name="s", sl_value=25, sl_type="pct", target_rr=2, lots=1)
    dep = SimpleNamespace(id=901, user=profile.user, index="NIFTY", strategy=strat, multiplier=1, paper_mode=True)
    engine = mock.Mock(return_value=mock.Mock(evaluate_all=mock.Mock(return_value=(True, {}))))
    with _gate(state), mock.patch.object(de, "ConditionEngine", engine), \
         mock.patch.object(de, "_get_option_chain", return_value={"spot": 24010}), \
         mock.patch.object(de, "_estimate_premium", return_value=100.0), \
         mock.patch.object(de, "_instrument_key", return_value=("NSE_FO|1", 65)):
        de._process_one(dep)
    assert AlgoTrade.objects.count() == 0 and AutoTrade.objects.count() == 0


@BLOCKING
def test_strategy_runner_bot_blocked(profile, state):
    # The event gate stops a bot before anything executes (futures execution
    # was removed 20 Oct 2026; the runner now only buys options).
    from strategy import futures_runner as fr

    dep = SimpleNamespace(id=902, user=profile.user, strategy_type="LONG", index="NIFTY",
                          futures_instrument="NIFTY_FUT", state="WAITING", multiplier=1, paper_mode=True)
    plugin = mock.Mock()
    plugin.generate_signal.return_value = SimpleNamespace(is_actionable=True, rationale="go", meta={})
    plugin.validate_entry.return_value = True
    with _gate(state), mock.patch.object(fr, "_resolve_plugin_name", return_value="p"), \
         mock.patch.object(fr, "_build_market_data", return_value={"spot": 24000}), \
         mock.patch.object(fr, "_record_dep_status") as rec, \
         mock.patch.object(fr, "_execute_option_signal") as exe:
        assert fr._process_deployment(dep, {"p": plugin}) is False
    assert not exe.called
    assert rec.call_args_list[-1].args[2:] == (False, state[1])


@BLOCKING
def test_copy_trade_signal_blocked(state):
    from copytrade.tasks import copy_trade_signal

    s = _sig()
    p1, p2 = _no_broker()
    with _gate(state), p1, p2:
        out = copy_trade_signal(s.pk)
    assert out == {"skipped": True, "reason": state[1]}


@BLOCKING
def test_tradingview_webhook_blocked(profile, state, client):
    from autotrade.models import FuturesPosition
    from strategy.models import WebhookConfig

    WebhookConfig.objects.create(user=profile.user, name="tv", token="tok-evt", is_active=True)
    with _gate(state):
        resp = client.post("/strategy/webhook/tok-evt/", data=json.dumps({"action": "buy", "price": 24000}),
                           content_type="application/json")
    assert resp.status_code == 409 and FuturesPosition.objects.count() == 0
