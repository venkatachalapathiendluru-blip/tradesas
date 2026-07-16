# marketdata/safety_calculations.py
"""
Calculation Logic for Option Buyer Safety Indicators
"""

try:
    import pandas as pd
except Exception:
    pd = None
import numpy as np
from decimal import Decimal
from datetime import datetime, timedelta, date
from django.db.models import Avg, Max, Min
from typing import Dict, List, Tuple, Optional


class ATRCalculator:
    """Calculate Average True Range"""

    @staticmethod
    def calculate_true_range(high: float, low: float, prev_close: float) -> float:
        """Calculate True Range for a single period"""
        tr1 = high - low
        tr2 = abs(high - prev_close)
        tr3 = abs(low - prev_close)
        return max(tr1, tr2, tr3)

    @staticmethod
    def calculate_atr(prices_df, period: int = 14) -> Dict:
        """
        Calculate ATR from OHLC data

        Args:
            prices_df: DataFrame with columns ['high', 'low', 'close']
            period: ATR period (default 14)

        Returns:
            Dict with ATR metrics
        """
        if len(prices_df) < period + 1:
            return None

        # Calculate True Range
        tr_list = []
        for i in range(1, len(prices_df)):
            tr = ATRCalculator.calculate_true_range(
                prices_df.iloc[i]["high"],
                prices_df.iloc[i]["low"],
                prices_df.iloc[i - 1]["close"],
            )
            tr_list.append(tr)

        # Calculate ATR (SMA of TR)
        tr_series = pd.Series(tr_list)
        atr_value = tr_series.rolling(window=period).mean().iloc[-1]

        # Calculate 30-day average ATR
        atr_30day_avg = tr_series.rolling(window=min(30, len(tr_series))).mean().mean()

        # Current day's movement
        current_movement = abs(prices_df.iloc[-1]["close"] - prices_df.iloc[-1]["open"])
        current_price = prices_df.iloc[-1]["close"]

        # ATR as percentage of price
        atr_percentage = (atr_value / current_price) * 100

        # ATR vs average
        vs_average = (
            ((atr_value - atr_30day_avg) / atr_30day_avg) * 100
            if atr_30day_avg > 0
            else 0
        )

        # Movement vs ATR
        movement_vs_atr = (current_movement / atr_value) * 100 if atr_value > 0 else 0

        # Determine volatility state
        if atr_percentage < 0.8:
            volatility_state = "LOW"
            safe_for_buying = False
        elif atr_percentage < 1.5:
            volatility_state = "NORMAL"
            safe_for_buying = vs_average > -30  # Not too low
        elif atr_percentage < 3.0:
            volatility_state = "HIGH"
            safe_for_buying = True
        else:
            volatility_state = "EXTREME"
            safe_for_buying = True  # High volatility = good for option buyers

        return {
            "atr_value": round(atr_value, 2),
            "atr_14": round(atr_value, 2),
            "atr_average": round(atr_30day_avg, 2),
            "atr_percentage": round(atr_percentage, 2),
            "vs_average": round(vs_average, 2),
            "current_day_movement": round(current_movement, 2),
            "movement_vs_atr": round(movement_vs_atr, 2),
            "volatility_state": volatility_state,
            "safe_for_buying": safe_for_buying,
        }


class VIXAnalyzer:
    """Analyze India VIX data"""

    @staticmethod
    def analyze_vix(current_vix: float, historical_vix: List[float]) -> Dict:
        """
        Analyze VIX value and trend

        Args:
            current_vix: Current VIX value
            historical_vix: List of past VIX values (newest first)

        Returns:
            Dict with VIX analysis
        """
        if not historical_vix or len(historical_vix) < 2:
            return None

        # Previous VIX
        prev_vix = historical_vix[1] if len(historical_vix) > 1 else current_vix

        # VIX Change
        vix_change = current_vix - prev_vix
        vix_change_percent = (vix_change / prev_vix) * 100 if prev_vix > 0 else 0

        # Historical Averages
        vix_5day_avg = (
            np.mean(historical_vix[:5]) if len(historical_vix) >= 5 else current_vix
        )
        vix_20day_avg = (
            np.mean(historical_vix[:20]) if len(historical_vix) >= 20 else current_vix
        )

        # 52-week high/low
        vix_52week_high = (
            max(historical_vix[:252])
            if len(historical_vix) >= 252
            else max(historical_vix)
        )
        vix_52week_low = (
            min(historical_vix[:252])
            if len(historical_vix) >= 252
            else min(historical_vix)
        )

        # VIX Percentile
        vix_percentile = (
            (current_vix - vix_52week_low) / (vix_52week_high - vix_52week_low) * 100
            if vix_52week_high > vix_52week_low
            else 50
        )

        # Trend Detection
        if len(historical_vix) >= 5:
            recent_5 = historical_vix[:5]
            trend_slope = (recent_5[0] - recent_5[-1]) / 5

            if trend_slope > 0.5:
                trend = "RISING"
                trend_strength = min(int(trend_slope * 10), 100)
            elif trend_slope < -0.5:
                trend = "FALLING"
                trend_strength = max(int(trend_slope * 10), -100)
            else:
                trend = "STABLE"
                trend_strength = 0
        else:
            trend = "STABLE"
            trend_strength = 0

        # VIX State Classification
        if current_vix < 15:
            vix_state = "LOW"
        elif current_vix < 20:
            vix_state = "MEDIUM"
        elif current_vix < 30:
            vix_state = "HIGH"
        else:
            vix_state = "EXTREME"

        # Safety for Option Buying
        # Good: VIX rising or stable at high levels
        # Bad: VIX falling (IV crush incoming)
        safe_for_buying = (trend == "RISING") or (
            trend == "STABLE" and vix_state in ["HIGH", "EXTREME"]
        )

        # Alert Message
        alert_message = ""
        if trend == "FALLING" and vix_change_percent < -5:
            alert_message = "⚠️ VIX CRASH ALERT: IV crush likely. Avoid buying options!"
        elif vix_state == "LOW" and trend == "FALLING":
            alert_message = "⚠️ LOW VIX WARNING: Low premiums, avoid option buying."
        elif vix_state == "EXTREME" and trend == "RISING":
            alert_message = (
                "⚡ EXTREME VIX: High premiums but strong directional moves possible."
            )

        return {
            "vix_value": round(current_vix, 2),
            "vix_change": round(vix_change, 2),
            "vix_change_percent": round(vix_change_percent, 2),
            "vix_5day_avg": round(vix_5day_avg, 2),
            "vix_20day_avg": round(vix_20day_avg, 2),
            "vix_52week_high": round(vix_52week_high, 2),
            "vix_52week_low": round(vix_52week_low, 2),
            "vix_percentile": round(vix_percentile, 2),
            "trend": trend,
            "trend_strength": trend_strength,
            "vix_state": vix_state,
            "safe_for_buying": safe_for_buying,
            "alert_message": alert_message,
        }


class OIAnalyzer:
    """Analyze Open Interest Data"""

    @staticmethod
    def analyze_oi_data(
        call_oi_current: int,
        call_oi_prev: int,
        put_oi_current: int,
        put_oi_prev: int,
        call_volume: int,
        put_volume: int,
        spot_price: float,
        strike_prices: List[int],
        call_oi_by_strike: Dict[int, int],
        put_oi_by_strike: Dict[int, int],
    ) -> Dict:
        """
        Analyze Open Interest and PCR

        Returns:
            Dict with OI analysis
        """
        # OI Changes
        call_oi_change = call_oi_current - call_oi_prev
        put_oi_change = put_oi_current - put_oi_prev

        call_oi_change_pct = (
            (call_oi_change / call_oi_prev * 100) if call_oi_prev > 0 else 0
        )
        put_oi_change_pct = (
            (put_oi_change / put_oi_prev * 100) if put_oi_prev > 0 else 0
        )

        # PCR Calculation
        pcr_oi = put_oi_current / call_oi_current if call_oi_current > 0 else 1.0
        pcr_volume = put_volume / call_volume if call_volume > 0 else 1.0

        # Find Max Pain
        max_pain_strike = OIAnalyzer._calculate_max_pain(
            strike_prices, call_oi_by_strike, put_oi_by_strike
        )

        # OI Interpretation Logic
        oi_interpretation = OIAnalyzer._interpret_oi_change(
            call_oi_change, put_oi_change, call_oi_change_pct, put_oi_change_pct
        )

        # Market Sentiment from PCR
        if pcr_oi > 1.3:
            sentiment = "BULLISH"  # More puts = bullish
            safe_for_call_buying = True
            safe_for_put_buying = False
        elif pcr_oi < 0.7:
            sentiment = "BEARISH"  # More calls = bearish
            safe_for_call_buying = False
            safe_for_put_buying = True
        else:
            sentiment = "NEUTRAL"
            safe_for_call_buying = False
            safe_for_put_buying = False

        # Additional logic: Check for short covering
        if oi_interpretation == "CALL_SHORT_COVERING":
            safe_for_call_buying = True
        elif oi_interpretation == "PUT_SHORT_COVERING":
            safe_for_put_buying = True

        # Notes
        notes = f"PCR: {pcr_oi:.3f}. {oi_interpretation.replace('_', ' ')}. Sentiment: {sentiment}"

        return {
            "call_oi_total": call_oi_current,
            "call_oi_change": call_oi_change,
            "call_oi_change_percent": round(call_oi_change_pct, 2),
            "put_oi_total": put_oi_current,
            "put_oi_change": put_oi_change,
            "put_oi_change_percent": round(put_oi_change_pct, 2),
            "pcr_oi": round(pcr_oi, 3),
            "pcr_volume": round(pcr_volume, 3),
            "call_volume_total": call_volume,
            "put_volume_total": put_volume,
            "max_pain_strike": max_pain_strike,
            "oi_interpretation": oi_interpretation,
            "sentiment": sentiment,
            "safe_for_call_buying": safe_for_call_buying,
            "safe_for_put_buying": safe_for_put_buying,
            "notes": notes,
        }

    @staticmethod
    def _interpret_oi_change(
        call_oi_change: int, put_oi_change: int, call_oi_pct: float, put_oi_pct: float
    ) -> str:
        """Interpret OI changes"""
        threshold = 5.0  # 5% change threshold

        if call_oi_change > 0 and call_oi_pct > threshold:
            return "CALL_BUILDUP"
        elif call_oi_change < 0 and abs(call_oi_pct) > threshold:
            return "CALL_UNWINDING"
        elif put_oi_change > 0 and put_oi_pct > threshold:
            return "PUT_BUILDUP"
        elif put_oi_change < 0 and abs(put_oi_pct) > threshold:
            return "PUT_UNWINDING"
        else:
            return "NEUTRAL"

    @staticmethod
    def _calculate_max_pain(
        strikes: List[int], call_oi: Dict[int, int], put_oi: Dict[int, int]
    ) -> int:
        """Calculate Max Pain Strike — delegates to canonical implementation."""
        from marketdata.max_pain import compute_max_pain
        return int(compute_max_pain(strikes=strikes, call_oi=call_oi, put_oi=put_oi))


class IVAnalyzer:
    """Analyze Implied Volatility"""

    @staticmethod
    def analyze_iv(
        call_iv: float,
        put_iv: float,
        historical_iv: List[float],
        prev_call_iv: float = None,
        prev_put_iv: float = None,
    ) -> Dict:
        """
        Analyze Implied Volatility

        Args:
            call_iv: Current ATM Call IV
            put_iv: Current ATM Put IV
            historical_iv: List of past average IV values
            prev_call_iv: Previous Call IV
            prev_put_iv: Previous Put IV

        Returns:
            Dict with IV analysis
        """
        if not historical_iv or len(historical_iv) < 2:
            return None

        # Average ATM IV
        avg_atm_iv = (call_iv + put_iv) / 2

        # IV Changes
        if prev_call_iv and prev_put_iv:
            prev_avg = (prev_call_iv + prev_put_iv) / 2
            call_iv_change = call_iv - prev_call_iv
            put_iv_change = put_iv - prev_put_iv
            avg_iv_change = avg_atm_iv - prev_avg
        else:
            call_iv_change = 0
            put_iv_change = 0
            avg_iv_change = 0

        # Historical Context
        iv_52week_high = (
            max(historical_iv[:252])
            if len(historical_iv) >= 252
            else max(historical_iv)
        )
        iv_52week_low = (
            min(historical_iv[:252])
            if len(historical_iv) >= 252
            else min(historical_iv)
        )

        # IV Percentile
        call_iv_percentile = (
            (call_iv - iv_52week_low) / (iv_52week_high - iv_52week_low) * 100
            if iv_52week_high > iv_52week_low
            else 50
        )
        put_iv_percentile = (
            (put_iv - iv_52week_low) / (iv_52week_high - iv_52week_low) * 100
            if iv_52week_high > iv_52week_low
            else 50
        )

        # IV Rank
        iv_rank = (
            (avg_atm_iv - iv_52week_low) / (iv_52week_high - iv_52week_low) * 100
            if iv_52week_high > iv_52week_low
            else 50
        )

        # IV State
        if avg_atm_iv < 15:
            iv_state = "EXTREMELY_LOW"
        elif avg_atm_iv < 20:
            iv_state = "LOW"
        elif avg_atm_iv < 30:
            iv_state = "NORMAL"
        elif avg_atm_iv < 40:
            iv_state = "HIGH"
        else:
            iv_state = "EXTREMELY_HIGH"

        # IV Trend
        if len(historical_iv) >= 5:
            recent_trend = np.mean(historical_iv[:3]) - np.mean(historical_iv[3:6])
            if recent_trend > 2:
                iv_trend = "RISING"
            elif recent_trend < -2:
                iv_trend = "FALLING"
            else:
                iv_trend = "STABLE"
        else:
            iv_trend = "STABLE"

        # IV Crush Detection
        iv_crush_detected = False
        iv_crush_severity = "NONE"

        if avg_iv_change < -5:
            iv_crush_detected = True
            if avg_iv_change < -10:
                iv_crush_severity = "SEVERE"
            elif avg_iv_change < -7:
                iv_crush_severity = "MODERATE"
            else:
                iv_crush_severity = "MILD"

        # Safety for Option Buying
        safe_for_buying = (
            (iv_trend == "RISING" or iv_trend == "STABLE")
            and (not iv_crush_detected)
            and (iv_state not in ["EXTREMELY_LOW", "LOW"])
        )

        # Alert Message
        alert_message = ""
        if iv_crush_detected:
            alert_message = (
                f"⚠️ IV CRUSH DETECTED ({iv_crush_severity}): Avoid buying options!"
            )
        elif iv_state == "EXTREMELY_LOW":
            alert_message = "⚠️ EXTREMELY LOW IV: Poor risk-reward for option buyers."
        elif iv_state == "EXTREMELY_HIGH" and iv_trend == "RISING":
            alert_message = "⚡ EXTREMELY HIGH IV: Expensive premiums, use caution."

        return {
            "call_iv": round(call_iv, 2),
            "call_iv_change": round(call_iv_change, 2),
            "call_iv_percentile": round(call_iv_percentile, 2),
            "put_iv": round(put_iv, 2),
            "put_iv_change": round(put_iv_change, 2),
            "put_iv_percentile": round(put_iv_percentile, 2),
            "avg_atm_iv": round(avg_atm_iv, 2),
            "avg_atm_iv_change": round(avg_iv_change, 2),
            "iv_rank": round(iv_rank, 2),
            "iv_52week_high": round(iv_52week_high, 2),
            "iv_52week_low": round(iv_52week_low, 2),
            "iv_state": iv_state,
            "iv_trend": iv_trend,
            "iv_crush_detected": iv_crush_detected,
            "iv_crush_severity": iv_crush_severity,
            "safe_for_buying": safe_for_buying,
            "alert_message": alert_message,
        }


class MarketStructureDetector:
    """Detect Market Structure Patterns"""

    @staticmethod
    def detect_structure(prices_df) -> Dict:
        """
        Detect market structure from price data

        Args:
            prices_df: DataFrame with ['high', 'low', 'close', 'volume']

        Returns:
            Dict with structure analysis
        """
        if len(prices_df) < 20:
            return None

        current_price = prices_df.iloc[-1]["close"]

        # Find swing points
        swing_points = MarketStructureDetector._find_swing_points(prices_df)

        # Determine structure type
        structure_analysis = MarketStructureDetector._determine_structure(
            prices_df, swing_points, current_price
        )

        # Volume analysis
        volume_analysis = MarketStructureDetector._analyze_volume(prices_df)

        return {
            **structure_analysis,
            **volume_analysis,
            "current_price": round(current_price, 2),
        }

    @staticmethod
    def _find_swing_points(df) -> Dict:
        """Find swing highs and lows"""
        highs = df["high"].values
        lows = df["low"].values

        swing_highs = []
        swing_lows = []

        # Simple swing point detection (3-period)
        for i in range(2, len(highs) - 2):
            if (
                highs[i] > highs[i - 1]
                and highs[i] > highs[i - 2]
                and highs[i] > highs[i + 1]
                and highs[i] > highs[i + 2]
            ):
                swing_highs.append((i, highs[i]))

            if (
                lows[i] < lows[i - 1]
                and lows[i] < lows[i - 2]
                and lows[i] < lows[i + 1]
                and lows[i] < lows[i + 2]
            ):
                swing_lows.append((i, lows[i]))

        return {
            "swing_highs": swing_highs[-5:] if swing_highs else [],
            "swing_lows": swing_lows[-5:] if swing_lows else [],
        }

    @staticmethod
    def _determine_structure(df, swing_points: Dict, current_price: float) -> Dict:
        """Determine market structure type"""
        swing_highs = swing_points["swing_highs"]
        swing_lows = swing_points["swing_lows"]

        # Default values
        structure_type = "NEUTRAL"
        trend_strength = 50
        safe_for_call = False
        safe_for_put = False
        avoid_trading = False

        # Check for uptrend (higher highs + higher lows)
        if len(swing_highs) >= 2 and len(swing_lows) >= 2:
            hh = swing_highs[-1][1] > swing_highs[-2][1]
            hl = swing_lows[-1][1] > swing_lows[-2][1]

            if hh and hl:
                structure_type = "UPTREND"
                trend_strength = 75
                safe_for_call = True
                safe_for_put = False

            # Check for downtrend
            lh = swing_highs[-1][1] < swing_highs[-2][1]
            ll = swing_lows[-1][1] < swing_lows[-2][1]

            if lh and ll:
                structure_type = "DOWNTREND"
                trend_strength = 75
                safe_for_call = False
                safe_for_put = True

        # Support & Resistance (use previous 19 bars, excluding current bar)
        # to avoid including current price in the range
        if len(df) > 1:
            recent_20 = df.iloc[-20:-1] if len(df) >= 20 else df.iloc[:-1]
        else:
            recent_20 = df

        nearest_support = recent_20["low"].min() if len(recent_20) > 0 else current_price
        nearest_resistance = recent_20["high"].max() if len(recent_20) > 0 else current_price

        # Breakout Detection (compare current price against PREVIOUS bars' levels)
        breakout_level = None
        breakout_confirmed = False
        breakout_direction = "NONE"

        if current_price > nearest_resistance * 1.001:  # 0.1% above resistance
            breakout_level = nearest_resistance
            breakout_confirmed = True
            breakout_direction = "UP"
            structure_type = "BREAKOUT_UP"
            safe_for_call = True
        elif current_price < nearest_support * 0.999:  # 0.1% below support
            breakout_level = nearest_support
            breakout_confirmed = True
            breakout_direction = "DOWN"
            structure_type = "BREAKDOWN"
            safe_for_put = True

        # Check for consolidation (low volatility) — but don't override trend
        recent_20_full = df.tail(20)
        price_range = recent_20_full["high"].max() - recent_20_full["low"].min()
        avg_price = recent_20_full["close"].mean()
        range_pct = (price_range / avg_price) * 100

        if range_pct < 2:  # Less than 2% range
            # Only set CONSOLIDATION if we're not in a clear trend
            if structure_type in ("UPTREND", "DOWNTREND"):
                # Flag pattern within trend — keep trend but note consolidation
                trend_strength = 50  # Moderate strength due to consolidation
                structure_type = f"{structure_type}_CONSOLIDATION"
            else:
                structure_type = "CONSOLIDATION"
                trend_strength = 25
                avoid_trading = True

        return {
            "structure_type": structure_type,
            "trend_strength": trend_strength,
            "nearest_support": round(nearest_support, 2),
            "nearest_resistance": round(nearest_resistance, 2),
            "breakout_level": round(breakout_level, 2) if breakout_level else None,
            "breakout_confirmed": breakout_confirmed,
            "breakout_direction": breakout_direction,
            "safe_for_call_buying": safe_for_call,
            "safe_for_put_buying": safe_for_put,
            "avoid_trading": avoid_trading,
            "structure_notes": f"{structure_type} detected. Trend strength: {trend_strength}/100",
        }

    @staticmethod
    def _analyze_volume(df) -> Dict:
        """Analyze volume patterns"""
        if "volume" not in df.columns:
            return {"volume_spike": False, "volume_vs_average": None}

        recent_volume = df.iloc[-1]["volume"]
        avg_volume_20 = df.tail(20)["volume"].mean()

        volume_vs_avg = (recent_volume / avg_volume_20) if avg_volume_20 > 0 else 1.0
        volume_spike = volume_vs_avg > 1.5  # 50% above average

        return {
            "volume_spike": volume_spike,
            "volume_vs_average": round(volume_vs_avg, 2),
        }
