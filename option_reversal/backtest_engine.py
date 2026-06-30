# option_reversal/backtest_engine.py
"""
Backtest Engine for Option Reversal Signals

This module backtests historical option reversal signals by:
1. Fetching option price data for the recommended strike
2. Simulating trade execution from signal date
3. Determining if Target or Stop Loss was hit
4. Calculating performance metrics
"""

from datetime import timedelta, date
from decimal import Decimal
from typing import Dict, Optional, Tuple, List
from django.db.models import QuerySet

from marketdata.models import OptionChain, MarketRecord
from .models import OptionReversal


class BacktestEngine:
    """
    Core backtesting engine for option signals
    """

    def __init__(self, lookback_days: int = 10):
        """
        Initialize backtest engine

        Args:
            lookback_days: Number of days to look forward from signal date
        """
        self.lookback_days = lookback_days

    def backtest_signal(self, reversal: OptionReversal) -> Dict:
        """
        Backtest a single option reversal signal

        Args:
            reversal: OptionReversal instance to backtest

        Returns:
            Dict with backtest results
        """
        result = {
            "success": False,
            "result": "HOLD",
            "hit_target": None,
            "time_to_hit": None,
            "max_premium": None,
            "min_premium": None,
            "profit_pct": Decimal("0"),
            "drawdown_pct": Decimal("0"),
            "message": "",
        }

        # Validate signal has necessary data
        if not self._validate_signal(reversal):
            result["message"] = "Missing required fields (strike, entry, targets, SL)"
            return result

        # Determine strike and entry price
        strike = reversal.otm_strike or reversal.atm_strike
        if not strike:
            result["message"] = "No valid strike price"
            return result

        entry_price = (
            (reversal.entry_price_min + reversal.entry_price_max) / 2
            if reversal.entry_price_min and reversal.entry_price_max
            else None
        )
        if not entry_price:
            result["message"] = "No valid entry price"
            return result

        # Get option type
        option_type = "CE" if reversal.option_signal == "BUY_CE" else "PE"

        # Fetch historical option data
        option_data = self._fetch_option_data(
            index=reversal.index,
            strike=strike,
            option_type=option_type,
            start_date=reversal.reversal_date,
            days=self.lookback_days,
        )

        if not option_data:
            result["message"] = (
                f"No option data found for {reversal.index} {strike} {option_type}"
            )
            return result

        # Simulate trade execution
        backtest_result = self._simulate_trade(
            option_data=option_data,
            entry_price=float(entry_price),
            target_1=float(reversal.target_1) if reversal.target_1 else None,
            target_2=float(reversal.target_2) if reversal.target_2 else None,
            target_3=float(reversal.target_3) if reversal.target_3 else None,
            stop_loss=float(reversal.stop_loss) if reversal.stop_loss else None,
            signal_date=reversal.reversal_date,
        )

        result.update(backtest_result)
        result["success"] = True

        return result

    def _validate_signal(self, reversal: OptionReversal) -> bool:
        """Validate signal has necessary fields for backtesting"""
        required_fields = [
            reversal.entry_price_min,
            reversal.entry_price_max,
            reversal.stop_loss,
        ]

        # Need at least one target
        has_target = any([reversal.target_1, reversal.target_2, reversal.target_3])

        return all(required_fields) and has_target

    def _fetch_option_data(
        self, index: str, strike: int, option_type: str, start_date: date, days: int
    ) -> List[Dict]:
        """
        Fetch historical option chain data

        Returns list of dicts with: {date, ltp, oi}
        """
        end_date = start_date + timedelta(days=days)

        # Try to fetch from OptionChain table
        option_records = OptionChain.objects.filter(
            index=index,
            strike_price=strike,
            expiry_date__gte=start_date,
            timestamp__gte=start_date,
            timestamp__lte=end_date,
        ).order_by("timestamp")

        data = []
        for record in option_records:
            ltp = record.call_ltp if option_type == "CE" else record.put_ltp
            if ltp:
                data.append(
                    {
                        "date": (
                            record.timestamp.date()
                            if hasattr(record.timestamp, "date")
                            else record.timestamp
                        ),
                        "ltp": float(ltp),
                        "oi": record.call_oi if option_type == "CE" else record.put_oi,
                    }
                )

        # If no option data, use spot price movement as proxy
        if not data:
            data = self._estimate_from_spot_movement(
                index, strike, option_type, start_date, days
            )

        return data

    def _estimate_from_spot_movement(
        self, index: str, strike: int, option_type: str, start_date: date, days: int
    ) -> List[Dict]:
        """
        Estimate option premium from spot price movement
        (Fallback when no option chain data available)
        """
        end_date = start_date + timedelta(days=days)

        market_records = MarketRecord.objects.filter(
            index=index, interval="1d", date__gte=start_date, date__lte=end_date
        ).order_by("date")

        if not market_records.exists():
            return []

        data = []
        for record in market_records:
            spot = float(record.close)

            # Rough estimation based on intrinsic + time value
            if option_type == "CE":
                intrinsic = max(spot - strike, 0)
            else:  # PE
                intrinsic = max(strike - spot, 0)

            # Add simple time value (decays over time)
            days_elapsed = (record.date - start_date).days
            time_value = max(50 - (days_elapsed * 5), 10)  # Simplified decay

            estimated_ltp = intrinsic + time_value

            data.append({"date": record.date, "ltp": estimated_ltp, "oi": 0})  # Unknown

        return data

    def _simulate_trade(
        self,
        option_data: List[Dict],
        entry_price: float,
        target_1: Optional[float],
        target_2: Optional[float],
        target_3: Optional[float],
        stop_loss: Optional[float],
        signal_date: date,
    ) -> Dict:
        """
        Simulate trade execution day by day

        Returns backtest result dict
        """
        result = {
            "result": "HOLD",
            "hit_target": "NONE",
            "time_to_hit": None,
            "max_premium": entry_price,
            "min_premium": entry_price,
            "profit_pct": Decimal("0"),
            "drawdown_pct": Decimal("0"),
        }

        max_premium = entry_price
        min_premium = entry_price

        for day_data in option_data:
            current_ltp = day_data["ltp"]
            current_date = day_data["date"]

            # Track max/min premiums
            if current_ltp > max_premium:
                max_premium = current_ltp
            if current_ltp < min_premium:
                min_premium = current_ltp

            # Check if Stop Loss hit
            if stop_loss and current_ltp <= stop_loss:
                result["result"] = "FAIL"
                result["hit_target"] = "SL"
                result["time_to_hit"] = current_date - signal_date
                break

            # Check if Target 3 hit
            if target_3 and current_ltp >= target_3:
                result["result"] = "PASS"
                result["hit_target"] = "T3"
                result["time_to_hit"] = current_date - signal_date
                break

            # Check if Target 2 hit
            if target_2 and current_ltp >= target_2:
                result["result"] = "PASS"
                result["hit_target"] = "T2"
                result["time_to_hit"] = current_date - signal_date
                break

            # Check if Target 1 hit
            if target_1 and current_ltp >= target_1:
                result["result"] = "PASS"
                result["hit_target"] = "T1"
                result["time_to_hit"] = current_date - signal_date
                break

        # Calculate final metrics
        result["max_premium"] = Decimal(str(max_premium))
        result["min_premium"] = Decimal(str(min_premium))

        # Profit percentage (based on max premium reached)
        if entry_price > 0:
            profit_pct = ((max_premium - entry_price) / entry_price) * 100
            result["profit_pct"] = Decimal(str(round(profit_pct, 2)))

        # Drawdown percentage (based on min premium reached)
        if entry_price > 0:
            drawdown_pct = ((entry_price - min_premium) / entry_price) * 100
            result["drawdown_pct"] = Decimal(str(round(drawdown_pct, 2)))

        # If no target/SL hit, mark as EXPIRED if past expiry
        if result["result"] == "HOLD" and option_data:
            last_date = option_data[-1]["date"]
            if (last_date - signal_date).days >= self.lookback_days - 1:
                result["result"] = "EXPIRED"

        return result

    def batch_backtest(self, reversals: QuerySet) -> Dict:
        """
        Backtest multiple signals in batch

        Args:
            reversals: QuerySet of OptionReversal instances

        Returns:
            Summary statistics
        """
        total = 0
        pass_count = 0
        fail_count = 0
        hold_count = 0
        expired_count = 0
        no_data_count = 0

        for reversal in reversals:
            total += 1
            result = self.backtest_signal(reversal)

            if result["success"]:
                # Update reversal with backtest results
                reversal.result = result["result"]
                reversal.hit_target = result["hit_target"]
                reversal.time_to_hit = result["time_to_hit"]
                reversal.max_premium = result["max_premium"]
                reversal.min_premium = result["min_premium"]
                reversal.profit_pct = result["profit_pct"]
                reversal.drawdown_pct = result["drawdown_pct"]
                reversal.backtest_status = "COMPLETED"
                reversal.backtest_date = date.today()
                reversal.save()

                # Count outcomes
                if result["result"] == "PASS":
                    pass_count += 1
                elif result["result"] == "FAIL":
                    fail_count += 1
                elif result["result"] == "EXPIRED":
                    expired_count += 1
                else:
                    hold_count += 1
            else:
                # Mark as no data
                reversal.backtest_status = "NO_DATA"
                reversal.backtest_date = date.today()
                reversal.save()
                no_data_count += 1

        # Calculate success ratio
        total_resolved = pass_count + fail_count
        success_ratio = (pass_count / total_resolved * 100) if total_resolved > 0 else 0

        return {
            "total": total,
            "pass": pass_count,
            "fail": fail_count,
            "hold": hold_count,
            "expired": expired_count,
            "no_data": no_data_count,
            "success_ratio": round(success_ratio, 2),
            "resolution_rate": round(
                (total_resolved / total * 100) if total > 0 else 0, 2
            ),
        }


def calculate_predicted_success_rate(reversal: OptionReversal) -> Optional[Decimal]:
    """
    Calculate predicted success rate for a signal based on historical similar signals

    Args:
        reversal: OptionReversal instance (new signal)

    Returns:
        Predicted success rate percentage (0-100)
    """
    # Find similar signals (same index, same signal type, similar confidence)
    confidence_range = 10  # +/- 10%
    min_conf = (
        reversal.confidence_score - confidence_range
        if reversal.confidence_score
        else 40
    )
    max_conf = (
        reversal.confidence_score + confidence_range
        if reversal.confidence_score
        else 100
    )

    similar_signals = OptionReversal.objects.filter(
        index=reversal.index,
        option_signal=reversal.option_signal,
        backtest_status="COMPLETED",
        confidence_score__gte=min_conf,
        confidence_score__lte=max_conf,
    ).exclude(id=reversal.id)

    if similar_signals.count() < 5:
        # Not enough data for prediction
        return None

    # Calculate success rate from similar signals
    total = similar_signals.count()
    passed = similar_signals.filter(result="PASS").count()

    success_rate = (passed / total * 100) if total > 0 else 0

    return Decimal(str(round(success_rate, 2)))
