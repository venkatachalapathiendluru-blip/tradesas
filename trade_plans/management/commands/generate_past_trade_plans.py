# trade_plans/management/commands/generate_past_trade_plans.py
"""
Management command to generate historical trade plans for backtesting.

Usage:
    python manage.py generate_past_trade_plans --days 30 --instrument NIFTY
"""

import logging
from datetime import date, datetime, timedelta, time as dt_time
from decimal import Decimal
from typing import Dict, Optional

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.db import transaction

from trade_plans.models import TradePlan, TradePlanSettings, get_next_weekly_expiry
from trade_plans.plan_generator import TradePlanGenerator
from trade_plans.backtester import ConfidenceScorer, PatternMatcher, WaitTimeEstimator
from marketdata.models import (
    MarketRecord, 
    OptionChain, 
    SniperLevel, 
    FiiDiiRecord, 
    MarketTrap,
    CandlestickPattern
)
from marketdata.models_indicators import (
    OptionBuyerSafetyScore,
    VIXIndicator,
    MarketStructure
)

logger = logging.getLogger(__name__)


class HistoricalTradePlanGenerator:
    """
    Generate trade plans using historical data
    """
    
    def __init__(self, instrument: str = "NIFTY"):
        self.instrument = instrument
        self.pattern_matcher = PatternMatcher()
        self.scorer = ConfidenceScorer()
        self.wait_estimator = WaitTimeEstimator()
        self.settings = TradePlanSettings.get_settings()
    
    def get_weekly_expiry_for_date(self, target_date: date) -> date:
        """Calculate weekly expiry (Thursday) for a given date"""
        days_ahead = (3 - target_date.weekday()) % 7  # Thursday = 3
        if days_ahead == 0:
            # If it's Thursday, use next Thursday
            days_ahead = 7
        return target_date + timedelta(days=days_ahead)
    
    def get_historical_market_conditions(self, target_date: date) -> Dict:
        """
        Fetch market conditions from historical data for a specific date
        """
        conditions = {
            "spot_price": None,
            "vix": None,
            "pcr": None,
            "trend": "NEUTRAL",
            "breakout": "NONE",
            "safety_score": None,
            "safe_for_trading": False,
            "trap_detected": False,
            "structure": None,
            "timeframe_trends": {},
            "trend_alignment_score": None,
            "fii_dii_bias": None,
            "active_patterns": [],
        }
        
        # Get latest intraday market record for that date
        try:
            latest_record = (
                MarketRecord.objects
                .filter(index=self.instrument, date=target_date)
                .exclude(interval="1d")
                .order_by("-hour")
                .first()
            )

            if latest_record:
                conditions["spot_price"] = float(latest_record.close)
                conditions["pcr"] = float(latest_record.pcr) if latest_record.pcr else None

                # Multi-timeframe trend detection
                def _detect_trend_for_interval(interval: str, lookback: int = 5) -> str:
                    qs = (
                        MarketRecord.objects
                        .filter(index=self.instrument, interval=interval, date=target_date)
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

                timeframe_trends = {
                    "2m": _detect_trend_for_interval("2m"),
                    "5m": _detect_trend_for_interval("5m"),
                    "15m": _detect_trend_for_interval("15m"),
                    "30m": _detect_trend_for_interval("30m"),
                    "1h": _detect_trend_for_interval("1h"),
                }

                conditions["timeframe_trends"] = timeframe_trends

                # Fallback simple intraday trend
                if float(latest_record.points) > 0:
                    conditions["trend"] = "UP"
                elif float(latest_record.points) < 0:
                    conditions["trend"] = "DOWN"

        except Exception as e:
            logger.error(f"Error fetching historical market record for {target_date}: {e}")
        
        # Get VIX for that date
        try:
            vix = VIXIndicator.objects.filter(date__lte=target_date).order_by("-date").first()
            if vix:
                conditions["vix"] = float(vix.vix_value)
        except Exception as e:
            logger.warning(f"Error fetching VIX for {target_date}: {e}")
        
        # Get safety score for that date
        try:
            safety = OptionBuyerSafetyScore.objects.filter(
                index=self.instrument,
                timestamp__date=target_date
            ).order_by("-timestamp").first()
            
            if safety:
                conditions["safety_score"] = safety.overall_score
                conditions["safe_for_trading"] = safety.verdict in [
                    "SAFE_CALL", "SAFE_PUT"
                ]
                conditions["suggested_side"] = safety.suggested_side
        except Exception as e:
            logger.warning(f"Error fetching safety score for {target_date}: {e}")
        
        # Get market structure
        try:
            structure = MarketStructure.objects.filter(
                index=self.instrument,
                date=target_date
            ).order_by("-created_at").first()
            
            if structure:
                conditions["structure"] = {
                    "type": structure.structure_type,
                    "breakout_direction": structure.breakout_direction,
                    "breakout_confirmed": structure.breakout_confirmed
                }
                
                if structure.breakout_confirmed:
                    conditions["breakout"] = structure.breakout_direction
        except Exception as e:
            logger.warning(f"Error fetching market structure for {target_date}: {e}")
        
        # Get trap detection
        try:
            trap = MarketTrap.objects.filter(date=target_date).first()
            if trap and trap.trap_detected:
                conditions["trap_detected"] = True
        except Exception as e:
            logger.warning(f"Error fetching MarketTrap for {target_date}: {e}")

        # FII/DII context
        try:
            fii_dii = FiiDiiRecord.objects.filter(date=target_date).first()
            if fii_dii:
                total_net = fii_dii.fii_net + fii_dii.dii_net
                if total_net > 0:
                    conditions["fii_dii_bias"] = "BULLISH"
                elif total_net < 0:
                    conditions["fii_dii_bias"] = "BEARISH"
                else:
                    conditions["fii_dii_bias"] = "NEUTRAL"
        except Exception as e:
            logger.warning(f"Error fetching FII/DII for {target_date}: {e}")

        # Candlestick patterns
        try:
            if latest_record:
                patterns_qs = CandlestickPattern.objects.filter(
                    record__index=self.instrument,
                    record__date=target_date,
                    is_current=True,
                ).order_by("-detected_at")[:5]
                conditions["active_patterns"] = [
                    {
                        "pattern": p.pattern_type,
                        "timeframe": p.timeframe,
                        "confidence": p.confidence,
                        "recommendation": p.trade_recommendation,
                    }
                    for p in patterns_qs
                ]
        except Exception as e:
            logger.warning(f"Error fetching candlestick patterns for {target_date}: {e}")

        # Breakout using sniper levels
        try:
            if conditions["spot_price"] is not None:
                sniper = SniperLevel.objects.filter(
                    index=self.instrument,
                    date__lte=target_date,
                ).order_by("-date").first()
                if sniper:
                    spot = conditions["spot_price"]
                    if spot >= sniper.upper:
                        conditions["breakout"] = "UP"
                    elif spot <= sniper.lower:
                        conditions["breakout"] = "DOWN"
        except Exception as e:
            logger.warning(f"Error computing breakout from SniperLevel for {target_date}: {e}")

        # Trend alignment score
        try:
            tf = conditions["timeframe_trends"] or {}
            trend_alignment_score = self.scorer.calculate_trend_alignment(
                trend_2m=tf.get("2m", "NEUTRAL"),
                trend_5m=tf.get("5m", "NEUTRAL"),
                trend_15m=tf.get("15m", "NEUTRAL"),
                trend_30m=tf.get("30m"),
                trend_1h=tf.get("1h"),
            )
            conditions["trend_alignment_score"] = trend_alignment_score
        except Exception as e:
            logger.warning(f"Error calculating trend alignment for {target_date}: {e}")
        
        return conditions
    
    def determine_trade_side(self, conditions: Dict) -> Optional[str]:
        """Determine whether to trade CE or PE based on conditions"""
        trend = conditions.get("trend", "NEUTRAL")
        breakout = conditions.get("breakout", "NONE")
        suggested_side = conditions.get("suggested_side")
        
        # If safety engine suggests a side, prefer it
        if suggested_side == "CALL":
            return "CE"
        elif suggested_side == "PUT":
            return "PE"
        
        # Otherwise use trend and breakout
        if breakout == "UP" or (trend == "UP" and breakout == "NONE"):
            return "CE"
        elif breakout == "DOWN" or (trend == "DOWN" and breakout == "NONE"):
            return "PE"
        
        return None
    
    def _select_atm_strike_from_chain(self, spot_price: float, target_date: date, expiry_date: date) -> Optional[int]:
        """Select nearest ATM strike using historical OptionChain data"""
        try:
            qs = OptionChain.objects.filter(
                index=self.instrument,
                expiry_date=expiry_date,
                timestamp__date=target_date
            ).order_by("strike_price")
            
            if not qs.exists():
                raise ValueError("No option chain rows")

            best_row = None
            best_diff = None
            for row in qs:
                diff = abs(float(row.strike_price) - float(spot_price))
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_row = row

            if best_row:
                return int(round(float(best_row.strike_price)))
        except Exception as e:
            logger.warning(f"Falling back to rounded ATM for {target_date}: {e}")

        # Fallback: 50-point ATM
        return int(round(spot_price / 50) * 50)

    def calculate_strike(self, spot_price: float, side: str, target_date: date, expiry_date: date) -> int:
        """Calculate recommended strike price"""
        atm = self._select_atm_strike_from_chain(spot_price, target_date, expiry_date)

        if side == "CE":
            return atm + 50
        else:
            return atm - 50
    
    def fetch_historical_option_premium(self, strike: int, side: str, target_date: date, expiry_date: date) -> Optional[float]:
        """Fetch historical option premium from OptionChain"""
        try:
            chain_row = OptionChain.objects.filter(
                index=self.instrument,
                strike_price=strike,
                expiry_date=expiry_date,
                timestamp__date=target_date
            ).order_by("-timestamp").first()
            
            if chain_row:
                if side == "CE":
                    return float(chain_row.call_ltp or 0)
                else:
                    return float(chain_row.put_ltp or 0)
        except Exception as e:
            logger.warning(f"Error fetching historical option premium for {target_date}: {e}")
        
        return None
    
    def compute_historical_result(
        self,
        instrument: str,
        side: str,
        strike: int,
        entry_price: float,
        sl_pct: float,
        target_pct: float,
        entry_date: date,
        expiry_date: date
    ) -> Dict:
        """
        Compute result (WIN/LOSS/BREAKEVEN) using future historical data
        Similar to tradeplan_monitor logic but using historical data
        """
        result = {
            "result": None,
            "result_reason": "",
            "final_pnl_pct": None,
            "hit_date": None  # Will be converted to string before saving
        }
        
        try:
            # Get market data from entry_date to expiry
            records = MarketRecord.objects.filter(
                index=instrument,
                date__gt=entry_date,
                date__lte=expiry_date
            ).order_by("date")
            
            if not records.exists():
                result["result"] = "EXPIRED_WORTHLESS"
                result["result_reason"] = "No market data available after entry"
                return result
            
            sl_level = entry_price * (1 - sl_pct / 100)
            target_level = entry_price * (1 + target_pct / 100)
            
            # Get entry spot price
            entry_record = MarketRecord.objects.filter(
                index=instrument,
                date=entry_date
            ).order_by("-hour").first()
            
            if not entry_record:
                result["result"] = "EXPIRED_WORTHLESS"
                result["result_reason"] = "No entry record found"
                return result
            
            entry_spot = float(entry_record.close)
            
            # Simulate option price movement day by day
            for rec in records:
                spot = float(rec.close)
                spot_change_pct = (spot - entry_spot) / entry_spot * 100
                
                # Estimate option price change (simplified delta ~0.5 for ATM)
                if side == "CE":
                    option_change_pct = spot_change_pct * 1.5  # Leverage effect
                else:
                    option_change_pct = -spot_change_pct * 1.5
                
                current_option_price = entry_price * (1 + option_change_pct / 100)
                
                # Check SL hit
                if current_option_price <= sl_level:
                    result["result"] = "LOSS"
                    result["result_reason"] = f"Stop loss hit on {rec.date}"
                    result["final_pnl_pct"] = -sl_pct
                    result["hit_date"] = str(rec.date)  # Convert to string for JSON
                    return result
                
                # Check target hit
                if current_option_price >= target_level:
                    result["result"] = "WIN"
                    result["result_reason"] = f"Target hit on {rec.date}"
                    result["final_pnl_pct"] = target_pct
                    result["hit_date"] = str(rec.date)  # Convert to string for JSON
                    return result
            
            # Expired without hitting SL or target
            final_record = records.last()
            final_spot = float(final_record.close)
            final_change_pct = (final_spot - entry_spot) / entry_spot * 100
            
            if side == "CE":
                final_option_change = final_change_pct * 1.5
            else:
                final_option_change = -final_change_pct * 1.5
            
            final_option_price = entry_price * (1 + final_option_change / 100)
            pnl_pct = ((final_option_price - entry_price) / entry_price) * 100
            
            if abs(pnl_pct) < 5:
                result["result"] = "BREAKEVEN"
                result["result_reason"] = f"Expired near breakeven on {expiry_date}"
            elif pnl_pct > 0:
                result["result"] = "PARTIAL"
                result["result_reason"] = f"Expired with partial profit on {expiry_date}"
            else:
                result["result"] = "LOSS"
                result["result_reason"] = f"Expired with loss on {expiry_date}"
            
            result["final_pnl_pct"] = round(pnl_pct, 2)
            result["hit_date"] = str(expiry_date)  # Convert to string for JSON
            
        except Exception as e:
            logger.error(f"Error computing historical result: {e}")
            result["result"] = "EXPIRED_WORTHLESS"
            result["result_reason"] = f"Error: {str(e)}"
        
        return result
    
    def generate_historical_plan(self, target_date: date) -> Optional[TradePlan]:
        """
        Generate a trade plan for a historical date
        """
        # Get market conditions for that date
        conditions = self.get_historical_market_conditions(target_date)
        
        # Check VIX threshold
        if conditions.get("vix") and conditions["vix"] > float(self.settings.max_vix_threshold):
            logger.info(f"VIX too high on {target_date}: {conditions['vix']}")
            return None
        
        # Check trap
        if conditions.get("trap_detected"):
            logger.info(f"Trap detected on {target_date}, skipping")
            return None
        
        # Determine side
        side = self.determine_trade_side(conditions)
        if not side:
            logger.info(f"Cannot determine trade side for {target_date}")
            return None
        
        spot_price = conditions.get("spot_price")
        if not spot_price:
            logger.warning(f"No spot price available for {target_date}")
            return None
        
        # Get expiry for that date
        expiry_date = self.get_weekly_expiry_for_date(target_date)
        
        # Calculate strike
        strike = self.calculate_strike(spot_price, side, target_date, expiry_date)
        
        # Fetch option premium
        entry_premium = self.fetch_historical_option_premium(strike, side, target_date, expiry_date)
        if not entry_premium or entry_premium < 10:
            entry_premium = 100  # Default estimate
        
        # Check if plan already exists
        existing_plan = TradePlan.objects.filter(
            instrument=self.instrument,
            expiry_date=expiry_date,
            side=side,
            strike=strike,
            predicted_at__date=target_date
        ).first()
        
        if existing_plan:
            logger.info(f"Plan already exists for {target_date} {side}@{strike}")
            return None
        
        # Run pattern matching
        backtest_result = self.pattern_matcher.find_similar_setups(
            instrument=self.instrument,
            current_trend=conditions.get("trend", "NEUTRAL"),
            current_breakout=conditions.get("breakout", "NONE"),
            spot_price=spot_price,
            vix=conditions.get("vix"),
            pcr=conditions.get("pcr")
        )
        
        # Calculate trend alignment score
        trend_score = conditions.get("trend_alignment_score") or 50
        if conditions.get("breakout") != "NONE" and trend_score < 90:
            trend_score += 10
        
        volume_score = 60  # Placeholder
        
        # Calculate confidence
        confidence_score, confidence_bucket = self.scorer.score_confidence(
            trend_alignment_score=trend_score,
            volume_confirmation_score=volume_score,
            backtest_success_rate=backtest_result.get("success_rate", 50),
            volatility_normalized=0.5,
            structure_score=conditions.get("safety_score", 50) or 50
        )
        
        # Skip if confidence too low
        if confidence_score < self.settings.min_confidence_for_plan:
            logger.info(f"Confidence too low on {target_date}: {confidence_score}")
            return None
        
        # Calculate lot sizing
        from trade_plans.plan_generator import calculate_suggested_lots, get_lot_size
        
        suggested_lots = calculate_suggested_lots(
            confidence_score=confidence_score,
            base_lot=self.settings.base_lot,
            max_lots=self.settings.max_lots,
            account_size=float(self.settings.account_size),
            risk_per_trade_pct=float(self.settings.risk_per_trade_pct),
            entry_premium=entry_premium,
            lot_size=get_lot_size(self.instrument),
            sl_pct=float(self.settings.default_sl_pct)
        )
        
        # Estimate wait time
        wait_time = self.wait_estimator.estimate_wait_time(
            backtest_matches=backtest_result.get("matches", []),
            breakout_just_occurred=conditions.get("breakout") != "NONE",
            entry_window_minutes=self.settings.entry_window_minutes
        )
        
        # Build reason text
        reason_parts = []
        reason_parts.append(f"Trend: {conditions.get('trend', 'NEUTRAL')}")
        if conditions.get("breakout") != "NONE":
            reason_parts.append(f"Breakout: {conditions.get('breakout')}")
        if conditions.get("safety_score"):
            reason_parts.append(f"Safety Score: {conditions['safety_score']}/100")
        if backtest_result.get("success_rate"):
            reason_parts.append(
                f"Historical Success: {backtest_result['success_rate']}% "
                f"({backtest_result.get('total_matches', 0)} similar patterns)"
            )
        
        reason_text = " | ".join(reason_parts)
        
        # Create historical timestamp (10:00 AM on that date)
        predicted_at = timezone.make_aware(
            datetime.combine(target_date, dt_time(10, 0))
        )
        
        # Create entry window
        entry_window_from = predicted_at
        entry_window_to = predicted_at + timedelta(minutes=self.settings.entry_window_minutes)
        
        # Calculate SL and target prices
        sl_pct = float(self.settings.default_sl_pct)
        target_pct = float(self.settings.default_target_pct)
        
        sl_price = round(entry_premium * (1 - sl_pct / 100), 2)
        target_price = round(entry_premium * (1 + target_pct / 100), 2)
        
        # Compute historical result
        historical_result = self.compute_historical_result(
            instrument=self.instrument,
            side=side,
            strike=strike,
            entry_price=entry_premium,
            sl_pct=sl_pct,
            target_pct=target_pct,
            entry_date=target_date,
            expiry_date=expiry_date
        )
        
        # Create the plan with HISTORICAL status
        plan = TradePlan.objects.create(
            instrument=self.instrument,
            expiry_date=expiry_date,
            side=side,
            strike=strike,
            spot_price=Decimal(str(spot_price)),
            entry_price_est=Decimal(str(entry_premium)),
            entry_window_from=entry_window_from,
            entry_window_to=entry_window_to,
            wait_time_est_seconds=wait_time,
            stop_loss_price=Decimal(str(sl_price)),
            stop_loss_pct=Decimal(str(sl_pct)),
            target_price=Decimal(str(target_price)),
            target_pct=Decimal(str(target_pct)),
            suggested_lots=suggested_lots,
            lot_size=get_lot_size(self.instrument),
            confidence_score=Decimal(str(confidence_score)),
            confidence_bucket=confidence_bucket,
            reason_text=reason_text,
            backtest_matches={"top_matches": [
                {
                    **match,
                    "date": str(match["date"]) if "date" in match and hasattr(match["date"], 'isoformat') else match.get("date")
                }
                for match in backtest_result.get("matches", [])[:5]
            ]},
            backtest_result_stats={
                "success_rate": backtest_result.get("success_rate"),
                "avg_pnl_pct": backtest_result.get("avg_pnl_pct"),
                "total_matches": backtest_result.get("total_matches")
            },
            market_context={
                "trend": conditions.get("trend"),
                "breakout": conditions.get("breakout"),
                "vix": conditions.get("vix"),
                "pcr": conditions.get("pcr"),
                "safety_score": conditions.get("safety_score"),
                "timeframe_trends": conditions.get("timeframe_trends"),
                "fii_dii_bias": conditions.get("fii_dii_bias"),
                "active_patterns": conditions.get("active_patterns"),
            },
            status="HISTORICAL",
            plan_origin="HISTORICAL",
            predicted_at=predicted_at,
            result=historical_result.get("result"),
            result_reason=historical_result.get("result_reason"),
            final_pnl_pct=Decimal(str(historical_result.get("final_pnl_pct") or 0)),
            auto_execute=False
        )
        
        logger.info(f"Created historical trade plan for {target_date}: {plan}")
        return plan


class Command(BaseCommand):
    help = "Generate historical trade plans for backtesting"
    
    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=30,
            help="Number of days to look back (default: 30)"
        )
        parser.add_argument(
            "--instrument",
            type=str,
            default="NIFTY",
            help="Instrument to generate plans for (default: NIFTY)"
        )
        parser.add_argument(
            "--start-date",
            type=str,
            help="Start date in YYYY-MM-DD format (overrides --days)"
        )
        parser.add_argument(
            "--end-date",
            type=str,
            help="End date in YYYY-MM-DD format (default: today)"
        )
    
    def handle(self, *args, **options):
        days = options["days"]
        instrument = options["instrument"]
        start_date_str = options.get("start_date")
        end_date_str = options.get("end_date")
        
        # Determine date range
        if end_date_str:
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
        else:
            end_date = date.today()
        
        if start_date_str:
            start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
        else:
            start_date = end_date - timedelta(days=days)
        
        self.stdout.write(
            self.style.SUCCESS(
                f"Generating historical trade plans for {instrument} "
                f"from {start_date} to {end_date}"
            )
        )
        
        generator = HistoricalTradePlanGenerator(instrument=instrument)
        
        created_count = 0
        skipped_count = 0
        error_count = 0
        
        current_date = start_date
        while current_date <= end_date:
            # Skip weekends
            if current_date.weekday() >= 5:  # Saturday = 5, Sunday = 6
                current_date += timedelta(days=1)
                continue
            
            try:
                self.stdout.write(f"Processing {current_date}...")
                
                plan = generator.generate_historical_plan(current_date)
                
                if plan:
                    created_count += 1
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"  ✓ Created plan: {plan.side}@{plan.strike} "
                            f"(Confidence: {plan.confidence_score}%, Result: {plan.result})"
                        )
                    )
                else:
                    skipped_count += 1
                    self.stdout.write(
                        self.style.WARNING(f"  - Skipped (conditions not met)")
                    )
                    
            except Exception as e:
                error_count += 1
                logger.exception(f"Error generating plan for {current_date}: {e}")
                self.stdout.write(
                    self.style.ERROR(f"  ✗ Error: {str(e)}")
                )
            
            current_date += timedelta(days=1)
        
        # Summary
        self.stdout.write("\n" + "="*60)
        self.stdout.write(
            self.style.SUCCESS(
                f"Historical plan generation completed!\n"
                f"  Created: {created_count}\n"
                f"  Skipped: {skipped_count}\n"
                f"  Errors: {error_count}"
            )
        )
        
        # Calculate success metrics
        if created_count > 0:
            historical_plans = TradePlan.objects.filter(
                instrument=instrument,
                plan_origin="HISTORICAL",
                predicted_at__date__gte=start_date,
                predicted_at__date__lte=end_date
            )
            
            wins = historical_plans.filter(result="WIN").count()
            losses = historical_plans.filter(result="LOSS").count()
            
            if wins + losses > 0:
                win_rate = (wins / (wins + losses)) * 100
                self.stdout.write(
                    self.style.SUCCESS(
                        f"\nBacktest Results:\n"
                        f"  Win Rate: {win_rate:.2f}%\n"
                        f"  Wins: {wins}\n"
                        f"  Losses: {losses}"
                    )
                )
