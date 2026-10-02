"""Same-account Upstox token sync between data-feed login and AutoTrade login."""

import base64
import json

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache

from autotrade.models import AutoTradeProfile
from marketdata.views import _sync_upstox_token, _upstox_account_id


def _tok(sub, n):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'HS256'})}.{enc({'sub': sub, 'iat': n})}.sig{n}"


def test_account_id_decodes_sub():
    assert _upstox_account_id(_tok("5TCB58", 1)) == "5TCB58"
    assert _upstox_account_id("garbage") is None


@pytest.mark.django_db
def test_newer_login_updates_same_account_only():
    cache.set("upstox_access_token", _tok("5TCB58", 1))
    mine = AutoTradeProfile.objects.create(
        user=User.objects.create_user("a"), upstox_access_token=_tok("5TCB58", 1))
    other = AutoTradeProfile.objects.create(
        user=User.objects.create_user("b"), upstox_access_token=_tok("OTHER1", 1))
    new = _tok("5TCB58", 2)
    _sync_upstox_token(new)
    mine.refresh_from_db(); other.refresh_from_db()
    assert mine.upstox_access_token == new
    assert other.upstox_access_token == _tok("OTHER1", 1)
    assert cache.get("upstox_access_token") == new
