"""Mobile OTP verification (24 Oct 2026).

Production sent no SMS because FAST2SMS_API_KEY was missing and the failure
was silent. Guarantees: a clear non-sensitive error when SMS is not configured,
the OTP is stored only after the provider accepts the SMS, OTPs and full
numbers are never logged, wrong guesses are capped, and a phone is marked
verified only with the real code. The SMS provider is always mocked.
"""
import logging
import re
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client

from accounts import sms_service, trial_guard
from accounts.models import UserProfile

User = get_user_model()
PHONE = "9123456780"


@pytest.fixture(autouse=True)
def _clean_cache():
    keys = [trial_guard._otp_cache_key(PHONE), trial_guard._otp_fail_key(PHONE)]
    cache.delete_many(keys)
    yield
    cache.delete_many(keys)


@pytest.fixture
def client_user(db):
    u = User.objects.create_user(username="otp_user", email="otp@example.com", password="pw-otp-test-1")
    cache.delete(f"otp_rate:{u.pk}")
    c = Client()
    c.force_login(u)
    yield c, u
    cache.delete(f"otp_rate:{u.pk}")


def _sent_otp(send):
    return re.search(r"\b(\d{6})\b", send.call_args[0][0]).group(1)


# ── send_phone_otp ─────────────────────────────────────────────────────────

def test_failed_send_stores_no_otp():
    with mock.patch("accounts.sms_service.send_sms", return_value=False):
        assert trial_guard.send_phone_otp(PHONE) is False
    assert cache.get(trial_guard._otp_cache_key(PHONE)) is None


def test_provider_exception_stores_no_otp():
    with mock.patch("accounts.sms_service.send_sms", side_effect=RuntimeError("boom")):
        assert trial_guard.send_phone_otp(PHONE) is False
    assert cache.get(trial_guard._otp_cache_key(PHONE)) is None


def test_successful_send_stores_the_sent_otp_and_normalises():
    with mock.patch("accounts.sms_service.send_sms", return_value=True) as send:
        assert trial_guard.send_phone_otp("+91 91234-56780") is True
    assert send.call_args.kwargs["phone"] == PHONE
    assert cache.get(trial_guard._otp_cache_key(PHONE)) == _sent_otp(send)


@pytest.mark.parametrize("bad", ["12345", "5123456780", "91234567801234"])
def test_invalid_number_never_calls_provider(bad):
    with mock.patch("accounts.sms_service.send_sms") as send:
        assert trial_guard.send_phone_otp(bad) is False
    send.assert_not_called()


# ── verify_phone_otp ───────────────────────────────────────────────────────

def test_wrong_guesses_discard_the_otp():
    with mock.patch("accounts.sms_service.send_sms", return_value=True) as send:
        trial_guard.send_phone_otp(PHONE)
    otp = _sent_otp(send)
    wrong = "000000" if otp != "000000" else "111111"
    for _ in range(trial_guard.OTP_MAX_ATTEMPTS):
        assert trial_guard.verify_phone_otp(PHONE, wrong) is False
    # Even the right code is refused once the cap is hit.
    assert trial_guard.verify_phone_otp(PHONE, otp) is False


def test_right_code_verifies_once():
    with mock.patch("accounts.sms_service.send_sms", return_value=True) as send:
        trial_guard.send_phone_otp(PHONE)
    otp = _sent_otp(send)
    assert trial_guard.verify_phone_otp("+91" + PHONE, otp) is True
    assert trial_guard.verify_phone_otp(PHONE, otp) is False  # single use


def test_no_otp_means_nothing_verifies():
    assert trial_guard.verify_phone_otp(PHONE, "123456") is False


# ── send_sms logging ───────────────────────────────────────────────────────

def test_send_sms_never_logs_otp_or_full_number(caplog):
    ok = mock.Mock(status_code=200)
    ok.json.return_value = {"return": True, "request_id": "r1"}
    bad = mock.Mock(status_code=400)
    bad.json.return_value = {"return": False, "status_code": 412, "message": "Invalid Authentication"}
    caplog.set_level(logging.DEBUG, logger="accounts.sms_service")
    with mock.patch.object(sms_service, "_API_KEY", "k-test"):
        for resp in (ok, bad):
            with mock.patch.object(sms_service._req, "post", return_value=resp):
                sms_service.send_sms("Your code is 482913.", phone=PHONE)
        with mock.patch.object(sms_service._req, "post", side_effect=ConnectionError("https://x?k-test")):
            assert sms_service.send_sms("Your code is 482913.", phone=PHONE) is False
    text = caplog.text
    assert "482913" not in text and PHONE not in text and "k-test" not in text
    assert "412" in text and "Invalid Authentication" in text


def test_missing_key_logs_a_warning(caplog):
    with mock.patch.object(sms_service, "_API_KEY", ""):
        assert sms_service.send_sms("x", phone=PHONE) is False
    assert "FAST2SMS_API_KEY is not configured" in caplog.text


# ── API views ──────────────────────────────────────────────────────────────

def test_unconfigured_sms_gives_clear_error_and_no_rate_lock(client_user):
    c, u = client_user
    with mock.patch("accounts.sms_service.sms_configured", return_value=False), \
         mock.patch("accounts.sms_service.send_sms") as send:
        r = c.post("/api/send-otp/", {"phone": "+91" + PHONE})
    assert r.status_code == 503 and "temporarily unavailable" in r.json()["error"]
    send.assert_not_called()
    assert cache.get(f"otp_rate:{u.pk}") is None


def test_invalid_number_rejected_before_rate_limit(client_user):
    c, u = client_user
    r = c.post("/api/send-otp/", {"phone": "12345"})
    assert r.status_code == 400 and "valid 10-digit" in r.json()["error"]
    assert cache.get(f"otp_rate:{u.pk}") is None


def test_provider_failure_message_is_generic(client_user):
    c, _ = client_user
    with mock.patch("accounts.sms_service.sms_configured", return_value=True), \
         mock.patch("accounts.sms_service.send_sms", return_value=False):
        r = c.post("/api/send-otp/", {"phone": "+91" + PHONE})
    assert r.status_code == 502
    body = r.content.decode()
    assert PHONE not in body and "Fast2SMS" not in body


def test_end_to_end_verify_marks_phone_only_with_real_code(client_user):
    c, u = client_user
    with mock.patch("accounts.sms_service.sms_configured", return_value=True), \
         mock.patch("accounts.sms_service.send_sms", return_value=True) as send:
        r = c.post("/api/send-otp/", {"phone": "+91" + PHONE})
    assert r.status_code == 200 and r.json()["ok"]
    assert c.post("/api/send-otp/", {"phone": "+91" + PHONE}).status_code == 429
    otp = _sent_otp(send)

    wrong = "000000" if otp != "000000" else "111111"
    assert c.post("/api/verify-otp/", {"phone": "+91" + PHONE, "otp": wrong}).status_code == 400
    assert not UserProfile.objects.filter(user=u, phone_verified=True).exists()

    r = c.post("/api/verify-otp/", {"phone": "+91" + PHONE, "otp": otp})
    assert r.status_code == 200 and r.json()["phone_hash"]
    assert UserProfile.objects.get(user=u).phone_verified


# ── Production config guarantees ───────────────────────────────────────────

def test_otp_sms_is_branded_tradeassist_pro():
    with mock.patch("accounts.sms_service.send_sms", return_value=True) as send:
        trial_guard.send_phone_otp(PHONE)
    text = send.call_args[0][0]
    assert text.startswith("Your TradeAssist Pro verification code is ") and len(text) <= 160


def test_alert_sms_without_owner_phone_sends_nothing():
    # Production sets FAST2SMS_API_KEY for OTP only and no FAST2SMS_PHONE, so
    # signal/night-plan alert SMS (which have no explicit number) must not go out.
    with mock.patch.object(sms_service, "_API_KEY", "k-test"), \
         mock.patch.object(sms_service, "_PHONE", ""), \
         mock.patch.object(sms_service._req, "post") as post:
        assert sms_service.send_sms("NIFTY Night Plan: ...") is False
        sms_service.notify_sms_iv_spike("NIFTY", 20.0, 22000.0)
    post.assert_not_called()


def test_onboarding_keeps_skip_option(client_user):
    c, _ = client_user
    html = c.get("/onboarding/?step=3").content.decode()
    assert "skipPhone()" in html
