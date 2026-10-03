"""
Dynamic exchange-holiday calendar + order gates (2026-10-02, Gandhi Jayanti:
quick_execute accepted a paper order on an exchange holiday).
"""
import datetime as dt
from unittest.mock import MagicMock, patch

import pytest
import pytz

IST = pytz.timezone("Asia/Kolkata")
pytestmark = pytest.mark.real_calendar

UPSTOX_PAYLOAD = {"data": [
    {"date": "2026-10-02", "description": "Gandhi Jayanti", "holiday_type": "TRADING_HOLIDAY",
     "closed_exchanges": ["NSE", "NFO", "BSE", "BFO"]},
    {"date": "2026-11-24", "description": "Guru Nanak Jayanti", "holiday_type": "TRADING_HOLIDAY",
     "closed_exchanges": ["NSE", "NFO", "BSE", "BFO"]},
    {"date": "2026-02-19", "description": "Shivaji Jayanti", "holiday_type": "SETTLEMENT_HOLIDAY",
     "closed_exchanges": []},
    {"date": "2026-11-08", "description": "Muhurat", "holiday_type": "SPECIAL_TIMING",
     "closed_exchanges": []},
    {"date": "2027-01-26", "description": "Republic Day", "holiday_type": "TRADING_HOLIDAY",
     "closed_exchanges": ["NSE", "NFO", "BSE", "BFO"]},
]}


@pytest.fixture
def calendar(clean_cache):
    """Official calendar loaded the way the 08:15 job loads it."""
    from marketdata import holidays as h

    with patch("requests.get", return_value=_resp(UPSTOX_PAYLOAD)):
        h.refresh()
    return clean_cache


@pytest.fixture
def clean_cache():
    from django.core.cache import cache

    from marketdata import holidays as h

    for k in (h.CACHE_KEY, h.LAST_GOOD_KEY, h.FAIL_KEY):
        cache.delete(k)
    yield cache
    for k in (h.CACHE_KEY, h.LAST_GOOD_KEY, h.FAIL_KEY):
        cache.delete(k)


def _resp(payload, status=200):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    return r


def test_fetch_keeps_only_fo_trading_holidays():
    from marketdata.holidays import fetch_from_upstox

    with patch("requests.get", return_value=_resp(UPSTOX_PAYLOAD)):
        got = fetch_from_upstox()
    assert got == {
        dt.date(2026, 10, 2): "Gandhi Jayanti",
        dt.date(2026, 11, 24): "Guru Nanak Jayanti",
        dt.date(2027, 1, 26): "Republic Day",       # new year's list arrives on its own
    }


def test_refresh_then_lookup_uses_cached_calendar(clean_cache):
    from marketdata import holidays as h

    with patch("requests.get", return_value=_resp(UPSTOX_PAYLOAD)):
        assert h.refresh() == 3
    with patch("requests.get", side_effect=AssertionError("must not refetch")):
        assert h.holiday_name(dt.date(2027, 1, 26)) == "Republic Day"
        assert h.is_trading_day(dt.date(2026, 2, 19))    # settlement holiday trades


def test_upstox_down_keeps_last_good_then_static(clean_cache):
    from marketdata import holidays as h

    with patch("requests.get", return_value=_resp(UPSTOX_PAYLOAD)):
        h.refresh()
    clean_cache.delete(h.CACHE_KEY)                     # daily copy expired
    with patch("requests.get", return_value=_resp({}, status=503)):
        assert h.refresh() == 0                         # previous calendar kept
    assert h.holiday_name(dt.date(2027, 1, 26)) == "Republic Day"
    clean_cache.delete(h.LAST_GOOD_KEY)
    # nothing cached at all → verified static list (pytest never hits the network)
    assert h.is_market_holiday(dt.date(2026, 10, 2))
    assert h.is_market_holiday(dt.date(2026, 3, 3))     # Holi, missing from the old market_utils list


def test_entry_block_reason_weekend_holiday_hours(calendar):
    from marketdata import holidays as h

    def at(y, m, d, hh, mm):
        return IST.localize(dt.datetime(y, m, d, hh, mm))

    assert "Gandhi Jayanti" in h.entry_block_reason(at(2026, 10, 2, 11, 0))
    assert "weekend" in h.entry_block_reason(at(2026, 10, 3, 11, 0))
    assert "Market closed (now 08:59" in h.entry_block_reason(at(2026, 10, 5, 8, 59))
    assert h.entry_block_reason(at(2026, 10, 5, 11, 0)) == ""


def test_market_utils_uses_dynamic_calendar(calendar):
    from marketdata import market_utils as mu

    assert mu.is_nse_holiday(dt.date(2026, 11, 24))       # was missing from its own list
    assert not mu.is_nse_holiday(dt.date(2026, 4, 17))    # its list had wrong dates nearby
    s = mu.get_market_session(IST.localize(dt.datetime(2026, 10, 2, 11, 0)))
    assert s["status"] == "HOLIDAY" and "Gandhi Jayanti" in s["label"]


@pytest.mark.django_db
def test_quick_execute_rejects_orders_on_a_holiday(client, calendar):
    from django.contrib.auth.models import User

    u = User.objects.create_user("holidaytrader", password="pw123456")
    client.force_login(u)
    holiday_11am = IST.localize(dt.datetime(2026, 10, 2, 11, 0))
    with patch("django.utils.timezone.now", return_value=holiday_11am):
        r = client.post("/autotrade/api/quick-execute/", data="{}", content_type="application/json")
    assert r.status_code == 400
    assert "Gandhi Jayanti" in r.json()["error"]


@pytest.mark.django_db
def test_paper_fanout_skips_on_a_holiday(calendar):
    from autotrade import tasks

    with patch("marketdata.holidays._dt") as fake_dt:
        fake_dt.date = dt.date
        fake_dt.datetime.now.return_value = IST.localize(dt.datetime(2026, 10, 2, 11, 0))
        result = tasks.paper_trade_signal.run(
            index="NIFTY", strike=22500, option_type="PE", entry_price=100,
            sl_price=90, target_price=130,
        )
    assert "Gandhi Jayanti" in result


def test_live_entry_window_closed_on_holiday(calendar):
    from autotrade import tasks

    with patch("django.utils.timezone.now",
               return_value=IST.localize(dt.datetime(2026, 10, 2, 11, 0))):
        assert tasks._live_entry_window_open() is False
    with patch("django.utils.timezone.now",
               return_value=IST.localize(dt.datetime(2026, 10, 5, 11, 0))):
        assert tasks._live_entry_window_open() is True


def test_static_fallback_message_has_no_duplicate_label(clean_cache):
    from marketdata import holidays as h

    msg = h.entry_block_reason(IST.localize(dt.datetime(2026, 10, 2, 11, 0)))
    assert msg == "Market closed today (exchange holiday). Orders are not accepted."
    assert h.closed_day_reason(dt.date(2026, 10, 2)) == "market closed (exchange holiday)"
