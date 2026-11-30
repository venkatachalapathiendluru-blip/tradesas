"""GET /api/v1/paper/summary/ — read-only paper account value for FundFlow."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.test import Client

from autotrade.models import AutoTradeProfile
from publicapi.models import APIKey

pytestmark = [pytest.mark.django_db]

URL = "/api/v1/paper/summary/"


def _user_with_key(balance="125000.00"):
    user = User.objects.create_user("treasury", "t@example.com", "pass")
    AutoTradeProfile.objects.update_or_create(
        user=user, defaults={"virtual_balance": Decimal(balance), "virtual_balance_initial": Decimal("100000")}
    )
    return user, APIKey.generate(user)


def test_requires_bearer_key():
    assert Client().get(URL).status_code == 401


def test_reports_paper_equity_without_open_trades():
    _, key = _user_with_key()
    r = Client().get(URL, HTTP_AUTHORIZATION=f"Bearer {key.key}")
    assert r.status_code == 200
    body = r.json()
    assert body["paper"] is True
    assert body["virtual_balance"] == 125000.0
    assert body["open_positions"] == 0
    assert body["equity"] == 125000.0


def test_is_read_only():
    _, key = _user_with_key()
    assert Client().post(URL, HTTP_AUTHORIZATION=f"Bearer {key.key}").status_code == 405
