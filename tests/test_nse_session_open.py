"""NSE session state for the stock scanner (kept when the scanner's futures
order ticket was removed, 20 Oct 2026)."""
from __future__ import annotations

import datetime as _dt
from unittest import mock


def test_nse_holiday_closes_session():
    from autotrade.views import _nse_session_open

    ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
    fake_now = _dt.datetime(2026, 10, 2, 11, 0, tzinfo=ist)  # Gandhi Jayanti, Friday 11:00
    with mock.patch("datetime.datetime") as m:
        m.now.return_value = fake_now
        ok, why = _nse_session_open()
    assert not ok and "holiday" in why
