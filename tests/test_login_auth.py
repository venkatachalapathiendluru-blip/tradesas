"""Login surface: quick-PIN brute-force protection, and the options that were
removed from the sign-in card.

There were no tests anywhere for the user login surface — not password login,
not PIN login, not the middleware. These cover the parts this change touched.
"""
import datetime as dt

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from accounts import pin_security
from accounts.models import UserProfile, UserAuditLog

User = get_user_model()


@pytest.fixture(autouse=True)
def isolated_rate_limits():
    """Run the throttle on a private in-process cache.

    Two reasons this is not optional: the counters live in the shared Redis
    (KEY_PREFIX "ta"), so without this every test in the file inherits the
    previous test's failures and lockouts, and 429s would bleed into the dev
    server's counters for this machine's IP.
    """
    from django.core.cache import cache
    from django.test import override_settings

    with override_settings(
        CACHES={
            "default": {
                "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                "LOCATION": "login-auth-tests",
            }
        }
    ):
        cache.clear()
        yield
        cache.clear()


@pytest.fixture
def user(db):
    u = User.objects.create_user(
        "trader1", email="trader1@example.com", password="Sup3rSecret!"
    )
    profile, _ = UserProfile.objects.get_or_create(user=u)
    profile.set_login_pin("4821")
    profile.save()
    return u


@pytest.fixture
def anon(db):
    return Client()


def _pin(client, email, pin, **extra):
    return client.post(
        "/auth/pin/",
        data={"email": email, "pin": pin},
        content_type="application/json",
        **extra,
    )


def _skip_cooldown(*user_ids):
    """Drop the 30s per-account pause so a test can act out several guesses.

    A real user takes ~2 minutes to accumulate 5 failures, which no test will
    sit through. This is the only place the wait is short-circuited.
    """
    for uid in user_ids:
        cache.delete(f"pinlogin:cool:{uid}")


def _guess(client, email, pin, user=None):
    if user is not None:
        _skip_cooldown(user.pk)
    return _pin(client, email, pin)


# ── PIN login: works ────────────────────────────────────────────────────────

@pytest.mark.django_db
def test_correct_pin_creates_a_session(user, anon):
    r = _pin(anon, "trader1@example.com", "4821")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert "_auth_user_id" in anon.session


@pytest.mark.django_db
def test_username_also_identifies_the_account(user, anon):
    """The form accepts a short handle, not just a full email address."""
    assert _pin(anon, "trader1", "4821").json()["ok"] is True


@pytest.mark.django_db
def test_successful_pin_login_is_audited(user, anon):
    _pin(anon, "trader1@example.com", "4821")
    assert UserAuditLog.objects.filter(
        action="LOGIN_OK", user=user, success=True
    ).exists()


# ── PIN login: brute-force protection ───────────────────────────────────────

@pytest.mark.django_db
def test_wrong_pin_is_rejected(user, anon):
    r = _pin(anon, "trader1@example.com", "9999")
    assert r.status_code == 401
    assert "_auth_user_id" not in anon.session


@pytest.mark.django_db
def test_cooldown_pauses_the_next_attempt(user, anon):
    """One bad guess costs the user 30s, correct PIN or not."""
    assert _pin(anon, "trader1@example.com", "0000").status_code == 401
    r = _pin(anon, "trader1@example.com", "4821")
    assert r.status_code == 429
    assert 0 < r.json()["retry_after"] <= pin_security.PIN_COOLDOWN_SECONDS
    assert "_auth_user_id" not in anon.session


@pytest.mark.django_db
def test_five_wrong_pins_lock_the_account(user, anon):
    """5 failures is the documented threshold shown on the login card."""
    for _ in range(pin_security.PIN_MAX_FAILURES - 1):
        assert _guess(anon, "trader1@example.com", "0000", user).status_code == 401
    r = _guess(anon, "trader1@example.com", "0000", user)
    assert r.status_code == 429
    assert r.json()["retry_after"] > 0


@pytest.mark.django_db
def test_locked_account_rejects_even_the_correct_pin(user, anon):
    for _ in range(pin_security.PIN_MAX_FAILURES):
        _guess(anon, "trader1@example.com", "0000", user)
    r = _pin(anon, "trader1@example.com", "4821")
    assert r.status_code == 429
    body = r.json()
    assert body["retry_after"] > 0, "the card shows a countdown, it needs the seconds"
    assert "password" in body["error"].lower(), "must offer the way out"
    assert "_auth_user_id" not in anon.session, "lockout must not be bypassable"


@pytest.mark.django_db
def test_failed_pin_login_is_audited(user, anon):
    _pin(anon, "trader1@example.com", "0000")
    log = UserAuditLog.objects.filter(action="LOGIN_FAIL", user=user).first()
    assert log is not None and log.success is False


@pytest.mark.django_db
def test_successful_login_clears_the_failure_count(user, anon):
    """A user who typos twice then gets it right must not stay on the clock."""
    for _ in range(pin_security.PIN_MAX_FAILURES - 2):
        _guess(anon, "trader1@example.com", "0000", user)
    assert _guess(anon, "trader1@example.com", "4821", user).json()["ok"] is True

    assert pin_security.lock_remaining(user.pk) == 0
    assert pin_security.cooldown_remaining(user.pk) == 0
    assert cache.get(f"pinlogin:fail:{user.pk}") is None

    # A fresh 4 wrong guesses must not be a lockout: the two pre-success typos
    # are gone, so the count starts from zero again.
    for _ in range(pin_security.PIN_MAX_FAILURES - 1):
        assert _guess(anon, "trader1@example.com", "0000", user).status_code == 401
    assert pin_security.lock_remaining(user.pk) == 0


@pytest.mark.django_db
def test_lockout_is_per_account(user, anon):
    """One locked account must not lock everyone else out."""
    other = User.objects.create_user("trader2", email="t2@example.com", password="x")
    p2, _ = UserProfile.objects.get_or_create(user=other)
    p2.set_login_pin("1111")
    p2.save()

    for _ in range(pin_security.PIN_MAX_FAILURES):
        _pin(anon, "trader1@example.com", "0000")

    assert _pin(anon, "t2@example.com", "1111").json()["ok"] is True


@pytest.mark.django_db
def test_unknown_account_looks_exactly_like_a_wrong_pin(anon):
    """Identical response — otherwise this form enumerates your user list."""
    r = _pin(anon, "nobody@example.com", "0000")
    assert r.status_code == 401
    assert r.json()["error"] == "Invalid credentials"


@pytest.mark.django_db
def test_pin_login_is_rate_limited_per_ip(user, anon):
    """The endpoint used to have no rate limit at all, unlike /login/.

    Uses throwaway addresses on purpose: an unknown account is never locked or
    counted per-account, so a 429 here can only have come from the IP limit.
    """
    codes = [
        _pin(anon, f"nobody{i}@example.com", "0000").status_code for i in range(14)
    ]
    assert codes[:10] == [401] * 10, "first 10 pass through the IP limit"
    assert 429 in codes[10:], "14 guesses from one IP must not all be evaluated"


@pytest.mark.django_db
def test_stale_lock_expires_instead_of_locking_forever(user):
    cache.set(
        f"pinlogin:lock:{user.pk}",
        timezone.now().timestamp() - 10,      # lock that ran out 10s ago
        3600,
    )
    assert pin_security.lock_remaining(user.pk) == 0
    assert cache.get(f"pinlogin:fail:{user.pk}") is None, "stale counter cleared"


# ── Options removed from the sign-in card ───────────────────────────────────

@pytest.mark.django_db
def test_login_page_offers_password_and_pin_as_tabs(anon):
    html = anon.get("/login/").content.decode()
    assert "Quick PIN" in html
    assert html.count('class="method-btn') == 2, "PIN must be a tab, not a text link"
    assert 'id="pane-password"' in html and 'id="pane-pin"' in html


@pytest.mark.django_db
def test_api_token_login_pane_is_gone(anon):
    html = anon.get("/login/").content.decode()
    for gone in ("pane-token", "tokenInput", "doTokenLogin", "Login with Token"):
        assert gone not in html, f"{gone} still present"
    assert "API Token" not in html


@pytest.mark.django_db
def test_token_login_form_endpoint_is_removed(anon):
    assert anon.post("/auth/token/form/", {"token": "x"}).status_code == 404


@pytest.mark.django_db
def test_token_login_json_endpoint_still_works_for_api_users(user, anon):
    """Removed from the UI, not from the API — Profile -> API documents it."""
    from accounts.models import APIToken

    token = APIToken.objects.get_or_create(user=user)[0]
    r = anon.post(
        "/auth/token/",
        data={"token": token.key},
        content_type="application/json",
    )
    assert r.json()["ok"] is True


@pytest.mark.django_db
def test_dead_google_id_token_js_is_gone(anon):
    """It targeted a #g-error element that does not exist and had no GIS script."""
    html = anon.get("/login/").content.decode()
    assert "handleGoogleResponse" not in html
    assert 'id="g-error"' not in html
    assert "switchTab" not in html


@pytest.mark.django_db
def test_login_card_links_to_password_reset(anon):
    assert anon.get("/login/").content.decode().count("/forgot-password/") >= 1


# ── Password reset ──────────────────────────────────────────────────────────

def _link_for(user):
    from django.contrib.auth.tokens import default_token_generator
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    return (
        f"/reset-password/{urlsafe_base64_encode(force_bytes(user.pk))}/"
        f"{default_token_generator.make_token(user)}/"
    )


@pytest.mark.django_db
def test_forgot_password_page_renders(anon):
    assert anon.get("/forgot-password/").status_code == 200


@pytest.mark.django_db
def test_reset_email_contains_a_working_link(user, anon):
    mail.outbox.clear()
    anon.post("/forgot-password/", {"email": "trader1@example.com"})
    assert len(mail.outbox) == 1
    body = mail.outbox[0].body
    assert "/reset-password/" in body
    assert "24 hours" in body


@pytest.mark.django_db
def test_unknown_email_looks_identical_and_sends_nothing(user, anon):
    """Same copy either way, or the form becomes a customer-list scraper."""
    mail.outbox.clear()
    known = anon.post("/forgot-password/", {"email": "trader1@example.com"})
    unknown = anon.post("/forgot-password/", {"email": "ghost@example.com"})
    assert known.status_code == unknown.status_code == 200
    assert b"Check your inbox" in unknown.content
    assert len(mail.outbox) == 1, "no email may be sent to an unknown address"


@pytest.mark.django_db
def test_reset_link_sets_a_working_password(user, anon):
    mail.outbox.clear()
    anon.post("/forgot-password/", {"email": "trader1@example.com"})
    anon.post(_link_for(user), {"password": "BrandNewPass9", "password2": "BrandNewPass9"})
    user.refresh_from_db()
    assert user.check_password("BrandNewPass9")
    assert "_auth_user_id" in anon.session, "reset signs the user straight in"


@pytest.mark.django_db
def test_reset_rejects_mismatched_passwords(user, anon):
    r = anon.post(_link_for(user), {"password": "BrandNewPass9", "password2": "Different1"})
    assert b"do not match" in r.content
    user.refresh_from_db()
    assert user.check_password("Sup3rSecret!"), "password must be unchanged"


@pytest.mark.django_db
def test_reset_rejects_short_passwords(user, anon):
    r = anon.post(_link_for(user), {"password": "abc", "password2": "abc"})
    assert b"at least 8" in r.content
    user.refresh_from_db()
    assert user.check_password("Sup3rSecret!")


@pytest.mark.django_db
def test_tampered_token_is_refused(user, anon):
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    url = f"/reset-password/{urlsafe_base64_encode(force_bytes(user.pk))}/not-a-real-token/"
    r = anon.post(url, {"password": "BrandNewPass9", "password2": "BrandNewPass9"})
    assert b"no longer valid" in r.content
    user.refresh_from_db()
    assert user.check_password("Sup3rSecret!")


@pytest.mark.django_db
def test_unknown_user_id_in_link_is_refused(db, anon):
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    url = f"/reset-password/{urlsafe_base64_encode(force_bytes(99999))}/whatever/"
    assert b"no longer valid" in anon.post(url, {"password": "x" * 12, "password2": "x" * 12}).content


@pytest.mark.django_db
def test_password_reset_is_audited(user, anon):
    anon.post(_link_for(user), {"password": "BrandNewPass9", "password2": "BrandNewPass9"})
    assert UserAuditLog.objects.filter(action="PASSWORD_CHANGED", user=user).exists()


@pytest.mark.django_db
def test_forgot_password_is_rate_limited(anon):
    codes = [
        anon.post("/forgot-password/", {"email": f"a{i}@example.com"}).status_code
        for i in range(8)
    ]
    assert 429 in codes, "otherwise this form can be used to spam a mailbox"
