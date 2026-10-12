"""Real GIFT Nifty since India's close (marketdata/gift_nifty.py)."""
import datetime as dt
from unittest.mock import patch

import pytz

IST = pytz.timezone("Asia/Kolkata")
QUOTE = {"status": "success", "data": {"GLOBAL_INDEX:SGX NIFTY": {
    "last_price": 22574.5, "net_change": -28.0, "last_trade_time": "1791620330000"}}}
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
    with patch.object(gift_nifty, "_get", side_effect=_fake):
        g = gift_nifty.since_close(close)
    assert g["ref"] == 22604.5 and g["price"] == 22574.5      # 15:00 candle's close = price at 15:30
    assert g["pts"] == -30.0 and g["pct"] == -0.13


def test_no_upstox_login_returns_none():
    from django.core.cache import cache

    from marketdata import gift_nifty

    cache.delete_pattern("gift_nifty:*")
    with patch.object(gift_nifty, "_get", return_value=None):
        assert gift_nifty.since_close(IST.localize(dt.datetime(2026, 10, 9, 15, 30))) is None
