"""
Candlestick Pattern Detection Module

This module provides pattern detection functionality for market data.
Detects various candlestick patterns including Doji, Hammer, Engulfing patterns, etc.
"""

import logging
from typing import List, Dict, Any

logger = logging.getLogger(__name__)


class PatternDetector:
    """
    Analyzes OHLC data to detect candlestick patterns
    """

    def __init__(self, records):
        """
        Initialize pattern detector with market records

        Args:
            records: List or QuerySet of MarketRecord objects (sorted by date ascending)
        """
        self.records = list(records)
        self.patterns_found = []

    def detect_all_patterns(self):
        """
        Scan all records and detect patterns

        Returns:
            List of detected patterns with metadata
        """
        if len(self.records) < 3:
            logger.warning(
                "Insufficient records for pattern detection (need at least 3)"
            )
            return []

        for i in range(2, len(self.records)):
            prev2 = self.records[i - 2]
            prev1 = self.records[i - 1]
            current = self.records[i]

            # Check each pattern type
            if self._is_doji(current):
                self._register_pattern("Doji", current, confidence=85)

            if self._is_hammer(current, prev1):
                self._register_pattern("Hammer", current, confidence=75)

            if self._is_shooting_star(current, prev1):
                self._register_pattern("Shooting Star", current, confidence=75)

            if self._is_bullish_engulfing(current, prev1):
                self._register_pattern("Bullish Engulfing", current, confidence=90)

            if self._is_bearish_engulfing(current, prev1):
                self._register_pattern("Bearish Engulfing", current, confidence=90)

            if self._is_morning_star(current, prev1, prev2):
                self._register_pattern("Morning Star", current, confidence=85)

            if self._is_evening_star(current, prev1, prev2):
                self._register_pattern("Evening Star", current, confidence=85)

            if self._is_three_white_soldiers(current, prev1, prev2):
                self._register_pattern("Three White Soldiers", current, confidence=80)

            if self._is_three_black_crows(current, prev1, prev2):
                self._register_pattern("Three Black Crows", current, confidence=80)

            if self._is_harami(current, prev1):
                self._register_pattern("Harami", current, confidence=70)

        return self.patterns_found

    def _register_pattern(self, pattern_type, record, confidence):
        """Register a detected pattern"""
        self.patterns_found.append(
            {
                "record": record,
                "type": pattern_type,
                "timeframe": record.interval,
                "confidence": confidence,
            }
        )

    # ==================== PATTERN DETECTION METHODS ====================

    def _is_doji(self, candle):
        """
        Doji: Open ≈ Close (body < 10% of high-low range)
        Indicates indecision in the market
        """
        try:
            body = abs(float(candle.close) - float(candle.open))
            range_hl = float(candle.high) - float(candle.low)

            if range_hl == 0:
                return False

            return (body / range_hl) < 0.1
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_hammer(self, current, prev):
        """
        Hammer (Bullish Reversal):
        - Small body at top
        - Long lower wick (2x body)
        - Little/no upper wick
        - Appears after downtrend
        """
        try:
            body = abs(float(current.close) - float(current.open))
            lower_wick = min(float(current.open), float(current.close)) - float(
                current.low
            )
            upper_wick = float(current.high) - max(
                float(current.open), float(current.close)
            )

            # Previous candle should be bearish (downtrend indication)
            prev_bearish = float(prev.close) < float(prev.open)

            is_hammer = (
                lower_wick > 2 * body
                and upper_wick < 0.3 * body
                and prev_bearish
                and body > 0  # Non-zero body
            )
            return is_hammer
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_shooting_star(self, current, prev):
        """
        Shooting Star (Bearish Reversal):
        - Small body at bottom
        - Long upper wick (2x body)
        - Little/no lower wick
        - Appears after uptrend
        """
        try:
            body = abs(float(current.close) - float(current.open))
            upper_wick = float(current.high) - max(
                float(current.open), float(current.close)
            )
            lower_wick = min(float(current.open), float(current.close)) - float(
                current.low
            )

            # Previous candle should be bullish (uptrend indication)
            prev_bullish = float(prev.close) > float(prev.open)

            is_shooting = (
                upper_wick > 2 * body
                and lower_wick < 0.3 * body
                and prev_bullish
                and body > 0
            )
            return is_shooting
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_bullish_engulfing(self, current, prev):
        """
        Bullish Engulfing:
        - Previous candle: Bearish (red)
        - Current candle: Bullish (green)
        - Current body completely engulfs previous body
        """
        try:
            prev_bearish = float(prev.close) < float(prev.open)
            curr_bullish = float(current.close) > float(current.open)

            engulfs = float(current.open) < float(prev.close) and float(
                current.close
            ) > float(prev.open)

            return prev_bearish and curr_bullish and engulfs
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_bearish_engulfing(self, current, prev):
        """
        Bearish Engulfing:
        - Previous candle: Bullish (green)
        - Current candle: Bearish (red)
        - Current body completely engulfs previous body
        """
        try:
            prev_bullish = float(prev.close) > float(prev.open)
            curr_bearish = float(current.close) < float(current.open)

            engulfs = float(current.open) > float(prev.close) and float(
                current.close
            ) < float(prev.open)

            return prev_bullish and curr_bearish and engulfs
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_morning_star(self, current, prev1, prev2):
        """
        Morning Star (3-candle bullish reversal):
        - Candle 1: Long bearish
        - Candle 2: Small body (doji/spinning top)
        - Candle 3: Long bullish
        """
        try:
            c1_bearish = float(prev2.close) < float(prev2.open)
            c1_body = abs(float(prev2.close) - float(prev2.open))

            c2_body = abs(float(prev1.close) - float(prev1.open))
            c2_small = c2_body < (0.3 * c1_body) if c1_body > 0 else False

            c3_bullish = float(current.close) > float(current.open)
            c3_body = abs(float(current.close) - float(current.open))
            c3_long = c3_body > (0.5 * c1_body) if c1_body > 0 else False

            return c1_bearish and c2_small and c3_bullish and c3_long
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_evening_star(self, current, prev1, prev2):
        """
        Evening Star (3-candle bearish reversal):
        - Candle 1: Long bullish
        - Candle 2: Small body (doji/spinning top)
        - Candle 3: Long bearish
        """
        try:
            c1_bullish = float(prev2.close) > float(prev2.open)
            c1_body = abs(float(prev2.close) - float(prev2.open))

            c2_body = abs(float(prev1.close) - float(prev1.open))
            c2_small = c2_body < (0.3 * c1_body) if c1_body > 0 else False

            c3_bearish = float(current.close) < float(current.open)
            c3_body = abs(float(current.close) - float(current.open))
            c3_long = c3_body > (0.5 * c1_body) if c1_body > 0 else False

            return c1_bullish and c2_small and c3_bearish and c3_long
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_three_white_soldiers(self, current, prev1, prev2):
        """
        Three White Soldiers (strong bullish pattern):
        - Three consecutive bullish candles
        - Each opens within previous body
        - Each closes higher than previous
        """
        try:
            all_bullish = (
                float(prev2.close) > float(prev2.open)
                and float(prev1.close) > float(prev1.open)
                and float(current.close) > float(current.open)
            )

            progressive = float(prev1.close) > float(prev2.close) and float(
                current.close
            ) > float(prev1.close)

            opens_within = (
                float(prev1.open) > float(prev2.open)
                and float(prev1.open) < float(prev2.close)
                and float(current.open) > float(prev1.open)
                and float(current.open) < float(prev1.close)
            )

            return all_bullish and progressive and opens_within
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_three_black_crows(self, current, prev1, prev2):
        """
        Three Black Crows (strong bearish pattern):
        - Three consecutive bearish candles
        - Each opens within previous body
        - Each closes lower than previous
        """
        try:
            all_bearish = (
                float(prev2.close) < float(prev2.open)
                and float(prev1.close) < float(prev1.open)
                and float(current.close) < float(current.open)
            )

            progressive = float(prev1.close) < float(prev2.close) and float(
                current.close
            ) < float(prev1.close)

            opens_within = (
                float(prev1.open) < float(prev2.open)
                and float(prev1.open) > float(prev2.close)
                and float(current.open) < float(prev1.open)
                and float(current.open) > float(prev1.close)
            )

            return all_bearish and progressive and opens_within
        except (ValueError, TypeError, AttributeError):
            return False

    def _is_harami(self, current, prev):
        """
        Harami (reversal indication):
        - Current candle body is completely within previous candle body
        - Indicates potential reversal
        """
        try:
            prev_body_top = max(float(prev.open), float(prev.close))
            prev_body_bottom = min(float(prev.open), float(prev.close))

            curr_body_top = max(float(current.open), float(current.close))
            curr_body_bottom = min(float(current.open), float(current.close))

            within = (
                curr_body_top < prev_body_top and curr_body_bottom > prev_body_bottom
            )

            return within
        except (ValueError, TypeError, AttributeError):
            return False
