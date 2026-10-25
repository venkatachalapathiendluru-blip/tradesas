"""Historical-data collection enablement (2026-09-18 implementation phase).

Deterministic, zero-provider-call tests for the enablement changes:
  * exact-contract identity (expiry + per-side instrument keys) persisted at
    tape capture time by traps.cvd_engine.capture_orderflow and
    traps.oi_flow.take_snapshot;
  * intraday MarketRecord volume preservation (genuine provider value or
    NULL — never derived, never dropped);
  * the canonical cache expiry passthrough helper (optionchain.data_cache).

Guard tests that already exist elsewhere (forensic + CAI suites) are run as
part of the full Phase-6 verification: synthetic rejection, freshness guard,
same-minute / same-bucket dedup, 375-minute session window, UTC-aware
timestamps, provenance REAL_LIVE, zero broker calls on the capture path.
"""
from datetime import date, datetime, timedelta
from contextlib import contextmanager

import pandas as pd
import pytest
import pytz
from unittest.mock import patch

REAL_PAYLOAD = {
    "source": "upstox",
    "spot": 23600.0,
    "pcr": 0.9,
    "max_pain": 23600,
    "expiry": "18-SEP-2026",
    "chain": {
        23600: {
            "expiry": "2026-09-18",
            "ce": 200.0,
            "pe": 180.0,
            "call_bid": 199.0,
            "call_ask": 201.0,
            "put_bid": 179.0,
            "put_ask": 181.0,
            "call_vol": 1000,
            "put_vol": 900,
            "ce_oi": 500000,
            "pe_oi": 550000,
            "ce_iv": 12.5,
            "put_iv": 13.5,
            "call_instrument_key": "NSE_FO|69797",
            "put_instrument_key": "NSE_FO|69798",
        }
    },
}


# ── Cache expiry passthrough ─────────────────────────────────────────────────


def test_cache_expiry_date_supports_canonical_formats():
    from optionchain.data_cache import cache_expiry_date

    assert cache_expiry_date("18-SEP-2026") == date(2026, 9, 18)  # payload legacy fmt
    assert cache_expiry_date("2026-09-18") == date(2026, 9, 18)  # upstox row fmt
    assert cache_expiry_date("18-09-2026") == date(2026, 9, 18)  # %d-%m-%Y fmt
    assert cache_expiry_date(None) is None
    assert cache_expiry_date("") is None
    assert cache_expiry_date("not-a-date") is None


# ── A · capture_orderflow: expiry + per-side instrument keys ─────────────────


@pytest.mark.django_db
def test_orderflow_persists_expiry_and_per_side_instrument_keys():
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    with patch("optionchain.data_cache.get", return_value=REAL_PAYLOAD), \
         patch("optionchain.data_cache.get_age", return_value=1):
        assert capture_orderflow("NIFTY") == 2

    ce = OrderFlowBar.objects.get(index="NIFTY", side="CE")
    pe = OrderFlowBar.objects.get(index="NIFTY", side="PE")
    # CE -> call_instrument_key, PE -> put_instrument_key (exact contract)
    assert ce.expiry == date(2026, 9, 18)
    assert ce.instrument_key == "NSE_FO|69797"
    assert pe.expiry == date(2026, 9, 18)
    assert pe.instrument_key == "NSE_FO|69798"


# ── C/D · take_snapshot: expiry + per-side keys, legacy singular stays blank ─


@pytest.mark.django_db
def test_oi_snapshot_persists_expiry_and_per_side_keys():
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot

    with patch("optionchain.data_cache.get", return_value=REAL_PAYLOAD), \
         patch("optionchain.data_cache.get_age", return_value=1):
        assert take_snapshot("NIFTY") == 1

    row = OISnapshot.objects.get(index="NIFTY", strike=23600)
    assert row.expiry == date(2026, 9, 18)
    assert row.call_instrument_key == "NSE_FO|69797"
    assert row.put_instrument_key == "NSE_FO|69798"
    # A dual-sided row has no single honest key — legacy field stays absent.
    assert row.instrument_key == ""
    # Premium + OI telemetry unregressed while identity is captured.
    assert row.call_ltp == 200.0
    assert row.put_ltp == 180.0
    assert row.call_oi == 500000
    assert row.put_oi == 550000
    assert row.provenance == "REAL_LIVE"


# ── G · missing identity is preserved as NULL/blank, never fabricated ────────


@pytest.mark.django_db
def test_identity_absent_is_preserved_null_blank_both_producers():
    from traps.cvd_engine import capture_orderflow
    from traps.oi_flow import take_snapshot
    from traps.models import OrderFlowBar, OISnapshot

    sparse = {
        "source": "upstox",
        "spot": 23600.0,
        "chain": {
            23600: {
                "ce": 200.0, "pe": 180.0,
                "call_bid": 199.0, "call_ask": 201.0,
                "put_bid": 179.0, "put_ask": 181.0,
                "call_vol": 1000, "put_vol": 900,
            }
        },
    }
    with patch("optionchain.data_cache.get", return_value=sparse), \
         patch("optionchain.data_cache.get_age", return_value=1):
        assert capture_orderflow("NIFTY") == 2
        assert take_snapshot("NIFTY") == 1

    bar = OrderFlowBar.objects.get(index="NIFTY", side="CE")
    assert bar.expiry is None and bar.instrument_key == ""
    row = OISnapshot.objects.get(index="NIFTY", strike=23600)
    assert row.expiry is None
    assert row.call_instrument_key == ""
    assert row.put_instrument_key == ""
    assert row.instrument_key == ""
    assert row.call_ltp == 200.0  # premium truth preserved without identity
    assert row.put_ltp == 180.0


# ── L · OISnapshot stores actual cache premiums (never re-derived) ──────────


@pytest.mark.django_db
def test_oi_snapshot_stores_actual_cache_premiums_with_identity():
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot

    payload = {
        "source": "upstox",
        "spot": 23600.0,
        "chain": {
            23600: {
                "expiry": "2026-09-18",
                "ce": 669.55, "pe": 505.55,
                "ce_ltp": 1.0, "pe_ltp": 2.0,  # legacy noise must LOSE
                "call_oi": 500, "put_oi": 700,
                "call_instrument_key": "NSE_FO|111",
                "put_instrument_key": "NSE_FO|222",
            }
        },
    }
    with patch("optionchain.data_cache.get", return_value=payload), \
         patch("optionchain.data_cache.get_age", return_value=1):
        take_snapshot("BANKNIFTY")

    row = OISnapshot.objects.get(index="BANKNIFTY", strike=23600)
    assert row.call_ltp == 669.55
    assert row.put_ltp == 505.55
    assert row.call_instrument_key == "NSE_FO|111"
    assert row.put_instrument_key == "NSE_FO|222"
    assert row.expiry == date(2026, 9, 18)


# ── M/N · intraday volume: genuine value preserved, NaN -> NULL ──────────────


class _FakeTicker:
    def __init__(self, symbol, frames_by_interval):
        self._symbol = symbol
        self._frames = frames_by_interval

    def history(self, **kwargs):
        if self._symbol == "^INDIAVIX":
            return pd.DataFrame()
        return self._frames.get(kwargs.get("interval"), pd.DataFrame())


# ── Deterministic market-data fixtures ───────────────────────────────────────
# run_update computes its freshness goal as "_expected_latest" (today during
# hours, the previous trading session before 09:00, rolling back non-trading
# days). We derive every fixture timestamp from precisely that same rule via
# the real is_trading_day utility, so the mocked feed is fresh precisely when
# production expects it to be — at any wall-clock time and on any date the
# suite is run.

_IST = pytz.timezone("Asia/Kolkata")


def _expected_latest_ist():
    """Mirror of marketdata.views.run_update's freshness target (uses the real
    is_trading_day utility so holiday rules can't drift between test/code)."""
    from datetime import time as _t

    from marketdata.market_utils import is_trading_day

    now_ist = datetime.now(_IST)
    expected = now_ist.date()
    if now_ist.time() < _t(9, 15):
        expected -= timedelta(days=1)
    while not is_trading_day(expected):
        expected -= timedelta(days=1)
    return expected


def _volume_frames(expected, stale=False):
    """Yahoo-style OHLCV frames pinned to the freshness target.

    stale=True reproduces the production incident this suite guards: the 1d feed
    frozen sessions behind while intraday bars for exactly one later session
    (expected-2) are present — enough to prove the stale feed isn't silently
    written, not enough to rebuild _expected_latest.
    """
    ohlcv = ["Open", "High", "Low", "Close", "Volume"]

    def _bar_ts(day, hours_minutes):
        """Naive UTC bar timestamps — fetch_index_history localizes them to IST."""
        return [datetime(day.year, day.month, day.day, h, m) for h, m in hours_minutes]

    if stale:
        daily = pd.DataFrame(
            [
                [26000.0, 26100.0, 25950.0, 26075.0, 120000000],
                [26075.0, 26200.0, 26050.0, 26150.0, 128000000],
                [26150.0, 26180.0, 26000.0, 26040.0, 115000000],
            ],
            index=pd.date_range(end=expected - timedelta(days=3), periods=3, freq="D"),
            columns=ohlcv,
        )
        # Only the expected-2 session has intraday bars.
        day_b = expected - timedelta(days=2)
        h30 = pd.DataFrame(
            [
                [26000.0, 26050.0, 26000.0, 26040.0, 4200],
                [26040.0, 26090.0, 26030.0, 26080.0, 4300],
            ],
            index=_bar_ts(day_b, [(4, 0), (4, 30)]),
            columns=ohlcv,
        )
        hh = pd.DataFrame(
            [
                [26000.0, 26100.0, 25990.0, 26090.0, 12400],
                [26090.0, 26150.0, 26080.0, 26120.0, 12800],
            ],
            index=_bar_ts(day_b, [(4, 0), (5, 0)]),
            columns=ohlcv,
        )
        return {"1d": daily, "30m": h30, "1h": hh, "5m": pd.DataFrame()}

    daily = pd.DataFrame(
        [
            [26000.0, 26100.0, 25950.0, 26075.0, 120000000],
            [26075.0, 26200.0, 26050.0, 26150.0, 128000000],
            [26150.0, 26180.0, 26000.0, 26040.0, 115000000],
        ],
        index=pd.date_range(end=expected, periods=3, freq="D"),
        columns=ohlcv,
    )
    # 30m bars on the expected session (now, or "yesterday" pre-09:00) and on
    # expected-2: the last NaN row must persist as NULL, never be derived.
    day_a = expected
    day_b = expected - timedelta(days=2)
    h30 = pd.DataFrame(
        [
            [26000.0, 26050.0, 26000.0, 26040.0, 4200],
            [26040.0, 26090.0, 26030.0, 26080.0, 4300],
            [26080.0, 26120.0, 26070.0, 26110.0, 4510],
            [26100.0, 26140.0, 26090.0, 26130.0, float("nan")],
        ],
        index=_bar_ts(day_b, [(4, 0), (4, 30)]) + _bar_ts(day_a, [(4, 0), (4, 30)]),
        columns=ohlcv,
    )
    hh = pd.DataFrame(
        [
            [26000.0, 26100.0, 25990.0, 26090.0, 12400],
            [26090.0, 26150.0, 26080.0, 26120.0, 12800],
        ],
        index=_bar_ts(day_b, [(4, 0), (5, 0)]),
        columns=ohlcv,
    )
    return {"1d": daily, "30m": h30, "1h": hh, "5m": pd.DataFrame()}


@contextmanager
def _mock_market(stale=False):
    """Fake yfinance feed + zeroed side feeds for run_update; yields the
    expected-latest date the fixtures were built around."""
    expected = _expected_latest_ist()
    frames = _volume_frames(expected, stale=stale)
    with patch(
            "marketdata.views.yf.Ticker",
            new=lambda sym: _FakeTicker(sym, frames),
        ), \
         patch("marketdata.views.fetch_intraday_pcr", return_value=0), \
         patch("marketdata.views.fetch_fii_dii", return_value=[]):
        yield expected


@pytest.mark.django_db
def test_fetch_index_history_preserves_intraday_volume_and_nan_becomes_null():
    from marketdata.views import fetch_index_history

    with _mock_market() as expected:
        records = fetch_index_history("^NSEI", days=5, include_live_daily=False)

    thirty = [r for r in records if r["interval"] == "30m"]
    assert len(thirty) == 4
    by_date_time = {
        (r["date"], f"{r['hour']:%H:%M}"): r["volume"] for r in thirty
    }
    yesterday = expected - timedelta(days=2)
    assert by_date_time[(yesterday, "09:30")] == 4200
    assert by_date_time[(yesterday, "10:00")] == 4300
    assert by_date_time[(expected, "09:30")] == 4510  # genuine value preserved
    assert by_date_time[(expected, "10:00")] is None  # NaN -> NULL, never derived

    daily = [r for r in records if r["interval"] == "1d"]
    assert all(int(r["volume"]) == r["volume"] for r in daily)  # daily unchanged


@pytest.mark.django_db
def test_run_update_persists_intraday_volume_and_daily_volume():
    from marketdata.models import MarketRecord
    from marketdata.views import run_update

    with _mock_market() as expected:
        msg = run_update(auto=False, index="NIFTY", _days_override=5)

    assert msg.startswith("✅ NIFTY synced")

    yesterday = expected - timedelta(days=2)

    thirty = MarketRecord.objects.filter(index="NIFTY", interval="30m")
    assert thirty.count() == 4
    vol_by_date_time = {
        (r["date"], r["hour"].strftime("%H:%M")): r["volume"]
        for r in thirty.values("date", "hour", "volume")
    }
    assert vol_by_date_time[(yesterday, "09:30")] == 4200
    assert vol_by_date_time[(yesterday, "10:00")] == 4300
    assert vol_by_date_time[(expected, "09:30")] == 4510  # persisted, not dropped
    assert vol_by_date_time[(expected, "10:00")] is None  # NaN row persisted NULL

    daily = MarketRecord.objects.filter(index="NIFTY", interval="1d")
    assert daily.count() == 3  # exactly the 3 provider sessions
    daily_vols = {v for v in daily.values_list("volume", flat=True)}
    assert daily_vols == {120000000, 128000000, 115000000}  # daily unchanged


@pytest.mark.django_db
def test_run_update_rejects_genuinely_stale_daily_feed():
    """A daily feed that cannot reach the freshness target must not be written
    (the Sep-2026 ^BSESN case: 1d frozen, intraday behind, nothing written)."""
    from marketdata.models import MarketRecord
    from marketdata.views import run_update

    with _mock_market(stale=True):
        msg = run_update(auto=False, index="NIFTY", _days_override=5)

    assert msg.startswith("WARNING NIFTY")
    assert "stale through" in msg
    assert "Existing records preserved" in msg
    # Stale daily data is rejected: nothing from the stale/gapped feed is written.
    assert MarketRecord.objects.filter(index="NIFTY").count() == 0

@pytest.mark.django_db
def test_run_update_keeps_a_stored_daily_candle_the_fetch_does_not_replace():
    """22 Oct 2026: each 5-min run fetched 21 Oct intraday bars but no 21 Oct 1d
    row, and the delete-by-date wiped the stored 21 Oct candle — pivots fell
    back to 19 Oct. Intraday rows are still replaced; the daily candle stays."""
    from marketdata.models import MarketRecord
    from marketdata.views import run_update

    with _mock_market() as expected:
        day_b = expected - timedelta(days=2)
        frames = _volume_frames(expected)
        frames["1d"] = frames["1d"][frames["1d"].index.date != day_b]
        MarketRecord.objects.create(index="NIFTY", date=day_b, interval="1d",
                                    open=1, high=3, low=1, close=2, points=0)
        MarketRecord.objects.create(index="NIFTY", date=day_b, interval="30m",
                                    hour=datetime(2000, 1, 1, 15, 0).time(),
                                    open=1, high=1, low=1, close=1, points=0)
        with patch("marketdata.views.yf.Ticker", new=lambda sym: _FakeTicker(sym, frames)):
            msg = run_update(auto=False, index="NIFTY", _days_override=5)

    assert msg.startswith("✅ NIFTY synced")
    kept = MarketRecord.objects.get(index="NIFTY", interval="1d", date=day_b)
    assert float(kept.close) == 2
    assert MarketRecord.objects.filter(index="NIFTY", interval="30m", date=day_b).count() == 2
    nxt = MarketRecord.objects.get(index="NIFTY", interval="1d", date=expected - timedelta(days=1))
    assert float(nxt.points) == 26150.0 - 2                 # moves from the kept candle
