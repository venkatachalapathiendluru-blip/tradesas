"""Platform Upstox OAuth (shared data-feed token): authorization + state.

Before 2026-10-13 /marketdata/upstox/auth/ needed no login and the callback
treated any request without a signed per-user state as the platform flow, so
anyone who reached the callback with a code for their own Upstox account
replaced the token behind every user's prices. Now:
  - only staff may start or finish the platform flow;
  - upstox_auth issues a random, signed state stored in the session;
  - the callback needs that exact state (single use, 10 min, same user).
All provider calls are mocked; no test uses a real credential.
"""
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core import signing

pytestmark = [pytest.mark.django_db]

AUTH = "/marketdata/upstox/auth/"
CALLBACK = "/marketdata/upstox/callback/"
FAKE_TOKEN = "fake-platform-token-not-real"


@pytest.fixture(autouse=True)
def _test_key(monkeypatch):
    monkeypatch.setenv("UPSTOX_API_KEY", "test-only-upstox-key")


@pytest.fixture
def staff(django_user_model):
    return django_user_model.objects.create_user("plat_staff", password="pw", is_staff=True)


@pytest.fixture
def member(django_user_model):
    return django_user_model.objects.create_user("plat_member", password="pw")


def _start(client):
    """Run upstox_auth; return the state it sent to Upstox."""
    r = client.get(AUTH)
    assert r.status_code == 302
    return parse_qs(urlsplit(r["Location"]).query)["state"][0]


@pytest.fixture
def exchange():
    with mock.patch("optionchain.upstox.exchange_code", return_value=FAKE_TOKEN) as m, \
         mock.patch("marketdata.views._sync_upstox_token"), \
         mock.patch("optionchain.data_cache._refresh_one"):
        yield m


# ── who may start ────────────────────────────────────────────────────────────

def test_anonymous_cannot_start_platform_auth(client):
    r = client.get(AUTH)
    assert r.status_code == 302 and "/login/" in r["Location"]


def test_non_staff_cannot_start_platform_auth(client, member):
    client.force_login(member)
    r = client.get(AUTH)
    assert r.status_code == 403
    assert "api.upstox.com" not in r.get("Location", "")


def test_staff_start_sends_a_signed_session_bound_state(client, staff):
    from marketdata.views import PLATFORM_OAUTH_SALT, PLATFORM_OAUTH_SESSION_KEY

    client.force_login(staff)
    state = _start(client)
    assert client.session[PLATFORM_OAUTH_SESSION_KEY] == state
    payload = signing.loads(state, salt=PLATFORM_OAUTH_SALT)
    assert payload["uid"] == staff.id and len(payload["nonce"]) >= 24
    assert _start(client) != state            # a fresh random nonce every time


# ── callback ─────────────────────────────────────────────────────────────────

def test_valid_staff_callback_stores_the_token(client, staff, exchange):
    client.force_login(staff)
    state = _start(client)
    r = client.get(CALLBACK, {"code": "c0de", "state": state})
    assert r.status_code == 302 and r["Location"].endswith("/marketdata/war-room/")
    exchange.assert_called_once_with("c0de")
    assert FAKE_TOKEN.encode() not in r.content


def test_missing_state_is_rejected(client, staff, exchange):
    client.force_login(staff)
    _start(client)
    r = client.get(CALLBACK, {"code": "c0de"})
    assert r.status_code == 400 and not exchange.called


def test_anonymous_attacker_code_cannot_replace_the_platform_token(client, exchange):
    """The reported attack: a stranger brings a code for their own account."""
    for params in ({"code": "attacker"}, {"code": "attacker", "state": "x"}):
        r = client.get(CALLBACK, params)
        assert r.status_code == 400
    assert not exchange.called


def test_mismatched_state_is_rejected(client, staff, exchange):
    from marketdata.views import PLATFORM_OAUTH_SALT

    client.force_login(staff)
    _start(client)
    other = signing.dumps({"kind": "platform", "uid": staff.id, "nonce": "z" * 32}, salt=PLATFORM_OAUTH_SALT)
    r = client.get(CALLBACK, {"code": "c0de", "state": other})
    assert r.status_code == 400 and not exchange.called


def test_forged_state_is_rejected(client, staff, exchange):
    client.force_login(staff)
    state = _start(client)
    r = client.get(CALLBACK, {"code": "c0de", "state": state[:-3] + "AAA"})
    assert r.status_code == 400 and not exchange.called


def test_replayed_state_is_rejected(client, staff, exchange):
    client.force_login(staff)
    state = _start(client)
    assert client.get(CALLBACK, {"code": "c0de", "state": state}).status_code == 302
    r = client.get(CALLBACK, {"code": "c0de-again", "state": state})
    assert r.status_code == 400
    assert exchange.call_count == 1


def test_expired_state_is_rejected(client, staff, exchange):
    from marketdata.views import PLATFORM_OAUTH_SALT, PLATFORM_OAUTH_SESSION_KEY

    client.force_login(staff)
    with mock.patch("django.core.signing.time.time", return_value=1_600_000_000):
        old = signing.dumps({"kind": "platform", "uid": staff.id, "nonce": "o" * 32}, salt=PLATFORM_OAUTH_SALT)
    sess = client.session
    sess[PLATFORM_OAUTH_SESSION_KEY] = old
    sess.save()
    r = client.get(CALLBACK, {"code": "c0de", "state": old})
    assert r.status_code == 400 and not exchange.called


def test_state_from_another_browser_session_is_rejected(client, staff, exchange, django_user_model):
    """A state issued to one staff session cannot be completed in another."""
    from django.test import Client

    client.force_login(staff)
    state = _start(client)
    other_staff = django_user_model.objects.create_user("plat_staff2", password="pw", is_staff=True)
    other = Client()
    other.force_login(other_staff)
    r = other.get(CALLBACK, {"code": "c0de", "state": state})
    assert r.status_code == 400 and not exchange.called


def test_non_staff_cannot_complete_even_with_a_valid_state(client, member, exchange):
    """Defence in depth: a valid platform state planted in a member's session
    (e.g. issued before their staff flag was removed) still cannot store."""
    from marketdata.views import PLATFORM_OAUTH_SALT, PLATFORM_OAUTH_SESSION_KEY

    client.force_login(member)
    state = signing.dumps({"kind": "platform", "uid": member.id, "nonce": "m" * 32}, salt=PLATFORM_OAUTH_SALT)
    sess = client.session
    sess[PLATFORM_OAUTH_SESSION_KEY] = state
    sess.save()
    r = client.get(CALLBACK, {"code": "c0de", "state": state})
    assert r.status_code == 403 and not exchange.called


def test_state_for_another_staff_user_is_rejected(client, staff, exchange, django_user_model):
    from marketdata.views import PLATFORM_OAUTH_SALT, PLATFORM_OAUTH_SESSION_KEY

    other = django_user_model.objects.create_user("plat_staff3", password="pw", is_staff=True)
    client.force_login(staff)
    state = signing.dumps({"kind": "platform", "uid": other.id, "nonce": "q" * 32}, salt=PLATFORM_OAUTH_SALT)
    sess = client.session
    sess[PLATFORM_OAUTH_SESSION_KEY] = state
    sess.save()
    r = client.get(CALLBACK, {"code": "c0de", "state": state})
    assert r.status_code == 403 and not exchange.called


def test_per_user_state_cannot_write_the_platform_token(client, member, exchange):
    """A user's AutoTrade state stays on the per-user branch — it can never
    reach the platform store."""
    client.force_login(member)
    state = signing.dumps({"uid": member.id, "nonce": "u" * 16}, salt="upstox-oauth-state")
    sess = client.session
    sess["autotrade_oauth_state"] = state
    sess.save()
    resp = mock.MagicMock()
    resp.json.return_value = {"errors": [{"message": "invalid_grant"}]}
    with mock.patch("requests.post", return_value=resp):
        r = client.get(CALLBACK, {"code": "c0de", "state": state})
    assert r["Location"].endswith("/autotrade/broker-setup/")
    assert not exchange.called


def test_error_parameter_is_escaped(client):
    r = client.get(CALLBACK, {"error": "<script>alert(1)</script>"})
    assert r.status_code == 400
    # The page has its own <script> tags; the injected one must be escaped.
    assert b"<script>alert(1)" not in r.content and b"&lt;script&gt;alert(1)" in r.content


def test_codes_and_tokens_are_not_logged(client, staff, exchange, caplog):
    client.force_login(staff)
    state = _start(client)
    with caplog.at_level("DEBUG"):
        client.get(CALLBACK, {"code": "secret-auth-code-123", "state": state})
        client.get(CALLBACK, {"code": "secret-auth-code-456", "state": "bad"})
    assert "secret-auth-code" not in caplog.text
    assert FAKE_TOKEN not in caplog.text


# ── localhost vs 127.0.0.1: start on the callback host (2026-10-14) ──────────
# Upstox returns to UPSTOX_REDIRECT_URI's host; a flow started on the other
# local alias stored its state in a different session cookie, so every
# callback was rejected as "state mismatch".

REDIRECT_URI = "http://127.0.0.1:8002/marketdata/upstox/callback/"


@pytest.mark.parametrize("path", [AUTH, "/autotrade/upstox/connect/"])
def test_flow_started_on_other_local_alias_moves_to_callback_host(client, staff, monkeypatch, path):
    monkeypatch.setenv("UPSTOX_REDIRECT_URI", REDIRECT_URI)
    client.force_login(staff)
    r = client.get(path, HTTP_HOST="localhost:8002")
    assert r.status_code == 302 and r["Location"] == f"http://127.0.0.1:8002{path}"
    assert "upstox_platform_oauth_state" not in client.session
    assert "autotrade_oauth_state" not in client.session


def test_flow_on_callback_host_issues_state(client, staff, monkeypatch):
    monkeypatch.setenv("UPSTOX_REDIRECT_URI", REDIRECT_URI)
    client.force_login(staff)
    r = client.get(AUTH, HTTP_HOST="127.0.0.1:8002")
    assert r.status_code == 302 and r["Location"].startswith("https://")
    assert client.session["upstox_platform_oauth_state"]
