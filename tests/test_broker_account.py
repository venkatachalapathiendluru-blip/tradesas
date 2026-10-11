"""Upstox account card (autotrade/services/broker_account.py)."""
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache

from autotrade.models import AutoTradeProfile
from autotrade.services import broker_account as ba

CLOSED_423 = {"status": "error", "http_status": 423,
              "message": "HTTP 423: {'errorCode': 'UDAPI100072', 'message': 'The Funds service is accessible from 5:30 AM to 12:00 AM IST daily.'}"}
FUNDS_OK = {"status": "success", "data": {"equity": {"available_margin": 52340.5, "used_margin": 21000}}}
POS_OK = {"status": "success", "data": [
    {"trading_symbol": "SENSEX26O0872300PE", "exchange": "BFO", "product": "D", "quantity": 420,
     "buy_price": 216.89, "sell_price": 0, "last_price": 155.55, "realised": 0, "unrealised": -25762.8,
     "pnl": -25762.8, "day_buy_quantity": 420, "day_sell_quantity": 0, "instrument_token": "BSE_FO|889440"},
    {"trading_symbol": "SENSEX26O0872600CE", "exchange": "BFO", "product": "D", "quantity": 0,
     "buy_price": 309.76, "sell_price": 332.48, "last_price": 189.35, "realised": 15904, "unrealised": 0,
     "pnl": 15904, "day_buy_quantity": 700, "day_sell_quantity": 700},
]}


@pytest.fixture
def profile(db):
    u = User.objects.create_user("bk_user", password="x")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.broker, p.upstox_access_token, p.margin_available = "upstox", "tok", Decimal("100000.17")
    p.save()
    cache.delete_many([f"broker_funds:{u.pk}", f"broker_positions:{u.pk}", f"broker_holdings:{u.pk}"])
    return p


def _get(responses):
    return lambda self, path, params=None: responses[path]


def test_closed_funds_window_keeps_last_balance(profile, monkeypatch):
    monkeypatch.setattr(ba, "_pre_open", lambda now=None: False)
    with patch("autotrade.services.upstox_orders.UpstoxOrderService._get",
               _get({"/user/get-funds-and-margin": CLOSED_423, "/portfolio/short-term-positions": POS_OK,
                     "/portfolio/long-term-holdings": {"status": "success", "data": []}})):
        snap = ba.snapshot(profile.user, force=True)
    profile.refresh_from_db()
    assert snap["funds"]["ok"] is False and snap["funds"]["code"] == "funds_closed"
    assert snap["funds"]["last_known"] == 100000.17 and float(profile.margin_available) == 100000.17
    pos = snap["positions"]
    assert pos["open_count"] == 1 and pos["rows"][0]["symbol"] == "SENSEX26O0872300PE"
    assert round(pos["day_pnl"]) == round(-25762.8 + 15904)


def test_live_funds_are_saved(profile):
    with patch("autotrade.services.upstox_orders.UpstoxOrderService._get",
               _get({"/user/get-funds-and-margin": FUNDS_OK})):
        f = ba.refresh_funds(profile, force=True)
    profile.refresh_from_db()
    assert f["ok"] and f["available"] == 52340.5 and float(profile.margin_available) == 52340.5


def test_expired_token_is_reported(profile):
    with patch("autotrade.services.upstox_orders.UpstoxOrderService._get",
               _get({"/user/get-funds-and-margin": {"status": "error", "http_status": 401, "message": "expired"}})):
        assert ba.refresh_funds(profile, force=True)["code"] == "token_expired"


def test_api_requires_login_and_reports_not_connected(client, db):
    assert client.get("/autotrade/api/broker-account/").status_code == 302
    u = User.objects.create_user("bk_user2", password="x")
    client.force_login(u)
    assert client.get("/autotrade/api/broker-account/").json() == {"connected": False}


ZERO_FUNDS = {"status": "success", "data": {"equity": {"used_margin": 0.0, "available_margin": 0.0, "payin_amount": 0.0}}}
EMPTY = {"status": "success", "data": []}


def test_pre_open_zero_funds_are_not_saved(profile, monkeypatch):
    monkeypatch.setattr(ba, "_pre_open", lambda now=None: True)
    with patch("autotrade.services.upstox_orders.UpstoxOrderService._get",
               _get({"/user/get-funds-and-margin": ZERO_FUNDS, "/portfolio/short-term-positions": EMPTY,
                     "/portfolio/long-term-holdings": EMPTY})):
        snap = ba.snapshot(profile.user, force=True)
    profile.refresh_from_db()
    assert snap["funds"]["code"] == "bod_pending" and float(profile.margin_available) == 100000.17
    assert snap["positions"]["code"] == "bod_pending"


def test_zero_funds_during_session_are_real(profile, monkeypatch):
    monkeypatch.setattr(ba, "_pre_open", lambda now=None: False)
    with patch("autotrade.services.upstox_orders.UpstoxOrderService._get",
               _get({"/user/get-funds-and-margin": ZERO_FUNDS})):
        f = ba.refresh_funds(profile, force=True)
    assert f["ok"] and f["available"] == 0.0


def test_holdings_are_listed(profile):
    hold = {"status": "success", "data": [{"trading_symbol": "ITC", "quantity": 10, "average_price": 400, "last_price": 420}]}
    with patch("autotrade.services.upstox_orders.UpstoxOrderService._get", _get({"/portfolio/long-term-holdings": hold})):
        h = ba.fetch_holdings(profile)
    assert h["rows"][0]["symbol"] == "ITC" and h["value"] == 4200 and h["pnl"] == 200
