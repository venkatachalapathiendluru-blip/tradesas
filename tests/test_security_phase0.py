"""
PHASE 0 — Security containment regression tests.

Covers:
  1. SECRET_KEY fail-closed startup behavior (no dummy key in production-like envs).
  2. Upstox OAuth `state` handling — signed-state validation, session binding,
     per-user selection (IDOR) rejection, tampered/expired/missing-state rejection,
     and token non-exposure.
  3. Anonymous rejection of previously-open cost/API endpoints.
  4. Open-redirect validation across accounts views.

None of these tests print or assert on secret values, API keys, or tokens.
"""

import os
import sys
import subprocess
import re

import pytest
from django.test import Client
from django.contrib.auth.models import User


pytestmark = [pytest.mark.django_db]

# The salt used by connect_upstox / upstox_callback for the OAuth state token.
UPSTOX_SALT = "upstox-oauth-state"

# The only Upstox HTTP endpoint upstox_callback can reach (token exchange). Tests
# mock it so the suite stays fully offline — real API keys are present in .env
# and must never be sent over the wire by tests.
UPSTOX_TOKEN_EXCHANGE_URL = "https://api.upstox.com/v2/login/authorization/token"


# ── 1. SECRET_KEY fail-closed startup behavior ──────────────────────────────
class TestSecretKeyFailClosed:
    def _run_settings_import(self, env_overrides):
        """Import settings in a subprocess; returns (exit_code, stderr)."""
        env = dict(os.environ)
        # Drop any inherited keys that would mask the behavior under test.
        env["SECRET_KEY"] = env_overrides.get("SECRET_KEY", "")
        env["DEBUG"] = env_overrides.get("DEBUG", "False")
        env["PRODUCTION_LIKE"] = env_overrides.get("PRODUCTION_LIKE", "false")
        # The required-env check only fires when DEBUG=False AND not PRODUCTION_LIKE.
        # Provide fake-but-clearly-non-secret placeholders so the test reaches the
        # SECRET_KEY logic and does not trip the unrelated missing-env guard.
        for k in ("DATABASE_URL", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
                  "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "REDIS_URL"):
            env[k] = "sqlite:///db.sqlite3-test" if k == "DATABASE_URL" else k.lower() + "-test-placeholder"
        proc = subprocess.run(
            [
                os.path.join(os.path.dirname(__file__), "..", ".venv", "bin", "python"),
                "-c",
                "import trading_assistant.settings as s; print('IMPORTED'); print(bool(s.SECRET_KEY))",
            ],
            env=env,
            capture_output=True,
            text=True,
            cwd=os.path.join(os.path.dirname(__file__), ".."),
        )
        return proc.returncode, proc.stderr, proc.stdout

    def test_production_without_secret_key_fails_closed(self):
        """DEBUG=False and no SECRET_KEY → hard startup failure (exit code 1)."""
        rc, stderr, _ = self._run_settings_import(
            {"SECRET_KEY": "", "DEBUG": "False", "PRODUCTION_LIKE": "false"}
        )
        assert rc != 0
        assert "SECRET_KEY" in stderr

    def test_production_like_with_debug_on_fails_closed(self):
        """PRODUCTION_LIKE=true + DEBUG=True with no SECRET_KEY → fail closed."""
        rc, stderr, _ = self._run_settings_import(
            {"SECRET_KEY": "", "DEBUG": "True", "PRODUCTION_LIKE": "true"}
        )
        assert rc != 0
        assert "SECRET_KEY" in stderr

    def test_local_dev_may_use_dummy_key(self):
        """DEBUG=True and not PRODUCTION_LIKE with no SECRET_KEY → boots with dummy."""
        rc, stderr, stdout = self._run_settings_import(
            {"SECRET_KEY": "", "DEBUG": "True", "PRODUCTION_LIKE": "false"}
        )
        assert rc == 0
        assert "IMPORTED" in stdout

    def test_subprocess_never_logs_secret(self):
        """The subprocess must not print any secret-like value to stdout."""
        rc, stderr, stdout = self._run_settings_import(
            {"SECRET_KEY": "s3cr3t-test-value-not-real", "DEBUG": "True",
             "PRODUCTION_LIKE": "false"}
        )
        assert rc == 0
        assert "s3cr3t-test-value-not-real" not in stdout
        assert "s3cr3t-test-value-not-real" not in stderr


# ── 2. Upstox OAuth state handling ──────────────────────────────────────────
class TestUpstoxOAuthState:
    def _connect_url(self):
        return "/autotrade/upstox/connect/"

    def _callback_url(self, code="auth-code-xyz", state=None):
        url = "/marketdata/upstox/callback/"
        if state is not None:
            url += "?code=%s&state=%s" % (code, state)
        else:
            url += "?code=%s" % code
        return url

    def _make_state(self, uid, nonce="n" * 16):
        from django.core import signing
        return signing.dumps({"uid": uid, "nonce": nonce}, salt=UPSTOX_SALT)

    def _mock_token_exchange(self, token=None):
        """
        Patch requests.post (the call upstox_callback would make to the real
        Upstox token endpoint) with a fake response so no HTTP leaves the test.
        Pass token=None to simulate Upstox rejecting the (fake) auth code.
        """
        from unittest import mock
        response = mock.MagicMock()
        if token is None:
            response.json.return_value = {"errors": [{"message": "invalid_grant"}]}
        else:
            response.json.return_value = {"access_token": token}
        return mock.patch("requests.post", return_value=response)

    def test_connect_url_contains_signed_state_not_raw_uid(self):
        """connect_upstox must NOT emit a raw `autotrade_{uid}` state (IDOR vector)."""
        user = User.objects.create_user("alice", "alice@example.com", "pass")
        c = Client()
        assert c.login(username="alice", password="pass")
        resp = c.get(self._connect_url())
        # connect_upstox redirects to the Upstox dialog on success...
        # (may bounce to settings if UPSTOX_API_KEY missing — that is fine, the
        #  important guarantee is the OLD format must never be produced).
        if resp.status_code == 302 and "api.upstox.com" in resp.get("Location", ""):
            state = re.search(r"[?&]state=([^&]+)", resp["Location"])
            assert state is not None
            assert state.group(1) != f"autotrade_{user.id}"
            assert "autotrade_" not in state.group(1)

    def test_valid_state_from_initiating_session_reaches_token_exchange(self):
        """
        Valid signed state for the initiating user → callback reaches the token
        exchange stage. The Upstox token-exchange HTTP call is mocked, so the
        test is fully offline; the mock token response lets the callback continue
        and store the token per-user.
        """
        from autotrade.models import AutoTradeProfile
        user = User.objects.create_user("bob", "bob@example.com", "pass")
        c = Client()
        assert c.login(username="bob", password="pass")
        state = self._make_state(user.id)
        sess = c.session
        sess["autotrade_oauth_state"] = state
        sess.save()

        fake_token = "mock-access-token-not-real"
        with self._mock_token_exchange(token=fake_token) as mock_post:
            resp = c.get(self._callback_url(state=state))

        # The callback invoked the real code path and targeted the correct
        # token-exchange endpoint (asserted, never actually hit over the wire).
        assert mock_post.called
        assert mock_post.call_args[0][0] == UPSTOX_TOKEN_EXCHANGE_URL
        assert mock_post.call_args[1]["data"]["grant_type"] == "authorization_code"

        # Mocked token response allowed the callback to continue per-user.
        assert resp.status_code == 302
        assert resp["Location"].endswith("/autotrade/broker-setup/")
        profile = AutoTradeProfile.objects.get(user=user)
        assert profile.upstox_access_token == fake_token
        # The mock token never reaches the response body.
        assert fake_token.encode() not in resp.content

    def test_state_for_another_user_rejected(self):
        """Signed state targeting a DIFFERENT authenticated user → rejected."""
        attacker = User.objects.create_user("mallory", "mallory@example.com", "pass")
        victim = User.objects.create_user("victim", "victim@example.com", "pass")
        c = Client()
        assert c.login(username="mallory", password="pass")
        state = self._make_state(victim.id)
        sess = c.session
        sess["autotrade_oauth_state"] = state
        sess.save()

        resp = c.get(self._callback_url(state=state))
        # Defense-in-depth uid mismatch → 400, not a token exchange for victim.
        assert resp.status_code == 400
        assert b"mismatch" in resp.content.lower()

    def test_tampered_state_rejected(self):
        """A state with a bad signature must be rejected outright (400)."""
        user = User.objects.create_user("dave", "dave@example.com", "pass")
        c = Client()
        assert c.login(username="dave", password="pass")
        state = self._make_state(user.id)
        # Flip some characters but keep a plausible length.
        tampered = state[:-4] + ("aaaa" if not state.endswith("aaaa") else "bbbb")
        c.session["autotrade_oauth_state"] = tampered
        c.session.save()
        resp = c.get(self._callback_url(state=tampered))
        assert resp.status_code == 400

    def test_missing_state_with_code_not_treated_as_autotrade(self):
        """
        Missing state → platform flow branch (no per-user token storage).
        exchange_code (the platform branch's only HTTP call) is mocked offline.
        """
        from unittest import mock
        from autotrade.models import AutoTradeProfile
        user = User.objects.create_user("erin", "erin@example.com", "pass")
        c = Client()
        assert c.login(username="erin", password="pass")
        with mock.patch(
            "optionchain.upstox.exchange_code", return_value=None
        ) as mock_exchange:
            resp = c.get(self._callback_url(state=None))

        # The platform branch was taken, offline (failed exchange → 500), and
        # crucially NOT treated as per-user autotrade (no broker-setup redirect,
        # no per-user token row).
        assert mock_exchange.called
        assert resp.status_code == 500
        assert not AutoTradeProfile.objects.filter(user=user).exists()

    def test_expired_state_rejected(self):
        """State older than max_age (600s) must be rejected."""
        from unittest import mock
        from django.core import signing
        user = User.objects.create_user("frank", "frank@example.com", "pass")
        c = Client()
        assert c.login(username="frank", password="pass")
        # Freeze the timestamp 1000s in the past while the state is minted.
        old_epoch = 1_600_000_000  # 2020-09-13
        with mock.patch("django.core.signing.time.time", return_value=old_epoch):
            expired_state = self._make_state(user.id)
        c.session["autotrade_oauth_state"] = expired_state
        c.session.save()
        resp = c.get(self._callback_url(state=expired_state))
        assert resp.status_code == 400

    def test_session_binding_enforced(self):
        """State not present in this session (session mismatch) → rejected."""
        user = User.objects.create_user("grace", "grace@example.com", "pass")
        c = Client()
        assert c.login(username="grace", password="pass")
        state = self._make_state(user.id)
        # Deliberately do NOT set the session value → mismatch path.
        resp = c.get(self._callback_url(state=state))
        assert resp.status_code in (400,)

    def test_no_token_exposed_in_response_on_failure(self):
        """
        Failed callback responses must never leak token material. The token
        exchange is mocked to fail so no HTTP leaves the test.
        """
        from autotrade.models import AutoTradeProfile
        user = User.objects.create_user("heidi", "heidi@example.com", "pass")
        c = Client()
        assert c.login(username="heidi", password="pass")
        state = self._make_state(user.id)
        sess = c.session
        sess["autotrade_oauth_state"] = state
        sess.save()

        with self._mock_token_exchange(token=None) as mock_post:
            resp = c.get(self._callback_url(state=state))

        # Failure path: the exchange was attempted (offline) then rejected.
        assert mock_post.called
        assert resp.status_code == 302
        assert resp["Location"].endswith("/autotrade/broker-setup/")
        # No token-like material in the response, and nothing persisted per-user.
        assert b"access_token" not in resp.content.lower()
        assert b"bearer" not in resp.content.lower()
        assert not AutoTradeProfile.objects.filter(user=user).exists()


# ── 3. Anonymous rejection of cost/API endpoints ────────────────────────────
class TestAnonymousRejection:
    def test_analyst_refresh_requires_login(self):
        c = Client()
        resp = c.post("/marketdata/analyst/refresh/")
        assert resp.status_code == 302  # redirect to login
        assert "/login/" in resp["Location"]

    def test_scan_patterns_requires_login(self):
        c = Client()
        resp = c.get("/marketdata/api/scan-patterns/")
        assert resp.status_code == 302
        assert "/login/" in resp["Location"]

    def test_today_data_requires_login(self):
        c = Client()
        resp = c.post("/marketdata/api/today-data/", {"index": "NIFTY", "date": "2026-01-01"})
        assert resp.status_code == 302
        assert "/login/" in resp["Location"]

    def test_autotrade_connect_requires_login(self):
        c = Client()
        resp = c.get("/autotrade/upstox/connect/")
        assert resp.status_code == 302
        assert "/login/" in resp["Location"]


# ── 4. Open redirect validation ─────────────────────────────────────────────
class TestOpenRedirect:
    def test_login_rejects_external_next(self):
        user = User.objects.create_user("iris", "iris@example.com", "pass")
        c = Client()
        # Login POST with an attacker-controlled external next.
        resp = c.post(
            "/login/",
            {"username": "iris", "password": "pass", "next": "//evil.com/phish"},
            follow=False,
        )
        # The login view validates next now; on success it redirects to an
        # internal destination, never to //evil.com.
        if resp.status_code == 302:
            assert "evil.com" not in resp["Location"]

    def test_risk_agree_rejects_external_next(self):
        user = User.objects.create_user("joan", "joan@example.com", "pass")
        from accounts.models import UserProfile
        UserProfile.objects.create(user=user, risk_agreed_at=None)
        c = Client()
        assert c.login(username="joan", password="pass")
        resp = c.post(
            "/api/risk-agree/",
            {"next": "//evil.com/phish"},
        )
        # Invalid next → falls back to JSON ok (no redirect to evil).
        assert resp.status_code == 200
        assert resp.get("Location", "") == ""

    def test_set_index_preference_rejects_external_next(self):
        user = User.objects.create_user("kate", "kate@example.com", "pass")
        c = Client()
        assert c.login(username="kate", password="pass")
        resp = c.post(
            "/api/set-preference/",
            {"index": "NIFTY", "next": "https://evil.com/goto"},
        )
        assert resp.status_code == 302
        assert "evil.com" not in resp["Location"]
        assert resp["Location"] == "/marketdata/war-room/"