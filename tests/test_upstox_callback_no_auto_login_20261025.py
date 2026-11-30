"""Per-user Upstox callback never logs anyone in (25 Oct 2026, readiness finding A4).

The callback used to call login() when the browser was not signed in. The
signed state is bound to the session, so the only way to reach that branch is
a session that still holds the state while the auth backend refuses its user —
e.g. an account deactivated mid-flow. It then exchanged the code, stored the
token for the deactivated user and called login() for them.
"""
from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.core import signing
from django.test import Client

UPSTOX_SALT = "upstox-oauth-state"


@pytest.mark.django_db
def test_session_holding_state_but_not_signed_in_is_refused_before_any_exchange():
    from autotrade.models import AutoTradeProfile

    user = User.objects.create_user("a4_user", "a4@example.test", "pw-for-tests-only")
    c = Client()
    assert c.login(username="a4_user", password="pw-for-tests-only")
    state = signing.dumps({"uid": user.id, "nonce": "n" * 16}, salt=UPSTOX_SALT)
    sess = c.session
    sess["autotrade_oauth_state"] = state
    sess.save()
    key_before = c.session.session_key
    User.objects.filter(id=user.id).update(is_active=False)    # deactivated mid-flow

    with mock.patch("requests.post", side_effect=AssertionError("must not exchange the code")) as post:
        r = c.get("/marketdata/upstox/callback/", {"code": "auth-code-xyz", "state": state})

    assert r.status_code == 400 and b"not signed in" in r.content
    assert not post.called
    assert not AutoTradeProfile.objects.filter(user=user).exclude(upstox_access_token="").exists()
    assert c.session.session_key == key_before                 # login() would have cycled it


@pytest.mark.django_db
def test_signed_in_owner_still_connects():
    """Positive control: the normal flow is unchanged."""
    from autotrade.models import AutoTradeProfile

    user = User.objects.create_user("a4_ok", "a4ok@example.test", "pw-for-tests-only")
    c = Client()
    assert c.login(username="a4_ok", password="pw-for-tests-only")
    state = signing.dumps({"uid": user.id, "nonce": "m" * 16}, salt=UPSTOX_SALT)
    sess = c.session
    sess["autotrade_oauth_state"] = state
    sess.save()
    resp = mock.MagicMock()
    resp.json.return_value = {"access_token": "mock-token-not-real"}
    with mock.patch("requests.post", return_value=resp), \
            mock.patch("autotrade.services.broker_accounts.upstox_account_taken", return_value=""):
        r = c.get("/marketdata/upstox/callback/", {"code": "auth-code-xyz", "state": state})

    assert r.status_code == 302 and r["Location"].endswith("/autotrade/broker-setup/")
    assert AutoTradeProfile.objects.get(user=user).upstox_access_token == "mock-token-not-real"


def test_callback_source_has_no_login_call():
    import inspect

    from marketdata import views

    src = inspect.getsource(views.upstox_callback)
    assert "auth_login" not in src and "login(request" not in src


@pytest.mark.django_db
def test_anonymous_session_holding_a_valid_state_is_refused():
    """Never signed in at all: same refusal, no exchange, no login."""
    user = User.objects.create_user("a4_anon", "a4anon@example.test", "pw-for-tests-only")
    c = Client()
    state = signing.dumps({"uid": user.id, "nonce": "p" * 16}, salt=UPSTOX_SALT)
    sess = c.session
    sess["autotrade_oauth_state"] = state
    sess.save()

    with mock.patch("requests.post", side_effect=AssertionError("must not exchange the code")) as post:
        r = c.get("/marketdata/upstox/callback/", {"code": "auth-code-xyz", "state": state})

    assert r.status_code == 400 and not post.called
    assert "_auth_user_id" not in c.session
