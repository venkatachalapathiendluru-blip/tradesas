"""
Unit tests for the Market Structure Engine.

All tests are pure / offline — no yfinance, no Django DB, no Redis, no external APIs.
Tests cover the swing_detector.py pure functions and the scoring / output logic.

Run with:
  DJANGO_SETTINGS_MODULE=trading_assistant.settings PYTEST_CURRENT_TEST=1 \
    .venv/bin/pytest tests/test_market_structure.py -v
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional, Tuple

import pytest

# ─────────────────────────────────────────────────────────────────────────────
# Fixtures — synthetic candle series
# ─────────────────────────────────────────────────────────────────────────────


def _uptrend_candles(n=30, base=24000.0, step=50.0):
    """Generate a clean uptrend OHLCV sequence."""
    opens = [base + i * step for i in range(n)]
    closes = [o + 30 for o in opens]
    highs = [c + 20 for c in closes]
    lows = [o - 10 for o in opens]
    return opens, highs, lows, closes


def _downtrend_candles(n=30, base=24000.0, step=50.0):
    """Generate a clean downtrend OHLCV sequence."""
    opens = [base - i * step for i in range(n)]
    closes = [o - 30 for o in opens]
    highs = [o + 10 for o in opens]
    lows = [c - 20 for c in closes]
    return opens, highs, lows, closes


def _ranging_candles(n=30, base=24000.0, amplitude=100.0):
    """Generate a sideways candle series (alternating up-down)."""
    opens, highs, lows, closes = [], [], [], []
    for i in range(n):
        direction = 1 if i % 4 < 2 else -1
        o = base + direction * amplitude * 0.3
        c = base + direction * amplitude * 0.7
        h = max(o, c) + 20
        l = min(o, c) - 20
        opens.append(o)
        closes.append(c)
        highs.append(h)
        lows.append(l)
    return opens, highs, lows, closes


def _times_for_today(n: int, start_h=9, start_m=15, interval_m=5):
    """Generate list of datetime objects for n 5-min candles starting at 9:15 AM."""
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    base = datetime(2026, 6, 21, start_h, start_m, 0, tzinfo=ist)
    from datetime import timedelta

    return [base + timedelta(minutes=i * interval_m) for i in range(n)]


# ─────────────────────────────────────────────────────────────────────────────
# 1. detect_swings
# ─────────────────────────────────────────────────────────────────────────────


class TestDetectSwings:
    def test_returns_empty_when_too_few_candles(self):
        from marketdata.services.swing_detector import detect_swings

        sh, sl = detect_swings([1, 2, 3], [1, 2, 3], lookback=3)
        assert sh == []
        assert sl == []

    def test_detects_single_swing_high_in_v_shape(self):
        from marketdata.services.swing_detector import detect_swings

        # Peak at index 5 — with lookback=3 valid range is [3, len-3) = [3, 9)
        highs = [100, 105, 110, 115, 118, 120, 116, 110, 105, 100, 95, 92]
        lows = [90, 95, 100, 105, 108, 110, 106, 100, 95, 90, 85, 82]
        sh, sl = detect_swings(highs, lows, lookback=3)
        assert len(sh) >= 1
        sh_prices = [p for _, p in sh]
        assert 120 in sh_prices

    def test_detects_single_swing_low_in_valley(self):
        from marketdata.services.swing_detector import detect_swings

        highs = [120, 110, 105, 100, 108, 115, 122, 130, 138]
        lows = [110, 100, 95, 90, 98, 105, 112, 120, 128]
        sh, sl = detect_swings(highs, lows, lookback=3)
        assert len(sl) >= 1
        sl_prices = [p for _, p in sl]
        assert 90 in sl_prices

    def test_uptrend_produces_multiple_swing_highs(self):
        from marketdata.services.swing_detector import detect_swings

        # Zigzag uptrend: 3 up candles then 2 pullback candles, repeat
        base = 24000.0
        highs, lows = [], []
        price = base
        for i in range(30):
            if i % 5 < 3:  # up phase
                highs.append(price + 80)
                lows.append(price - 10)
                price += 60
            else:  # pullback
                highs.append(price + 20)
                lows.append(price - 50)
                price -= 30
        sh, _ = detect_swings(highs, lows, lookback=3)
        assert len(sh) >= 2

    def test_lookback_affects_sensitivity(self):
        from marketdata.services.swing_detector import detect_swings

        highs = [100, 105, 103, 108, 104, 110, 107, 115, 112, 120, 116]
        lows = [90, 95, 93, 98, 94, 100, 97, 105, 102, 110, 106]
        sh_tight, _ = detect_swings(highs, lows, lookback=1)
        sh_loose, _ = detect_swings(highs, lows, lookback=3)
        assert len(sh_tight) >= len(sh_loose)  # tighter lookback = more swings

    def test_returns_tuples_of_idx_price(self):
        from marketdata.services.swing_detector import detect_swings

        _, highs, lows, _ = _uptrend_candles(20)
        sh, sl = detect_swings(highs, lows, lookback=3)
        for item in sh + sl:
            assert isinstance(item, tuple)
            assert len(item) == 2
            idx, price = item
            assert isinstance(idx, int)
            assert isinstance(price, float)

    def test_indices_within_candle_range(self):
        from marketdata.services.swing_detector import detect_swings

        _, highs, lows, _ = _uptrend_candles(30)
        sh, sl = detect_swings(highs, lows, lookback=3)
        n = len(highs)
        for idx, _ in sh + sl:
            assert 0 <= idx < n


# ─────────────────────────────────────────────────────────────────────────────
# 2. classify_structure_events (HH / HL / LH / LL)
# ─────────────────────────────────────────────────────────────────────────────


class TestClassifyStructureEvents:
    def _make_swings(self, sh_prices, sl_prices):
        sh = list(enumerate(sh_prices))
        sl = [(i + len(sh_prices), p) for i, p in enumerate(sl_prices)]
        return sh, sl

    def test_empty_input_returns_empty(self):
        from marketdata.services.swing_detector import classify_structure_events

        assert classify_structure_events([], []) == []

    def test_single_sh_is_seed(self):
        from marketdata.services.swing_detector import classify_structure_events

        sh = [(0, 24000.0)]
        events = classify_structure_events(sh, [])
        assert events[0]["kind"] == "SH"

    def test_second_higher_sh_is_hh(self):
        from marketdata.services.swing_detector import classify_structure_events

        sh = [(0, 24000.0), (10, 24200.0)]
        events = classify_structure_events(sh, [])
        kinds = [e["kind"] for e in events]
        assert "HH" in kinds

    def test_second_lower_sh_is_lh(self):
        from marketdata.services.swing_detector import classify_structure_events

        sh = [(0, 24200.0), (10, 24000.0)]
        events = classify_structure_events(sh, [])
        kinds = [e["kind"] for e in events]
        assert "LH" in kinds

    def test_higher_low_is_hl(self):
        from marketdata.services.swing_detector import classify_structure_events

        sl = [(0, 23800.0), (10, 23900.0)]
        events = classify_structure_events([], sl)
        kinds = [e["kind"] for e in events]
        assert "HL" in kinds

    def test_lower_low_is_ll(self):
        from marketdata.services.swing_detector import classify_structure_events

        sl = [(0, 23900.0), (10, 23800.0)]
        events = classify_structure_events([], sl)
        kinds = [e["kind"] for e in events]
        assert "LL" in kinds

    def test_uptrend_sequence_hh_hl(self):
        from marketdata.services.swing_detector import classify_structure_events

        sh = [(0, 100.0), (4, 110.0), (8, 120.0)]
        sl = [(2, 90.0), (6, 95.0), (10, 100.0)]
        events = classify_structure_events(sh, sl)
        kinds = [e["kind"] for e in events if e["kind"] not in ("SH", "SL")]
        assert "HH" in kinds
        assert "HL" in kinds
        assert "LH" not in kinds
        assert "LL" not in kinds

    def test_events_sorted_by_index(self):
        from marketdata.services.swing_detector import classify_structure_events

        sh = [(0, 100.0), (8, 110.0)]
        sl = [(4, 90.0), (12, 95.0)]
        events = classify_structure_events(sh, sl)
        indices = [e["idx"] for e in events]
        assert indices == sorted(indices)


# ─────────────────────────────────────────────────────────────────────────────
# 3. detect_bos
# ─────────────────────────────────────────────────────────────────────────────


class TestDetectBos:
    def test_bullish_bos_when_close_above_swing_high(self):
        from marketdata.services.swing_detector import detect_bos

        sh = [(0, 24000.0)]
        sl = [(1, 23500.0)]
        result = detect_bos(24100.0, sh, sl)
        assert result is not None
        assert result["direction"] == "BULLISH"
        assert result["type"] == "BOS"

    def test_bearish_bos_when_close_below_swing_low(self):
        from marketdata.services.swing_detector import detect_bos

        sh = [(0, 24000.0)]
        sl = [(1, 23500.0)]
        result = detect_bos(23400.0, sh, sl)
        assert result is not None
        assert result["direction"] == "BEARISH"

    def test_no_bos_inside_range(self):
        from marketdata.services.swing_detector import detect_bos

        sh = [(0, 24000.0)]
        sl = [(1, 23500.0)]
        result = detect_bos(23750.0, sh, sl)
        assert result is None

    def test_no_bos_with_empty_swings(self):
        from marketdata.services.swing_detector import detect_bos

        result = detect_bos(24000.0, [], [])
        assert result is None

    def test_bos_uses_most_recent_swing(self):
        from marketdata.services.swing_detector import detect_bos

        sh = [(0, 24000.0), (5, 24500.0)]
        sl = [(2, 23500.0), (7, 23800.0)]
        # Close just above 24500 (most recent SH)
        result = detect_bos(24510.0, sh, sl)
        assert result["direction"] == "BULLISH"
        assert result["level"] == 24500.0

    def test_bos_level_is_exact_swing_price(self):
        from marketdata.services.swing_detector import detect_bos

        sh = [(0, 24123.45)]
        result = detect_bos(24200.0, sh, [])
        assert result["level"] == 24123.45


# ─────────────────────────────────────────────────────────────────────────────
# 4. detect_choch
# ─────────────────────────────────────────────────────────────────────────────


class TestDetectChoch:
    def _events(self, kinds, start_price=24000.0, step=50.0):
        events = []
        price = start_price
        for i, k in enumerate(kinds):
            events.append({"kind": k, "price": price, "idx": i})
            price += step if k in ("HH", "HL") else -step
        return events

    def test_no_choch_with_insufficient_events(self):
        from marketdata.services.swing_detector import detect_choch

        events = self._events(["HH"])
        assert detect_choch(events, min_trend_swings=2) is None

    def test_no_choch_in_clean_uptrend(self):
        from marketdata.services.swing_detector import detect_choch

        events = self._events(["SH", "SL", "HH", "HL", "HH", "HL"])
        assert detect_choch(events, min_trend_swings=2) is None

    def test_choch_bearish_after_uptrend(self):
        from marketdata.services.swing_detector import detect_choch

        events = self._events(["SH", "SL", "HH", "HL", "LH"])
        result = detect_choch(events, min_trend_swings=2)
        assert result is not None
        assert result["direction"] == "BEARISH"
        assert result["type"] == "CHOCH"

    def test_choch_bullish_after_downtrend(self):
        from marketdata.services.swing_detector import detect_choch

        events = self._events(["SH", "SL", "LH", "LL", "HL"])
        result = detect_choch(events, min_trend_swings=2)
        assert result is not None
        assert result["direction"] == "BULLISH"

    def test_choch_requires_min_trend_swings(self):
        from marketdata.services.swing_detector import detect_choch

        # Only 1 bullish swing before LH — min_trend_swings=2 → no CHOCH
        events = self._events(["SH", "SL", "HH", "LH"])
        result = detect_choch(events, min_trend_swings=2)
        assert result is None

    def test_choch_includes_detail_string(self):
        from marketdata.services.swing_detector import detect_choch

        events = self._events(["SH", "SL", "HH", "HL", "LH"])
        result = detect_choch(events, min_trend_swings=2)
        assert "detail" in result
        assert len(result["detail"]) > 0

    def test_choch_seed_events_not_counted_in_trend(self):
        from marketdata.services.swing_detector import detect_choch

        # SH and SL (seeds) should not count as bullish for min_trend_swings
        events = self._events(["SH", "SL", "LL"])
        result = detect_choch(events, min_trend_swings=2)
        assert result is None  # only SH, SL, LL — not enough bearish trend


# ─────────────────────────────────────────────────────────────────────────────
# 5. detect_liquidity_sweep
# ─────────────────────────────────────────────────────────────────────────────


class TestLiquiditySweep:
    def test_no_sweep_without_equal_levels(self):
        from marketdata.services.swing_detector import detect_liquidity_sweep

        sh = [(0, 100.0), (5, 150.0)]  # NOT equal
        sl = [(2, 80.0), (7, 60.0)]
        h = [100] * 5 + [102]  # last candle just taps resistance
        l = [90] * 5 + [88]
        c = [95] * 5 + [90]
        result = detect_liquidity_sweep(h, l, c, sh, sl)
        assert result is None

    def test_buy_side_sweep_detected(self):
        from marketdata.services.swing_detector import detect_liquidity_sweep

        level = 24000.0
        # Two equal highs at 24000
        sh = [(0, level), (5, level * 1.0002)]  # within 0.1%
        sl = [(2, 23500.0), (7, 23600.0)]
        highs = [23800] * 7 + [24050.0]  # last candle wicks above 24000
        lows = [23600] * 7 + [23700.0]
        closes = [23750] * 7 + [23950.0]  # closes BELOW 24000
        result = detect_liquidity_sweep(highs, lows, closes, sh, sl)
        assert result is not None
        assert result["direction"] == "BUY_SIDE"
        assert result["interpretation"] == "BEARISH"

    def test_sell_side_sweep_detected(self):
        from marketdata.services.swing_detector import detect_liquidity_sweep

        level = 23500.0
        sh = [(0, 24000.0), (5, 24050.0)]
        sl = [(2, level), (7, level * 0.9998)]  # equal lows
        highs = [24200] * 7 + [23600.0]
        lows = [23600] * 7 + [23450.0]  # last candle wicks below equal low
        closes = [23800] * 7 + [23550.0]  # closes ABOVE equal low
        result = detect_liquidity_sweep(highs, lows, closes, sh, sl)
        assert result is not None
        assert result["direction"] == "SELL_SIDE"
        assert result["interpretation"] == "BULLISH"

    def test_no_sweep_when_too_few_candles(self):
        from marketdata.services.swing_detector import detect_liquidity_sweep

        result = detect_liquidity_sweep([1, 2], [0, 1], [1, 1], [], [])
        assert result is None

    def test_sweep_includes_swept_level(self):
        from marketdata.services.swing_detector import detect_liquidity_sweep

        level = 24000.0
        sh = [(0, level), (5, level * 1.0001)]
        highs = [23800.0] * 7 + [24050.0]
        lows = [23600.0] * 7 + [23700.0]
        closes = [23750.0] * 7 + [23950.0]
        result = detect_liquidity_sweep(highs, lows, closes, sh, [])  # empty swing_lows
        # With equal highs within 0.01%, a buy-side sweep should be detected
        assert result is not None
        assert "swept_level" in result
        assert "confirmed" in result


# ─────────────────────────────────────────────────────────────────────────────
# 6. detect_displacement
# ─────────────────────────────────────────────────────────────────────────────


class TestDetectDisplacement:
    def _make_series(
        self, big_body: float, direction: str, avg_body: float = 20.0, n: int = 15
    ):
        opens = [24000.0] * n
        closes = [24020.0] * n
        highs = [24030.0] * n
        lows = [23990.0] * n
        # Last candle is the displacement
        if direction == "BULLISH":
            opens[-1] = 24000.0
            closes[-1] = 24000.0 + big_body
            highs[-1] = closes[-1] + 5
            lows[-1] = opens[-1] - 3
        else:
            opens[-1] = 24000.0
            closes[-1] = 24000.0 - big_body
            lows[-1] = closes[-1] - 5
            highs[-1] = opens[-1] + 3
        return opens, highs, lows, closes

    def test_no_displacement_when_too_few_candles(self):
        from marketdata.services.swing_detector import detect_displacement

        result = detect_displacement([1] * 5, [1] * 5, [1] * 5, [1] * 5, min_candles=10)
        assert result is None

    def test_bullish_displacement_detected(self):
        from marketdata.services.swing_detector import detect_displacement

        opens, highs, lows, closes = self._make_series(100.0, "BULLISH", avg_body=20.0)
        result = detect_displacement(opens, highs, lows, closes)
        assert result is not None
        assert result["direction"] == "BULLISH"
        assert result["magnitude"] > 2.0

    def test_bearish_displacement_detected(self):
        from marketdata.services.swing_detector import detect_displacement

        opens, highs, lows, closes = self._make_series(100.0, "BEARISH", avg_body=20.0)
        result = detect_displacement(opens, highs, lows, closes)
        assert result is not None
        assert result["direction"] == "BEARISH"

    def test_small_candle_not_displacement(self):
        from marketdata.services.swing_detector import detect_displacement

        opens, highs, lows, closes = self._make_series(25.0, "BULLISH", avg_body=20.0)
        result = detect_displacement(opens, highs, lows, closes)
        # 25 / 20 = 1.25× < 2.0× threshold → should be None
        assert result is None

    def test_whippy_candle_not_displacement(self):
        from marketdata.services.swing_detector import detect_displacement

        # Big body but very big wick too (body_ratio < 0.55)
        opens = [24000.0] * 14 + [24000.0]
        closes = [24020.0] * 14 + [24080.0]  # body = 80
        highs = [24030.0] * 14 + [24500.0]  # huge wick = range 500
        lows = [23990.0] * 14 + [23990.0]
        result = detect_displacement(opens, highs, lows, closes)
        assert result is None

    def test_displacement_includes_magnitude(self):
        from marketdata.services.swing_detector import detect_displacement

        opens, highs, lows, closes = self._make_series(100.0, "BULLISH")
        result = detect_displacement(opens, highs, lows, closes)
        if result:
            assert "magnitude" in result
            assert result["magnitude"] > 1.0


# ─────────────────────────────────────────────────────────────────────────────
# 7. detect_bull_trap / detect_bear_trap
# ─────────────────────────────────────────────────────────────────────────────


class TestTraps:
    def test_no_bull_trap_when_too_few_candles(self):
        from marketdata.services.swing_detector import detect_bull_trap

        result = detect_bull_trap([100.0, 105.0], [105.0, 108.0], [], lookback=5)
        assert result is False

    def test_bull_trap_intrabar_sweep(self):
        from marketdata.services.swing_detector import detect_bull_trap

        resistance = 24000.0
        sh = [(0, resistance)]
        # Candle wicks above resistance but closes below it
        closes = [23900.0] * 6 + [23950.0]
        highs = [23950.0] * 6 + [24050.0]  # wick above 24000
        closes[-1] = 23980.0  # but closes below
        result = detect_bull_trap(closes, highs, sh, pdh=None, orh=None, lookback=5)
        assert result is True

    def test_bull_trap_two_bar_rejection(self):
        from marketdata.services.swing_detector import detect_bull_trap

        resistance = 24000.0
        sh = [(0, resistance)]
        closes = [23900.0] * 5 + [
            24020.0,
            23980.0,
        ]  # breaks above, then closes back below
        highs = [23950.0] * 5 + [24050.0, 24010.0]
        result = detect_bull_trap(closes, highs, sh, lookback=5)
        assert result is True

    def test_no_bull_trap_when_level_holds(self):
        from marketdata.services.swing_detector import detect_bull_trap

        resistance = 24000.0
        sh = [(0, resistance)]
        # Clean breakout — stays above resistance
        closes = [23900.0] * 4 + [24020.0, 24050.0, 24080.0]
        highs = [23950.0] * 4 + [24060.0, 24080.0, 24100.0]
        result = detect_bull_trap(closes, highs, sh, lookback=5)
        assert result is False

    def test_bear_trap_intrabar_sweep(self):
        from marketdata.services.swing_detector import detect_bear_trap

        support = 23500.0
        sl = [(0, support)]
        closes = [23600.0] * 6 + [23520.0]
        lows = [23550.0] * 6 + [23450.0]  # wick below 23500
        closes[-1] = 23530.0  # closes above
        result = detect_bear_trap(closes, lows, sl, lookback=5)
        assert result is True

    def test_bear_trap_two_bar_recovery(self):
        from marketdata.services.swing_detector import detect_bear_trap

        support = 23500.0
        sl = [(0, support)]
        closes = [23600.0] * 5 + [23480.0, 23540.0]
        lows = [23550.0] * 5 + [23450.0, 23510.0]
        result = detect_bear_trap(closes, lows, sl, lookback=5)
        assert result is True

    def test_pdh_used_as_resistance_for_bull_trap(self):
        from marketdata.services.swing_detector import detect_bull_trap

        pdh = 24100.0
        closes = [24000.0] * 6 + [24050.0]
        highs = [24050.0] * 6 + [24150.0]  # wicks above PDH
        closes[-1] = 24080.0  # closes below PDH
        result = detect_bull_trap(closes, highs, [], pdh=pdh, lookback=5)
        assert result is True

    def test_orh_used_as_resistance(self):
        from marketdata.services.swing_detector import detect_bull_trap

        orh = 23950.0
        closes = [23800.0] * 6 + [23920.0]
        highs = [23860.0] * 6 + [23990.0]  # wicks above ORH
        closes[-1] = 23930.0  # closes below ORH
        result = detect_bull_trap(closes, highs, [], orh=orh, lookback=5)
        assert result is True


# ─────────────────────────────────────────────────────────────────────────────
# 8. compute_opening_range
# ─────────────────────────────────────────────────────────────────────────────


class TestOpeningRange:
    def test_or_extracted_from_first_15_min(self):
        from marketdata.services.swing_detector import compute_opening_range

        times = _times_for_today(n=10, start_h=9, start_m=15)
        highs = [100, 105, 108, 103, 101, 115, 112, 110, 108, 106]
        lows = [95, 98, 100, 96, 93, 105, 108, 104, 102, 100]
        orh, orl = compute_opening_range(highs, lows, times, or_minutes=15)
        # First 3 candles (9:15, 9:20, 9:25) are within 15 min
        assert orh == max(highs[:3])
        assert orl == min(lows[:3])

    def test_returns_none_when_no_or_candles(self):
        from marketdata.services.swing_detector import compute_opening_range
        import pytz
        from datetime import datetime, timedelta

        ist = pytz.timezone("Asia/Kolkata")
        # Candles starting at 10:00 — outside 9:15 OR window
        times = [
            datetime(2026, 6, 21, 10, 0, 0, tzinfo=ist) + timedelta(minutes=5 * i)
            for i in range(5)
        ]
        highs = [100] * 5
        lows = [90] * 5
        orh, orl = compute_opening_range(highs, lows, times)
        assert orh is None
        assert orl is None

    def test_or_high_always_gte_or_low(self):
        from marketdata.services.swing_detector import compute_opening_range

        times = _times_for_today(5)
        highs = [105, 110, 108, 103, 107]
        lows = [98, 102, 100, 96, 99]
        orh, orl = compute_opening_range(highs, lows, times)
        assert orh >= orl

    def test_custom_or_window_30_min(self):
        from marketdata.services.swing_detector import compute_opening_range

        times = _times_for_today(10)  # 9:15 to 10:00
        highs = [100] * 10
        lows = [90] * 10
        orh30, orl30 = compute_opening_range(highs, lows, times, or_minutes=30)
        orh15, orl15 = compute_opening_range(highs, lows, times, or_minutes=15)
        # 30-min window covers more candles
        # With uniform data both should be same
        assert orh30 == orh15


# ─────────────────────────────────────────────────────────────────────────────
# 9. compute_market_structure_score
# ─────────────────────────────────────────────────────────────────────────────


class TestMarketStructureScore:
    def _events(self, kinds):
        return [{"kind": k, "price": 24000.0, "idx": i} for i, k in enumerate(kinds)]

    def test_no_events_returns_zero(self):
        from marketdata.services.swing_detector import compute_market_structure_score

        assert compute_market_structure_score([], None, None, None, False, False) == 0

    def test_all_bullish_events_high_score(self):
        from marketdata.services.swing_detector import compute_market_structure_score

        events = self._events(["HH", "HL", "HH", "HL", "HH", "HL", "HH", "HL"])
        score = compute_market_structure_score(events, None, None, None, False, False)
        assert score >= 80

    def test_all_bearish_events_high_score(self):
        from marketdata.services.swing_detector import compute_market_structure_score

        events = self._events(["LH", "LL", "LH", "LL", "LH", "LL", "LH", "LL"])
        score = compute_market_structure_score(events, None, None, None, False, False)
        assert score >= 80

    def test_mixed_events_low_score(self):
        from marketdata.services.swing_detector import compute_market_structure_score

        events = self._events(["HH", "LL", "HL", "LH", "HH", "LL"])
        score = compute_market_structure_score(events, None, None, None, False, False)
        assert score <= 30

    def test_bos_adds_to_score(self):
        from marketdata.services.swing_detector import compute_market_structure_score

        # Use 3 events (2 bull, 1 bear) so base is below 100, leaving room for BOS bonus
        events = self._events(["HH", "HL", "LH"])
        score_no = compute_market_structure_score(
            events, None, None, None, False, False
        )
        score_bos = compute_market_structure_score(
            events, {"direction": "BULLISH"}, None, None, False, False
        )
        assert score_bos > score_no

    def test_choch_reduces_score(self):
        from marketdata.services.swing_detector import compute_market_structure_score

        events = self._events(["HH", "HL", "HH", "HL"])
        score_no = compute_market_structure_score(
            events, None, None, None, False, False
        )
        score_choch = compute_market_structure_score(
            events, None, {"direction": "BEARISH"}, None, False, False
        )
        assert score_choch < score_no

    def test_trap_reduces_score(self):
        from marketdata.services.swing_detector import compute_market_structure_score

        events = self._events(["HH", "HL", "HH", "HL"])
        score_ok = compute_market_structure_score(
            events, None, None, None, False, False
        )
        score_trap = compute_market_structure_score(
            events, None, None, None, True, False
        )
        assert score_trap < score_ok

    def test_score_always_in_0_100(self):
        from marketdata.services.swing_detector import compute_market_structure_score

        for kinds in [
            ["HH", "HL"] * 4,
            ["LH", "LL"] * 4,
            ["HH", "LL", "HL", "LH"] * 2,
            [],
        ]:
            events = self._events(kinds)
            score = compute_market_structure_score(events, None, None, None, True, True)
            assert 0 <= score <= 100


# ─────────────────────────────────────────────────────────────────────────────
# 10. compute_institutional_bias_score
# ─────────────────────────────────────────────────────────────────────────────


class TestInstitutionalBiasScore:
    def _vpie(self, poc, vah, val):
        return {
            "poc": poc,
            "vah": vah,
            "val": val,
            "hvn": [],
            "lvn": [],
            "bias": "NEUTRAL",
        }

    def test_neutral_when_no_data(self):
        from marketdata.services.swing_detector import compute_institutional_bias_score

        score = compute_institutional_bias_score(
            [], None, None, None, None, 24000.0, {}, None, None
        )
        assert score == 50

    def test_bullish_when_above_vah(self):
        from marketdata.services.swing_detector import compute_institutional_bias_score

        vpie = self._vpie(poc=23800, vah=23900, val=23700)
        score = compute_institutional_bias_score(
            [], None, None, None, None, 24000.0, vpie, None, None
        )
        assert score > 60

    def test_bearish_when_below_val(self):
        from marketdata.services.swing_detector import compute_institutional_bias_score

        vpie = self._vpie(poc=24200, vah=24300, val=24100)
        score = compute_institutional_bias_score(
            [], None, None, None, None, 24000.0, vpie, None, None
        )
        assert score < 40

    def test_sell_side_sweep_adds_bull_points(self):
        from marketdata.services.swing_detector import compute_institutional_bias_score

        sweep = {
            "direction": "SELL_SIDE",
            "interpretation": "BULLISH",
            "swept_level": 23500,
        }
        score = compute_institutional_bias_score(
            [], None, None, sweep, None, 24000.0, {}, None, None
        )
        assert score > 55

    def test_choch_bull_increases_score(self):
        from marketdata.services.swing_detector import compute_institutional_bias_score

        choch = {
            "direction": "BULLISH",
            "price": 24000,
            "idx": 10,
            "type": "CHOCH",
            "detail": "x",
        }
        score = compute_institutional_bias_score(
            [], None, choch, None, None, 24000.0, {}, None, None
        )
        assert score > 55

    def test_choch_bear_decreases_score(self):
        from marketdata.services.swing_detector import compute_institutional_bias_score

        choch = {
            "direction": "BEARISH",
            "price": 24000,
            "idx": 10,
            "type": "CHOCH",
            "detail": "x",
        }
        score = compute_institutional_bias_score(
            [], None, choch, None, None, 24000.0, {}, None, None
        )
        assert score < 45

    def test_score_always_in_0_100(self):
        from marketdata.services.swing_detector import compute_institutional_bias_score

        vpie = self._vpie(poc=24200, vah=24300, val=24100)
        choch = {
            "direction": "BEARISH",
            "price": 24000,
            "idx": 10,
            "type": "CHOCH",
            "detail": "x",
        }
        sweep = {
            "direction": "BUY_SIDE",
            "interpretation": "BEARISH",
            "swept_level": 24300,
        }
        score = compute_institutional_bias_score(
            [], None, choch, sweep, None, 23900.0, vpie, 24350.0, 23800.0
        )
        assert 0 <= score <= 100


# ─────────────────────────────────────────────────────────────────────────────
# 11. determine_output
# ─────────────────────────────────────────────────────────────────────────────


class TestDetermineOutput:
    def _events(self, kinds):
        return [{"kind": k, "price": 24000.0, "idx": i} for i, k in enumerate(kinds)]

    def test_bullish_output_when_bull_events_dominant(self):
        from marketdata.services.swing_detector import determine_output

        events = self._events(["HH", "HL", "HH", "HL", "HH", "HL"])
        stype, conf = determine_output(events, None, None, mss=70, ibs=65)
        assert stype == "BULLISH"
        assert conf > 0

    def test_bearish_output_when_bear_events_dominant(self):
        from marketdata.services.swing_detector import determine_output

        events = self._events(["LH", "LL", "LH", "LL", "LH", "LL"])
        stype, conf = determine_output(events, None, None, mss=70, ibs=35)
        assert stype == "BEARISH"
        assert conf > 0

    def test_reversal_when_choch_present(self):
        from marketdata.services.swing_detector import determine_output

        events = self._events(["HH", "HL", "LH"])
        choch = {
            "direction": "BEARISH",
            "price": 24000,
            "idx": 2,
            "type": "CHOCH",
            "detail": "",
        }
        stype, conf = determine_output(events, None, choch, mss=60, ibs=50)
        assert stype == "REVERSAL"

    def test_range_when_mixed_events(self):
        from marketdata.services.swing_detector import determine_output

        events = self._events(["HH", "LL", "HL", "LH"])
        stype, conf = determine_output(events, None, None, mss=20, ibs=50)
        assert stype == "RANGE"

    def test_range_when_ibs_neutral_despite_bull_events(self):
        from marketdata.services.swing_detector import determine_output

        events = self._events(["HH", "HL", "HH", "HL"])
        stype, _ = determine_output(events, None, None, mss=70, ibs=50)  # IBS neutral
        assert stype == "RANGE"

    def test_confidence_always_in_0_100(self):
        from marketdata.services.swing_detector import determine_output

        for kinds, ibs, choch in [
            (["HH", "HL"] * 4, 70, None),
            (["LH", "LL"] * 4, 30, None),
            (
                ["HH", "HL", "LH"],
                50,
                {
                    "direction": "BEARISH",
                    "price": 0,
                    "idx": 0,
                    "type": "CHOCH",
                    "detail": "",
                },
            ),
            (["HH", "LL"] * 3, 50, None),
        ]:
            events = self._events(kinds)
            _, conf = determine_output(events, None, choch, mss=60, ibs=ibs)
            assert 0 <= conf <= 100, f"confidence {conf} out of range for {kinds}"

    def test_reversal_confidence_boosted_by_bos(self):
        from marketdata.services.swing_detector import determine_output

        events = self._events(["HH", "HL", "LH"])
        choch = {
            "direction": "BEARISH",
            "price": 24000,
            "idx": 2,
            "type": "CHOCH",
            "detail": "",
        }
        bos = {"direction": "BEARISH", "level": 23900.0, "type": "BOS"}
        _, conf_no_bos = determine_output(events, None, choch, mss=60, ibs=50)
        _, conf_bos = determine_output(events, bos, choch, mss=60, ibs=50)
        assert conf_bos >= conf_no_bos


# ─────────────────────────────────────────────────────────────────────────────
# 12. compute_trade_readiness_score
# ─────────────────────────────────────────────────────────────────────────────


class TestTradeReadinessScore:
    def test_zero_without_any_signals(self):
        from marketdata.services.swing_detector import compute_trade_readiness_score

        score = compute_trade_readiness_score(
            mss=0,
            ibs=50,
            structure_type="RANGE",
            bos=None,
            choch=None,
            bull_trap=False,
            bear_trap=False,
            orb=False,
            orbd=False,
            vpie={},
            current_price=24000.0,
        )
        assert score == 0

    def test_high_score_with_aligned_signals(self):
        from marketdata.services.swing_detector import compute_trade_readiness_score

        vpie = {"poc": 23800, "vah": 23900, "val": 23700}
        score = compute_trade_readiness_score(
            mss=80,
            ibs=70,
            structure_type="BULLISH",
            bos={"direction": "BULLISH", "level": 23900, "type": "BOS"},
            choch=None,
            bull_trap=False,
            bear_trap=False,
            orb=True,
            orbd=False,
            vpie=vpie,
            current_price=24000.0,  # above VAH
        )
        assert score >= 60

    def test_trap_reduces_score(self):
        from marketdata.services.swing_detector import compute_trade_readiness_score

        base_score = compute_trade_readiness_score(
            mss=70,
            ibs=65,
            structure_type="BULLISH",
            bos=None,
            choch=None,
            bull_trap=False,
            bear_trap=False,
            orb=False,
            orbd=False,
            vpie={},
            current_price=24000.0,
        )
        trap_score = compute_trade_readiness_score(
            mss=70,
            ibs=65,
            structure_type="BULLISH",
            bos=None,
            choch=None,
            bull_trap=True,
            bear_trap=False,
            orb=False,
            orbd=False,
            vpie={},
            current_price=24000.0,
        )
        assert trap_score < base_score

    def test_orb_adds_to_score(self):
        from marketdata.services.swing_detector import compute_trade_readiness_score

        s_no = compute_trade_readiness_score(
            mss=60,
            ibs=65,
            structure_type="BULLISH",
            bos=None,
            choch=None,
            bull_trap=False,
            bear_trap=False,
            orb=False,
            orbd=False,
            vpie={},
            current_price=24000.0,
        )
        s_orb = compute_trade_readiness_score(
            mss=60,
            ibs=65,
            structure_type="BULLISH",
            bos=None,
            choch=None,
            bull_trap=False,
            bear_trap=False,
            orb=True,
            orbd=False,
            vpie={},
            current_price=24000.0,
        )
        assert s_orb > s_no

    def test_score_always_in_0_100(self):
        from marketdata.services.swing_detector import compute_trade_readiness_score

        for bull_trap, bear_trap in [
            (False, False),
            (True, False),
            (False, True),
            (True, True),
        ]:
            score = compute_trade_readiness_score(
                mss=100,
                ibs=0,
                structure_type="BEARISH",
                bos=None,
                choch=None,
                bull_trap=bull_trap,
                bear_trap=bear_trap,
                orb=True,
                orbd=True,
                vpie={},
                current_price=24000.0,
            )
            assert 0 <= score <= 100
