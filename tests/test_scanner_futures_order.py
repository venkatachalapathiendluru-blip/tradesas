"""
Stock Scanner order ticket → paper stock-futures position.

The endpoint must:
  * only ever create PAPER positions (even for a live-futures profile),
  * reject LIVE requests outright,
  * reject orders when NSE is closed,
  * size with the exchange lot from the Upstox master (not NIFTY defaults),
  * never call the broker order API.

No network: the stock master, LTP and session check are patched.
"""

from __future__ import annotations

import datetime as _dt
import json
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from autotrade.models import AutoTradeProfile, FuturesPosition

URL = "/autotrade/api/futures/scanner-order/"
_MASTER = {
    "YESBANK": {
        "lot": 31100,
        "step": 1,
        "expiry": _dt.date(2026, 10, 27),
        "fut_key": "NSE_FO|99999",
        "name": "YES BANK LIMITED",
    }
}


@pytest.fixture
def client_profile(db):
    user = get_user_model().objects.create_user("scanner_t", password="x")
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    c = Client()
    c.force_login(user)
    return c, profile


def _post(c, **body):
    payload = {"symbol": "YESBANK", "direction": "LONG", "lots": 1, "sl_pct": 1.5, "target_pct": 2.5}
    payload.update(body)
    return c.post(URL, data=json.dumps(payload), content_type="application/json")


def _patches(open_=True):
    return [
        mock.patch("autotrade.views._nse_session_open", return_value=(open_, "" if open_ else "NSE is closed today")),
        mock.patch("marketdata.stock_signal_engine._fo_stock_master", return_value=_MASTER),
        mock.patch("autotrade.services.futures_orders.get_futures_ltp", return_value=20.0),
        mock.patch("autotrade.services.futures_executor._is_market_hours", return_value=True),
    ]


def _run(c, open_=True, **body):
    ps = _patches(open_)
    for p in ps:
        p.start()
    try:
        from autotrade.services import futures_orders as fo

        real_place = fo.place_futures_market_order
        with mock.patch.object(fo, "place_futures_market_order", wraps=real_place) as place, \
                mock.patch.object(fo, "place_futures_sl_order") as sl_order:
            resp = _post(c, **body)
            for call in place.call_args_list:
                assert call.kwargs.get("paper") is True, "only paper orders may be placed"
            assert not sl_order.called, "no broker SL order for paper"
        return resp
    finally:
        for p in ps:
            p.stop()


def test_paper_position_uses_master_lot_and_levels(client_profile):
    c, profile = client_profile
    resp = _run(c)
    data = resp.json()
    assert resp.status_code == 200, data
    assert data["ok"] and data["mode"] == "PAPER"
    pos = FuturesPosition.objects.get(pk=data["position_id"])
    assert pos.paper_trade is True
    assert pos.instrument == "YESBANK_FUT"
    assert pos.instrument_key == "NSE_FO|99999"
    assert pos.lot_size == 31100 and pos.quantity == 31100
    assert pos.direction == "LONG"
    assert float(pos.sl_price) == pytest.approx(19.70, abs=0.01)
    assert float(pos.target_price) == pytest.approx(20.50, abs=0.01)
    assert pos.expiry == _dt.date(2026, 10, 27)


def test_short_levels_are_on_the_correct_side(client_profile):
    c, _ = client_profile
    data = _run(c, direction="SHORT").json()
    pos = FuturesPosition.objects.get(pk=data["position_id"])
    assert float(pos.sl_price) > float(pos.entry_price) > float(pos.target_price)


def test_live_profile_still_gets_paper(client_profile):
    c, profile = client_profile
    profile.futures_paper_mode = False
    profile.futures_enabled = True
    profile.save()
    data = _run(c).json()
    assert data["ok"]
    assert FuturesPosition.objects.get(pk=data["position_id"]).paper_trade is True
    profile.refresh_from_db()
    assert profile.futures_paper_mode is False  # user setting untouched


def test_live_mode_rejected(client_profile):
    c, _ = client_profile
    resp = _run(c, mode="LIVE")
    assert resp.status_code == 403
    assert not FuturesPosition.objects.exists()


def test_closed_market_rejected(client_profile):
    c, _ = client_profile
    resp = _run(c, open_=False)
    assert resp.status_code == 400
    assert "closed" in resp.json()["error"]
    assert not FuturesPosition.objects.exists()


@pytest.mark.parametrize("body", [
    {"direction": "UP"}, {"lots": 0}, {"lots": 11}, {"sl_pct": 0}, {"target_pct": 50}, {"symbol": "NOTASTOCK"},
])
def test_bad_input_rejected(client_profile, body):
    c, _ = client_profile
    resp = _run(c, **body)
    assert resp.status_code == 400
    assert not FuturesPosition.objects.exists()


def test_nse_holiday_closes_session():
    from autotrade.views import _nse_session_open

    ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
    fake_now = _dt.datetime(2026, 10, 2, 11, 0, tzinfo=ist)  # Gandhi Jayanti, Friday 11:00
    with mock.patch("datetime.datetime") as m:
        m.now.return_value = fake_now
        ok, why = _nse_session_open()
    assert not ok and "holiday" in why
