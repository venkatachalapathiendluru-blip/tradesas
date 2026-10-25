"""/api/trade-now/ when India VIX data is missing (dashboard/trade_now_view.py).

An empty yfinance frame used to raise IndexError → HTTP 500, and the other
failure paths fabricated VIX 18.0 "NORMAL". Without VIX the endpoint must
answer 200 with VIX marked UNAVAILABLE and no VIX-derived numbers. Every data
source is stubbed: no network.
"""
import json

import pandas as pd
import pytest

pytestmark = pytest.mark.django_db


class _FakeTicker:
    frames = {}

    def __init__(self, symbol):
        self.symbol = symbol

    def history(self, *args, **kwargs):
        got = _FakeTicker.frames.get(self.symbol, pd.DataFrame())
        if isinstance(got, Exception):
            raise got
        return got


@pytest.fixture
def offline_sources(monkeypatch):
    import yfinance

    _FakeTicker.frames = {}
    monkeypatch.setattr(yfinance, "Ticker", _FakeTicker)

    def _no_chain(idx):
        raise RuntimeError("option chain unavailable (test)")

    monkeypatch.setattr("optionchain.services.fetch_option_chain", _no_chain)
    return _FakeTicker


def _build(rf):
    from dashboard.trade_now_view import _build_trade_now

    resp = _build_trade_now(rf.get("/api/trade-now/"))
    return resp.status_code, json.loads(resp.content)


def test_empty_vix_frame_degrades_without_500_or_fabricated_value(rf, offline_sources):
    status, data = _build(rf)
    assert status == 200
    vix = data["vix"]
    assert vix["value"] is None
    assert vix["state"] == "UNAVAILABLE"
    assert vix["available"] is False
    assert vix["value"] != 18.0


def test_vix_fetch_error_degrades_without_500(rf, offline_sources):
    """A network/feed error (e.g. DNS failure inside yfinance) is 'unavailable'
    too — the isolated run hit this path as well as the empty frame."""
    offline_sources.frames["^INDIAVIX"] = ConnectionError("Could not resolve host (test)")
    status, data = _build(rf)
    assert status == 200
    assert data["vix"]["state"] == "UNAVAILABLE" and data["vix"]["value"] is None


def test_vix_present_is_reported_as_is(rf, offline_sources):
    offline_sources.frames["^INDIAVIX"] = pd.DataFrame({"Close": [14.2, 15.6]})
    status, data = _build(rf)
    assert status == 200
    assert data["vix"]["value"] == 15.6
    assert data["vix"]["prev"] == 14.2
    assert data["vix"]["rising"] is True
    assert data["vix"]["state"] == "NORMAL"


def test_sensex_premium_not_estimated_without_vix(rf, offline_sources, monkeypatch):
    """The SENSEX branch estimates a premium from VIX; without VIX it must say
    so rather than fall back to a default volatility."""
    monkeypatch.setattr(
        "optionchain.services.fetch_option_chain",
        lambda idx: ([], 72000.0, ["16-Oct-2026"], 1.0, 72000, 100, ""),
    )
    status, data = _build(rf)
    assert status == 200
    assert data["option_chain"]["SENSEX"] == {"error": "VIX unavailable — SENSEX premium not estimated"}


def test_endpoint_returns_200_when_vix_missing(client, django_user_model, offline_sources):
    from django.core.cache import cache

    from dashboard.trade_now_view import _TRADE_NOW_CACHE_KEY

    cache.delete(_TRADE_NOW_CACHE_KEY)
    user = django_user_model.objects.create_user(username="tn_vix", password="pw-for-tests-only")
    client.force_login(user)
    resp = client.get("/api/trade-now/")
    assert resp.status_code == 200
    assert json.loads(resp.content)["vix"]["state"] == "UNAVAILABLE"
    cache.delete(_TRADE_NOW_CACHE_KEY)
