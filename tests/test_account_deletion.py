"""Tests for account deletion / anonymization (approved D1).

Verifies the data-retention policy behaviour:
  * user-owned data is deleted (TradeMemory, journal, AutoTrade, profile tokens)
  * retained records are anonymized (UserAuditLog user FK nulled, secrets scrubbed)
  * global market knowledge is NOT touched
  * open LIVE positions block deletion (409) to avoid orphaning
"""

import json

import pytest
from django.contrib.auth.models import User
from django.test import Client

from accounts.account_deletion import (
    ActiveLivePositionsError,
    delete_user_account,
)
from accounts.models import APIToken, TradeJournalEntry, UserAuditLog
from autotrade.models import AutoTrade, AutoTradeProfile
from mbie.trade_memory.models import TradeMemory

pytestmark = [pytest.mark.django_db]

DELETE_URL = "/api/delete-account/"


def _make_user(username="alice"):
    return User.objects.create_user(username, f"{username}@example.com", "pass")


def _autotrade_profile(user, with_token=True):
    return AutoTradeProfile.objects.create(
        user=user,
        enabled=True,
        paper_mode=True,
        upstox_access_token="dummy-oauth-token-123" if with_token else "",
        webhook_token="wh-alice" if with_token else "",
    )


def _audit_log(user, detail=None):
    return UserAuditLog.objects.create(
        user=user,
        action="LOGIN_OK",
        detail=detail or {"ip": "1.2.3.4"},
    )


class TestDeleteUserAccountService:
    def test_deletes_user_owned_data_and_anonymizes(self):
        user = _make_user()
        _autotrade_profile(user)
        TradeJournalEntry.objects.create(user=user, entry_reason="day notes")
        TradeMemory.objects.create(
            user=user,
            trade_id="TM-test-1",
            broker_order_id="O1",
            broker_execution_id="E1",
            instrument_token="NSE_FO|46341",
            symbol="NIFTY2651110000CE",
            index="NIFTY",
            trade_type="CE",
            action="BUY",
            quantity=65,
            lot_size=65,
            entry_price_requested=100,
            entry_qty_requested=65,
            entry_qty_actual=65,
            timestamp_requested="2026-09-11T05:00:00Z",
            timestamp_executed="2026-09-11T05:00:01Z",
            timestamp_closed="2026-09-11T08:00:00Z",
            entry_cost=6500,
            gross_pnl=100,
            net_pnl=90,
            pnl_pct=1.5,
            order_type="LIMIT",
            product_type="MIS",
            validity="DAY",
            exchange="NFO",
            exchange_timestamp="2026-09-11T05:00:01Z",
            data_source="SIMULATED",
            data_quality="SYNTHETIC",
        )
        _audit_log(user, detail={"ip": "9.9.9.9", "auth_header": "Bearer secret"})
        APIToken.objects.create(user=user)

        summary = delete_user_account(user, requested_by="test")

        assert not User.objects.filter(pk=user.pk).exists()
        assert not AutoTradeProfile.objects.filter(pk=1).exists()
        assert not TradeJournalEntry.objects.exists()
        assert not TradeMemory.objects.exists()
        assert not APIToken.objects.exists()
        # Retained audit log anonymized + scrubbed
        log = UserAuditLog.objects.get()
        assert log.user is None
        assert log.detail["auth_header"] == "<redacted>"
        assert log.detail["ip"] == "9.9.9.9"
        assert "deleted_user_id" in summary
        assert any("UserAuditLog" in x for x in summary["anonymized"])

    def test_global_market_data_retained(self):
        from marketdata.models import MarketRecord

        from datetime import date

        user = _make_user()
        from marketdata.models import MarketRecord

        MarketRecord.objects.create(
            index="NIFTY", date=date(2026, 9, 11),
            interval="1D", open=23400, high=23500, low=23300, close=23450,
        )
        UserAuditLog.objects.create(user=user, action="LOGIN_OK")

        delete_user_account(user)

        assert not User.objects.exists()
        assert MarketRecord.objects.filter(index="NIFTY").exists()

    def test_blocks_on_open_live_positions(self):
        from copytrade.models import CopySubscription, TraderProfile

        user = _make_user()
        _autotrade_profile(user)
        AutoTrade.objects.create(
            user=user,
            index="NIFTY",
            strike=23500,
            option_type="CE",
            lots=1,
            lot_size=65,
            quantity=65,
            entry_price=105.0,
            status="OPEN",
            paper_trade=False,
        )

        with pytest.raises(ActiveLivePositionsError):
            delete_user_account(user)
        assert User.objects.filter(pk=user.pk).exists()

    def test_blocks_on_open_live_copied_positions(self):
        from copytrade.models import CopiedTrade, CopySubscription, TraderProfile

        leader = _make_user("leader")
        follower = _make_user("follower")
        tp = TraderProfile.objects.create(user=leader, display_name="Leader")
        sub = CopySubscription.objects.create(follower=follower, leader=tp)
        CopiedTrade.objects.create(
            subscription=sub,
            index="NIFTY",
            direction="CE",
            strike=23500,
            lots=1,
            status="OPEN",
            paper_trade=False,
        )

        with pytest.raises(ActiveLivePositionsError):
            delete_user_account(follower)

    def test_blocks_on_open_live_futures(self):
        from autotrade.models import FuturesPosition

        user = _make_user()
        FuturesPosition.objects.create(
            user=user,
            direction="BUY",
            instrument="NIFTY_FUT",
            lots=1,
            status="OPEN",
        )
        with pytest.raises(ActiveLivePositionsError):
            delete_user_account(user)

    def test_paper_open_positions_do_not_block(self):
        user = _make_user()
        _autotrade_profile(user)
        AutoTrade.objects.create(
            user=user,
            index="NIFTY",
            strike=23500,
            option_type="CE",
            lots=1,
            lot_size=65,
            quantity=65,
            entry_price=105.0,
            status="OPEN",
            paper_trade=True,
        )
        delete_user_account(user)
        assert not User.objects.exists()


class TestDeleteAccountEndpoint:
    def test_requires_auth(self):
        resp = Client().post(DELETE_URL, data=json.dumps({"confirm": "DELETE"}), content_type="application/json")
        assert resp.status_code in (401, 403)

    def test_requires_confirmation_string(self):
        user = _make_user()
        c = Client()
        c.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        resp = c.post(DELETE_URL, data=json.dumps({"confirm": "YES"}), content_type="application/json")
        assert resp.status_code == 400
        assert User.objects.filter(pk=user.pk).exists()

    def test_deletes_and_logs_out(self):
        user = _make_user()
        _autotrade_profile(user)
        c = Client()
        c.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        resp = c.post(DELETE_URL, data=json.dumps({"confirm": "DELETE"}), content_type="application/json")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert not User.objects.filter(pk=user.pk).exists()
        assert any("AutoTradeProfile" in x for x in body["summary"]["deleted"])

    def test_409_when_live_positions_open(self):
        user = _make_user()
        _autotrade_profile(user)
        AutoTrade.objects.create(
            user=user,
            index="NIFTY",
            strike=23500,
            option_type="CE",
            lots=1,
            lot_size=65,
            quantity=65,
            entry_price=105.0,
            status="OPEN",
            paper_trade=False,
        )
        c = Client()
        c.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        resp = c.post(DELETE_URL, data=json.dumps({"confirm": "DELETE"}), content_type="application/json")
        assert resp.status_code == 409
        assert User.objects.filter(pk=user.pk).exists()