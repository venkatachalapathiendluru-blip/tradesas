"""
Day-direction guard (review 2026-10-20).

93 resolved signals 8–19 Oct: a side bought against the day (spot ≥0.15% below
the open for CE, above it for PE) went 0/10, −106%; with the day 56%, +585%.
2026-10-19: NIFTY open 23,151, CE fired at 23,101 on a bounce and stopped out.
"""
from unittest.mock import patch

import pytest
from django.test import override_settings


def _blocks(side, spot, day_open=23150.85, source="TREND", **live):
    from marketdata.secondary_signal_tasks import day_direction_blocks

    ctx = {"spot": spot, "day_open": day_open, **live}
    with patch("optionchain.data_cache.get", return_value=ctx):
        return day_direction_blocks("NIFTY", side, source)


def test_ce_on_red_day_is_blocked():
    assert _blocks("CE", spot=23100.95) is True       # 19 Oct 10:30, −0.22%


def test_pe_on_red_day_is_allowed():
    assert _blocks("PE", spot=22947.25) is False      # 19 Oct 12:15 winner


def test_pe_on_green_day_is_blocked():
    assert _blocks("PE", spot=23200.0, day_open=23150.0) is True


def test_ce_on_green_day_is_allowed():
    assert _blocks("CE", spot=23200.0, day_open=23150.0) is False


@pytest.mark.parametrize("side", ["CE", "PE"])
def test_inside_threshold_is_allowed(side):
    assert _blocks(side, spot=23150.0 * 1.001, day_open=23150.0 * (1.002 if side == "CE" else 1.0)) is False


def test_missing_open_does_not_block():
    assert _blocks("CE", spot=23000.0, day_open=None) is False


def test_cache_error_does_not_block():
    from marketdata.secondary_signal_tasks import day_direction_blocks

    with patch("optionchain.data_cache.get", side_effect=RuntimeError("down")):
        assert day_direction_blocks("NIFTY", "CE") is False


@override_settings(DAY_DIRECTION_GUARD_MODE="shadow")
def test_shadow_mode_only_logs():
    assert _blocks("CE", spot=23000.0) is False


@override_settings(DAY_DIRECTION_GUARD_MODE="off")
def test_off_mode_skips():
    assert _blocks("CE", spot=23000.0) is False


@override_settings(DAY_DIRECTION_GUARD_PCT=0.5)
def test_threshold_is_configurable():
    assert _blocks("CE", spot=23100.95) is False      # −0.22% < 0.5%


def test_central_gate_blocks_counter_day_intraday_signal():
    from marketdata import secondary_signal_tasks as m

    with patch.object(m, "_tape_alignment_ok", return_value=True), \
            patch.object(m, "_counter_trend_reversal_blocked", return_value=False), \
            patch.object(m, "_opposite_side_recent", return_value=False), \
            patch.object(m, "_counter_trend_chase_blocked", return_value=False), \
            patch.object(m, "day_direction_blocks", return_value=True) as guard, \
            patch.object(m, "_hour_momentum_blocked", return_value=False):
        assert m.gate_allows_signal("BANKNIFTY", "CE", "OCCHAIN") is False
    guard.assert_called_once_with("BANKNIFTY", "CE", "OCCHAIN")


def test_central_gate_exempts_nightplan():
    from marketdata import secondary_signal_tasks as m

    with patch.object(m, "_tape_alignment_ok", return_value=True), \
            patch.object(m, "_counter_trend_reversal_blocked", return_value=False), \
            patch.object(m, "_opposite_side_recent", return_value=False), \
            patch.object(m, "day_direction_blocks", return_value=True) as guard:
        assert m.gate_allows_signal("SENSEX", "PE", "NIGHTPLAN") is True
    guard.assert_not_called()
