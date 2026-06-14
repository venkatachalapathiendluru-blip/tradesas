# trade_plans/plan_generator.py
"""
Trade Plan Generator

Generates trade plans based on market conditions, safety scores, and pattern matching.
"""

from datetime import datetime, timedelta, date, time as dt_time
from decimal import Decimal
from typing import Dict, Optional, Tuple
import logging

from django.utils import timezone
from django.db.models import Avg

from .models import TradePlan, TradePlanSettings
from marketdata.models import (
    MarketRecord,
    OptionChain,
    FiiDiiRecord,
    MarketTrap,
    CandlestickPattern,
    SniperLevel,
)
from .backtester import (
    PatternMatcher, 
    ConfidenceScorer, 
    WaitTimeEstimator,
    calculate_suggested_lots
)

logger = logging.getLogger(__name__)


def get_next_weekly_expiry(for_date: date = None) -> date:
    """Calculate next NIFTY weekly expiry (Thursday)"""
    today = for_date or date.today()
    days_ahead = (3 - today.weekday()) % 7  # Thursday = 3
    
    # If today is Thursday and market closed, use next week
    if days_ahead == 0:
        now = datetime.now()
        if now.hour >= 15 or for_date:  # After market hours
            days_ahead = 7
    
    return today + timedelta(days=days_ahead)


def get_lot_size(instrument: str) -> int:
    """Get lot size for instrument (NSE/BSE 2025-2026 revised sizes)"""
    lot_sizes = {
        "NIFTY":  65,
        "SENSEX": 20,
    }
    return lot_sizes.get(str(instrument).upper(), 65)


class TradePlanGenerator:
    """
    Generate trade plans based on market intelligence
    """
    
    def __init__(self, instrument: str = "NIFTY"):
        self.instrument = instrument
        self.pattern_matcher = PatternMatcher()
        self.scorer = ConfidenceScorer()
        self.wait_estimator = WaitTimeEstimator()
        self.settings = TradePlanSettings.get_settings()
    
    def should_generate_plan(self) -> Tuple[bool, str]:
        """
        Check if conditions are suitable for plan generation
        
        Returns:
            Tuple of (should_generate, reason)
        """
        if not self.settings.enabled:
            return False, "Trade plan generation is disabled"
        
        now = datetime.now()
        
        # Check market hours (9:15 AM to 3:15 PM IST)
        market_open = dt_time(9, 15)
        market_close = dt_time(15, 15)
        
        if not (market_open <= now.time() <= market_close):
            return False, "Outside market hours"
        
        # Check first N minutes
        minutes_since_open = (
            now.hour * 60 + now.minute - 9 * 60 - 15
        )
        if minutes_since_open < self.settings.skip_first_n_minutes:
            return False, f"Waiting first {self.settings.skip_first_n_minutes} minutes"
        
        # Check if too close to expiry
        next_expiry = get_next_weekly_expiry()
        days_to_expiry = (next_expiry - date.today()).days
        
        if days_to_expiry > self.settings.max_days_to_expiry:
            return False, f"Expiry too far: {days_to_expiry} days"
        
        return True, "OK"
    
    def get_market_conditions(self) -> Dict:
        """
        Fetch current market conditions from various sources
        """
        from marketdata.models import MarketSnapshot
        from marketdata.models_indicators import (
            OptionBuyerSafetyScore, 
            VIXIndicator,
            MarketStructure
        )
        
        today = date.today()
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
            # multi-timeframe trend context
            "timeframe_trends": {},
            "trend_alignment_score": None,
            # FII/DII & pattern context
            "fii_dii_bias": None,
            "active_patterns": [],
        }
        
        # Get latest intraday market record (prefer shorter timeframe for near-expiry trades)
        try:
            latest_record = (
                MarketRecord.objects
                .filter(index=self.instrument, date=today)
                .exclude(interval="1d")
                .order_by("-date", "-hour")
                .first()
            )

            if latest_record:
                conditions["spot_price"] = float(latest_record.close)
                conditions["pcr"] = float(latest_record.pcr) if latest_record.pcr else None

                # --- Multi-timeframe trend detection ---
                def _detect_trend_for_interval(interval: str, lookback: int = 5) -> str:
                    qs = (
                        MarketRecord.objects
                        .filter(index=self.instrument, interval=interval, date=today)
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

                # Fallback simple intraday trend from latest candle
                if float(latest_record.points) > 0:
                    conditions["trend"] = "UP"
                elif float(latest_record.points) < 0:
                    conditions["trend"] = "DOWN"

        except Exception as e:
            logger.error(f"Error fetching market record / trends: {e}")
        
        # Get VIX
        try:
            vix = VIXIndicator.objects.order_by("-date").first()
            if vix:
                conditions["vix"] = float(vix.vix_value)
        except Exception as e:
            logger.warning(f"Error fetching VIX: {e}")
        
        # Get safety score
        try:
            safety = OptionBuyerSafetyScore.objects.filter(
                index=self.instrument
            ).order_by("-timestamp").first()
            
            if safety:
                conditions["safety_score"] = safety.overall_score
                conditions["safe_for_trading"] = safety.verdict in [
                    "SAFE_CALL", "SAFE_PUT"
                ]
                conditions["suggested_side"] = safety.suggested_side
        except Exception as e:
            logger.warning(f"Error fetching safety score: {e}")
        
        # Get market structure
        try:
            structure = MarketStructure.objects.filter(
                index=self.instrument,
                date=today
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
            logger.warning(f"Error fetching market structure: {e}")
        
        # Get latest snapshot for trap detection
        try:
            snapshot = MarketSnapshot.objects.filter(
                index=self.instrument,
                date=today
            ).order_by("-timestamp").first()
            
            if snapshot:
                conditions["trap_detected"] = snapshot.trap_flag
        except Exception as e:
            logger.warning(f"Error fetching snapshot: {e}")

        # --- FII/DII context (daily) ---
        try:
            fii_dii = FiiDiiRecord.objects.filter(date=today).first()
            if fii_dii:
                total_net = fii_dii.fii_net + fii_dii.dii_net
                if total_net > 0:
                    conditions["fii_dii_bias"] = "BULLISH"
                elif total_net < 0:
                    conditions["fii_dii_bias"] = "BEARISH"
                else:
                    conditions["fii_dii_bias"] = "NEUTRAL"
        except Exception as e:
            logger.warning(f"Error fetching FII/DII context: {e}")

        # --- Market trap context ---
        try:
            trap = MarketTrap.objects.filter(date=today).first()
            if trap and trap.trap_detected:
                conditions["trap_detected"] = True
        except Exception as e:
            logger.warning(f"Error fetching MarketTrap: {e}")

        # --- Candlestick patterns near current time ---
        try:
            if latest_record:
                patterns_qs = CandlestickPattern.objects.filter(
                    record__index=self.instrument,
                    record__date=today,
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
            logger.warning(f"Error fetching candlestick patterns: {e}")

        # --- Breakout using sniper levels (daily reference) ---
        try:
            if conditions["spot_price"] is not None:
                sniper = SniperLevel.objects.filter(
                    index=self.instrument,
                    date__lte=today,
                ).order_by("-date").first()
                if sniper:
                    spot = conditions["spot_price"]
                    if spot >= sniper.upper:
                        conditions["breakout"] = "UP"
                    elif spot <= sniper.lower:
                        conditions["breakout"] = "DOWN"
        except Exception as e:
            logger.warning(f"Error computing breakout from SniperLevel: {e}")

        # --- Multi-timeframe trend alignment score for confidence scorer ---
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
            logger.warning(f"Error calculating trend alignment score: {e}")
        
        return conditions
    
    def determine_trade_side(self, conditions: Dict) -> Optional[str]:
        """
        Determine whether to trade CE or PE.
        Priority: live data_cache signal > safety engine suggestion > trend/breakout.
        """
        # 1. Live data_cache signal (same source as Daily Setup — highest priority)
        try:
            from optionchain.data_cache import get as _dc_get
            _dc = _dc_get(self.instrument)
            if _dc:
                _sig = _dc.get("signal", {})
                _dir = _sig.get("direction") if _sig else None
                _conf = float(_sig.get("confidence", 0) or 0) if _sig else 0
                if _dir in ("CE", "PE") and _conf >= 40:
                    return _dir
        except Exception:
            pass

        # 2. Safety engine suggestion
        suggested_side = conditions.get("suggested_side")
        if suggested_side == "CALL":
            return "CE"
        elif suggested_side == "PUT":
            return "PE"

        # 3. Trend + breakout fallback
        trend = conditions.get("trend", "NEUTRAL")
        breakout = conditions.get("breakout", "NONE")
        if breakout == "UP" or (trend == "UP" and breakout == "NONE"):
            return "CE"
        elif breakout == "DOWN" or (trend == "DOWN" and breakout == "NONE"):
            return "PE"

        return None
    
    def _select_atm_strike_from_chain(self, spot_price: float) -> Optional[int]:
        """Select nearest ATM strike for current instrument using OptionChain.

        Falls back to 50-point rounding if no chain is available.
        """
        try:
            today = date.today()
            qs = OptionChain.objects.filter(
                index=self.instrument,
                expiry_date__gte=today,
            ).order_by("expiry_date", "strike_price")
            if not qs.exists():
                raise ValueError("No option chain rows")

            # Prefer the nearest expiry row where strike is closest to spot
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
            logger.warning(f"Falling back to rounded ATM due to OptionChain error: {e}")

        # Fallback: 50-point ATM
        return int(round(spot_price / 50) * 50)

    def calculate_strike(self, spot_price: float, side: str) -> int:
        """Calculate recommended strike price using ATM from OptionChain.

        For CE: ATM or slightly OTM (next 50-point strike)
        For PE: ATM or slightly OTM (previous 50-point strike)
        """
        atm = self._select_atm_strike_from_chain(spot_price)

        if side == "CE":
            # Slightly OTM for better risk/reward
            return atm + 50
        else:
            return atm - 50
    
    def fetch_option_premium(self, strike: int, side: str) -> Optional[float]:
        """
        Fetch current option premium from the live option chain cache.
        Falls back to a VIX-based estimate when cache is empty (outside market hours).
        """
        # 1. Try the live option chain cache (keyed by instrument)
        try:
            from django.core.cache import cache as _cache
            cached = _cache.get(f"oc:{self.instrument.upper()}")
            if cached:
                chain = cached.get("chain") or []
                if isinstance(chain, list):
                    for row in chain:
                        if row.get("strikePrice") == strike:
                            opt = row.get(side) or row.get(side.lower()) or {}
                            price = opt.get("lastPrice") or opt.get("last") or 0
                            if price and float(price) >= 5:
                                return float(price)
                elif isinstance(chain, dict):
                    entry = chain.get(str(strike)) or chain.get(strike)
                    if entry:
                        opt = entry.get(side) or entry.get(side.lower()) or {}
                        price = opt.get("lastPrice") or opt.get("last") or 0
                        if price and float(price) >= 5:
                            return float(price)
        except Exception as e:
            logger.warning(f"Cache premium lookup failed: {e}")

        # 2. Estimate from spot price + VIX using simplified option pricing
        try:
            from django.core.cache import cache as _cache
            cached = _cache.get(f"oc:{self.instrument.upper()}")
            spot = (cached or {}).get("spot")
            if not spot:
                from marketdata.models_indicators import VIXIndicator
                vix_row = VIXIndicator.objects.order_by("-date").first()
                vix = float(vix_row.vix_value) if vix_row else 15.0
                # Rough ATM premium ≈ spot * vix/100 * sqrt(days_to_expiry/365) / 2.5
                import math
                days = 5  # assume near-expiry plan
                atm_premium = (strike * vix / 100 * math.sqrt(days / 365)) / 2.5
                return round(max(atm_premium, 30), 2)
        except Exception as e:
            logger.warning(f"VIX-based estimate failed: {e}")

        return None
    
    def generate_plan(self, force: bool = False) -> Optional[TradePlan]:
        """
        Generate a new trade plan if conditions are suitable
        
        Args:
            force: Skip condition checks (for testing)
            
        Returns:
            TradePlan object or None
        """
        # Check if we should generate
        if not force:
            should_gen, reason = self.should_generate_plan()
            if not should_gen:
                logger.info(f"Skipping plan generation: {reason}")
                return None
        
        # Get market conditions (including multi-timeframe trend & breakout)
        conditions = self.get_market_conditions()
        
        # Check VIX threshold
        if conditions.get("vix") and conditions["vix"] > float(self.settings.max_vix_threshold):
            logger.info(f"VIX too high: {conditions['vix']}")
            return None
        
        # Check trap
        if conditions.get("trap_detected"):
            logger.info("Trap detected, skipping plan")
            return None
        
        # Determine side
        side = self.determine_trade_side(conditions)
        if not side:
            logger.info("Cannot determine trade side")
            return None
        
        spot_price = conditions.get("spot_price")
        if not spot_price:
            logger.warning("No spot price available")
            return None
        
        # Calculate strike
        strike = self.calculate_strike(spot_price, side)
        
        # Fetch option premium
        entry_premium = self.fetch_option_premium(strike, side)
        if not entry_premium or entry_premium < 10:
            entry_premium = 100  # Default estimate
        
        # Get expiry
        expiry_date = get_next_weekly_expiry()
        
        # Run pattern matching
        backtest_result = self.pattern_matcher.find_similar_setups(
            instrument=self.instrument,
            current_trend=conditions.get("trend", "NEUTRAL"),
            current_breakout=conditions.get("breakout", "NONE"),
            spot_price=spot_price,
            vix=conditions.get("vix"),
            pcr=conditions.get("pcr")
        )
        
        # Calculate trend alignment score (multi-timeframe aware)
        trend_score = conditions.get("trend_alignment_score") or 50
        if conditions.get("breakout") != "NONE" and trend_score < 90:
            trend_score += 10
        
        # Volume score (placeholder using neutral 60; can be wired to MarketSnapshot volumes)
        volume_score = 60
        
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
            logger.info(f"Confidence too low: {confidence_score}")
            return None
        
        # Calculate lot sizing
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
        
        # Create entry window
        now = timezone.now()
        entry_window_from = now
        entry_window_to = now + timedelta(minutes=self.settings.entry_window_minutes)
        
        # Calculate SL and target prices
        sl_pct = float(self.settings.default_sl_pct)
        target_pct = float(self.settings.default_target_pct)
        
        sl_price = round(entry_premium * (1 - sl_pct / 100), 2)
        target_price = round(entry_premium * (1 + target_pct / 100), 2)
        
        # Create the plan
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
            backtest_matches={"top_matches": backtest_result.get("matches", [])[:5]},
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
            status="PENDING",
            auto_execute=(
                self.settings.auto_execute_enabled and 
                confidence_bucket != "LOW"
            )
        )
        
        logger.info(f"Created trade plan: {plan}")
        return plan


def generate_trade_plan(
    instrument: str = "NIFTY",
    force: bool = False
) -> Optional[TradePlan]:
    """
    Convenience function to generate a trade plan
    """
    generator = TradePlanGenerator(instrument=instrument)
    return generator.generate_plan(force=force)
