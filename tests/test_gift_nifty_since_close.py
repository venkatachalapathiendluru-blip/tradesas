"""marketdata.gift_nifty.since_close must not report a gap from a stale quote.

22 Oct 2026: a GIFT quote last traded 20 Oct 19:31 stayed in cache (the clock
had been set two days ahead for 48 s) and read "+1.23% GAP-UP EXPECTED"
against 21 Oct's close; NIFTY opened −0.54%."""
import datetime
from unittest.mock import patch

import pytz

from marketdata import gift_nifty

IST = pytz.timezone("Asia/Kolkata")
CLOSE = IST.localize(datetime.datetime(2026, 10, 21, 15, 30))


def _quote(at):
    return {"price": 23009.0, "day_chg": 0.0, "at": at, "feed": "NSE IX"}


def test_quote_from_before_the_close_is_no_gap():
    with patch.object(gift_nifty, "live_quote", return_value=_quote(CLOSE - datetime.timedelta(hours=20))), \
         patch.object(gift_nifty, "price_at", return_value=22728.5):
        assert gift_nifty.since_close(CLOSE) is None


def test_quote_after_the_close_measures_the_gap():
    with patch.object(gift_nifty, "live_quote", return_value=_quote(CLOSE + datetime.timedelta(hours=15))), \
         patch.object(gift_nifty, "price_at", return_value=22728.5):
        assert gift_nifty.since_close(CLOSE)["pct"] == 1.23
