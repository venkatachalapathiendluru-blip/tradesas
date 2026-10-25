"""accounts.razorpay_webhook must verify Razorpay's signature (24 Oct 2026).

An unsigned request, or any request while RAZORPAY_WEBHOOK_SECRET is unset,
used to skip verification — anyone could grant themselves a paid plan.
"""
import hashlib
import hmac
import json

import pytest
from django.test import Client, override_settings

URL = "/payment/webhook/"


def _payload(user_id):
    return json.dumps({"event": "subscription.activated", "payload": {"subscription": {"entity": {
        "id": "sub_test", "notes": {"user_id": user_id, "plan": "yearly"}}}}}).encode()


@pytest.fixture
def user(db):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.create_user("wh_user", password="pw")


def _is_pro(user):
    from accounts.models import Subscription

    sub = Subscription.objects.filter(user=user).first()
    return bool(sub and sub.is_pro)


@override_settings(RAZORPAY_WEBHOOK_SECRET="")
def test_no_secret_configured_rejects_and_grants_nothing(user):
    r = Client().post(URL, _payload(user.id), content_type="application/json")
    assert r.status_code == 503 and not _is_pro(user)


@override_settings(RAZORPAY_WEBHOOK_SECRET="whsec_test")
def test_unsigned_request_rejected(user):
    r = Client().post(URL, _payload(user.id), content_type="application/json")
    assert r.status_code == 400 and not _is_pro(user)


@override_settings(RAZORPAY_WEBHOOK_SECRET="whsec_test")
def test_wrong_signature_rejected(user):
    r = Client().post(URL, _payload(user.id), content_type="application/json",
                      HTTP_X_RAZORPAY_SIGNATURE="0" * 64)
    assert r.status_code == 400 and not _is_pro(user)


@override_settings(RAZORPAY_WEBHOOK_SECRET="whsec_test")
def test_valid_signature_accepted(user):
    body = _payload(user.id)
    sig = hmac.new(b"whsec_test", body, hashlib.sha256).hexdigest()
    r = Client().post(URL, body, content_type="application/json", HTTP_X_RAZORPAY_SIGNATURE=sig)
    assert r.status_code == 200 and _is_pro(user)
