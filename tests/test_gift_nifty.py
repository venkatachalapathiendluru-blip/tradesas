"""Real GIFT Nifty since India's close (marketdata/gift_nifty.py)."""
import datetime as dt
from unittest.mock import patch

import pytz

IST = pytz.timezone("Asia/Kolkata")
QUOTE = {"status": "success", "data": {"GLOBAL_INDEX:SGX NIFTY": {
    "last_price": 22574.5, "net_change": -28.0, "last_trade_time": "1791570530000"}}}
CANDLES = {"status": "success", "data": {"candles": [
    ["2026-10-09T15:30:00+05:30", 22606.0, 22611.0, 22599.5, 22602.5],
    ["2026-10-09T15:00:00+05:30", 22637.5, 22637.5, 22592.5, 22604.5],
    ["2026-10-09T14:30:00+05:30", 22627.5, 22643.5, 22609.5, 22638.0]]}}


def _fake(path, params=None):
    return QUOTE if path.startswith("market-quote") else CANDLES


def test_since_close_uses_the_price_at_india_close():
    from django.core.cache import cache

    from marketdata import gift_nifty

    cache.delete_pattern("gift_nifty:*")
    close = IST.localize(dt.datetime(2026, 10, 9, 15, 30))
    with patch.object(gift_nifty, "_get", side_effect=_fake), patch.object(gift_nifty, "_nseix_quote", return_value=None):
        g = gift_nifty.since_close(close)
    assert g["ref"] == 22604.5 and g["price"] == 22574.5      # 15:00 candle's close = price at 15:30
    assert g["pts"] == -30.0 and g["pct"] == -0.13


def test_no_upstox_login_returns_none():
    from django.core.cache import cache

    from marketdata import gift_nifty

    cache.delete_pattern("gift_nifty:*")
    with patch.object(gift_nifty, "_get", return_value=None), patch.object(gift_nifty, "_nseix_quote", return_value=None):
        assert gift_nifty.since_close(IST.localize(dt.datetime(2026, 10, 9, 15, 30))) is None


NSEIX = {"data": [
    {"INSTRUMENTTYPE": "FUTIDX", "SYMBOL": "NIFTY", "EXPIRYDATE": "23-Nov-2026", "LASTPRICE": "22620.00",
     "DAYCHANGE_1": -70, "TIMESTMP": "09-Oct-2026 18:17:20"},
    {"INSTRUMENTTYPE": "FUTIDX", "SYMBOL": "NIFTY", "EXPIRYDATE": "27-Oct-2026", "LASTPRICE": "22575.50",
     "DAYCHANGE_1": -27, "TIMESTMP": "10-Oct-2026 02:30:09"}]}


def test_nseix_near_month_wins_over_staler_upstox():
    from unittest.mock import MagicMock

    from django.core.cache import cache

    from marketdata import gift_nifty

    cache.delete_pattern("gift_nifty:*")
    resp = MagicMock()
    resp.json.return_value = NSEIX
    with patch("requests.get", return_value=resp), patch.object(gift_nifty, "_get", side_effect=_fake):
        q = gift_nifty.live_quote()
        g = gift_nifty.since_close(IST.localize(dt.datetime(2026, 10, 9, 15, 30)))
    assert q["feed"] == "NSE IX" and q["price"] == 22575.5 and q["at"].strftime("%d %H:%M") == "10 02:30"
    assert g["pts"] == -29.0 and g["source"] == "GIFT Nifty (NSE IX)"
