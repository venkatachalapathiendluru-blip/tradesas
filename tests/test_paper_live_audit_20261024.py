"""Paper / Live audit of Broker Setup (24 Oct 2026).

Regression tests for the 7 defects found while tracing every order path
(H1 manual live order in a Paper account, M1/M1b live switch for brokers
the live path refuses, M2 unvalidated limits, M3 paywall masking errors,
L1 unavailable-broker callbacks, L2 live multi-leg), plus guards that held
already. They were strict xfails until the fixes of 24 Oct 2026.
Everything provider-facing is mocked; no request leaves the process.
"""
import json
from unittest import mock

import pytest
from django.contrib.auth.models import User

pytestmark = [pytest.mark.django_db]

SETUP = "/autotrade/broker-setup/"
QUICK = "/autotrade/api/quick-execute/"


def _user(name, paid=True, risk=True, **profile):
    import datetime as dt

    from accounts.models import Subscription, UserProfile
    from autotrade.models import AutoTradeProfile
    from django.utils import timezone

    u = User.objects.create_user(name, password="pw-for-tests-only")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    for k, v in profile.items():
        setattr(p, k, v)
    p.save()
    if paid:
        Subscription.objects.update_or_create(
            user=u, defaults={"plan": "monthly", "status": "active",
                              "active_until": timezone.now() + dt.timedelta(days=30)})
    up, _ = UserProfile.objects.get_or_create(user=u)
    up.risk_agreed_at = timezone.now() if risk else None
    up.save()
    return u


def _profile(u):
    from autotrade.models import AutoTradeProfile

    return AutoTradeProfile.objects.get(user=u)


def _settings_post(**over):
    data = {"paper_mode": "1", "lots": "1", "max_trades": "1", "loss_limit": "3000",
            "max_trades_per_day": "5", "max_consecutive_losses": "3",
            "confidence": "HIGH", "indices": ["NIFTY"]}
    data.update(over)
    return data


# ── 1. Paper mode vs. manual live orders ─────────────────────────────────────

def test_paper_mode_account_refuses_a_live_manual_order(client):
    from autotrade.services.quote_gate import QuoteDecision

    u = _user("aud_paper", paper_mode=True, broker="upstox", upstox_access_token="tok")
    client.force_login(u)
    spy = mock.MagicMock(return_value=(False, [{"code": "x", "step": "x", "msg": "stop here"}]))
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")), \
         mock.patch("autotrade.services.execution_guard.check_exit_monitor", return_value=(True, "")), \
         mock.patch("autotrade.services.buyer_protection.event_entry_gate", return_value=(True, "")), \
         mock.patch("autotrade.services.quote_gate.claim_idempotency", return_value=True), \
         mock.patch("autotrade.services.instrument_lookup.get_instrument_key", return_value=("NSE_FO|1", 65)), \
         mock.patch("autotrade.services.quote_gate.get_live_quote",
                    return_value=QuoteDecision(allowed=True, ltp=100.0, source="test")), \
         mock.patch("autotrade.services.live_readiness.live_readiness", spy), \
         mock.patch("autotrade.services.upstox_orders.UpstoxOrderService") as svc:
        r = client.post(QUICK, json.dumps({"index": "NIFTY", "strike": 25000, "option_type": "CE",
                                            "paper": False, "sl_pct": 10, "lots": 1,
                                            "idempotency_key": "k1"}),
                        content_type="application/json")
    assert not svc.called                      # holds today only because readiness was stubbed to fail
    assert r.status_code >= 400
    # The account is in Paper mode: the request must be refused before any live gate runs.
    assert not spy.called


# ── 2. Live switch prerequisites ─────────────────────────────────────────────

def test_live_switch_refused_without_plan(client):
    u = _user("aud_free", paid=False, broker="upstox", upstox_access_token="tok", paper_mode=True)
    client.force_login(u)
    client.post(SETUP, _settings_post(paper_mode="0"))
    assert _profile(u).paper_mode is True


def test_live_switch_refused_with_kill_switch(client):
    u = _user("aud_kill", broker="upstox", upstox_access_token="tok", paper_mode=True, kill_switch=True)
    client.force_login(u)
    client.post(SETUP, _settings_post(paper_mode="0"))
    assert _profile(u).paper_mode is True


def test_live_switch_refused_for_broker_that_cannot_trade_live(client):
    u = _user("aud_dhan", broker="dhan", dhan_client_id="D1", dhan_access_token="tok", paper_mode=True)
    client.force_login(u)
    client.post(SETUP, _settings_post(paper_mode="0"))
    assert _profile(u).paper_mode is True


def test_readiness_message_is_true_for_angel_one():
    from autotrade.services.live_readiness import live_readiness

    u = _user("aud_angel", broker="angelone", angel_one_access_token="jwt", paper_mode=True)
    _, issues = live_readiness(u, _profile(u))
    assert not any("not connected" in i["msg"] for i in issues)


# ── 3. Safety limits are validated server-side ───────────────────────────────

def test_lots_per_trade_is_capped(client):
    u = _user("aud_lots")
    client.force_login(u)
    client.post(SETUP, _settings_post(lots="1000"))
    assert _profile(u).lots_per_trade <= 10


def test_bad_number_is_a_message_not_the_paywall(client):
    u = _user("aud_nan")
    client.force_login(u)
    r = client.post(SETUP, _settings_post(lots="abc"))
    assert b"Unlock" not in r.content
    assert r.status_code == 302


def test_confidence_and_indices_are_whitelisted(client):
    u = _user("aud_vals")
    client.force_login(u)
    client.post(SETUP, _settings_post(confidence="ANYTHING", indices=["NIFTY", "FAKEIDX"]))
    p = _profile(u)
    assert p.min_confidence in ("HIGH", "MEDIUM")
    assert set(p.index_list()) <= {"NIFTY", "SENSEX", "BANKNIFTY"}


def test_limits_are_clamped_where_the_code_clamps(client):
    u = _user("aud_clamp")
    client.force_login(u)
    client.post(SETUP, _settings_post(max_trades="99", loss_limit="1", max_trades_per_day="999",
                                      max_consecutive_losses="0"))
    p = _profile(u)
    assert p.max_open_trades == 5 and float(p.daily_loss_limit) == 500
    assert p.max_trades_per_day == 20 and p.max_consecutive_losses == 1


def test_can_trade_enforces_kill_loss_streak_and_daily_count():
    u = _user("aud_can")
    p = _profile(u)
    p.kill_switch = True
    assert p.can_trade()[0] is False
    p.kill_switch = False
    from django.utils import timezone

    p.pnl_reset_date = timezone.localdate()     # counters reset on a new day
    p.trades_today, p.max_trades_per_day = 5, 5
    assert p.can_trade()[0] is False
    p.trades_today, p.consecutive_losses, p.max_consecutive_losses = 0, 3, 3
    assert p.can_trade()[0] is False


# ── 4. Live entry paths that must stay closed ────────────────────────────────

def test_multi_leg_live_deploy_never_reaches_a_broker(client):
    """Live multi-leg calls upstox_orders.place_option_order, which does not
    exist — every leg fails today. Guard: it must keep failing closed."""
    from autotrade.models import MultiLegPosition, MultiLegStrategy

    u = _user("aud_ml", broker="upstox", upstox_access_token="tok")
    s = MultiLegStrategy.objects.create(user=u, name="t", index="NIFTY", paper_mode=False)
    MultiLegPosition.objects.create(strategy=s, option_type="CE", action="SELL", strike=25000, lots=1)
    client.force_login(u)
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")), \
         mock.patch("autotrade.services.live_readiness.live_readiness", return_value=(True, [])), \
         mock.patch("autotrade.services.upstox_orders.UpstoxOrderService") as svc, \
         mock.patch("requests.post") as post:
        r = client.post(f"/autotrade/api/multi-leg/{s.id}/deploy/")
    body = r.json()
    assert body["ok"] is False and not svc.called and not post.called
    s.refresh_from_db()
    assert s.status != "deployed"


def test_live_policy_allows_only_upstox_for_live_orders():
    from autotrade.services.live_policy import broker_live_block

    for b in ("dhan", "angelone", "kite", "fyers", "icici"):
        assert broker_live_block(mock.Mock(broker=b))
    assert broker_live_block(mock.Mock(broker="upstox")) == ""


# ── 5. Connecting a broker never turns trading on ────────────────────────────

def test_dhan_connect_keeps_autotrade_off(client):
    u = _user("aud_dhan_c")
    client.force_login(u)
    with mock.patch("autotrade.views._validate_dhan_token", return_value=True):
        client.post("/autotrade/dhan/connect/", {"dhan_client_id": "MYID", "dhan_access_token": "tok"})
    p = _profile(u)
    assert p.dhan_access_token == "tok" and p.enabled is False and p.paper_mode is True


# ── 6. Unavailable brokers: callbacks called directly ────────────────────────

def test_kite_callback_without_sdk_stores_nothing(client):
    u = _user("aud_kite_cb", kite_api_key="K", kite_api_secret="S")
    client.force_login(u)
    with mock.patch.dict("sys.modules", {"kiteconnect": None}):
        r = client.get("/autotrade/kite/callback/", {"request_token": "rt", "status": "success"})
    assert r.status_code == 302 and _profile(u).kite_access_token == ""


def test_icici_callback_refused_while_icici_unavailable(client):
    import types

    u = _user("aud_icici_cb", icici_api_key="K", icici_api_secret="S")
    client.force_login(u)
    fake = types.ModuleType("breeze_connect")   # the real module does network I/O on import
    fake.BreezeConnect = mock.MagicMock()
    with mock.patch.dict("sys.modules", {"breeze_connect": fake}):
        client.get("/autotrade/icici/callback/", {"apisession": "sess"})
    assert _profile(u).icici_access_token == ""


# ── Added with the fixes ─────────────────────────────────────────────────────

def _quick(client, **body):
    data = {"index": "NIFTY", "strike": 25000, "option_type": "CE", "sl_pct": 10,
            "lots": 1, "idempotency_key": "k1"}
    data.update(body)
    return client.post(QUICK, json.dumps(data), content_type="application/json")


@pytest.mark.parametrize("live_flag", [False, 0, None])
def test_crafted_live_requests_in_paper_account_are_refused(client, live_flag):
    """paper:false / 0 / null all ask for live; a Paper account refuses each
    before any live gate, quote or broker client."""
    u = _user(f"aud_craft_{live_flag}", paper_mode=True, broker="upstox", upstox_access_token="tok")
    client.force_login(u)
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")), \
         mock.patch("autotrade.services.live_readiness.live_readiness") as ready, \
         mock.patch("autotrade.services.quote_gate.get_live_quote") as quote, \
         mock.patch("autotrade.services.upstox_orders.UpstoxOrderService") as svc, \
         mock.patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
        r = _quick(client, paper=live_flag)
    assert r.status_code == 409 and r.json()["step"] == "broker_setup"
    assert "Paper mode" in r.json()["error"]
    assert not (ready.called or quote.called or svc.called or adapter.called)


def test_paper_request_never_builds_a_broker_client(client):
    u = _user("aud_paper_req", paper_mode=True, broker="upstox", upstox_access_token="tok")
    client.force_login(u)
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")), \
         mock.patch("autotrade.tasks._entry_quote", return_value=(None, {})), \
         mock.patch("autotrade.services.upstox_orders.UpstoxOrderService") as svc, \
         mock.patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
        r = _quick(client, paper=True)
    assert r.status_code == 409                  # no quote → no paper fill, and nothing live
    assert not svc.called and not adapter.called


def test_live_account_live_request_still_reaches_the_live_gates(client):
    """The fix must not break a genuinely Live account: its request goes on
    to live_readiness (stubbed to refuse here, so nothing is sent)."""
    from autotrade.services.quote_gate import QuoteDecision

    u = _user("aud_live_acct", paper_mode=False, broker="upstox", upstox_access_token="tok")
    client.force_login(u)
    spy = mock.MagicMock(return_value=(False, [{"code": "x", "step": "x", "msg": "stop here"}]))
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")), \
         mock.patch("autotrade.services.execution_guard.check_exit_monitor", return_value=(True, "")), \
         mock.patch("autotrade.services.buyer_protection.event_entry_gate", return_value=(True, "")), \
         mock.patch("autotrade.services.quote_gate.claim_idempotency", return_value=True), \
         mock.patch("autotrade.services.instrument_lookup.get_instrument_key", return_value=("NSE_FO|1", 65)), \
         mock.patch("autotrade.services.quote_gate.get_live_quote",
                    return_value=QuoteDecision(allowed=True, ltp=100.0, source="test")), \
         mock.patch("autotrade.services.live_readiness.live_readiness", spy), \
         mock.patch("autotrade.services.upstox_orders.UpstoxOrderService") as svc:
        r = _quick(client, paper=False)
    assert spy.called and not svc.called and r.status_code == 400


def test_go_live_refused_for_broker_that_cannot_trade_live(client):
    u = _user("aud_golive_dhan", broker="dhan", dhan_client_id="D2", dhan_access_token="tok",
              paper_mode=True, enabled=True)
    client.force_login(u)
    r = client.post("/autotrade/api/go-live/", json.dumps({"confirm": True}),
                    content_type="application/json")
    assert r.status_code == 400 and "Upstox only" in r.json()["error"]
    assert _profile(u).paper_mode is True


def test_live_switch_message_names_the_live_broker_limit(client):
    u = _user("aud_dhan_msg", broker="dhan", dhan_client_id="D3", dhan_access_token="tok", paper_mode=True)
    client.force_login(u)
    r = client.post(SETUP, _settings_post(paper_mode="0"), follow=True)
    assert b"Live orders currently support Upstox only" in r.content


def test_readiness_connection_state_is_separate_from_live_capability():
    from autotrade.services.live_readiness import live_readiness, live_switch_readiness

    connected = _user("aud_ang_on", broker="angelone", angel_one_access_token="jwt")
    gone = _user("aud_ang_off", broker="angelone", angel_one_access_token="")
    _, on_issues = live_readiness(connected, _profile(connected))
    _, off_issues = live_readiness(gone, _profile(gone))
    assert [i["code"] for i in on_issues] == []
    assert [i["code"] for i in off_issues] == ["broker_token"]
    assert "Angel One not connected" in off_issues[0]["msg"]
    ok, sw = live_switch_readiness(connected, _profile(connected))
    assert ok is False and [i["code"] for i in sw] == ["broker_live_unsupported"]


def test_upstox_connected_account_passes_the_live_switch_check():
    from autotrade.services.live_readiness import live_switch_readiness

    u = _user("aud_upx_ok", broker="upstox", upstox_access_token="tok")
    assert live_switch_readiness(u, _profile(u)) == (True, [])


@pytest.mark.parametrize("field,value", [
    ("lots", "abc"), ("lots", "2.5"), ("loss_limit", "inf"), ("loss_limit", "nan"),
    ("max_trades", "x"), ("confidence", "LOW"), ("indices", ["NIFTY", "FINNIFTY"]),
    ("carry_forward", "yes"),
])
def test_invalid_settings_change_nothing(client, field, value):
    u = _user(f"aud_inv_{field}_{str(value)[:6]}", lots_per_trade=3, indices="NIFTY,SENSEX",
              min_confidence="MEDIUM", max_open_trades=2)
    client.force_login(u)
    # One bad field next to an otherwise valid change (lots 3 → 4): nothing may change.
    data = _settings_post(lots="4")
    data[field] = value
    r = client.post(SETUP, data, follow=True)
    p = _profile(u)
    assert (p.lots_per_trade, p.indices, p.min_confidence, p.max_open_trades) == (3, "NIFTY,SENSEX", "MEDIUM", 2)
    assert b"Nothing was saved" in r.content and b"Unlock" not in r.content


def test_valid_settings_are_saved(client):
    u = _user("aud_valid")
    client.force_login(u)
    client.post(SETUP, _settings_post(lots="4", confidence="MEDIUM", indices=["SENSEX", "BANKNIFTY"],
                                      carry_forward="1"))
    p = _profile(u)
    assert (p.lots_per_trade, p.min_confidence, p.indices, p.carry_forward) == (4, "MEDIUM", "SENSEX,BANKNIFTY", True)


# ── M3: decorator boundary ───────────────────────────────────────────────────

def _decorated_request(user):
    from django.test import RequestFactory

    r = RequestFactory().get("/x/")
    r.user = user
    r.session = {}
    return r


def test_pro_view_error_is_raised_not_shown_as_paywall():
    from accounts.decorators import preview_for_non_pro, pro_required

    def boom(request):
        raise RuntimeError("real view bug")

    u = _user("aud_dec_paid")
    for deco in (pro_required, preview_for_non_pro):
        with pytest.raises(RuntimeError, match="real view bug"):
            deco(boom)(_decorated_request(u))


def test_free_user_still_gets_the_gate_and_the_view_never_runs(client):
    from accounts.decorators import pro_required

    ran = mock.MagicMock()
    u = _user("aud_dec_free", paid=False)
    r = pro_required(ran)(_decorated_request(u))
    assert not ran.called and r.status_code in (200, 402, 403)
    assert b"Unlock" in r.content or b"subscri" in r.content.lower()


def test_anonymous_still_redirected_by_pro_required():
    from django.contrib.auth.models import AnonymousUser

    from accounts.decorators import pro_required

    ran = mock.MagicMock()
    r = pro_required(ran)(_decorated_request(AnonymousUser()))
    assert r.status_code == 302 and "/login/" in r["Location"] and not ran.called


# ── L1: unavailable-broker callbacks ─────────────────────────────────────────

@pytest.mark.parametrize("path,broker,field", [
    ("/autotrade/kite/callback/?request_token=rt&status=success", "kite", "kite_access_token"),
    ("/autotrade/fyers/callback/?auth_code=ac", "fyers", "fyers_access_token"),
])
def test_unavailable_callback_exchanges_nothing(client, path, broker, field):
    u = _user(f"aud_cb_{broker}", kite_api_key="K", kite_api_secret="S", fyers_app_id="F-100",
              fyers_app_secret="S")
    client.force_login(u)
    with mock.patch("autotrade.services.broker_accounts.unavailable_reason",
                    side_effect=lambda b: f"{b} not available" if b == broker else ""), \
         mock.patch("requests.post") as post:
        r = client.get(path)
    assert r.status_code == 302 and r["Location"].endswith(SETUP)
    assert getattr(_profile(u), field) == "" and not post.called


# ── L2: live multi-leg is explicitly blocked ─────────────────────────────────

def test_multi_leg_live_is_blocked_before_readiness_or_any_order_helper(client):
    import sys
    import types

    from autotrade.models import MultiLegPosition, MultiLegStrategy

    u = _user("aud_ml2", broker="upstox", upstox_access_token="tok")
    s = MultiLegStrategy.objects.create(user=u, name="t2", index="NIFTY", paper_mode=False)
    MultiLegPosition.objects.create(strategy=s, option_type="CE", action="BUY", strike=25000, lots=1)
    client.force_login(u)
    # Even if the missing helper existed one day, it must not be reached.
    helper = mock.MagicMock(return_value="ORDER-1")
    import autotrade.services.upstox_orders as uo
    with mock.patch.object(uo, "place_option_order", helper, create=True), \
         mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")), \
         mock.patch("autotrade.services.live_readiness.live_readiness", return_value=(True, [])) as ready:
        r = client.post(f"/autotrade/api/multi-leg/{s.id}/deploy/")
    assert r.status_code == 409 and "multi-leg" in r.json()["error"]
    assert not helper.called and not ready.called


def test_multi_leg_paper_deploy_still_works(client):
    from autotrade.models import MultiLegPosition, MultiLegStrategy

    u = _user("aud_ml_paper")
    s = MultiLegStrategy.objects.create(user=u, name="p", index="NIFTY", paper_mode=True)
    MultiLegPosition.objects.create(strategy=s, option_type="CE", action="BUY", strike=25000, lots=1, premium=100)
    client.force_login(u)
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")):
        r = client.post(f"/autotrade/api/multi-leg/{s.id}/deploy/")
    assert r.json()["ok"] is True


# ── paper_mode request contract (Broker Setup / Trader Profile forms) ────────
# Both real forms always send paper_mode "1" or "0". Only an explicit "0"
# asks for Live, and only through live_switch_readiness.

def _live_ready(name, **over):
    kw = dict(broker="upstox", upstox_access_token="tok", paper_mode=True)
    kw.update(over)
    return _user(name, **kw)


def test_missing_paper_mode_means_paper_even_for_a_live_ready_account(client):
    u = _live_ready("aud_pm_missing")
    client.force_login(u)
    data = _settings_post()
    del data["paper_mode"]
    client.post(SETUP, data)
    assert _profile(u).paper_mode is True


def test_explicit_live_choice_passes_only_through_the_full_checks(client):
    ok = _live_ready("aud_pm_live_ok")
    client.force_login(ok)
    client.post(SETUP, _settings_post(paper_mode="0"))
    assert _profile(ok).paper_mode is False            # every live requirement met

    for name, over in (("aud_pm_norisk", {}), ("aud_pm_kill", {"kill_switch": True}),
                       ("aud_pm_dhan", {"broker": "dhan", "dhan_access_token": "t", "dhan_client_id": "DZ"})):
        u = _user(name, risk=(name != "aud_pm_norisk"), **{**dict(broker="upstox", upstox_access_token="tok",
                                                                   paper_mode=True), **over})
        client.force_login(u)
        client.post(SETUP, _settings_post(paper_mode="0"))
        assert _profile(u).paper_mode is True, name


def test_explicit_paper_choice_is_saved(client):
    u = _live_ready("aud_pm_paper", paper_mode=False)
    client.force_login(u)
    client.post(SETUP, _settings_post(paper_mode="1"))
    assert _profile(u).paper_mode is True


@pytest.mark.parametrize("value", ["true", "false", "yes", "on", "", "00", "2"])
def test_malformed_paper_mode_is_refused_and_nothing_changes(client, value):
    u = _live_ready(f"aud_pm_bad_{value or 'empty'}", lots_per_trade=3)
    client.force_login(u)
    r = client.post(SETUP, _settings_post(paper_mode=value, lots="4"), follow=True)
    p = _profile(u)
    assert p.paper_mode is True and p.lots_per_trade == 3
    assert b"Nothing was saved" in r.content


def test_live_account_saving_limits_with_explicit_live_stays_live(client):
    u = _live_ready("aud_pm_keep_live", paper_mode=False)
    client.force_login(u)
    client.post(SETUP, _settings_post(paper_mode="0", lots="2"))
    p = _profile(u)
    assert p.paper_mode is False and p.lots_per_trade == 2


# ── Manual-order screens follow the account mode ─────────────────────────────

PAGES = {
    "terminal": ("/marketdata/trade-terminal/?index=NIFTY", 'id="bs-paper" type="checkbox" checked disabled'),
    "war_room": ("/marketdata/war-room/?index=NIFTY", 'disabled aria-disabled="true" title="Account is in Paper mode'),
    "option_chain": ("/option-chain/", 'id="qeModeLive" onclick="_setQEMode(false)" aria-disabled="true"'),
}


@pytest.mark.parametrize("page", sorted(PAGES))
def test_paper_account_sees_live_locked(client, page):
    url, marker = PAGES[page]
    u = _user(f"aud_ui_p_{page}", paper_mode=True)
    client.force_login(u)
    r = client.get(url)
    html = r.content.decode()
    assert r.status_code == 200, page
    assert marker in html, page
    assert "/autotrade/broker-setup/" in html


@pytest.mark.parametrize("page", sorted(PAGES))
def test_live_account_keeps_the_live_control(client, page):
    url, marker = PAGES[page]
    u = _user(f"aud_ui_l_{page}", paper_mode=False, broker="upstox", upstox_access_token="tok")
    client.force_login(u)
    r = client.get(url)
    html = r.content.decode()
    assert r.status_code == 200, page
    assert marker not in html, page
    assert 'title="Account is in Paper mode' not in html     # the JS guard text exists either way


def test_context_processor_defaults_to_paper():
    from django.contrib.auth.models import AnonymousUser
    from django.test import RequestFactory

    from accounts.context_processors import account_trade_mode

    r = RequestFactory().get("/")
    r.user = AnonymousUser()
    assert account_trade_mode(r)["account_is_paper"]() is True
    no_profile = User.objects.create_user("aud_cp_none", password="pw-for-tests-only")
    r.user = no_profile
    assert account_trade_mode(r)["account_is_paper"]() is True


@pytest.mark.parametrize("paper", [True, False])
def test_zero_dte_execute_panel_follows_account_mode(rf, paper):
    """The 0DTE execute panel renders only with a live trade plan, which the
    test DB has no market data for — render the template with one."""
    from django.template.loader import render_to_string

    u = _user(f"aud_ui_0dte_{paper}", paper_mode=paper)
    req = rf.get("/marketdata/0dte/")
    req.user = u
    html = render_to_string("marketdata/zero_dte.html",
                            {"trade_plan": {"strike": 25000, "side": "CE"}, "trade_window_open": True,
                             "index": "NIFTY"}, request=req)
    locked = 'id="z-paper" type="checkbox" checked disabled'
    assert (locked in html) is paper
    assert ('var paper = true ||' in html) is paper        # JS forces paper too
