"""marketdata.open_outlook_log._intraday: empty / tz-naive downloads and cache TTL."""
import sys
import types

import pandas as pd

from marketdata import open_outlook_log as ool


def _fake_yf(frames):
    calls = []

    def download(*a, **k):
        calls.append(a)
        return frames.pop(0)

    return types.SimpleNamespace(download=download), calls


def test_empty_download_returns_none_and_is_not_cached(monkeypatch):
    ool._INTRA_CACHE.clear()
    good = pd.DataFrame({"Close": [1.0]}, index=pd.DatetimeIndex(["2026-10-15 03:45"], tz="UTC"))
    yf, calls = _fake_yf([pd.DataFrame(), good])
    monkeypatch.setitem(sys.modules, "yfinance", yf)
    assert ool._intraday("NIFTY") is None          # empty → None, no tz_convert crash
    df = ool._intraday("NIFTY")                     # retried, not stuck on None
    assert df is not None and str(df.index.tz) == "Asia/Kolkata" and len(calls) == 2


def test_naive_index_is_treated_as_utc(monkeypatch):
    ool._INTRA_CACHE.clear()
    naive = pd.DataFrame({"Close": [1.0]}, index=pd.DatetimeIndex(["2026-10-15 03:45"]))
    yf, _ = _fake_yf([naive])
    monkeypatch.setitem(sys.modules, "yfinance", yf)
    df = ool._intraday("NIFTY")
    assert df.index[0].strftime("%H:%M") == "09:15"


def test_cache_expires(monkeypatch):
    ool._INTRA_CACHE.clear()
    mk = lambda: pd.DataFrame({"Close": [1.0]}, index=pd.DatetimeIndex(["2026-10-15 03:45"], tz="UTC"))
    yf, calls = _fake_yf([mk(), mk()])
    monkeypatch.setitem(sys.modules, "yfinance", yf)
    ool._intraday("NIFTY"); ool._intraday("NIFTY")
    assert len(calls) == 1                          # within TTL: one download
    monkeypatch.setattr(ool, "_INTRA_TTL_S", -1)
    ool._intraday("NIFTY")
    assert len(calls) == 2                          # expired: downloads again


import datetime as dt  # noqa: E402

import pytest  # noqa: E402


@pytest.mark.django_db
def test_no_data_rows_are_retried_within_window(monkeypatch):
    import pytz

    from marketdata.models import OpenOutlookLog

    ist = pytz.timezone("Asia/Kolkata")
    from django.utils import timezone

    mk = lambda d, st: OpenOutlookLog.objects.create(index="NIFTY", session_date=d, status=st, news_lean="BEARISH",
                                                     gap_call="UP", implied_gap_pct=0.22,
                                                     window_start=timezone.now(), logged_at=timezone.now())
    recent = mk(dt.date(2026, 10, 15), OpenOutlookLog.STATUS_NO_DATA)
    old = mk(dt.date(2026, 9, 1), OpenOutlookLog.STATUS_NO_DATA)
    monkeypatch.setattr(ool, "session_prices", lambda ix, d: {"prev_close": 22623.0, "open": 22700.0,
                                                               "p1015": 22760.0, "close": 22999.0})
    n = ool.grade_pending(now=ist.localize(dt.datetime(2026, 10, 15, 20, 50)))
    recent.refresh_from_db(); old.refresh_from_db()
    assert n == 1 and recent.status == OpenOutlookLog.STATUS_GRADED and recent.lean_ok is False
    assert old.status == OpenOutlookLog.STATUS_NO_DATA
