"""New-user Broker Setup (2026-10-24).

A signed-in user who opened /marketdata/upstox/auth/ got a bare 403 line,
and Broker Setup itself was behind the paywall, so new users could not see
how connecting works. Now:
  * Broker Setup is viewable by any signed-in user (saving limits stays paid);
  * the platform data-feed link explains the two connections, staff only flow;
  * brokers this server cannot connect are shown as "not available yet" and
    their connect views refuse;
  * the per-user Upstox callback handles denial / duplicates / errors and a
    connection never turns AutoTrade on or places an order.
All provider calls are mocked; no test uses a real credential.
"""
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import User

pytestmark = [pytest.mark.django_db]

SETUP = "/autotrade/broker-setup/"
FEED = "/marketdata/upstox/auth/"
CALLBACK = "/marketdata/upstox/callback/"
FAKE_TOKEN = "fake-user-token-not-real"


def _profile(u):
    from autotrade.models import AutoTradeProfile

    return AutoTradeProfile.objects.get_or_create(user=u)[0]


def _paid(u):
    import datetime as dt

    from accounts.models import Subscription
    from django.utils import timezone

    Subscription.objects.update_or_create(
        user=u, defaults={"plan": "monthly", "status": "active",
                          "active_until": timezone.now() + dt.timedelta(days=30)})
    return u


@pytest.fixture
def member():
    return User.objects.create_user("bs_member", password="pw-for-tests-only")


@pytest.fixture
def upstox_env(monkeypatch):
    monkeypatch.setenv("UPSTOX_API_KEY", "test-only-upstox-key")
    monkeypatch.setenv("UPSTOX_API_SECRET", "test-only-upstox-secret")
    monkeypatch.setenv("UPSTOX_REDIRECT_URI", "http://testserver/marketdata/upstox/callback/")


@pytest.fixture
def no_upstox_env(monkeypatch):
    for k in ("UPSTOX_API_KEY", "UPSTOX_API_SECRET", "UPSTOX_REDIRECT_URI"):
        monkeypatch.delenv(k, raising=False)


# ── who can open Broker Setup ────────────────────────────────────────────────

def test_anonymous_is_sent_to_login(client):
    r = client.get(SETUP)
    assert r.status_code == 302 and "/login/" in r["Location"]


def test_free_user_sees_broker_setup_and_guide(client, member):
    client.force_login(member)
    r = client.get(SETUP)
    html = r.content.decode()
    assert r.status_code == 200
    assert "How broker setup works" in html
    assert "Connecting never starts trading" in html
    assert "needs an active plan or free trial" in html   # save is locked, not hidden


def test_free_user_cannot_save_limits(client, member):
    client.force_login(member)
    client.post(SETUP, {"paper_mode": "1", "lots": "7", "max_trades": "1",
                        "loss_limit": "3000", "indices": ["NIFTY"]})
    assert _profile(member).lots_per_trade != 7


def test_paid_user_saves_limits(client, member):
    client.force_login(_paid(member))
    r = client.post(SETUP, {"paper_mode": "1", "lots": "3", "max_trades": "1",
                            "loss_limit": "3000", "indices": ["NIFTY"]})
    assert r.status_code == 302 and _profile(member).lots_per_trade == 3


# ── platform data feed stays administrator-managed ───────────────────────────

def test_platform_feed_link_explains_instead_of_blank_403(client, member, upstox_env):
    client.force_login(member)
    r = client.get(FEED)
    html = r.content.decode()
    assert r.status_code == 403
    assert "api.upstox.com" not in r.get("Location", "")
    assert "managed by an administrator" in html
    assert 'href="/autotrade/broker-setup/"' in html
    assert "upstox_platform_oauth_state" not in client.session


def test_header_broker_button_sends_members_to_their_own_setup(client, member):
    client.force_login(member)
    html = client.get(SETUP).content.decode()
    assert "window.location='/autotrade/broker-setup/'" in html
    assert "window.location='/marketdata/upstox/auth/'" not in html


def test_staff_still_starts_the_platform_flow(client, upstox_env):
    staff = User.objects.create_user("bs_staff", password="pw-for-tests-only", is_staff=True)
    client.force_login(staff)
    r = client.get(FEED)
    assert r.status_code == 302 and "upstox.com" in r["Location"]


# ── only brokers this server can really connect ──────────────────────────────

def test_upstox_without_platform_app_is_not_offered(client, member, no_upstox_env):
    client.force_login(member)
    html = client.get(SETUP).content.decode()
    assert "Upstox login is not set up on this server yet" in html
    r = client.get("/autotrade/upstox/connect/")
    assert r.status_code == 302 and r["Location"].endswith(SETUP)
    assert "autotrade_oauth_state" not in client.session


def test_icici_connect_is_refused_and_stores_nothing(client, member):
    client.force_login(member)
    r = client.post("/autotrade/icici/connect/", {"api_key": "K", "api_secret": "S"})
    assert r.status_code == 302 and r["Location"].endswith(SETUP)
    p = _profile(member)
    assert (p.icici_api_key, p.icici_api_secret) == ("", "")


def test_unavailable_reason_reports_missing_sdk():
    from autotrade.services import broker_accounts as ba

    with mock.patch("importlib.util.find_spec", return_value=None):
        assert "not available on this server" in ba.unavailable_reason("kite")
    assert ba.unavailable_reason("nope") == "Unknown broker."


def test_failed_angel_one_login_saves_no_secrets(client, member):
    client.force_login(member)
    fake = mock.MagicMock()
    fake.return_value.generateSession.return_value = {"message": "Invalid totp"}
    with mock.patch("SmartApi.SmartConnect", fake), \
         mock.patch("pyotp.TOTP") as totp:
        totp.return_value.now.return_value = "123456"
        client.post("/autotrade/angelone/connect/", {
            "api_key": "AK", "client_id": "C1", "mpin": "1234", "totp_secret": "BASE32SECRET"})
    p = _profile(member)
    assert (p.angel_one_pin, p.angel_one_totp_secret, p.angel_one_access_token) == ("", "", "")


# ── cross-user isolation ─────────────────────────────────────────────────────

def test_disconnect_only_touches_the_signed_in_user(client, member):
    other = User.objects.create_user("bs_other", password="pw-for-tests-only")
    po = _profile(other)
    po.dhan_client_id, po.dhan_access_token, po.broker = "OTHERID", "other-tok", "dhan"
    po.save()
    client.force_login(member)
    # A user id in the payload is ignored: disconnect acts on request.user.
    client.post("/autotrade/dhan/disconnect/", {"user_id": other.id, "user": other.id})
    assert _profile(other).dhan_access_token == "other-tok"
    html = client.get(SETUP).content.decode()
    assert "OTHERID" not in html and "OT••••" not in html


# ── per-user Upstox OAuth callback ───────────────────────────────────────────

def _start_user_flow(client):
    r = client.get("/autotrade/upstox/connect/")
    assert r.status_code == 302 and r["Location"].startswith("https://api.upstox.com/")
    return parse_qs(urlsplit(r["Location"]).query)["state"][0]


def _token_reply(token=FAKE_TOKEN):
    resp = mock.MagicMock()
    resp.json.return_value = {"access_token": token} if token else {"errors": [{"message": "invalid_grant"}]}
    return mock.patch("requests.post", return_value=resp)


@pytest.fixture
def no_side_effects():
    with mock.patch("marketdata.views._sync_upstox_token"), \
         mock.patch("autotrade.services.broker_account.refresh_funds"):
        yield


def test_connect_stores_token_but_never_enables_trading(client, member, upstox_env, no_side_effects):
    from autotrade.models import AutoTrade

    client.force_login(member)
    state = _start_user_flow(client)
    with _token_reply() as post, \
         mock.patch("autotrade.services.broker_adapter.get_broker_adapter") as adapter:
        r = client.get(CALLBACK, {"code": "c0de", "state": state}, follow=True)
    p = _profile(member)
    assert p.upstox_access_token == FAKE_TOKEN
    assert p.enabled is False and p.paper_mode is True
    assert post.call_count == 1                        # only the token exchange
    assert not adapter.called and AutoTrade.objects.filter(user=member).count() == 0
    html = r.content.decode()
    assert "AutoTrade is still off" in html and FAKE_TOKEN not in html


def test_duplicate_callback_is_rejected(client, member, upstox_env, no_side_effects):
    client.force_login(member)
    state = _start_user_flow(client)
    with _token_reply() as post:
        client.get(CALLBACK, {"code": "c0de", "state": state})
        r = client.get(CALLBACK, {"code": "c0de", "state": state})
    assert r.status_code == 400 and b"already used" in r.content
    assert post.call_count == 1


def test_user_denial_returns_to_setup_and_connects_nothing(client, member, upstox_env):
    client.force_login(member)
    state = _start_user_flow(client)
    with _token_reply() as post:
        r = client.get(CALLBACK, {"error": "access_denied", "state": state}, follow=True)
    assert r.redirect_chain[-1][0].endswith(SETUP)
    assert b"cancelled or declined" in r.content
    assert not post.called and _profile(member).upstox_access_token == ""
    assert "autotrade_oauth_state" not in client.session


def test_provider_error_detail_is_not_shown(client, member, upstox_env, no_side_effects):
    client.force_login(member)
    state = _start_user_flow(client)
    with mock.patch("requests.post", side_effect=RuntimeError("secret-detail-xyz")):
        r = client.get(CALLBACK, {"code": "c0de", "state": state}, follow=True)
    assert b"secret-detail-xyz" not in r.content
    assert b"Upstox connection failed" in r.content
    assert _profile(member).upstox_access_token == ""


def test_expired_session_is_shown(client, member):
    import datetime as dt

    from django.utils import timezone

    p = _profile(member)
    p.upstox_access_token, p.broker = "old-tok", "upstox"
    p.upstox_connected_at = timezone.now() - dt.timedelta(days=2)
    p.save()
    client.force_login(member)
    html = client.get(SETUP).content.decode()
    assert "Session expired" in html and "old-tok" not in html
