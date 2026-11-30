"""
Counter-trend chase guard + daily-candle fallback (loss audit 2026-10-02).

Audit over 157 resolved signals with real 1-min candles: a counter-trend side
(CE below daily EMA20 / PE above it) bought in the top/bottom 20% of the day's
range went 2W / 13L / 21E (sum -169%); the same chase WITH the trend won 64%.
"""
from unittest.mock import patch

import pytest

MOD = "marketdata.secondary_signal_tasks"


def _ctx(spot, hi=22610.0, lo=22217.0, ema20=23222.0):
    live = {"spot": spot, "day_high": hi, "day_low": lo}
    return (
        patch("marketdata.night_engine.get_daily_candles", return_value=[{"close": 1}] * 30),
        patch("marketdata.night_engine._compute_technicals", return_value={"ema20": ema20}),
        patch("optionchain.data_cache.get", return_value=live),
    )


def _blocked(side, **kw):
    from marketdata.secondary_signal_tasks import _counter_trend_chase_blocked

    a, b, c = _ctx(**kw)
    with a, b, c:
        return _counter_trend_chase_blocked("NIFTY", side)


def test_ce_at_day_high_below_ema20_is_blocked():
    assert _blocked("CE", spot=22590.0) is True          # 95% of range, below EMA20


def test_ce_at_day_high_with_trend_is_allowed():
    assert _blocked("CE", spot=22590.0, ema20=22000.0) is False   # above EMA20


def test_ce_mid_range_counter_trend_is_allowed():
    assert _blocked("CE", spot=22420.0) is False         # ~52% of range


def test_pe_at_day_low_above_ema20_is_blocked():
    assert _blocked("PE", spot=22230.0, ema20=22000.0) is True


def test_pe_at_day_low_with_trend_is_allowed():
    assert _blocked("PE", spot=22230.0) is False          # below EMA20 = with trend


def test_missing_data_does_not_block():
    from marketdata.secondary_signal_tasks import _counter_trend_chase_blocked

    with patch("marketdata.night_engine.get_daily_candles", return_value=[]), \
            patch("optionchain.data_cache.get", return_value={}):
        assert _counter_trend_chase_blocked("NIFTY", "CE") is False


@pytest.mark.parametrize("source,expected", [("VOLPROFILE", False), ("NIGHTPLAN", True)])
def test_gate_applies_chase_guard_to_intraday_engines_only(source, expected):
    from marketdata import secondary_signal_tasks as sst

    with patch.object(sst, "_tape_alignment_ok", return_value=True), \
            patch.object(sst, "_counter_trend_reversal_blocked", return_value=False), \
            patch.object(sst, "_opposite_side_recent", return_value=False), \
            patch.object(sst, "_counter_trend_chase_blocked", return_value=True), \
            patch("marketdata.scalp_engine._short_term_pct", return_value=0.5):
        assert sst.gate_allows_signal("NIFTY", "CE", source) is expected


def test_daily_candles_fall_back_to_upstox_when_angelone_empty():
    from django.core.cache import cache

    from marketdata import night_engine as ne

    cache.delete("nightplan:candles:BANKNIFTY")
    rows = [{"date": f"2026-09-{d:02d}", "open": 1, "high": 2, "low": 0.5, "close": 1.5,
             "volume": 0} for d in range(1, 26)]
    try:
        with patch("optionchain.angelone.fetch_historical_candles", return_value=[]), \
                patch.object(ne, "_upstox_daily_candles", return_value=rows) as up:
            assert ne.get_daily_candles("BANKNIFTY") == rows
            up.assert_called_once()
        # second read is served from cache
        with patch.object(ne, "_upstox_daily_candles") as up2:
            assert ne.get_daily_candles("BANKNIFTY") == rows
            up2.assert_not_called()
    finally:
        cache.delete("nightplan:candles:BANKNIFTY")
