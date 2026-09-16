"""Regression tests for P0-9 + approved phase-9 decision D2.

The TradingView webhook is INFORMATIONAL ONLY. Before the fix (phase 9), the
EXIT action flipped ANY OPEN trade to CLOSED + exit_reason=WEBHOOK with no
broker SELL and no SL cancellation — orphaning real live positions at the
broker and stopping monitoring (audit P0-9). Decision D2 then removed the
webhook entirely as an execution mechanism: it can never submit broker
orders, close or modify any position (paper OR live), or bypass the
canonical autotrade gateway.
"""

import json

import pytest
from django.contrib.auth.models import User
from django.test import Client

from autotrade.models import AutoTrade, AutoTradeProfile

pytestmark = [pytest.mark.django_db]

WEBHOOK_URL = "/autotrade/api/webhook/tradingview/"


@pytest.fixture
def profile(db):
    user = User.objects.create_user("tvuser", "tv@example.com", "pass")
    return AutoTradeProfile.objects.create(
        user=user,
        webhook_token="tok-p0-9-safety",
    )


def _open_trade(profile, paper=True):
    return AutoTrade.objects.create(
        user=profile.user,
        index="NIFTY",
        strike=23500,
        option_type="CE",
        lots=1,
        lot_size=65,
        quantity=65,
        entry_price=105.0,
        sl_price=78.75,
        target_price=141.75,
        paper_trade=paper,
        status="OPEN",
    )


class TestWebhookInfoOnly:
    def test_exit_never_mutates_live_trades(self, profile):
        live = _open_trade(profile, paper=False)
        client = Client()
        resp = client.post(
            WEBHOOK_URL,
            data=json.dumps({"token": "tok-p0-9-safety", "action": "EXIT", "index": "NIFTY"}),
            content_type="application/json",
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["executed"] is False
        live.refresh_from_db()
        assert live.status == "OPEN"
        assert live.exit_reason != "WEBHOOK"

    def test_exit_never_closes_paper_trades(self, profile):
        paper = _open_trade(profile, paper=True)
        client = Client()
        resp = client.post(
            WEBHOOK_URL,
            data=json.dumps({"token": "tok-p0-9-safety", "action": "EXIT", "index": "NIFTY"}),
            content_type="application/json",
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["executed"] is False
        paper.refresh_from_db()
        assert paper.status == "OPEN"
        assert paper.exit_reason != "WEBHOOK"

    def test_buy_cannot_submit_broker_order(self, profile):
        client = Client()
        resp = client.post(
            WEBHOOK_URL,
            data=json.dumps({
                "token": "tok-p0-9-safety",
                "action": "BUY_CE",
                "index": "NIFTY",
                "strike": 23500,
                "lots": 1,
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["executed"] is False
        assert not AutoTrade.objects.filter(user=profile.user).exists()

    def test_exit_acknowledged_but_not_executed(self, profile):
        live = _open_trade(profile, paper=False)
        paper = _open_trade(profile, paper=True)
        client = Client()
        resp = client.post(
            WEBHOOK_URL,
            data=json.dumps({"token": "tok-p0-9-safety", "action": "EXIT", "index": "NIFTY"}),
            content_type="application/json",
        )
        assert resp.status_code == 200
        live.refresh_from_db()
        paper.refresh_from_db()
        assert live.status == "OPEN"
        assert paper.status == "OPEN"

    def test_rejects_bad_token(self, profile):
        _open_trade(profile, paper=True)
        client = Client()
        resp = client.post(
            WEBHOOK_URL,
            data=json.dumps({"token": "wrong-token", "action": "EXIT", "index": "NIFTY"}),
            content_type="application/json",
        )
        assert resp.status_code == 403