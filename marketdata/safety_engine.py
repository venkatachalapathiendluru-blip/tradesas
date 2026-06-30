# marketdata/safety_engine.py
"""
Option Buyer Safety Engine
Aggregates all indicators and provides final verdict
"""

from typing import Dict, List, Tuple
from decimal import Decimal
from datetime import datetime


class OptionBuyerSafetyEngine:
    """
    Main Safety Engine - Evaluates all indicators and provides verdict
    """

    # Scoring weights
    WEIGHTS = {"atr": 0.25, "vix": 0.25, "oi": 0.20, "iv": 0.20, "structure": 0.10}

    @classmethod
    def evaluate_safety(
        cls,
        atr_data: Dict,
        vix_data: Dict,
        oi_data: Dict,
        iv_data: Dict,
        structure_data: Dict,
        index: str = "NIFTY",
    ) -> Dict:
        """
        Main evaluation function

        Returns comprehensive safety analysis with:
        - Individual scores
        - Overall score
        - Verdict
        - Risk level
        - Reasoning
        - Suggested action
        """

        # Calculate individual scores
        atr_score, atr_factors = cls._score_atr(atr_data)
        vix_score, vix_factors = cls._score_vix(vix_data)
        oi_score, oi_factors = cls._score_oi(oi_data)
        iv_score, iv_factors = cls._score_iv(iv_data)
        structure_score, structure_factors = cls._score_structure(structure_data)

        # Calculate weighted overall score
        overall_score = int(
            atr_score * cls.WEIGHTS["atr"]
            + vix_score * cls.WEIGHTS["vix"]
            + oi_score * cls.WEIGHTS["oi"]
            + iv_score * cls.WEIGHTS["iv"]
            + structure_score * cls.WEIGHTS["structure"]
        )

        # Collect all factors
        positive_factors = []
        negative_factors = []

        for factors in [
            atr_factors,
            vix_factors,
            oi_factors,
            iv_factors,
            structure_factors,
        ]:
            positive_factors.extend(factors["positive"])
            negative_factors.extend(factors["negative"])

        # Determine verdict and suggested action
        verdict, suggested_side, risk_level = cls._determine_verdict(
            overall_score,
            atr_data,
            vix_data,
            oi_data,
            iv_data,
            structure_data,
            negative_factors,
        )

        # Generate reasoning
        reasoning = cls._generate_reasoning(
            overall_score,
            verdict,
            positive_factors,
            negative_factors,
            atr_data,
            vix_data,
            oi_data,
            iv_data,
            structure_data,
        )

        # Confidence level
        confidence_level = cls._calculate_confidence(
            [atr_score, vix_score, oi_score, iv_score, structure_score],
            len(positive_factors),
            len(negative_factors),
        )

        return {
            "atr_score": atr_score,
            "vix_score": vix_score,
            "oi_score": oi_score,
            "iv_score": iv_score,
            "structure_score": structure_score,
            "overall_score": overall_score,
            "verdict": verdict,
            "risk_level": risk_level,
            "suggested_side": suggested_side,
            "reasoning": reasoning,
            "positive_factors": positive_factors,
            "negative_factors": negative_factors,
            "confidence_level": confidence_level,
        }

    @classmethod
    def _score_atr(cls, atr_data: Dict) -> Tuple[int, Dict]:
        """Score ATR indicator (0-100)"""
        if not atr_data:
            return 50, {"positive": [], "negative": ["ATR data not available"]}

        score = 0
        positive = []
        negative = []

        volatility_state = atr_data.get("volatility_state")
        vs_average = float(atr_data.get("vs_average", 0))
        atr_percentage = float(atr_data.get("atr_percentage", 0))

        # ATR vs Average (40 points)
        if vs_average > 30:
            score += 40
            positive.append(f"ATR {vs_average:.1f}% above average - High volatility")
        elif vs_average > 0:
            score += 30
            positive.append(f"ATR {vs_average:.1f}% above average - Good volatility")
        elif vs_average > -20:
            score += 20
            negative.append(f"ATR slightly below average ({vs_average:.1f}%)")
        else:
            score += 10
            negative.append(
                f"ATR {abs(vs_average):.1f}% below average - Low volatility"
            )

        # Volatility State (40 points)
        if volatility_state == "HIGH" or volatility_state == "EXTREME":
            score += 40
            positive.append(
                f"{volatility_state} volatility - Excellent for option buying"
            )
        elif volatility_state == "NORMAL":
            score += 25
        elif volatility_state == "LOW":
            score += 10
            negative.append("LOW volatility - Poor for option buying")

        # ATR Percentage (20 points)
        if atr_percentage > 2.0:
            score += 20
            positive.append(
                f"ATR {atr_percentage:.2f}% of price - Strong movements expected"
            )
        elif atr_percentage > 1.0:
            score += 15
        else:
            score += 5
            negative.append(
                f"ATR only {atr_percentage:.2f}% of price - Small movements"
            )

        return score, {"positive": positive, "negative": negative}

    @classmethod
    def _score_vix(cls, vix_data: Dict) -> Tuple[int, Dict]:
        """Score VIX indicator (0-100)"""
        if not vix_data:
            return 50, {"positive": [], "negative": ["VIX data not available"]}

        score = 0
        positive = []
        negative = []

        vix_state = vix_data.get("vix_state")
        trend = vix_data.get("trend")
        vix_change_percent = float(vix_data.get("vix_change_percent", 0))
        vix_value = float(vix_data.get("vix_value", 0))

        # VIX Trend (50 points) - MOST IMPORTANT
        if trend == "RISING":
            score += 50
            positive.append(
                f"VIX RISING ({vix_change_percent:+.1f}%) - Great for option buying"
            )
        elif trend == "STABLE":
            score += 30
        elif trend == "FALLING":
            score += 10
            negative.append(f"VIX FALLING ({vix_change_percent:.1f}%) - IV crush risk")

        # VIX State (30 points)
        if vix_state == "HIGH" or vix_state == "EXTREME":
            score += 30
            positive.append(
                f"{vix_state} VIX ({vix_value:.1f}) - High premiums but directional moves"
            )
        elif vix_state == "MEDIUM":
            score += 20
        elif vix_state == "LOW":
            score += 10
            negative.append(f"LOW VIX ({vix_value:.1f}) - Low premiums, small moves")

        # VIX Change (20 points)
        if vix_change_percent > 10:
            score += 20
            positive.append(f"VIX spike +{vix_change_percent:.1f}% - Fear increasing")
        elif vix_change_percent > 5:
            score += 15
        elif vix_change_percent < -10:
            score += 0
            negative.append(f"VIX crash {vix_change_percent:.1f}% - Avoid buying")
        else:
            score += 10

        return score, {"positive": positive, "negative": negative}

    @classmethod
    def _score_oi(cls, oi_data: Dict) -> Tuple[int, Dict]:
        """Score Open Interest indicator (0-100)"""
        if not oi_data:
            return 50, {"positive": [], "negative": ["OI data not available"]}

        score = 0
        positive = []
        negative = []

        pcr_oi = float(oi_data.get("pcr_oi", 1.0))
        sentiment = oi_data.get("sentiment", "NEUTRAL")
        oi_interpretation = oi_data.get("oi_interpretation", "NEUTRAL")

        # PCR Analysis (50 points)
        if pcr_oi > 1.3:
            score += 50
            positive.append(
                f"High PCR {pcr_oi:.3f} - Bullish (more puts = call buying safe)"
            )
        elif pcr_oi > 1.0:
            score += 35
            positive.append(f"PCR {pcr_oi:.3f} - Slightly bullish")
        elif pcr_oi < 0.7:
            score += 50
            positive.append(
                f"Low PCR {pcr_oi:.3f} - Bearish (more calls = put buying safe)"
            )
        elif pcr_oi < 1.0:
            score += 35
            positive.append(f"PCR {pcr_oi:.3f} - Slightly bearish")
        else:
            score += 20
            negative.append(f"Neutral PCR {pcr_oi:.3f} - No clear direction")

        # OI Interpretation (30 points)
        if oi_interpretation == "CALL_SHORT_COVERING":
            score += 30
            positive.append("Call short covering - Bullish signal")
        elif oi_interpretation == "PUT_SHORT_COVERING":
            score += 30
            positive.append("Put short covering - Bearish signal")
        elif oi_interpretation == "CALL_BUILDUP":
            score += 15
            negative.append("Call long buildup - Could be bearish")
        elif oi_interpretation == "PUT_BUILDUP":
            score += 15
            negative.append("Put long buildup - Could be bullish")
        else:
            score += 10

        # Sentiment Alignment (20 points)
        if sentiment in ["BULLISH", "BEARISH"]:
            score += 20
            positive.append(f"{sentiment} sentiment from OI analysis")
        else:
            score += 10
            negative.append("Neutral OI sentiment - No clear direction")

        return score, {"positive": positive, "negative": negative}

    @classmethod
    def _score_iv(cls, iv_data: Dict) -> Tuple[int, Dict]:
        """Score Implied Volatility indicator (0-100)"""
        if not iv_data:
            return 50, {"positive": [], "negative": ["IV data not available"]}

        score = 0
        positive = []
        negative = []

        iv_state = iv_data.get("iv_state")
        iv_trend = iv_data.get("iv_trend")
        iv_crush_detected = iv_data.get("iv_crush_detected", False)
        iv_rank = float(iv_data.get("iv_rank", 50))
        avg_atm_iv = float(iv_data.get("avg_atm_iv", 0))

        # IV Crush (CRITICAL - 40 points)
        if iv_crush_detected:
            score += 0
            negative.append(f"⚠️ IV CRUSH DETECTED - DO NOT BUY OPTIONS")
        else:
            score += 40
            positive.append("No IV crush - Safe to proceed")

        # IV Trend (30 points)
        if iv_trend == "RISING":
            score += 30
            positive.append(f"IV RISING - Good for option buyers")
        elif iv_trend == "STABLE":
            score += 20
        elif iv_trend == "FALLING":
            score += 10
            negative.append("IV FALLING - Premiums decreasing")

        # IV State (20 points)
        if iv_state in ["NORMAL", "HIGH"]:
            score += 20
            positive.append(f"{iv_state} IV ({avg_atm_iv:.1f}%) - Acceptable levels")
        elif iv_state == "EXTREMELY_HIGH":
            score += 10
            negative.append(
                f"EXTREMELY HIGH IV ({avg_atm_iv:.1f}%) - Expensive premiums"
            )
        elif iv_state in ["LOW", "EXTREMELY_LOW"]:
            score += 5
            negative.append(f"{iv_state} IV ({avg_atm_iv:.1f}%) - Poor risk/reward")

        # IV Rank (10 points)
        if 30 < iv_rank < 70:
            score += 10
            positive.append(f"IV Rank {iv_rank:.0f} - Moderate levels")
        else:
            score += 5

        return score, {"positive": positive, "negative": negative}

    @classmethod
    def _score_structure(cls, structure_data: Dict) -> Tuple[int, Dict]:
        """Score Market Structure indicator (0-100)"""
        if not structure_data:
            return 50, {"positive": [], "negative": ["Structure data not available"]}

        score = 0
        positive = []
        negative = []

        structure_type = structure_data.get("structure_type")
        trend_strength = int(structure_data.get("trend_strength", 0))
        breakout_confirmed = structure_data.get("breakout_confirmed", False)
        avoid_trading = structure_data.get("avoid_trading", False)

        # Structure Type (50 points)
        if structure_type == "UPTREND":
            score += 50
            positive.append(f"Clear UPTREND - Call buying safe")
        elif structure_type == "DOWNTREND":
            score += 50
            positive.append(f"Clear DOWNTREND - Put buying safe")
        elif structure_type == "BREAKOUT_UP":
            score += 45
            positive.append("BREAKOUT (Upside) - Call buying opportunity")
        elif structure_type == "BREAKDOWN":
            score += 45
            positive.append("BREAKDOWN (Downside) - Put buying opportunity")
        elif structure_type in ["CONSOLIDATION", "RANGE_BOUND"]:
            score += 10
            negative.append(f"{structure_type} - Avoid option buying")
        else:
            score += 25

        # Trend Strength (30 points)
        if trend_strength > 70:
            score += 30
            positive.append(f"Strong trend (strength: {trend_strength}/100)")
        elif trend_strength > 50:
            score += 20
        elif trend_strength < 30:
            score += 5
            negative.append(f"Weak trend (strength: {trend_strength}/100)")
        else:
            score += 10

        # Breakout (20 points)
        if breakout_confirmed:
            score += 20
            positive.append("Breakout confirmed - Momentum trade")
        else:
            score += 10

        # Avoid Trading Flag
        if avoid_trading:
            score = min(score, 30)  # Cap score at 30
            negative.append("⚠️ RANGE-BOUND - AVOID OPTION BUYING")

        return score, {"positive": positive, "negative": negative}

    @classmethod
    def _determine_verdict(
        cls,
        overall_score: int,
        atr_data: Dict,
        vix_data: Dict,
        oi_data: Dict,
        iv_data: Dict,
        structure_data: Dict,
        negative_factors: List[str],
    ) -> Tuple[str, str, str]:
        """
        Determine final verdict, suggested side, and risk level

        Returns: (verdict, suggested_side, risk_level)
        """

        # Check critical failures first
        if iv_data and iv_data.get("iv_crush_detected"):
            return "UNSAFE_IV_CRUSH", "NONE", "EXTREME"

        if (
            vix_data
            and vix_data.get("trend") == "FALLING"
            and vix_data.get("vix_change_percent", 0) < -10
        ):
            return "UNSAFE_VIX_FALLING", "NONE", "HIGH"

        if (
            atr_data
            and atr_data.get("volatility_state") == "LOW"
            and atr_data.get("vs_average", 0) < -30
        ):
            return "UNSAFE_LOW_ATR", "NONE", "HIGH"

        if structure_data and structure_data.get("avoid_trading"):
            return "UNSAFE_RANGEBOUND", "NONE", "HIGH"

        # Check for contradicting signals
        oi_sentiment = oi_data.get("sentiment") if oi_data else "NEUTRAL"
        structure_type = (
            structure_data.get("structure_type") if structure_data else "NEUTRAL"
        )

        oi_bullish = oi_sentiment == "BULLISH"
        oi_bearish = oi_sentiment == "BEARISH"
        structure_bullish = structure_type in ["UPTREND", "BREAKOUT_UP"]
        structure_bearish = structure_type in ["DOWNTREND", "BREAKDOWN"]

        if (oi_bullish and structure_bearish) or (oi_bearish and structure_bullish):
            return "UNSAFE_OI_CONFLICT", "NONE", "MEDIUM"

        # Low volatility check
        if (
            vix_data
            and vix_data.get("vix_state") == "LOW"
            and atr_data
            and atr_data.get("volatility_state") == "LOW"
        ):
            return "UNSAFE_LOW_VOL", "NONE", "MEDIUM"

        # Determine side and verdict based on score
        if overall_score >= 70:
            # Determine which side
            if oi_bullish or structure_bullish:
                suggested_side = "CALL"
                verdict = "SAFE_CALL"
            elif oi_bearish or structure_bearish:
                suggested_side = "PUT"
                verdict = "SAFE_PUT"
            else:
                suggested_side = "CALL"
                verdict = "SAFE_CALL"

            # Risk level
            if overall_score >= 85:
                risk_level = "LOW"
            else:
                risk_level = "MEDIUM"

        elif overall_score >= 50:
            verdict = "NEUTRAL"
            suggested_side = "NONE"
            risk_level = "MEDIUM"
        else:
            verdict = "UNSAFE_LOW_VOL"
            suggested_side = "NONE"
            risk_level = "HIGH"

        return verdict, suggested_side, risk_level

    @classmethod
    def _generate_reasoning(
        cls,
        overall_score: int,
        verdict: str,
        positive_factors: List[str],
        negative_factors: List[str],
        atr_data: Dict,
        vix_data: Dict,
        oi_data: Dict,
        iv_data: Dict,
        structure_data: Dict,
    ) -> str:
        """Generate human-readable reasoning"""

        reasoning_parts = []

        # Opening statement
        if overall_score >= 70:
            reasoning_parts.append(f"✅ **GOOD SETUP** (Score: {overall_score}/100)")
        elif overall_score >= 50:
            reasoning_parts.append(
                f"⚠️ **MODERATE SETUP** (Score: {overall_score}/100)"
            )
        else:
            reasoning_parts.append(f"❌ **POOR SETUP** (Score: {overall_score}/100)")

        reasoning_parts.append("")

        # Verdict explanation
        verdict_explanations = {
            "SAFE_CALL": "✅ **Option Buying is SAFE - CALL side recommended**",
            "SAFE_PUT": "✅ **Option Buying is SAFE - PUT side recommended**",
            "UNSAFE_RANGEBOUND": "❌ **Market is RANGE-BOUND - Avoid option buying**",
            "UNSAFE_LOW_VOL": "❌ **LOW VOLATILITY - Poor risk/reward for options**",
            "UNSAFE_LOW_ATR": "❌ **LOW ATR - Insufficient price movement expected**",
            "UNSAFE_OI_CONFLICT": "❌ **CONTRADICTING SIGNALS - OI vs Structure mismatch**",
            "UNSAFE_IV_CRUSH": "❌ **IV CRUSH DETECTED - Do NOT buy options**",
            "UNSAFE_VIX_FALLING": "❌ **VIX COLLAPSING - IV crush risk, avoid buying**",
            "NEUTRAL": "⚠️ **NEUTRAL CONDITIONS - Wait for better setup**",
        }

        reasoning_parts.append(verdict_explanations.get(verdict, "Analysis complete"))
        reasoning_parts.append("")

        # Key metrics summary
        reasoning_parts.append("**Key Metrics:**")
        if atr_data:
            reasoning_parts.append(
                f"• ATR: {atr_data.get('atr_14')} ({atr_data.get('volatility_state')}) "
                f"- {atr_data.get('vs_average', 0):+.1f}% vs average"
            )
        if vix_data:
            reasoning_parts.append(
                f"• VIX: {vix_data.get('vix_value')} ({vix_data.get('vix_state')}) "
                f"- {vix_data.get('trend')} ({vix_data.get('vix_change_percent', 0):+.1f}%)"
            )
        if oi_data:
            reasoning_parts.append(
                f"• PCR: {oi_data.get('pcr_oi')} - {oi_data.get('sentiment')} "
                f"({oi_data.get('oi_interpretation', 'NEUTRAL').replace('_', ' ')})"
            )
        if iv_data:
            reasoning_parts.append(
                f"• IV: {iv_data.get('avg_atm_iv')}% ({iv_data.get('iv_state')}) "
                f"- {iv_data.get('iv_trend')}"
            )
        if structure_data:
            reasoning_parts.append(
                f"• Structure: {structure_data.get('structure_type')} "
                f"(Strength: {structure_data.get('trend_strength')}/100)"
            )

        reasoning_parts.append("")

        # Positive factors
        if positive_factors:
            reasoning_parts.append("**✅ Positive Signals:**")
            for factor in positive_factors[:5]:  # Top 5
                reasoning_parts.append(f"• {factor}")
            reasoning_parts.append("")

        # Negative factors
        if negative_factors:
            reasoning_parts.append("**❌ Risk Factors:**")
            for factor in negative_factors[:5]:  # Top 5
                reasoning_parts.append(f"• {factor}")
            reasoning_parts.append("")

        # Action recommendation
        if overall_score >= 70:
            reasoning_parts.append(
                "**💡 Recommendation:** Proceed with option buying with proper stop-loss."
            )
        elif overall_score >= 50:
            reasoning_parts.append(
                "**💡 Recommendation:** Wait for better confirmation before entering."
            )
        else:
            reasoning_parts.append(
                "**💡 Recommendation:** Avoid option buying. Consider other strategies."
            )

        return "\n".join(reasoning_parts)

    @classmethod
    def _calculate_confidence(
        cls, individual_scores: List[int], positive_count: int, negative_count: int
    ) -> int:
        """Calculate confidence level based on score consistency"""

        # Check score variance
        score_std = np.std(individual_scores) if len(individual_scores) > 1 else 0
        avg_score = np.mean(individual_scores)

        # Low variance = high confidence
        if score_std < 10:
            confidence = 90
        elif score_std < 20:
            confidence = 75
        elif score_std < 30:
            confidence = 60
        else:
            confidence = 50

        # Adjust based on factor balance
        if positive_count > negative_count * 2:
            confidence += 5
        elif negative_count > positive_count * 2:
            confidence += 5

        # Adjust based on absolute score
        if avg_score > 80 or avg_score < 20:
            confidence += 5

        return min(confidence, 100)


# Import numpy for calculations
import numpy as np
