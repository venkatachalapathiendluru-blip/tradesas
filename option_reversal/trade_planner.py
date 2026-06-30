"""
Advanced Trade Planning System for Option Buyers
Includes market trap detection, historical analysis, and future predictions
"""

from decimal import Decimal
from datetime import date, timedelta
import statistics

# ===========================================================================
# 1. MARKET TRAP DETECTOR
# ===========================================================================


def detect_market_trap(reversal, recent_reversals, market_records):
    """
    Detect if the current signal might be a market trap

    Returns:
        dict with trap_detected, trap_type, confidence_adjustment, and warnings
    """
    traps = []
    warnings = []
    confidence_adjustment = 0

    # Trap 1: Frequent reversals (whipsaw)
    if recent_reversals and len(recent_reversals) >= 3:
        recent_dates = [r.reversal_date for r in recent_reversals[:3]]
        if all(
            (recent_dates[i] - recent_dates[i + 1]).days <= 3
            for i in range(len(recent_dates) - 1)
        ):
            traps.append("WHIPSAW")
            warnings.append("⚠️ Multiple reversals in 3 days - possible whipsaw market")
            confidence_adjustment -= 20

    # Trap 2: Low volume reversal
    if reversal.new_streak_days < 2:
        traps.append("WEAK_REVERSAL")
        warnings.append("⚠️ Reversal only 1 day old - wait for confirmation")
        confidence_adjustment -= 15

    # Trap 3: Opposite to major trend
    if len(recent_reversals) >= 5:
        bullish_count = sum(1 for r in recent_reversals[:5] if r.to_trend == "Bullish")
        if reversal.to_trend == "Bullish" and bullish_count < 2:
            traps.append("COUNTER_TREND")
            warnings.append("⚠️ Bullish signal against bearish trend - higher risk")
            confidence_adjustment -= 10
        elif reversal.to_trend == "Bearish" and bullish_count > 3:
            traps.append("COUNTER_TREND")
            warnings.append("⚠️ Bearish signal against bullish trend - higher risk")
            confidence_adjustment -= 10

    # Trap 4: Near expiry (theta trap)
    if reversal.days_to_expiry and reversal.days_to_expiry < 3:
        traps.append("THETA_TRAP")
        warnings.append(
            "🚫 Only {reversal.days_to_expiry} days to expiry - high theta decay!"
        )
        confidence_adjustment -= 25

    # Trap 5: High IV (expensive options)
    if reversal.iv_percentile and reversal.iv_percentile > 80:
        traps.append("HIGH_IV")
        warnings.append("⚠️ IV very high - options expensive, may crash after event")
        confidence_adjustment -= 10

    # Trap 6: Small price change
    if reversal.new_change and abs(float(reversal.new_change)) < 100:
        traps.append("WEAK_MOVE")
        warnings.append("⚠️ Small price change - weak momentum")
        confidence_adjustment -= 15

    # Recommendations
    recommendations = []
    if not traps:
        recommendations.append("✅ No major traps detected - signal looks clean")
    else:
        if "WHIPSAW" in traps:
            recommendations.append("💡 Skip this trade - wait for market stability")
        if "THETA_TRAP" in traps:
            recommendations.append("💡 Avoid weekly options - use monthly expiry")
        if "HIGH_IV" in traps:
            recommendations.append(
                "💡 Wait for IV to cool down or reduce position size"
            )
        if "WEAK_MOVE" in traps:
            recommendations.append("💡 Wait for stronger price confirmation")

    return {
        "trap_detected": len(traps) > 0,
        "trap_types": traps,
        "warnings": warnings,
        "recommendations": recommendations,
        "confidence_adjustment": confidence_adjustment,
        "risk_level": (
            "HIGH" if len(traps) >= 3 else "MEDIUM" if len(traps) >= 1 else "LOW"
        ),
    }


# ===========================================================================
# 2. HISTORICAL ANALYSIS
# ===========================================================================


def analyze_historical_performance(reversal, all_trades, similar_reversals):
    """
    Analyze past performance of similar signals

    Returns:
        dict with win_rate, avg_return, best_strike_history, avg_days_to_target
    """
    # Filter similar reversals (same index, same trend direction)
    similar = [
        r
        for r in similar_reversals
        if r.index == reversal.index
        and r.to_trend == reversal.to_trend
        and r.id != reversal.id
    ]

    if not similar:
        return {
            "historical_win_rate": None,
            "avg_return": None,
            "sample_size": 0,
            "best_performing_strike": "OTM",  # Default
            "avg_days_to_target": None,
            "historical_note": "No historical data available for this pattern",
        }

    # Get trades for similar reversals
    related_trades = [
        t
        for r in similar
        for t in r.trades.filter(
            status__in=[
                "CLOSED",
                "TARGET_1_HIT",
                "TARGET_2_HIT",
                "TARGET_3_HIT",
                "STOPPED_OUT",
            ]
        )
    ]

    if not related_trades:
        return {
            "historical_win_rate": None,
            "avg_return": None,
            "sample_size": len(similar),
            "best_performing_strike": "OTM",
            "avg_days_to_target": None,
            "historical_note": f"Found {len(similar)} similar signals but no completed trades",
        }

    # Calculate statistics
    wins = [t for t in related_trades if t.profit_loss and t.profit_loss > 0]
    win_rate = (len(wins) / len(related_trades) * 100) if related_trades else 0

    returns = [
        float(t.profit_loss_percent) for t in related_trades if t.profit_loss_percent
    ]
    avg_return = statistics.mean(returns) if returns else 0

    # Strike analysis (simplified - would need actual strike data)
    best_strike = "OTM"  # Typically OTM performs best for buyers

    # Days to target
    days_list = []
    for t in wins:
        if t.exit_date and t.entry_date:
            days_list.append((t.exit_date - t.entry_date).days)
    avg_days = statistics.mean(days_list) if days_list else None

    return {
        "historical_win_rate": round(win_rate, 1),
        "avg_return": round(avg_return, 1),
        "sample_size": len(related_trades),
        "best_performing_strike": best_strike,
        "avg_days_to_target": round(avg_days) if avg_days else None,
        "total_wins": len(wins),
        "total_losses": len(related_trades) - len(wins),
        "historical_note": f"Based on {len(related_trades)} similar trades ({len(similar)} signals)",
    }


# ===========================================================================
# 3. FUTURE EXPECTATION PREDICTOR
# ===========================================================================


def predict_future_expectation(reversal, historical_analysis, pivot_levels):
    """
    Predict what to expect in next 1-5 days

    Returns:
        dict with predictions, probability, target_dates, key_levels
    """
    predictions = []

    # Base prediction on trend
    if reversal.to_trend == "Bullish":
        predictions.append(
            {
                "day": "Day 1-2",
                "expectation": "Initial momentum - Look for spot to break R1",
                "spot_target": pivot_levels.get("R1") if pivot_levels else None,
                "option_behavior": "Premium should increase 20-40%",
                "action": "Hold and watch",
                "probability": "70%",
            }
        )

        predictions.append(
            {
                "day": "Day 3-4",
                "expectation": "Consolidation or continued rally to R2",
                "spot_target": pivot_levels.get("R2") if pivot_levels else None,
                "option_behavior": "Target 1 (50% profit) likely to hit",
                "action": "Book 30-40% of position at T1",
                "probability": "60%",
            }
        )

        predictions.append(
            {
                "day": "Day 5+",
                "expectation": "Either strong rally to R3 or reversal",
                "spot_target": pivot_levels.get("R3") if pivot_levels else None,
                "option_behavior": "Target 2 (100%) possible if momentum continues",
                "action": "Trail stop loss, book remaining at T2",
                "probability": "40%",
            }
        )
    else:  # Bearish
        predictions.append(
            {
                "day": "Day 1-2",
                "expectation": "Initial selling - Look for spot to break S1",
                "spot_target": pivot_levels.get("S1") if pivot_levels else None,
                "option_behavior": "Premium should increase 20-40%",
                "action": "Hold and watch",
                "probability": "70%",
            }
        )

        predictions.append(
            {
                "day": "Day 3-4",
                "expectation": "Consolidation or continued fall to S2",
                "spot_target": pivot_levels.get("S2") if pivot_levels else None,
                "option_behavior": "Target 1 (50% profit) likely to hit",
                "action": "Book 30-40% of position at T1",
                "probability": "60%",
            }
        )

        predictions.append(
            {
                "day": "Day 5+",
                "expectation": "Either sharp fall to S3 or bounce",
                "spot_target": pivot_levels.get("S3") if pivot_levels else None,
                "option_behavior": "Target 2 (100%) possible if selling continues",
                "action": "Trail stop loss, book remaining at T2",
                "probability": "40%",
            }
        )

    # Adjust based on historical performance
    if historical_analysis.get("historical_win_rate"):
        if historical_analysis["historical_win_rate"] > 70:
            for p in predictions:
                p["note"] = (
                    f"✅ Historical win rate is {historical_analysis['historical_win_rate']}% - Good odds"
                )
        elif historical_analysis["historical_win_rate"] < 40:
            for p in predictions:
                p["note"] = (
                    f"⚠️ Historical win rate only {historical_analysis['historical_win_rate']}% - Be cautious"
                )

    return {
        "predictions": predictions,
        "overall_outlook": (
            f"{reversal.to_trend.upper()} momentum expected"
            if reversal.confidence_score >= 70
            else f"Weak {reversal.to_trend} - be cautious"
        ),
        "best_case": (
            f"Target 2 hit in {historical_analysis.get('avg_days_to_target', 5)} days"
            if historical_analysis.get("avg_days_to_target")
            else "Target 2 hit in 3-5 days"
        ),
        "worst_case": "Stop loss hit if reversal fails",
        "most_likely": "Target 1 hit in 2-3 days, book partial profit",
    }


# ===========================================================================
# 4. COMPREHENSIVE TRADE PLAN GENERATOR
# ===========================================================================


def generate_trade_plan(
    reversal, capital, lot_size, historical_analysis, trap_analysis, future_prediction
):
    """
    Generate complete actionable trade plan

    Returns:
        dict with complete trade plan including what to do, what not to do, entry, exit, capital allocation
    """
    # Adjust confidence based on trap detection
    adjusted_confidence = (reversal.confidence_score or 50) + trap_analysis[
        "confidence_adjustment"
    ]
    adjusted_confidence = max(0, min(100, adjusted_confidence))

    # Determine if trade is worth taking
    trade_recommendation = (
        "TAKE"
        if adjusted_confidence >= 60 and trap_analysis["risk_level"] != "HIGH"
        else "SKIP"
    )

    # Position sizing based on confidence and capital
    if adjusted_confidence >= 80:
        position_size_pct = 15  # 15% of capital for high confidence
    elif adjusted_confidence >= 60:
        position_size_pct = 10  # 10% for moderate
    else:
        position_size_pct = 5  # 5% for low confidence

    position_capital = capital * position_size_pct / 100

    # Calculate lots
    if reversal.entry_price_max:
        avg_entry = (
            float(reversal.entry_price_min) + float(reversal.entry_price_max)
        ) / 2
        cost_per_lot = avg_entry * lot_size
        recommended_lots = (
            int(position_capital / cost_per_lot) if cost_per_lot > 0 else 1
        )
        recommended_lots = max(1, min(recommended_lots, 5))  # Between 1-5 lots
    else:
        recommended_lots = 1

    # What to do
    dos = []
    if trade_recommendation == "TAKE":
        dos.append(
            f"✅ Enter at {reversal.otm_strike} {reversal.option_signal} between ₹{reversal.entry_price_min}-{reversal.entry_price_max}"
        )
        dos.append(
            f"✅ Buy {recommended_lots} lot(s) = {recommended_lots * lot_size} quantity"
        )
        dos.append(f"✅ Set stop loss at ₹{reversal.stop_loss} (place immediately)")
        dos.append(
            f"✅ Set Target 1 at ₹{reversal.target_1} - Book {position_size_pct*2}% profit"
        )
        dos.append(
            f"✅ Set Target 2 at ₹{reversal.target_2} - Book {position_size_pct*3}% profit"
        )
        dos.append("✅ Trail stop loss to cost when T1 is hit")
        dos.append("✅ Monitor daily - this is not a 'buy and forget' trade")

        if reversal.theta and abs(float(reversal.theta)) > 20:
            dos.append("✅ Check premium daily - theta decay is high")
    else:
        dos.append("🚫 SKIP THIS TRADE - Risk is too high")
        dos.append("✅ Wait for better opportunity with higher confidence")
        dos.append(
            "✅ Monitor for confirmation - may enter later if conditions improve"
        )

    # What NOT to do
    donts = []
    if trap_analysis["risk_level"] == "HIGH":
        donts.append("🚫 DO NOT trade - too many warning signs")

    donts.append(f"🚫 DO NOT enter above ₹{reversal.entry_price_max} - you'll overpay")
    donts.append("🚫 DO NOT trade without stop loss - this is mandatory")
    donts.append(
        f"🚫 DO NOT hold beyond {reversal.recommended_expiry} - exit before expiry"
    )

    if reversal.theta_warning:
        donts.append("🚫 DO NOT hold overnight if in profit - theta will eat premium")

    donts.append("🚫 DO NOT average down if trade goes against you")
    donts.append("🚫 DO NOT remove stop loss hoping for recovery")
    donts.append(
        f"🚫 DO NOT trade more than {recommended_lots} lots - stick to risk management"
    )

    # Entry conditions
    entry_conditions = []
    if reversal.to_trend == "Bullish":
        if reversal.resistance_1:
            entry_conditions.append(f"✅ Spot should be above Pivot")
            entry_conditions.append(
                f"✅ Ideally wait for spot to cross R1 ({reversal.resistance_1})"
            )
        else:
            entry_conditions.append(f"✅ Wait for bullish momentum confirmation")
    else:
        if reversal.support_1:
            entry_conditions.append(f"✅ Spot should be below Pivot")
            entry_conditions.append(
                f"✅ Ideally wait for spot to break S1 ({reversal.support_1})"
            )
        else:
            entry_conditions.append(f"✅ Wait for bearish momentum confirmation")

    entry_conditions.append(
        f"✅ Option premium should be within ₹{reversal.entry_price_min}-{reversal.entry_price_max}"
    )
    entry_conditions.append("✅ Avoid entry in first 15 min and last 15 min of market")

    # Exit strategy
    exit_strategy = {
        "target_1": {
            "price": f"₹{reversal.target_1}",
            "action": "Book 30-40% of position",
            "move_sl": "Trail stop to cost (break-even)",
        },
        "target_2": {
            "price": f"₹{reversal.target_2}",
            "action": "Book 50-60% of remaining position",
            "move_sl": f"Trail stop to ₹{float(reversal.target_1) * 0.9:.0f}",
        },
        "target_3": {
            "price": f"₹{reversal.target_3}",
            "action": "Book all remaining position",
            "note": "Rarely hits - don't wait for it",
        },
        "stop_loss": {
            "price": f"₹{reversal.stop_loss}",
            "action": "Exit immediately - no questions asked",
            "note": "This is mandatory - protect your capital",
        },
    }

    # Capital allocation
    total_investment = (
        recommended_lots
        * lot_size
        * (float(reversal.entry_price_max) if reversal.entry_price_max else 100)
    )
    max_loss = (
        recommended_lots
        * lot_size
        * (float(reversal.entry_price_max) - float(reversal.stop_loss))
        if reversal.entry_price_max and reversal.stop_loss
        else 0
    )
    max_profit_t2 = (
        recommended_lots
        * lot_size
        * (float(reversal.target_2) - float(reversal.entry_price_max))
        if reversal.entry_price_max and reversal.target_2
        else 0
    )

    capital_allocation = {
        "total_capital": capital,
        "allocated_capital": round(position_capital, 0),
        "allocation_pct": position_size_pct,
        "lots": recommended_lots,
        "quantity": recommended_lots * lot_size,
        "total_investment": round(total_investment, 0),
        "max_loss_amount": round(max_loss, 0),
        "max_loss_pct": round((max_loss / capital * 100), 2) if capital > 0 else 0,
        "potential_profit_t2": round(max_profit_t2, 0),
        "potential_profit_pct": (
            round((max_profit_t2 / capital * 100), 2) if capital > 0 else 0
        ),
        "risk_reward_ratio": (
            f"1:{reversal.risk_reward_ratio}" if reversal.risk_reward_ratio else "1:2"
        ),
    }

    # Overall verdict
    if trade_recommendation == "TAKE":
        verdict = f"🟢 TRADE THIS SIGNAL (Confidence: {adjusted_confidence}%)"
        verdict_detail = f"This is a {trap_analysis['risk_level'].lower()} risk trade with {adjusted_confidence}% confidence. "

        if historical_analysis.get("historical_win_rate"):
            verdict_detail += (
                f"Historical win rate: {historical_analysis['historical_win_rate']}%. "
            )

        verdict_detail += f"Risk ₹{capital_allocation['max_loss_amount']:.0f} to make ₹{capital_allocation['potential_profit_t2']:.0f}."
    else:
        verdict = f"🔴 SKIP THIS TRADE (Confidence: {adjusted_confidence}%)"
        verdict_detail = (
            f"This is a {trap_analysis['risk_level'].lower()} risk trade. "
            + ". ".join(trap_analysis["recommendations"])
        )

    return {
        "recommendation": trade_recommendation,
        "verdict": verdict,
        "verdict_detail": verdict_detail,
        "adjusted_confidence": adjusted_confidence,
        "risk_level": trap_analysis["risk_level"],
        "dos": dos,
        "donts": donts,
        "entry_conditions": entry_conditions,
        "exit_strategy": exit_strategy,
        "capital_allocation": capital_allocation,
        "warnings": trap_analysis["warnings"],
        "traps_detected": trap_analysis["trap_types"],
        "timeline": future_prediction["predictions"],
        "outlook": future_prediction["overall_outlook"],
        "best_case": future_prediction["best_case"],
        "worst_case": future_prediction["worst_case"],
        "most_likely": future_prediction["most_likely"],
    }


# ===========================================================================
# 5. LOT SIZE CALCULATOR WITH CAPITAL
# ===========================================================================


def calculate_lots_for_capital(capital, entry_premium, lot_size, max_lots=5):
    """
    Calculate how many lots to buy based on capital

    Args:
        capital: Available capital
        entry_premium: Entry price per option
        lot_size: Lot size for the index
        max_lots: Maximum lots allowed (default 5)

    Returns:
        dict with recommended lots and allocation
    """
    # Conservative approach: use 10% of capital per trade
    allocated_capital = capital * 0.10

    # Cost per lot
    cost_per_lot = entry_premium * lot_size

    # Calculate lots
    if cost_per_lot > 0:
        lots = int(allocated_capital / cost_per_lot)
    else:
        lots = 1

    # Ensure between 1 and max_lots
    lots = max(1, min(lots, max_lots))

    # Calculate actual investment
    total_investment = lots * cost_per_lot

    return {
        "recommended_lots": lots,
        "quantity": lots * lot_size,
        "cost_per_lot": round(cost_per_lot, 0),
        "total_investment": round(total_investment, 0),
        "allocated_capital": round(allocated_capital, 0),
        "remaining_capital": round(capital - total_investment, 0),
        "capital_utilization_pct": round((total_investment / capital * 100), 2),
    }


# Helper function to get pivot levels as dict
def get_pivot_levels_dict(pivot_daily):
    """Convert pivot object to dictionary"""
    if not pivot_daily:
        return {}

    return {
        "P": pivot_daily.get("P"),
        "R1": pivot_daily.get("R1"),
        "R2": pivot_daily.get("R2"),
        "R3": pivot_daily.get("R3"),
        "S1": pivot_daily.get("S1"),
        "S2": pivot_daily.get("S2"),
        "S3": pivot_daily.get("S3"),
    }
