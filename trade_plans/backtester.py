# trade_plans/backtester.py
"""
Pattern Matching and Backtesting Module for Trade Plans

Provides:
- find_similar_setups(): Historical pattern matching
- score_confidence(): Multi-factor confidence scoring
- run_backtest(): Simulate historical outcomes
"""

from datetime import datetime, timedelta, date, time as dt_time
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
import logging

from django.db.models import Avg, Count, Q
from django.utils import timezone

from marketdata.models import MarketRecord

logger = logging.getLogger(__name__)


class PatternMatcher:
    """
    Find historical patterns similar to current market conditions
    """
    
    def __init__(self, lookback_days: int = 730):
        self.lookback_days = lookback_days
    
    def find_similar_setups(
        self,
        instrument: str,
        current_trend: str,
        current_breakout: str,
        spot_price: float,
        vix: float = None,
        pcr: float = None,
        volume_ratio: float = None,
        timeframe: str = "15m"
    ) -> Dict:
        """
        Find historical setups matching current conditions
        
        Args:
            instrument: NIFTY, BANKNIFTY, SENSEX
            current_trend: "UP", "DOWN", "NEUTRAL"
            current_breakout: "UP", "DOWN", "NONE"
            spot_price: Current spot price
            vix: Current VIX value
            pcr: Current Put-Call Ratio
            volume_ratio: Current volume vs average
            timeframe: Primary timeframe for analysis
            
        Returns:
            Dict with matches, stats, and success_rate
        """
        from marketdata.models import MarketSnapshot
        
        start_date = date.today() - timedelta(days=self.lookback_days)
        
        # Query historical records
        records = MarketRecord.objects.filter(
            index=instrument,
            interval="1d",
            date__gte=start_date,
            date__lt=date.today()
        ).order_by("date")
        
        matches = []
        
        for i, rec in enumerate(records):
            if i < 5:  # Need at least 5 prior days for analysis
                continue
                
            # Calculate trend from prior days (daily)
            prior_5 = list(records[max(0, i-5):i])
            if len(prior_5) < 3:
                continue
            
            ups = sum(1 for r in prior_5 if float(r.close) > float(r.open))
            hist_trend = "UP" if ups >= 4 else "DOWN" if ups <= 1 else "NEUTRAL"

            # Optional: refine with intraday multi-timeframe trend on same date
            try:
                intraday_trends = self._multi_timeframe_trend_for_date(
                    instrument=instrument,
                    on_date=rec.date,
                )
            except Exception:
                intraday_trends = {}
            
            # Check for breakout (large move > 1% of range)
            try:
                day_range = float(rec.high) - float(rec.low)
                day_change = float(rec.close) - float(rec.open)
                breakout = "NONE"
                
                if day_range > 0:
                    change_pct = abs(day_change) / float(rec.open) * 100
                    if change_pct > 0.7:
                        breakout = "UP" if day_change > 0 else "DOWN"
            except (ValueError, ZeroDivisionError):
                continue
            
            # Match conditions
            trend_match = (current_trend == hist_trend) or current_trend == "NEUTRAL"
            breakout_match = (current_breakout == breakout) or current_breakout == "NONE"
            
            if trend_match and breakout_match:
                # Get outcome (next 1-3 days)
                outcome_days = list(records[i+1:i+4])
                if outcome_days:
                    entry_price = float(rec.close)
                    exit_prices = [float(r.close) for r in outcome_days]
                    max_price = max(exit_prices)
                    min_price = min(exit_prices)
                    final_price = exit_prices[-1] if exit_prices else entry_price
                    
                    # Determine if trade would have been successful
                    if current_breakout == "UP" or (current_trend == "UP" and current_breakout == "NONE"):
                        # CE trade - need price to go up
                        pnl_pct = (max_price - entry_price) / entry_price * 100
                        success = pnl_pct >= 0.5  # 0.5% min target for underlying
                        side = "CE"
                    else:
                        # PE trade - need price to go down
                        pnl_pct = (entry_price - min_price) / entry_price * 100
                        success = pnl_pct >= 0.5
                        side = "PE"
                    
                    matches.append({
                        "date": rec.date,
                        "trend": hist_trend,
                        "intraday_trends": intraday_trends,
                        "breakout": breakout,
                        "entry_price": entry_price,
                        "max_price": max_price,
                        "min_price": min_price,
                        "final_price": final_price,
                        "pnl_pct": round(pnl_pct, 2),
                        "success": success,
                        "side": side,
                        "hold_days": len(outcome_days)
                    })
        
        # Calculate stats
        if matches:
            total = len(matches)
            wins = sum(1 for m in matches if m["success"])
            avg_pnl = sum(m["pnl_pct"] for m in matches) / total
            avg_hold = sum(m["hold_days"] for m in matches) / total
            
            # Approximate historical multi-timeframe alignment (for debugging/analysis)
            scorer = ConfidenceScorer()
            try:
                sample = matches[-1]
                tf = sample.get("intraday_trends") or {}
                _ = scorer.calculate_trend_alignment(
                    trend_2m=tf.get("2m", "NEUTRAL"),
                    trend_5m=tf.get("5m", "NEUTRAL"),
                    trend_15m=tf.get("15m", "NEUTRAL"),
                    trend_30m=tf.get("30m"),
                    trend_1h=tf.get("1h"),
                )
            except Exception:
                pass
            
            return {
                "matches": matches[-20:],  # Return last 20 matches
                "total_matches": total,
                "success_rate": round(wins / total * 100, 2),
                "avg_pnl_pct": round(avg_pnl, 2),
                "avg_hold_days": round(avg_hold, 1),
                "wins": wins,
                "losses": total - wins
            }
        
        return {
            "matches": [],
            "total_matches": 0,
            "success_rate": 50.0,
            "avg_pnl_pct": 0.0,
            "avg_hold_days": 1.0,
            "wins": 0,
            "losses": 0
        }

    def _multi_timeframe_trend_for_date(self, instrument: str, on_date: date) -> Dict[str, str]:
        """Compute simple intraday trend for multiple intervals on a given date.

        This mirrors the logic in TradePlanGenerator.get_market_conditions
        but is scoped to a single historical date for backtesting context.
        """

        def _detect(interval: str, lookback: int = 5) -> str:
            qs = (
                MarketRecord.objects
                .filter(index=instrument, interval=interval, date=on_date)
                .order_by("hour")
            )
            candles = list(qs)[-lookback:]
            if len(candles) < 2:
                return "NEUTRAL"
            ups = sum(1 for c in candles if float(c.close) > float(c.open))
            downs = sum(1 for c in candles if float(c.close) < float(c.open))
            if ups >= 3 and ups > downs:
                return "UP"
            if downs >= 3 and downs > ups:
                return "DOWN"
            return "NEUTRAL"

        return {
            "2m": _detect("2m"),
            "5m": _detect("5m"),
            "15m": _detect("15m"),
            "30m": _detect("30m"),
            "1h": _detect("1h"),
        }


class ConfidenceScorer:
    """
    Calculate confidence score for a trade plan
    """
    
    # Weights for confidence components
    WEIGHTS = {
        "trend_alignment": 0.35,
        "volume_confirmation": 0.20,
        "backtest_success": 0.25,
        "volatility_factor": 0.10,
        "structure_factor": 0.10
    }
    
    def score_confidence(
        self,
        trend_alignment_score: float,
        volume_confirmation_score: float,
        backtest_success_rate: float,
        volatility_normalized: float = 0.5,
        structure_score: float = 50.0
    ) -> Tuple[float, str]:
        """
        Calculate weighted confidence score
        
        Args:
            trend_alignment_score: 0-100, how well trends align across timeframes
            volume_confirmation_score: 0-100, volume confirmation of move
            backtest_success_rate: 0-100, historical success rate
            volatility_normalized: 0-1, normalized volatility (0.5 = average)
            structure_score: 0-100, market structure score
            
        Returns:
            Tuple of (confidence_score, confidence_bucket)
        """
        # Normalize volatility score (low vol = higher score for options)
        # We want mid-range volatility - not too low, not too high
        if volatility_normalized < 0.3:
            vol_score = 40  # Too low, less movement expected
        elif volatility_normalized > 0.8:
            vol_score = 50  # Too high, risky
        else:
            vol_score = 80  # Good range
        
        # Calculate weighted score
        confidence_score = (
            self.WEIGHTS["trend_alignment"] * trend_alignment_score +
            self.WEIGHTS["volume_confirmation"] * volume_confirmation_score +
            self.WEIGHTS["backtest_success"] * backtest_success_rate +
            self.WEIGHTS["volatility_factor"] * vol_score +
            self.WEIGHTS["structure_factor"] * structure_score
        )
        
        # Clamp to 0-100
        confidence_score = max(0, min(100, confidence_score))
        
        # Determine bucket
        if confidence_score >= 70:
            bucket = "HIGH"
        elif confidence_score >= 45:
            bucket = "MEDIUM"
        else:
            bucket = "LOW"
        
        return round(confidence_score, 2), bucket
    
    def calculate_trend_alignment(
        self,
        trend_2m: str,
        trend_5m: str,
        trend_15m: str,
        trend_30m: str = None,
        trend_1h: str = None
    ) -> float:
        """
        Calculate trend alignment across multiple timeframes
        
        Returns 0-100 score based on how aligned the trends are
        """
        trends = [trend_2m, trend_5m, trend_15m]
        if trend_30m:
            trends.append(trend_30m)
        if trend_1h:
            trends.append(trend_1h)
        
        # Count direction
        up_count = sum(1 for t in trends if t == "UP")
        down_count = sum(1 for t in trends if t == "DOWN")
        total = len(trends)
        
        # Perfect alignment = 100
        max_aligned = max(up_count, down_count)
        alignment_ratio = max_aligned / total
        
        # Scale to 0-100
        score = alignment_ratio * 100
        
        # Bonus for higher timeframe confirmation
        if trend_1h and ((trend_1h == "UP" and up_count >= 3) or 
                         (trend_1h == "DOWN" and down_count >= 3)):
            score = min(100, score + 10)
        
        return round(score, 2)
    
    def calculate_volume_score(
        self,
        current_volume: float,
        avg_volume: float,
        breakout_direction: str = None
    ) -> float:
        """
        Calculate volume confirmation score
        
        Higher volume during breakout = higher score
        """
        if avg_volume <= 0:
            return 50.0
        
        ratio = current_volume / avg_volume
        
        if ratio >= 2.0:
            score = 100
        elif ratio >= 1.5:
            score = 85
        elif ratio >= 1.2:
            score = 70
        elif ratio >= 0.8:
            score = 50
        else:
            score = 30  # Low volume, less reliable
        
        # Breakout confirmation bonus
        if breakout_direction and breakout_direction != "NONE" and ratio >= 1.3:
            score = min(100, score + 10)
        
        return round(score, 2)


class WaitTimeEstimator:
    """
    Estimate wait time for trade entry
    """
    
    def estimate_wait_time(
        self,
        backtest_matches: List[Dict],
        breakout_just_occurred: bool = False,
        entry_window_minutes: int = 15
    ) -> int:
        """
        Estimate seconds to wait for entry
        
        Returns:
            Estimated wait time in seconds
        """
        if breakout_just_occurred:
            return 300  # 5 minutes - immediate opportunity
        
        if backtest_matches:
            # Use median from historical data
            hold_times = [m.get("hold_days", 1) * 60 * 5 for m in backtest_matches]
            if hold_times:
                median_idx = len(hold_times) // 2
                sorted_times = sorted(hold_times)
                return min(sorted_times[median_idx], entry_window_minutes * 60)
        
        # Default: half of entry window
        return (entry_window_minutes * 60) // 2


class TradePlanBacktester:
    """
    Run backtests on historical trade plans
    """
    
    def __init__(self):
        self.pattern_matcher = PatternMatcher()
        self.scorer = ConfidenceScorer()
    
    def backtest_plan(
        self,
        instrument: str,
        side: str,
        strike: int,
        entry_price: float,
        sl_pct: float,
        target_pct: float,
        backtest_date: date,
        expiry_date: date
    ) -> Dict:
        """
        Backtest a specific plan against historical data
        
        Returns:
            Dict with simulated outcome
        """
        from marketdata.models import MarketRecord
        
        # Get market data from backtest_date to expiry
        records = MarketRecord.objects.filter(
            index=instrument,
            interval="1d",
            date__gte=backtest_date,
            date__lte=expiry_date
        ).order_by("date")
        
        if not records:
            return {"status": "NO_DATA", "pnl": 0}
        
        entry_spot = float(records[0].close)
        sl_level = entry_price * (1 - sl_pct / 100)
        target_level = entry_price * (1 + target_pct / 100)
        
        # Simulate option price movement (simplified)
        for rec in records[1:]:
            spot = float(rec.close)
            spot_change_pct = (spot - entry_spot) / entry_spot * 100
            
            # Estimate option price change (delta ~0.5 for ATM)
            if side == "CE":
                option_change_pct = spot_change_pct * 1.5  # Leverage
            else:
                option_change_pct = -spot_change_pct * 1.5
            
            current_option_price = entry_price * (1 + option_change_pct / 100)
            
            # Check SL hit
            if current_option_price <= sl_level:
                return {
                    "status": "SL_HIT",
                    "hit_date": rec.date,
                    "pnl_pct": -sl_pct,
                    "pnl": round(sl_level - entry_price, 2)
                }
            
            # Check target hit
            if current_option_price >= target_level:
                return {
                    "status": "TARGET_HIT",
                    "hit_date": rec.date,
                    "pnl_pct": target_pct,
                    "pnl": round(target_level - entry_price, 2)
                }
        
        # Expired without hitting SL or target
        final_spot = float(records.last().close)
        final_change_pct = (final_spot - entry_spot) / entry_spot * 100
        
        if side == "CE":
            final_option_change = final_change_pct * 1.5
        else:
            final_option_change = -final_change_pct * 1.5
        
        final_option_price = entry_price * (1 + final_option_change / 100)
        pnl = final_option_price - entry_price
        
        return {
            "status": "EXPIRED",
            "hit_date": expiry_date,
            "pnl_pct": round(final_option_change, 2),
            "pnl": round(pnl, 2)
        }
    
    def run_bulk_backtest(
        self,
        instrument: str = "NIFTY",
        lookback_days: int = 730,
        sample_size: int = 500
    ) -> Dict:
        """
        Run backtests across historical data
        
        Returns:
            Aggregate metrics
        """
        from marketdata.models import MarketRecord
        
        start_date = date.today() - timedelta(days=lookback_days)
        
        records = MarketRecord.objects.filter(
            index=instrument,
            interval="1d",
            date__gte=start_date
        ).order_by("date")[:sample_size]
        
        results = {
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "expired": 0,
            "total_pnl_pct": 0,
            "avg_pnl_pct": 0,
            "win_rate": 0
        }
        
        for rec in records:
            # Simulate a trade for each day
            spot = float(rec.close)
            strike = round(spot / 50) * 50
            
            # Determine side based on prior trend
            prior_change = float(rec.close) - float(rec.open)
            side = "CE" if prior_change > 0 else "PE"
            
            # Get next expiry (Thursday)
            rec_date = rec.date
            days_to_thursday = (3 - rec_date.weekday()) % 7
            if days_to_thursday == 0:
                days_to_thursday = 7
            expiry = rec_date + timedelta(days=days_to_thursday)
            
            # Backtest
            outcome = self.backtest_plan(
                instrument=instrument,
                side=side,
                strike=strike,
                entry_price=100,  # Normalized entry
                sl_pct=25,
                target_pct=40,
                backtest_date=rec_date,
                expiry_date=expiry
            )
            
            results["total_trades"] += 1
            results["total_pnl_pct"] += outcome.get("pnl_pct", 0)
            
            if outcome["status"] == "TARGET_HIT":
                results["wins"] += 1
            elif outcome["status"] == "SL_HIT":
                results["losses"] += 1
            else:
                results["expired"] += 1
        
        if results["total_trades"] > 0:
            results["avg_pnl_pct"] = round(
                results["total_pnl_pct"] / results["total_trades"], 2
            )
            results["win_rate"] = round(
                results["wins"] / results["total_trades"] * 100, 2
            )
        
        return results


def calculate_suggested_lots(
    confidence_score: float,
    base_lot: int = 1,
    max_lots: int = 5,
    account_size: float = 100000,
    risk_per_trade_pct: float = 2.0,
    entry_premium: float = 100,
    lot_size: int = 75,
    sl_pct: float = 25
) -> int:
    """
    Calculate suggested number of lots based on confidence and risk
    
    Formula:
        suggested_lots = max(1, floor(base_lot * (confidence_score / 50)))
        
    Also considers risk management:
        max_risk = account_size * risk_per_trade_pct / 100
        max_lots_by_risk = max_risk / (entry_premium * lot_size * sl_pct / 100)
    """
    # Confidence-based calculation
    confidence_multiplier = confidence_score / 50
    confidence_lots = max(1, round(base_lot * confidence_multiplier))
    
    # Risk-based calculation
    max_risk = account_size * risk_per_trade_pct / 100
    risk_per_lot = entry_premium * lot_size * sl_pct / 100
    
    if risk_per_lot > 0:
        risk_lots = int(max_risk / risk_per_lot)
    else:
        risk_lots = max_lots
    
    # Take minimum of confidence-based and risk-based
    suggested = min(confidence_lots, risk_lots, max_lots)
    
    return max(1, suggested)
