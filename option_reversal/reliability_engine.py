# option_reversal/reliability_engine.py
"""
Prediction Reliability Index (PRI) - Smart Scoring Engine

Calculates a composite reliability score (0-100) for each trading signal based on:
- Historical Success Rate (40% weight)
- Confidence Score (40% weight)
- Drawdown Risk Factor (20% weight)

Formula:
PRI = (Historical Success × 0.4) + (Confidence × 0.4) + ((1 − Drawdown Risk) × 100 × 0.2)

Example:
- Historical Success: 72%
- Confidence: 80%
- Drawdown Risk: 15% (so 1 - 0.15 = 0.85)
- PRI = (72 × 0.4) + (80 × 0.4) + (0.85 × 100 × 0.2)
- PRI = 28.8 + 32 + 17 = 77.8
"""

from decimal import Decimal
from typing import Optional, Dict
import math

from .models import OptionReversal
from django.db.models import Avg, Count, Q

# Weights for PRI calculation
WEIGHT_HISTORICAL = 0.4
WEIGHT_CONFIDENCE = 0.4
WEIGHT_DRAWDOWN = 0.2


def compute_reliability(signal: OptionReversal) -> Decimal:
    """
    Calculate Prediction Reliability Index (PRI) for a given signal.

    Args:
        signal: OptionReversal instance

    Returns:
        PRI score (0-100)
    """
    # 1. Base confidence score (0-100)
    confidence = float(signal.confidence_score or 50)

    # 2. Historical success rate
    # First try to use predicted_success_rate if available
    if signal.predicted_success_rate:
        hist_success = float(signal.predicted_success_rate)
    else:
        # Calculate from similar signals
        hist_success = calculate_historical_success(signal)

    # 3. Drawdown risk factor (0-1, where 1 is lowest risk)
    # Drawdown is percentage loss, so we invert it
    drawdown_pct = float(signal.drawdown_pct or 0)
    drawdown_risk = 1 - (min(drawdown_pct, 100) / 100)  # Cap at 100%
    drawdown_risk = max(0, min(drawdown_risk, 1))  # Clamp to 0-1

    # 4. Weighted composite calculation
    pri = (
        (hist_success * WEIGHT_HISTORICAL)
        + (confidence * WEIGHT_CONFIDENCE)
        + (drawdown_risk * 100 * WEIGHT_DRAWDOWN)
    )

    # Round and ensure valid range
    pri = round(pri, 2)

    # Handle NaN or invalid values
    if math.isnan(pri) or pri < 0:
        pri = 0
    elif pri > 100:
        pri = 100

    return Decimal(str(pri))


def calculate_historical_success(signal: OptionReversal) -> float:
    """
    Calculate historical success rate for similar signals

    Args:
        signal: OptionReversal instance

    Returns:
        Historical success percentage (0-100)
    """
    # Define similarity criteria
    confidence_range = 10  # +/- 10%

    if signal.confidence_score:
        min_conf = max(0, signal.confidence_score - confidence_range)
        max_conf = min(100, signal.confidence_score + confidence_range)
    else:
        min_conf = 40
        max_conf = 100

    # Find similar signals with backtest results
    similar_signals = OptionReversal.objects.filter(
        index=signal.index,
        momentum_bias=signal.momentum_bias,
        backtest_status="COMPLETED",
        confidence_score__gte=min_conf,
        confidence_score__lte=max_conf,
    ).exclude(id=signal.id)

    # Calculate success rate
    total = similar_signals.count()
    if total < 3:  # Not enough data
        return 50.0  # Default to neutral

    passed = similar_signals.filter(result="PASS").count()
    success_rate = (passed / total) * 100

    return success_rate


def compute_reliability_with_details(signal: OptionReversal) -> Dict:
    """
    Calculate PRI with detailed breakdown of components

    Args:
        signal: OptionReversal instance

    Returns:
        Dict with PRI and component scores
    """
    confidence = float(signal.confidence_score or 50)

    if signal.predicted_success_rate:
        hist_success = float(signal.predicted_success_rate)
    else:
        hist_success = calculate_historical_success(signal)

    drawdown_pct = float(signal.drawdown_pct or 0)
    drawdown_risk = 1 - (min(drawdown_pct, 100) / 100)
    drawdown_risk = max(0, min(drawdown_risk, 1))

    # Calculate component contributions
    conf_contribution = confidence * WEIGHT_CONFIDENCE
    hist_contribution = hist_success * WEIGHT_HISTORICAL
    drawdown_contribution = drawdown_risk * 100 * WEIGHT_DRAWDOWN

    # Total PRI
    pri = conf_contribution + hist_contribution + drawdown_contribution
    pri = round(min(max(pri, 0), 100), 2)

    return {
        "pri": Decimal(str(pri)),
        "confidence_score": confidence,
        "confidence_contribution": round(conf_contribution, 2),
        "historical_success": round(hist_success, 2),
        "historical_contribution": round(hist_contribution, 2),
        "drawdown_risk_factor": round(drawdown_risk, 2),
        "drawdown_contribution": round(drawdown_contribution, 2),
        "components": {
            "confidence": f"{round(conf_contribution, 1)} ({int(WEIGHT_CONFIDENCE*100)}%)",
            "historical": f"{round(hist_contribution, 1)} ({int(WEIGHT_HISTORICAL*100)}%)",
            "drawdown": f"{round(drawdown_contribution, 1)} ({int(WEIGHT_DRAWDOWN*100)}%)",
        },
    }


def update_reliability_all(index: Optional[str] = None, force: bool = False) -> int:
    """
    Recalculate PRI for all signals (or filtered by index)

    Args:
        index: Optional index filter (NIFTY, SENSEX)
        force: If True, update all signals. If False, only update those with backtest data

    Returns:
        Number of signals updated
    """
    # Build query
    query = OptionReversal.objects.all()

    if index:
        query = query.filter(index=index)

    # Filter by backtest status unless forced
    if not force:
        query = query.filter(backtest_status="COMPLETED")

    # Update each signal
    updated_count = 0
    for signal in query:
        try:
            pri = compute_reliability(signal)
            signal.prediction_reliability = pri
            signal.save(update_fields=["prediction_reliability"])
            updated_count += 1
        except Exception as e:
            print(f"Error updating PRI for signal {signal.id}: {e}")
            continue

    return updated_count


def get_reliability_summary(index: Optional[str] = None, days: int = 30) -> Dict:
    """
    Get summary statistics for reliability scores

    Args:
        index: Optional index filter
        days: Number of days to look back

    Returns:
        Dict with summary statistics
    """
    from datetime import date, timedelta

    # Build query
    query = OptionReversal.objects.filter(prediction_reliability__isnull=False)

    if index:
        query = query.filter(index=index)

    # Filter by date
    cutoff_date = date.today() - timedelta(days=days)
    query = query.filter(reversal_date__gte=cutoff_date)

    # Calculate statistics
    total_signals = query.count()

    if total_signals == 0:
        return {
            "total_signals": 0,
            "avg_reliability": 0,
            "median_reliability": 0,
            "best_signal": None,
            "worst_signal": None,
        }

    # Average PRI
    avg_pri = (
        query.aggregate(Avg("prediction_reliability"))["prediction_reliability__avg"]
        or 0
    )

    # Median (approximate using order by)
    median_idx = total_signals // 2
    median_signal = query.order_by("prediction_reliability")[
        median_idx : median_idx + 1
    ].first()
    median_pri = float(median_signal.prediction_reliability) if median_signal else 0

    # Best and worst
    best_signal = query.order_by("-prediction_reliability").first()
    worst_signal = query.order_by("prediction_reliability").first()

    # By signal type
    ce_signals = query.filter(momentum_bias="BUY_CE")
    pe_signals = query.filter(momentum_bias="BUY_PE")

    ce_avg = (
        ce_signals.aggregate(Avg("prediction_reliability"))[
            "prediction_reliability__avg"
        ]
        or 0
    )
    pe_avg = (
        pe_signals.aggregate(Avg("prediction_reliability"))[
            "prediction_reliability__avg"
        ]
        or 0
    )

    # Reliability distribution
    excellent = query.filter(prediction_reliability__gte=80).count()
    good = query.filter(
        prediction_reliability__gte=60, prediction_reliability__lt=80
    ).count()
    fair = query.filter(
        prediction_reliability__gte=40, prediction_reliability__lt=60
    ).count()
    poor = query.filter(prediction_reliability__lt=40).count()

    return {
        "total_signals": total_signals,
        "avg_reliability": round(float(avg_pri), 2),
        "median_reliability": round(median_pri, 2),
        "best_signal": (
            {
                "index": best_signal.index,
                "type": best_signal.momentum_bias,
                "strike": best_signal.otm_strike or best_signal.atm_strike,
                "date": best_signal.reversal_date.isoformat(),
                "pri": round(float(best_signal.prediction_reliability), 2),
            }
            if best_signal
            else None
        ),
        "worst_signal": (
            {
                "index": worst_signal.index,
                "type": worst_signal.momentum_bias,
                "pri": round(float(worst_signal.prediction_reliability), 2),
            }
            if worst_signal
            else None
        ),
        "by_signal_type": {
            "buy_ce": {"count": ce_signals.count(), "avg_pri": round(float(ce_avg), 2)},
            "buy_pe": {"count": pe_signals.count(), "avg_pri": round(float(pe_avg), 2)},
            "best_performing": "BUY_CE" if ce_avg > pe_avg else "BUY_PE",
        },
        "distribution": {
            "excellent": excellent,  # 80+
            "good": good,  # 60-80
            "fair": fair,  # 40-60
            "poor": poor,  # <40
        },
        "quality_percentage": {
            "excellent": round(
                (excellent / total_signals * 100) if total_signals > 0 else 0, 1
            ),
            "good": round((good / total_signals * 100) if total_signals > 0 else 0, 1),
            "fair": round((fair / total_signals * 100) if total_signals > 0 else 0, 1),
            "poor": round((poor / total_signals * 100) if total_signals > 0 else 0, 1),
        },
    }


def get_reliability_grade(pri: float) -> str:
    """
    Convert PRI score to letter grade

    Args:
        pri: Prediction Reliability Index (0-100)

    Returns:
        Letter grade (A+, A, B, C, D, F)
    """
    if pri >= 90:
        return "A+"
    elif pri >= 80:
        return "A"
    elif pri >= 70:
        return "B+"
    elif pri >= 60:
        return "B"
    elif pri >= 50:
        return "C"
    elif pri >= 40:
        return "D"
    else:
        return "F"


def get_reliability_color(pri: float) -> str:
    """
    Get color code for PRI visualization

    Args:
        pri: Prediction Reliability Index (0-100)

    Returns:
        Color name (green, yellow, orange, red)
    """
    if pri >= 75:
        return "green"
    elif pri >= 60:
        return "yellow"
    elif pri >= 40:
        return "orange"
    else:
        return "red"


def get_reliability_emoji(pri: float) -> str:
    """
    Get emoji for PRI score

    Args:
        pri: Prediction Reliability Index (0-100)

    Returns:
        Emoji string
    """
    if pri >= 80:
        return "🌟"  # Excellent
    elif pri >= 70:
        return "✅"  # Very Good
    elif pri >= 60:
        return "👍"  # Good
    elif pri >= 50:
        return "🤔"  # Fair
    elif pri >= 40:
        return "⚠️"  # Caution
    else:
        return "❌"  # Poor
