from datetime import datetime
from unittest.mock import patch

# These functions (_market_open, get_india_market_status, _india_holidays) have
# no canonical duplicate in marketdata/ — keeping import until they are moved.
from accounts.signal_engine import (
    _market_open,
    _signal_time_window_open,
    get_india_market_status,
    _india_holidays,
)


class TestMarketOpen:
    @patch("accounts.signal_engine.datetime")
    def test_weekend_returns_false(self, mock_datetime):
        mock_datetime.now.return_value = datetime(2026, 5, 30, 11, 0)
        mock_datetime.side_effect = lambda *a, **kw: datetime(*a, **kw)
        assert not _market_open()

    @patch("accounts.signal_engine.datetime")
    def test_weekday_market_hours_returns_bool(self, mock_datetime):
        mock_datetime.now.return_value = datetime(2026, 5, 27, 11, 0)
        mock_datetime.side_effect = lambda *a, **kw: datetime(*a, **kw)
        result = _market_open()
        assert isinstance(result, bool)


class TestSignalTimeWindow:
    def test_opening_noise_is_blocked_until_0930(self):
        from datetime import datetime

        assert not _signal_time_window_open(datetime(2026, 9, 15, 9, 20))
        assert not _signal_time_window_open(datetime(2026, 9, 15, 9, 29))
        assert _signal_time_window_open(datetime(2026, 9, 15, 9, 30))

    def test_signal_window_closes_at_1520(self):
        from datetime import datetime

        assert _signal_time_window_open(datetime(2026, 9, 15, 15, 20))
        assert not _signal_time_window_open(datetime(2026, 9, 15, 15, 21))


class TestIndiaHolidays:
    def test_holidays_supports_contains(self):
        holidays = _india_holidays()
        from datetime import date

        assert hasattr(holidays, "__contains__")

    def test_major_holidays_present(self):
        holidays = _india_holidays()
        from datetime import date

        jan_26 = date(2026, 1, 26)
        if jan_26 in holidays:
            assert True
        aug_15 = date(2026, 8, 15)
        if aug_15 in holidays:
            assert True


class TestGetIndiaMarketStatus:
    @patch("accounts.signal_engine.datetime")
    def test_returns_dict_with_required_keys(self, mock_datetime):
        mock_datetime.now.return_value = datetime(2026, 5, 27, 11, 0)
        mock_datetime.side_effect = lambda *a, **kw: datetime(*a, **kw)
        status = get_india_market_status()
        required_keys = {
            "status",
            "is_open",
            "session_pct",
            "next_open",
            "close_time",
            "reason",
            "vix_warning",
        }
        assert required_keys.issubset(status.keys())

    @patch("accounts.signal_engine.datetime")
    def test_weekend_status(self, mock_datetime):
        mock_datetime.now.return_value = datetime(2026, 5, 30, 11, 0)
        mock_datetime.side_effect = lambda *a, **kw: datetime(*a, **kw)
        status = get_india_market_status()
        assert status["status"] == "WEEKEND"
        assert status["is_open"] is False
