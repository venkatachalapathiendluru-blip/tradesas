"""Bots received empty inputs (16 Oct 2026) — fixes pinned here.

* candle_service asked Upstox v2 for "5minute"/"15minute" → HTTP 400
  ("Interval accepts one of (1minute,30minute)"), so every bot used volume-less
  index-spot candles.
* VPIE read Redis hashes with str keys while the raw client returns bytes →
  tick_count always 0 → "INSUFFICIENT_DATA" despite 63k stored ticks.
* futures_runner read vpie:/mse:/vix_value cache keys nothing writes → no VWAP,
  no opening range, VIX always 15.0.
"""
import datetime as dt
from unittest import mock

import pytest


# ── candle service routing ──────────────────────────────────────────────────

class _Resp:
    status_code = 200

    def __init__(self, url):
        self.url = url

    def json(self):
        return {"data": {"candles": [["2026-10-16T09:20:00+05:30", 10, 12, 9, 11, 500, 0],
                                     ["2026-10-16T09:15:00+05:30", 9, 11, 8, 10, 400, 0]]}}


@pytest.mark.parametrize("interval,path", [("5minute", "/v3/historical-candle/intraday/NSE_FO%7C1/minutes/5"),
                                           ("15minute", "/v3/historical-candle/intraday/NSE_FO%7C1/minutes/15"),
                                           ("1minute", "/v2/historical-candle/intraday/NSE_FO%7C1/1minute"),
                                           ("30minute", "/v2/historical-candle/intraday/NSE_FO%7C1/30minute")])
def test_intervals_use_an_endpoint_that_accepts_them(interval, path):
    from autotrade.services import candle_service as cs

    seen = {}

    def _get(url, **k):
        seen["url"] = url
        return _Resp(url)

    with mock.patch("django.core.cache.cache.get", return_value="tok"), mock.patch("requests.get", _get):
        out = cs._fetch_from_upstox("NSE_FO|1", interval=interval)
    assert seen["url"].endswith(path)
    assert [c["volume"] for c in out] == [400, 500]          # chronological, volume kept


def test_15m_getter_asks_for_15_minute_bars():
    from autotrade.services import candle_service as cs

    with mock.patch.object(cs, "_fetch_from_upstox", return_value=[]) as f, \
         mock.patch("django.core.cache.cache.get", return_value=None):
        cs.get_candles_15m("NSE_FO|1")
    assert f.call_args.kwargs["interval"] == "15minute"


# ── VPIE reads bytes replies ────────────────────────────────────────────────

def test_vpie_decodes_bytes_hash_replies():
    from marketdata.services import volume_profile_engine as V

    assert V._hash_str({b"tick_count": b"63609", b"last_price": b"23126.05"}) == \
        {"tick_count": "63609", "last_price": "23126.05"}
    fake = mock.Mock()
    fake.hgetall.return_value = {b"tick_count": b"12", b"last_price": b"100.5", b"last_ts": b"1"}
    with mock.patch.object(V, "_r", return_value=fake):
        st = V.get_status("NIFTY")
    assert st["tick_count"] == 12 and st["last_price"] == 100.5


def test_vpie_rolling_profile_reads_bytes_members():
    from marketdata.services import volume_profile_engine as V

    fake = mock.Mock()
    fake.zrangebyscore.return_value = [b"100.00|5", b"105.00|3", b"110.00|2", b"100.00|1"]
    with mock.patch.object(V, "_r", return_value=fake), \
         mock.patch.object(V, "_build_profile", side_effect=lambda m: m) as bp:
        out = V._compute_rolling_profile("NIFTY", 300)
    assert out == {"100.00": 6.0, "105.00": 3.0, "110.00": 2.0}


# ── runner market data ──────────────────────────────────────────────────────

def _bars():
    t = ["09:15", "09:20", "09:25", "09:30"]
    return [{"time": f"2026-10-16T{x}:00+05:30", "open": 100 + i, "high": 102 + i, "low": 99 + i,
             "close": 101 + i, "volume": 1000} for i, x in enumerate(t)]


def test_vwap_is_basis_adjusted_to_spot():
    from strategy.futures_runner import _basis_adjusted_vwap

    out = _basis_adjusted_vwap(_bars(), spot=94.0)            # futures last close 104 → basis +10
    assert out["vwap_source"] == "futures_5m_basis_adjusted"
    # typical price of bar i = (102+i + 99+i + 101+i)/3 = 100.67+i → VWAP 102.17, minus basis 10
    assert out["vwap"] == pytest.approx(102.17 - 10, abs=0.01)
    assert out["std_dev"] > 0


def test_vwap_needs_volume():
    from strategy.futures_runner import _basis_adjusted_vwap

    no_vol = [dict(b, volume=0) for b in _bars()]
    assert _basis_adjusted_vwap(no_vol, spot=94.0) == {}


def test_opening_range_from_first_three_bars():
    from strategy.futures_runner import _opening_range

    out = _opening_range(_bars(), spot=94.0)
    assert out == {"or_high": 104 - 10, "or_low": 99 - 10, "or_source": "futures_5m_basis_adjusted"}
    assert _opening_range(_bars()[:2], spot=94.0) == {}       # before 09:30


def test_fill_live_context_uses_vpie_vwap_or_and_real_vix():
    from strategy import futures_runner as fr

    data = {"spot": 94.0, "vix": 15.0, "vpie": {}, "mse": {}, "candles_5m": _bars()}
    vpie = {"has_data": True, "state": "ACTIVE", "poc": 95.0}
    with mock.patch("marketdata.services.volume_profile_engine.get_vpie_result", return_value=vpie), \
         mock.patch("optionchain.data_cache.get", return_value={}), \
         mock.patch("optionchain.vix.for_decision", return_value=(14.0, "available")):
        fr._fill_live_context(data, "NIFTY")
    assert data["vpie"]["poc"] == 95.0 and data["vpie"]["vwap"] > 0
    assert data["mse"]["or_high"] == 94 and data["vix"] == 14.0 and data["vix_available"] is True


def test_fill_live_context_flags_missing_vix():
    from strategy import futures_runner as fr

    data = {"spot": 94.0, "vix": 15.0, "vpie": {}, "mse": {}, "candles_5m": []}
    with mock.patch("marketdata.services.volume_profile_engine.get_vpie_result", return_value={"has_data": False}), \
         mock.patch("optionchain.data_cache.get", return_value={}), \
         mock.patch("optionchain.vix.for_decision", return_value=(15.0, "unavailable")):
        fr._fill_live_context(data, "NIFTY")
    assert data["vix"] == 15.0 and data["vix_available"] is False and not data["vpie"]


def test_candle_cache_keeps_the_full_day_for_every_caller():
    """scalp_scanner asks for 25 bars, the runner for 78 — the cache must not
    hand the runner the scanner's trimmed list."""
    from django.core.cache import cache

    from autotrade.services import candle_service as cs

    day = [{"time": f"t{i}", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1} for i in range(39)]
    cache.delete("candles_5m_svc:NSE_FO|9")
    try:
        with mock.patch.object(cs, "_fetch_from_upstox", return_value=day) as f:
            assert len(cs.get_candles_5m("NSE_FO|9", n_bars=25)) == 25
            assert len(cs.get_candles_5m("NSE_FO|9")) == 39          # served from cache, full day
        assert f.call_count == 1
    finally:
        cache.delete("candles_5m_svc:NSE_FO|9")


@pytest.mark.django_db
def test_option_selling_bot_is_signal_only(django_user_model):
    """Iron condor / straddle bots used to open a SHORT index future priced at
    the condor credit (FuturesPosition #1–#4, Oct 2026)."""
    from types import SimpleNamespace

    from autotrade.models import AutoTradeProfile
    from strategy import futures_runner as fr

    u = django_user_model.objects.create_user("condor_bot", password="x")
    AutoTradeProfile.objects.create(user=u, paper_mode=True)
    dep = SimpleNamespace(id=990, user=u, strategy_type="STRADDLE", index="NIFTY",
                          futures_instrument="NIFTY_FUT", state="WAITING", multiplier=1, paper_mode=True)
    plugin = mock.Mock()
    plugin.generate_signal.return_value = SimpleNamespace(
        is_actionable=True, direction="SELL", rationale="Iron Condor NIFTY credit=54.1", meta={})
    plugin.validate_entry.return_value = True
    with mock.patch.object(fr, "_resolve_plugin_name", return_value="iron_condor"), \
         mock.patch.object(fr, "_build_market_data", return_value={"spot": 22500}), \
         mock.patch.object(fr, "_record_dep_status") as rec, \
         mock.patch.object(fr, "_execute_option_signal") as exe:
        assert fr._process_deployment(dep, {"iron_condor": plugin}) is False
    assert not exe.called
    assert "not executed yet" in rec.call_args_list[-1].args[3]
