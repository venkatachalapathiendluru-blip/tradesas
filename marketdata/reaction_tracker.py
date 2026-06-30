"""
Reaction Tracker Module

Analyzes market behavior after pattern detection to determine
pattern effectiveness and success rates.
"""

import logging
from datetime import timedelta
from .models import MarketRecord, CandlestickPattern
from .pattern_detector import PatternDetector

logger = logging.getLogger(__name__)


class ReactionTracker:
    """
    Analyzes market reactions after pattern detection
    """

    def analyze_pattern_outcome(self, pattern_record, lookforward_candles=10):
        """
        Analyze market behavior after pattern detection

        Args:
            pattern_record: MarketRecord where pattern was detected
            lookforward_candles: Number of candles to analyze (default: 10)

        Returns:
            Dictionary with reaction metrics or None if insufficient data
        """
        try:
            # Fetch next N candles after pattern
            next_candles = MarketRecord.objects.filter(
                index=pattern_record.index,
                interval=pattern_record.interval,
                date__gt=pattern_record.date,
            ).order_by("date")[:lookforward_candles]

            if not next_candles or len(next_candles) < 5:
                return None

            entry_price = float(pattern_record.close)
            prices = [float(c.close) for c in next_candles]

            # Calculate metrics
            final_price = prices[-1]
            pct_change = ((final_price - entry_price) / entry_price) * 100

            max_gain = max((p - entry_price) / entry_price * 100 for p in prices)
            max_loss = min((p - entry_price) / entry_price * 100 for p in prices)

            # Determine direction
            if pct_change > 2:
                direction = "rise"
            elif pct_change < -2:
                direction = "fall"
            else:
                direction = "sideways"

            # Duration until reversal (simplified: count candles until opposite movement)
            duration = len(next_candles)
            for i, price in enumerate(prices):
                if abs((price - entry_price) / entry_price * 100) > 5:
                    duration = i + 1
                    break

            return {
                "direction": direction,
                "magnitude": round(pct_change, 2),
                "duration": duration,
                "max_gain": round(max_gain, 2),
                "max_loss": round(max_loss, 2),
            }

        except Exception as e:
            logger.error(f"Error analyzing pattern outcome: {e}")
            return None

    def determine_success(self, pattern_type, reaction_direction):
        """
        Determine if pattern prediction was successful

        Args:
            pattern_type: Type of pattern detected
            reaction_direction: Actual market direction after pattern

        Returns:
            Boolean indicating success
        """
        expected = self._get_expected_direction(pattern_type)
        return reaction_direction == expected

    def _get_expected_direction(self, pattern_type):
        """
        Get expected market direction for a pattern type

        Args:
            pattern_type: Type of pattern

        Returns:
            Expected direction: 'rise', 'fall', or 'sideways'
        """
        bullish_patterns = [
            "Hammer",
            "Morning Star",
            "Bullish Engulfing",
            "Three White Soldiers",
            "Piercing Line",
            "Inverted Hammer",
        ]

        bearish_patterns = [
            "Shooting Star",
            "Evening Star",
            "Bearish Engulfing",
            "Three Black Crows",
            "Dark Cloud Cover",
            "Hanging Man",
        ]

        if pattern_type in bullish_patterns:
            return "rise"
        elif pattern_type in bearish_patterns:
            return "fall"
        else:
            return "sideways"  # Doji, Harami, etc.

    def calculate_pattern_success_rate(self, pattern_type, timeframe, days_back=90):
        """
        Calculate historical success rate for a pattern

        Args:
            pattern_type: Type of pattern to analyze
            timeframe: Timeframe to filter (1d, 1h, etc.)
            days_back: Number of days to look back

        Returns:
            Success rate as percentage (float)
        """
        try:
            from datetime import date

            cutoff_date = date.today() - timedelta(days=days_back)

            historical_patterns = CandlestickPattern.objects.filter(
                pattern_type=pattern_type,
                timeframe=timeframe,
                record__date__gte=cutoff_date,
                success__isnull=False,  # Only patterns with analyzed outcomes
            )

            if not historical_patterns.exists():
                return 50.0  # Neutral if no historical data

            total = historical_patterns.count()
            successful = historical_patterns.filter(success=True).count()

            return round((successful / total) * 100, 1) if total > 0 else 50.0

        except Exception as e:
            logger.error(f"Error calculating success rate: {e}")
            return 50.0

    def detect_repeated_pattern(self, pattern_type, pattern_record):
        """
        Check if same pattern is detected in current market

        Args:
            pattern_type: Type of pattern to check
            pattern_record: MarketRecord of the detected pattern

        Returns:
            Boolean (True if pattern repeats in current market)
        """
        try:
            # Get the most recent record for same index/interval
            latest_record = (
                MarketRecord.objects.filter(
                    index=pattern_record.index, interval=pattern_record.interval
                )
                .order_by("-date", "-hour")
                .first()
            )

            if not latest_record or latest_record.date == pattern_record.date:
                return False

            # Run pattern detection on latest record and 2 previous
            recent_records = MarketRecord.objects.filter(
                index=pattern_record.index,
                interval=pattern_record.interval,
                date__lte=latest_record.date,
            ).order_by("-date")[:3]

            if len(list(recent_records)) < 3:
                return False

            # Reverse to get chronological order
            recent_records = list(reversed(list(recent_records)))

            detector = PatternDetector(recent_records)
            current_patterns = detector.detect_all_patterns()

            # Check if same pattern type detected
            for p in current_patterns:
                if p["type"] == pattern_type:
                    return True

            return False

        except Exception as e:
            logger.error(f"Error detecting repeated pattern: {e}")
            return False

    def update_pattern_recommendations(self, pattern):
        """
        Update trade recommendation based on reaction analysis

        Args:
            pattern: CandlestickPattern instance

        Returns:
            Updated recommendation: 'TAKE', 'AVOID', or 'WAIT'
        """
        try:
            # If pattern repeats in current market, avoid
            if pattern.is_current:
                return "AVOID"

            # If high confidence and good historical success
            if pattern.confidence > 80 and pattern.success_rate_historical > 70:
                return "TAKE"

            # If pattern failed previously
            if pattern.success is False:
                return "AVOID"

            # If low confidence or low success rate
            if pattern.confidence < 60 or pattern.success_rate_historical < 50:
                return "WAIT"

            # Default
            return "WAIT"

        except Exception as e:
            logger.error(f"Error updating recommendations: {e}")
            return "WAIT"
