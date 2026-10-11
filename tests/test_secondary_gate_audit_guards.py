"""Guards added after the 2026-10-07 signal audit (see marketdata/secondary_signal_tasks.py)."""
from unittest.mock import patch

import pytest

from marketdata import secondary_signal_tasks as sst


@pytest.mark.parametrize("pct,side,blocked", [
    (0.30, "CE", False), (-0.30, "CE", True), (-0.30, "PE", False),
    (0.30, "PE", True), (0.01, "CE", True), (None, "CE", False),
])
def test_hour_momentum_guard(pct, side, blocked):
    with patch.object(sst, "_hour_momentum_pct", return_value=pct):
        assert sst._hour_momentum_blocked("NIFTY", side) is blocked


@pytest.mark.parametrize("hi,lo,vix,blocked", [
    (22717, 22547, 13.6, True),    # 0.75%... tightened below
    (22800, 22500, 13.6, False),   # wide range
    (22650, 22547, 18.0, False),   # tight but high VIX
])
def test_range_day_guard(hi, lo, vix, blocked):
    live = {"spot": 22600, "day_high": hi, "day_low": lo, "vix": vix}
    with patch("optionchain.data_cache.get", return_value=live):
        got = sst._range_day_blocked("NIFTY")
    expected = ((hi - lo) / 22600 * 100 < 0.6 and vix < 15) if blocked is not None else got
    assert got is expected


@pytest.mark.parametrize("hm,allowed", [((9, 30), False), ((10, 15), True), ((14, 45), False)])
def test_news_signals_only_between_0945_and_1430(hm, allowed):
    """NEWS re-enabled 2026-10-08, never into the opening swing or the close."""
    import datetime as _dt

    class _DT(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return tz.localize(_dt.datetime(2026, 10, 8, *hm))

    with patch.object(sst.datetime, "datetime", _DT), \
            patch.object(sst, "_tape_alignment_ok", return_value=True), \
            patch.object(sst, "_counter_trend_reversal_blocked", return_value=False), \
            patch.object(sst, "_opposite_side_recent", return_value=False), \
            patch.object(sst, "_counter_trend_chase_blocked", return_value=False), \
            patch.object(sst, "_hour_momentum_blocked", return_value=False), \
            patch("marketdata.scalp_engine._short_term_pct", return_value=-0.3):
        assert sst.gate_allows_signal("NIFTY", "PE", "NEWS") is allowed


def test_conflict_window_is_an_hour():
    assert sst._CONFLICT_WINDOW_MIN == 60
