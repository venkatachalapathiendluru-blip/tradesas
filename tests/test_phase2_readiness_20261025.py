"""
Phase 2 readiness fixes (25 Oct 2026). Mocks only — the conftest network guard
keeps every broker host unreachable, and no test needs a real key or token.

  * TREND signals are never saved from a model-estimate ("synthetic") or
    untagged data-cache chain.
  * Production never falls back to the localhost Upstox redirect URI.
  * go_live / activate-all never echo internal exception text.
  * activate-all honours the dashboard's plan boundary and the kill switch.
  * Production live entries need a verified order IP (order_egress_block).
  * service_health checks FastAPI only where it is deployed.
  * The tunnel test's fake proxy reads a whole request, not one recv().
"""

import json
import socket
import time
from unittest import mock

import pytest

from tests.test_paper_live_audit_20261024 import _user


# ── TREND signal provider guard ─────────────────────────────────────────────

def _run_trend(monkeypatch, source):
    from accounts import signal_engine as se
    from optionchain import data_cache as dc

    chain = {"spot": 23650.0, "vix": 14.2, "pcr": 1.05, "atm_ce": 150.0, "atm_pe": 140.0,
             "atm_ce_ltp": 150.0, "atm_pe_ltp": 140.0, "source": source, "data_source": source,
             "ce_wall": 24000, "pe_wall": 23000, "max_pain": 23600, "chain": {}}
    sig = {"trade_side": "CE", "confidence_score": 80, "conf_pct": 80, "confidence": "HIGH",
           "spot": 23650.0, "atm": 23650, "strike": 23650, "entry_lo": 145.0, "entry_hi": 155.0,
           "stop_loss": 128.0, "target1": 175.0, "target2": 200.0, "pcr": 1.05, "vix": 14.2,
           "vix_status": "available", "dte": 3, "quality_grade": "A", "quality_label": "A"}
    monkeypatch.setattr(se, "_market_open", lambda: True)
    monkeypatch.setattr(se, "_signal_time_window_open", lambda *a, **k: True)
    monkeypatch.setattr(dc, "get", lambda i: dict(chain))
    monkeypatch.setattr(dc, "get_age", lambda i: 1.0)
    monkeypatch.setitem(dc._last_refresh, "NIFTY", time.time())
    monkeypatch.setattr("marketdata.views._fetch_global_markets", lambda *a, **k: None)
    monkeypatch.setattr("marketdata.master_signal_engine.generate_trade_signal_for_index",
                        lambda i: dict(sig))
    return se.generate_signals_now(index="NIFTY")


@pytest.mark.django_db
@pytest.mark.parametrize("source", ["synthetic", "", "nse_scrape"])
def test_trend_signal_not_saved_without_a_genuine_feed(monkeypatch, source):
    from accounts.models import TradeSignal

    assert _run_trend(monkeypatch, source) == 0
    assert not TradeSignal.objects.exists()


@pytest.mark.django_db
def test_trend_signal_still_saved_from_a_genuine_feed(monkeypatch):
    """Positive control: the guard only removes untrusted chains."""
    from accounts.models import TradeSignal

    assert _run_trend(monkeypatch, "upstox") == 1
    assert TradeSignal.objects.get().quote_source == "upstox"


# ── Upstox redirect URI ─────────────────────────────────────────────────────

@pytest.mark.parametrize("prod, expected", [(True, ""), (False, "http://127.0.0.1:8002/marketdata/upstox/callback/")])
def test_redirect_uri_default_only_outside_production(settings, monkeypatch, prod, expected):
    from optionchain.upstox import _creds

    settings.IS_PRODUCTION = prod
    monkeypatch.delenv("UPSTOX_REDIRECT_URI", raising=False)
    assert _creds()["redirect_uri"] == expected


def test_configured_redirect_uri_is_used_in_production(settings, monkeypatch):
    from optionchain.upstox import _creds

    settings.IS_PRODUCTION = True
    monkeypatch.setenv("UPSTOX_REDIRECT_URI", "https://trade.example.test/marketdata/upstox/callback/")
    assert _creds()["redirect_uri"] == "https://trade.example.test/marketdata/upstox/callback/"


def test_code_exchange_refuses_without_redirect_uri(settings, monkeypatch):
    from optionchain import upstox

    settings.IS_PRODUCTION = True
    monkeypatch.setenv("UPSTOX_API_KEY", "test-key-not-real")
    monkeypatch.delenv("UPSTOX_REDIRECT_URI", raising=False)
    with mock.patch.object(upstox.requests, "post", side_effect=AssertionError("must not call Upstox")):
        assert upstox.exchange_code("one-time-code") is None


@pytest.mark.django_db
def test_platform_login_refuses_without_redirect_uri(client, settings, monkeypatch):
    from django.contrib.auth.models import User

    settings.IS_PRODUCTION = True
    monkeypatch.setenv("UPSTOX_API_KEY", "test-key-not-real")
    monkeypatch.delenv("UPSTOX_REDIRECT_URI", raising=False)
    staff = User.objects.create_user("p2_staff", password="pw-for-tests-only", is_staff=True)
    client.force_login(staff)
    r = client.get("/marketdata/upstox/auth/")
    assert r.status_code == 503
    assert b"UPSTOX_REDIRECT_URI" in r.content
    assert b"127.0.0.1" not in r.content


# ── go_live / activate-all ──────────────────────────────────────────────────

@pytest.mark.django_db
def test_go_live_error_hides_internal_detail(client):
    u = _user("p2_golive_err", paper_mode=True, enabled=True)
    client.force_login(u)
    with mock.patch("autotrade.services.live_readiness.live_switch_readiness",
                    side_effect=RuntimeError("db host 10.0.0.5 password=hunter2")):
        r = client.post("/autotrade/api/go-live/", json.dumps({"confirm": True}),
                        content_type="application/json")
    assert r.status_code == 500
    body = r.content.decode()
    assert "hunter2" not in body and "10.0.0.5" not in body
    assert "still in Paper mode" in r.json()["error"]


@pytest.mark.django_db
def test_activate_all_refuses_without_plan(client):
    from autotrade.models import AutoTradeProfile

    u = _user("p2_act_free", paid=False, paper_mode=True, enabled=False)
    client.force_login(u)
    r = client.post("/autotrade/api/activate-all/")
    assert r.status_code == 403 and r.json()["step"] == "subscribe"
    assert AutoTradeProfile.objects.get(user=u).enabled is False


@pytest.mark.django_db
def test_activate_all_refuses_while_kill_switch_on(client):
    from autotrade.models import AutoTradeProfile

    u = _user("p2_act_kill", paper_mode=True, enabled=False, kill_switch=True)
    client.force_login(u)
    r = client.post("/autotrade/api/activate-all/")
    assert r.status_code == 409
    p = AutoTradeProfile.objects.get(user=u)
    assert p.enabled is False and p.kill_switch is True


@pytest.mark.django_db
def test_activate_all_with_plan_enables_and_keeps_paper(client):
    from autotrade.models import AutoTradeProfile

    u = _user("p2_act_ok", paper_mode=True, enabled=False)
    client.force_login(u)
    r = client.post("/autotrade/api/activate-all/")
    assert r.status_code == 200 and r.json()["ok"] is True
    p = AutoTradeProfile.objects.get(user=u)
    assert p.enabled is True and p.paper_mode is True


@pytest.mark.django_db
def test_activate_all_error_hides_internal_detail(client):
    u = _user("p2_act_err", paper_mode=True, enabled=False)
    client.force_login(u)
    with mock.patch("autotrade.models.StrategyDeployment.objects.filter",
                    side_effect=RuntimeError("secret-internal-path /opt/x")):
        r = client.post("/autotrade/api/activate-all/")
    assert r.status_code == 500 and "secret-internal-path" not in r.content.decode()


# ── Production order-IP gate ────────────────────────────────────────────────

@pytest.fixture
def egress(settings):
    from django.core.cache import cache

    from autotrade.services.live_policy import EGRESS_VERIFIED_KEY

    settings.IS_PRODUCTION = True
    settings.UPSTOX_ORDER_PROXY = ""
    settings.UPSTOX_ORDER_EGRESS_IP = "203.0.113.7"
    cache.delete(EGRESS_VERIFIED_KEY)
    yield settings
    cache.delete(EGRESS_VERIFIED_KEY)


def _record(ip, route):
    from django.core.cache import cache

    from autotrade.services.live_policy import EGRESS_VERIFIED_KEY

    cache.set(EGRESS_VERIFIED_KEY, {"ip": ip, "route": route, "at": time.time()}, 600)


@pytest.mark.order_egress_gate
def test_egress_gate_off_outside_production(egress):
    from autotrade.services.live_policy import order_egress_block

    egress.IS_PRODUCTION = False
    egress.UPSTOX_ORDER_EGRESS_IP = ""
    assert order_egress_block() == ""


@pytest.mark.order_egress_gate
@pytest.mark.parametrize("ip, phrase", [("", "not configured"), ("not-an-ip", "fail-closed")])
def test_egress_gate_refuses_missing_or_malformed_ip(egress, ip, phrase):
    from autotrade.services.live_policy import order_egress_block

    egress.UPSTOX_ORDER_EGRESS_IP = ip
    assert phrase in order_egress_block()


@pytest.mark.order_egress_gate
def test_env_ip_alone_is_not_enough(egress):
    from autotrade.services.live_policy import order_egress_block

    assert "not verified" in order_egress_block()


@pytest.mark.order_egress_gate
def test_matching_record_allows_entry(egress):
    from autotrade.services.live_policy import order_egress_block

    _record("203.0.113.7", "direct")
    assert order_egress_block() == ""


@pytest.mark.order_egress_gate
@pytest.mark.parametrize("ip, route, proxy", [
    ("198.51.100.9", "direct", ""),                          # measured a different IP
    ("203.0.113.7", "direct", "http://127.0.0.1:8888"),      # route changed after recording
])
def test_stale_or_mismatched_record_refuses(egress, ip, route, proxy):
    from autotrade.services.live_policy import order_egress_block

    egress.UPSTOX_ORDER_PROXY = proxy
    _record(ip, route)
    assert "no longer matches" in order_egress_block()


@pytest.mark.order_egress_gate
@pytest.mark.django_db(transaction=True)
def test_lock_live_entry_refuses_unverified_order_ip(egress):
    from django.db import transaction

    from autotrade.models import AutoTradeProfile
    from autotrade.services.live_policy import lock_live_entry

    u = _user("p2_egress_lock", paper_mode=False, broker="upstox")
    p = AutoTradeProfile.objects.get(user=u)
    with transaction.atomic():
        reason = lock_live_entry(p, "NIFTY", 23650, "CE")
    assert "order IP is not verified" in reason


@pytest.mark.order_egress_gate
@pytest.mark.parametrize("measured, stored", [("203.0.113.7", True), ("198.51.100.9", False),
                                              ("unreachable (ConnectTimeout)", False)])
def test_ip_check_record_stores_only_an_exact_match(egress, measured, stored):
    from django.core.cache import cache
    from django.core.management import call_command

    from autotrade.services.live_policy import EGRESS_VERIFIED_KEY

    _record("203.0.113.7", "direct")  # a previous good record must not survive a mismatch
    reply = mock.Mock(text=measured)
    with mock.patch("autotrade.management.commands.upstox_ip_check.requests.get", return_value=reply):
        call_command("upstox_ip_check", "--record", stdout=open("/dev/null", "w"))
    rec = cache.get(EGRESS_VERIFIED_KEY)
    assert (rec is not None and rec["ip"] == "203.0.113.7" and rec["route"] == "direct") is stored


# ── service_health FastAPI semantics ────────────────────────────────────────

def _snapshot_without_infra(**kw):
    from autotrade import service_health as sh

    ok = {"ok": True, "name": "x", "detail": ""}
    names = ("check_database", "check_cache", "check_workers", "check_backlog", "check_heartbeats",
             "check_realtime_feed", "check_order_proxy", "check_exit_tasks", "check_live_safety")
    with mock.patch.multiple(sh, **{n: mock.Mock(return_value=dict(ok)) for n in names}), \
         mock.patch.object(sh, "check_fastapi", return_value={"ok": False, "name": "fastapi", "detail": "down"}) as fa:
        return sh.snapshot(app=object(), web=False, **kw), fa


def test_fastapi_not_checked_where_not_deployed(settings):
    settings.SERVICE_HEALTH_FASTAPI = False
    snap, fa = _snapshot_without_infra()
    assert snap["ok"] is True and not fa.called
    assert any(c["name"] == "fastapi" and "not part of this deployment" in c["detail"] for c in snap["checks"])


def test_fastapi_still_checked_by_default(settings):
    settings.SERVICE_HEALTH_FASTAPI = True
    snap, fa = _snapshot_without_infra()
    assert fa.called and snap["ok"] is False


# ── Tunnel test fake proxy ──────────────────────────────────────────────────

def test_fake_proxy_assembles_a_request_split_across_writes():
    from tests.test_healthcheck_tunnel_fastapi import FakeProxy

    want = b"CONNECT api.upstox.com:443 HTTP/1.1\r\nHost: api.upstox.com:443\r\n\r\n"
    p = FakeProxy()
    try:
        s = socket.create_connection(("127.0.0.1", p.port))
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.sendall(want[:-2])
        time.sleep(0.2)
        s.sendall(want[-2:])
        assert s.recv(64).startswith(b"HTTP/1.1 200")
        s.close()
        assert p.received == want
    finally:
        p.close()
