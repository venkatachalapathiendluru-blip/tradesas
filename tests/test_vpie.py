"""
Unit tests for the Volume Profile Intelligence Engine (VPIE).

Run with:
  .venv/bin/pytest tests/test_vpie.py -v

All tests are pure / offline — no Redis, no Django DB, no external APIs.
"""

from __future__ import annotations

import pytest

# ─────────────────────────────────────────────────────────────────────────────
# price_action_engine tests (pure functions, no I/O)
# ─────────────────────────────────────────────────────────────────────────────

from marketdata.services.price_action_engine import (
    detect_poc_rejection,
    detect_poc_acceptance,
    detect_vah_breakout,
    detect_val_breakdown,
    detect_hvn_bounce,
    detect_lvn_acceleration,
    get_price_action_signals,
    _empty_signals,
)


class TestPOCRejection:
    def test_rejection_detected_when_price_was_at_poc_and_moved_away(self):
        poc = 24000.0
        # history[0] = current (already away), history[1..] contains poc touch
        price_history = [24100.0, 24001.0, 24000.0, 23999.0, 24002.0]
        assert detect_poc_rejection(24100.0, poc, price_history) is True

    def test_no_rejection_when_price_still_at_poc(self):
        poc = 24000.0
        price_history = [24000.5, 24001.0, 23999.5, 24000.2, 24001.0]
        assert detect_poc_rejection(24000.5, poc, price_history) is False

    def test_no_rejection_with_empty_history(self):
        assert detect_poc_rejection(24100.0, 24000.0, []) is False

    def test_no_rejection_with_zero_poc(self):
        assert detect_poc_rejection(24100.0, 0.0, [24001.0, 24000.0]) is False


class TestPOCAcceptance:
    def test_acceptance_when_clustered_near_poc(self):
        poc = 24000.0
        # 5 out of 8 prices within 0.15% of 24000 = 36 points
        history = [
            24010.0,
            24000.5,
            24001.0,
            23999.5,
            24000.0,
            24002.0,
            23998.5,
            24001.5,
        ]
        assert detect_poc_acceptance(24000.5, poc, history) is True

    def test_no_acceptance_when_spread_out(self):
        poc = 24000.0
        history = [
            23900.0,
            24200.0,
            23800.0,
            24300.0,
            23700.0,
            24400.0,
            23600.0,
            24500.0,
        ]
        assert detect_poc_acceptance(24000.0, poc, history) is False

    def test_no_acceptance_with_zero_poc(self):
        assert detect_poc_acceptance(24000.0, 0.0, [24000.0] * 5) is False


class TestVAHBreakout:
    def test_breakout_when_holding_above_vah(self):
        vah = 24100.0
        history = [24150.0, 24130.0, 24120.0, 24110.0, 24105.0]
        assert detect_vah_breakout(24150.0, vah, history) is True

    def test_no_breakout_only_one_tick_above(self):
        vah = 24100.0
        history = [24150.0, 24090.0, 24080.0, 24070.0, 24060.0]
        assert detect_vah_breakout(24150.0, vah, history) is False

    def test_no_breakout_when_below_vah(self):
        vah = 24100.0
        history = [24050.0, 24060.0, 24070.0, 24080.0, 24090.0]
        assert detect_vah_breakout(24050.0, vah, history) is False


class TestVALBreakdown:
    def test_breakdown_when_holding_below_val(self):
        val = 23900.0
        history = [23850.0, 23860.0, 23870.0, 23880.0, 23890.0]
        assert detect_val_breakdown(23850.0, val, history) is True

    def test_no_breakdown_only_one_tick_below(self):
        val = 23900.0
        history = [23850.0, 23920.0, 23930.0, 23940.0, 23950.0]
        assert detect_val_breakdown(23850.0, val, history) is False

    def test_no_breakdown_when_above_val(self):
        val = 23900.0
        history = [23950.0, 23960.0, 23970.0, 23980.0, 23990.0]
        assert detect_val_breakdown(23950.0, val, history) is False


class TestHVNBounce:
    def test_bounce_detected_from_hvn(self):
        hvn = [24000.0, 24200.0]
        # price was near 24000 (HVN) and bounced up to 24050
        history = [24050.0, 24005.0, 24000.5, 24001.0, 23999.5, 24002.0]
        assert detect_hvn_bounce(24050.0, hvn, history) is True

    def test_no_bounce_when_still_at_hvn(self):
        hvn = [24000.0]
        history = [24000.5, 24001.0, 23999.5, 24000.5, 24001.0]
        assert detect_hvn_bounce(24000.5, hvn, history) is False

    def test_no_bounce_with_empty_hvn(self):
        assert detect_hvn_bounce(24000.0, [], [24000.0] * 6) is False

    def test_no_bounce_with_short_history(self):
        assert detect_hvn_bounce(24050.0, [24000.0], [24050.0]) is False


class TestLVNAcceleration:
    def test_acceleration_through_lvn(self):
        lvn = [24050.0]
        # large move that crossed the LVN level
        history = [24080.0, 24070.0, 24060.0, 24050.0, 24040.0]
        assert detect_lvn_acceleration(24080.0, lvn, history) is True

    def test_no_acceleration_small_range(self):
        lvn = [24050.0]
        history = [24052.0, 24051.0, 24050.5, 24050.0, 24051.5]
        assert detect_lvn_acceleration(24052.0, lvn, history) is False

    def test_no_acceleration_lvn_not_in_range(self):
        lvn = [24200.0]
        history = [24080.0, 24070.0, 24060.0, 24050.0, 24040.0]
        assert detect_lvn_acceleration(24080.0, lvn, history) is False

    def test_no_acceleration_empty_lvn(self):
        assert detect_lvn_acceleration(24080.0, [], [24080.0, 24040.0]) is False


class TestGetPriceActionSignals:
    def test_returns_all_keys(self):
        result = get_price_action_signals(
            24000.0, 24000.0, 24100.0, 23900.0, [], [], []
        )
        expected_keys = {
            "poc_rejection",
            "poc_acceptance",
            "vah_breakout",
            "val_breakdown",
            "hvn_bounce",
            "lvn_acceleration",
            "sell_side_liquidity_sweep",
            "buy_side_liquidity_sweep",
        }
        assert set(result.keys()) == expected_keys

    def test_all_false_with_zero_poc(self):
        result = get_price_action_signals(24000.0, 0.0, 24100.0, 23900.0, [], [], [])
        assert result == _empty_signals()

    def test_sweep_fields_always_false(self):
        # sweep signals are filled by the smart money layer, not price_action_engine
        result = get_price_action_signals(
            24000.0, 24000.0, 24100.0, 23900.0, [24000.0] * 10, [], []
        )
        assert result["sell_side_liquidity_sweep"] is False
        assert result["buy_side_liquidity_sweep"] is False


# ─────────────────────────────────────────────────────────────────────────────
# volume_profile_engine — pure-function tests (no Redis required)
# ─────────────────────────────────────────────────────────────────────────────

from marketdata.services.volume_profile_engine import (
    _build_profile,
    _interpret,
    _detect_smart_money,
    _ai_summary,
    _empty_profile,
    VALUE_AREA_PCT,
    HVN_MULTIPLIER,
    LVN_MULTIPLIER,
)


class TestBuildProfile:
    def _make_vol_map(self) -> dict:
        # Synthetic profile: spike at 24100 (POC), normal around it, thin at edges
        return {
            "24000.0": 500,
            "24005.0": 800,
            "24010.0": 1200,
            "24015.0": 1800,
            "24020.0": 2400,  # <-- highest = POC
            "24025.0": 1600,
            "24030.0": 1000,
            "24035.0": 600,
            "24040.0": 300,
        }

    def test_poc_is_price_with_max_volume(self):
        vol_map = self._make_vol_map()
        result = _build_profile(vol_map)
        assert result["poc"] == 24020.0

    def test_vah_above_val(self):
        result = _build_profile(self._make_vol_map())
        assert result["vah"] > result["val"]

    def test_poc_between_val_and_vah(self):
        result = _build_profile(self._make_vol_map())
        assert result["val"] <= result["poc"] <= result["vah"]

    def test_value_area_covers_70_pct(self):
        vol_map = self._make_vol_map()
        result = _build_profile(vol_map)
        total = sum(float(v) for v in vol_map.values())
        # Find vol within [val, vah]
        area_vol = sum(
            float(v)
            for p, v in vol_map.items()
            if result["val"] <= float(p) <= result["vah"]
        )
        assert area_vol / total >= VALUE_AREA_PCT - 0.01  # allow 1% tolerance

    def test_hvn_volume_above_threshold(self):
        vol_map = self._make_vol_map()
        result = _build_profile(vol_map)
        avg = result["avg_vol"]
        for hvn_price in result["hvn"]:
            v = float(
                vol_map.get(f"{hvn_price:.2f}", vol_map.get(f"{hvn_price:.1f}", 0))
            )
            assert v > avg * (
                HVN_MULTIPLIER - 0.05
            ), f"HVN {hvn_price} vol={v} avg={avg}"

    def test_lvn_volume_below_threshold(self):
        vol_map = self._make_vol_map()
        result = _build_profile(vol_map)
        avg = result["avg_vol"]
        for lvn_price in result["lvn"]:
            v = float(
                vol_map.get(f"{lvn_price:.2f}", vol_map.get(f"{lvn_price:.1f}", 0))
            )
            assert v < avg * (
                LVN_MULTIPLIER + 0.05
            ), f"LVN {lvn_price} vol={v} avg={avg}"

    def test_returns_has_data_true(self):
        assert _build_profile(self._make_vol_map())["has_data"] is True

    def test_insufficient_data_returns_empty(self):
        result = _build_profile({"24000.0": 100})
        assert result == _empty_profile()

    def test_empty_map_returns_empty(self):
        assert _build_profile({}) == _empty_profile()


class TestInterpret:
    def test_above_vah_bull_2(self):
        bull, bear, bias = _interpret(24200.0, 24000.0, 24100.0, 23900.0)
        assert bull >= 2
        assert bias == "ABOVE_VAH"

    def test_below_val_bear_2(self):
        bull, bear, bias = _interpret(23800.0, 24000.0, 24100.0, 23900.0)
        assert bear >= 2
        assert bias == "BELOW_VAL"

    def test_above_poc_inside_va_bull_1(self):
        bull, bear, bias = _interpret(24050.0, 24000.0, 24100.0, 23900.0)
        assert bull == 1
        assert "ABOVE_POC" in bias

    def test_below_poc_inside_va_bear_1(self):
        bull, bear, bias = _interpret(23950.0, 24000.0, 24100.0, 23900.0)
        assert bear == 1
        assert "BELOW_POC" in bias

    def test_at_poc_neutral(self):
        bull, bear, bias = _interpret(24000.0, 24000.0, 24100.0, 23900.0)
        assert bull == 0 and bear == 0
        assert "POC" in bias


class TestDetectSmartMoney:
    def test_sell_side_sweep_detected(self):
        # price dipped below val=23900, now reclaimed at 23950
        hist = [23950.0, 23940.0, 23920.0, 23890.0, 23880.0, 23870.0]
        result = _detect_smart_money(23950.0, 24100.0, 23900.0, hist)
        assert result["sell_side_sweep"] is True
        assert result["sweep_details"]["type"] == "SELL_SIDE_LIQUIDITY_SWEEP"

    def test_buy_side_sweep_detected(self):
        # price spiked above vah=24100, now rejected back to 24050
        hist = [24050.0, 24060.0, 24080.0, 24120.0, 24130.0, 24140.0]
        result = _detect_smart_money(24050.0, 24100.0, 23900.0, hist)
        assert result["buy_side_sweep"] is True
        assert result["sweep_details"]["type"] == "BUY_SIDE_LIQUIDITY_SWEEP"

    def test_no_sweep_normal_price_action(self):
        hist = [24050.0, 24040.0, 24030.0, 24020.0, 24010.0]
        result = _detect_smart_money(24050.0, 24100.0, 23900.0, hist)
        assert result["sell_side_sweep"] is False
        assert result["buy_side_sweep"] is False
        assert result["sweep_details"] is None

    def test_no_sweep_with_insufficient_history(self):
        result = _detect_smart_money(24050.0, 24100.0, 23900.0, [24050.0])
        assert result["sell_side_sweep"] is False
        assert result["buy_side_sweep"] is False


class TestAISummary:
    def test_bullish_state_when_bull_wins(self):
        signals = {
            k: False
            for k in [
                "poc_rejection",
                "poc_acceptance",
                "vah_breakout",
                "val_breakdown",
                "hvn_bounce",
                "lvn_acceleration",
            ]
        }
        smart = {"sell_side_sweep": False, "buy_side_sweep": False}
        result = _ai_summary(3, 0, "ABOVE_VAH", signals, smart)
        assert result["market_state"] == "BULLISH"
        assert result["confidence"] > 50

    def test_bearish_state_when_bear_wins(self):
        signals = {
            k: False
            for k in [
                "poc_rejection",
                "poc_acceptance",
                "vah_breakout",
                "val_breakdown",
                "hvn_bounce",
                "lvn_acceleration",
            ]
        }
        smart = {"sell_side_sweep": False, "buy_side_sweep": False}
        result = _ai_summary(0, 3, "BELOW_VAL", signals, smart)
        assert result["market_state"] == "BEARISH"

    def test_drivers_not_empty(self):
        signals = {
            k: False
            for k in [
                "poc_rejection",
                "poc_acceptance",
                "vah_breakout",
                "val_breakdown",
                "hvn_bounce",
                "lvn_acceleration",
            ]
        }
        smart = {"sell_side_sweep": False, "buy_side_sweep": False}
        result = _ai_summary(1, 1, "AT_POC", signals, smart)
        assert len(result["drivers"]) >= 1

    def test_sell_sweep_forces_bullish(self):
        signals = {
            k: False
            for k in [
                "poc_rejection",
                "poc_acceptance",
                "vah_breakout",
                "val_breakdown",
                "hvn_bounce",
                "lvn_acceleration",
            ]
        }
        smart = {"sell_side_sweep": True, "buy_side_sweep": False}
        result = _ai_summary(0, 2, "BELOW_VAL", signals, smart)
        assert result["market_state"] == "BULLISH"

    def test_confidence_capped_at_95(self):
        signals = {
            k: True
            for k in [
                "poc_rejection",
                "poc_acceptance",
                "vah_breakout",
                "val_breakdown",
                "hvn_bounce",
                "lvn_acceleration",
            ]
        }
        smart = {"sell_side_sweep": True, "buy_side_sweep": True}
        result = _ai_summary(3, 0, "ABOVE_VAH", signals, smart)
        assert result["confidence"] <= 95


class TestConstants:
    def test_value_area_is_70_pct(self):
        assert VALUE_AREA_PCT == 0.70

    def test_hvn_multiplier_is_1_5(self):
        assert HVN_MULTIPLIER == 1.5

    def test_lvn_multiplier_is_0_5(self):
        assert LVN_MULTIPLIER == 0.5
