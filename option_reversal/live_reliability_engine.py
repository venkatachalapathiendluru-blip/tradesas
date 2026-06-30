# option_reversal/live_reliability_engine.py
"""
Live Adaptive Reliability Engine

Dynamically recalculates PRI based on:
- Real-time option premiums (LTP)
- Implied Volatility changes
- Spot price movements
- Drawdown progression

This engine "breathes" with the market, adjusting reliability scores
as conditions change throughout the trading day.
"""

from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timedelta, date
import math

from django.db.models import Avg
from django.utils import timezone

from .models import OptionReversal, ReliabilityHistory
from marketdata.models import OptionChain, MarketRecord

# Weight configuration for adaptive PRI
# Adjusted from base PRI to emphasize market conditions
LIVE_WEIGHT_HISTORICAL = 0.35  # Slightly reduced (was 0.40)
LIVE_WEIGHT_CONFIDENCE = 0.35  # Slightly reduced (was 0.40)
LIVE_WEIGHT_DRAWDOWN = 0.30  # Increased (was 0.20) - more reactive to risk


def get_live_option_data(signal: OptionReversal) -> Optional[Dict]:
    """
    Fetch live option data for a signal

    Priority:
    1. Real OptionChain data if available
    2. Theoretical calculation from spot price
    3. None if no data available

    Returns dict with: ltp, iv, spot_price, or None
    """

    # Try to get real option chain data
    strike = signal.otm_strike or signal.atm_strike
    if not strike:
        return None

    # Determine option type
    option_type = "CE" if signal.momentum_bias == "BUY_CE" else "PE"

    # Get latest option chain entry
    option_chain = (
        OptionChain.objects.filter(index=signal.index, strike_price=strike)
        .order_by("-timestamp")
        .first()
    )

    if option_chain:
        # Use real data
        if option_type == "CE":
            ltp = option_chain.call_ltp
            iv = option_chain.call_iv
            oi = option_chain.call_oi
        else:
            ltp = option_chain.put_ltp
            iv = option_chain.put_iv
            oi = option_chain.put_oi

        # Get spot price from latest market record
        latest_market = (
            MarketRecord.objects.filter(index=signal.index, interval="1d")
            .order_by("-date")
            .first()
        )

        spot_price = float(latest_market.close) if latest_market else None

        return {
            "ltp": float(ltp) if ltp else None,
            "iv": float(iv) if iv else None,
            "spot_price": spot_price,
            "oi": float(oi) if oi else None,
            "source": "LIVE",
        }

    # Fallback: Calculate theoretical premium
    latest_market = (
        MarketRecord.objects.filter(index=signal.index, interval="1d")
        .order_by("-date")
        .first()
    )

    if not latest_market:
        return None

    spot = float(latest_market.close)

    # Simple theoretical premium calculation
    # For CE: intrinsic value + time value
    if option_type == "CE":
        intrinsic = max(0, spot - strike)
        # Time value diminishes as we approach expiry
        time_value = strike * 0.02  # Rough estimate
        ltp = intrinsic + time_value
    else:  # PE
        intrinsic = max(0, strike - spot)
        time_value = strike * 0.02
        ltp = intrinsic + time_value

    return {
        "ltp": round(ltp, 2),
        "iv": 20.0,  # Default IV assumption
        "spot_price": spot,
        "oi": None,
        "source": "THEORETICAL",
    }


def calculate_adaptive_confidence(
    base_confidence: float, iv: Optional[float], spot_volatility: float = 0
) -> float:
    """
    Adjust confidence score based on market volatility

    Args:
        base_confidence: Original confidence score (0-100)
        iv: Implied Volatility percentage
        spot_volatility: Recent spot price volatility

    Returns:
        Adjusted confidence (0-100)
    """

    adj_confidence = base_confidence

    # IV adjustment: High IV = more uncertainty = lower confidence
    if iv:
        # IV above 30 starts reducing confidence
        if iv > 30:
            iv_penalty = min((iv - 30) / 100, 0.20)  # Max 20% reduction
            adj_confidence *= 1 - iv_penalty

        # Very low IV (<10) also questionable
        if iv < 10:
            adj_confidence *= 0.95

    # Spot volatility adjustment
    if spot_volatility > 2:  # More than 2% daily moves
        vol_penalty = min(spot_volatility / 100, 0.15)  # Max 15% reduction
        adj_confidence *= 1 - vol_penalty

    return round(max(0, min(adj_confidence, 100)), 2)


def calculate_live_drawdown(
    entry_price: float, current_ltp: float, signal_type: str
) -> Tuple[float, float]:
    """
    Calculate current drawdown and distance from entry

    Args:
        entry_price: Original entry price
        current_ltp: Current Last Traded Price
        signal_type: BUY_CE or BUY_PE

    Returns:
        (drawdown_pct, distance_from_entry_pct)
    """

    if entry_price <= 0:
        return (0.0, 0.0)

    # Distance from entry (can be positive or negative)
    distance_pct = ((current_ltp - entry_price) / entry_price) * 100

    # Drawdown is always positive, represents maximum loss
    # For option buyers, drawdown occurs when LTP < entry
    if current_ltp < entry_price:
        drawdown_pct = ((entry_price - current_ltp) / entry_price) * 100
    else:
        # No drawdown if in profit
        drawdown_pct = 0.0

    return (round(drawdown_pct, 2), round(distance_pct, 2))


def compute_live_reliability(
    signal: OptionReversal, market_data: Dict, save_history: bool = True
) -> Decimal:
    """
    Calculate live PRI incorporating real-time market conditions

    Args:
        signal: OptionReversal instance
        market_data: Dict with ltp, iv, spot_price
        save_history: Whether to save snapshot to ReliabilityHistory

    Returns:
        Updated PRI score (0-100)
    """

    # 1. Base confidence with adaptive adjustment
    base_conf = float(signal.confidence_score or 50)
    iv = market_data.get("iv")
    spot = market_data.get("spot_price")

    # Calculate spot volatility (if we have recent history)
    spot_volatility = 0.0
    if spot:
        recent_records = MarketRecord.objects.filter(
            index=signal.index, interval="1d"
        ).order_by("-date")[:5]

        if recent_records.count() >= 2:
            prices = [float(r.close) for r in recent_records]
            # Simple volatility: average of daily percentage changes
            changes = [
                abs((prices[i] - prices[i + 1]) / prices[i + 1] * 100)
                for i in range(len(prices) - 1)
            ]
            spot_volatility = sum(changes) / len(changes) if changes else 0.0

    adjusted_conf = calculate_adaptive_confidence(base_conf, iv, spot_volatility)

    # 2. Historical success rate (unchanged from base PRI)
    if signal.predicted_success_rate:
        hist_success = float(signal.predicted_success_rate)
    else:
        # Quick lookup for similar signals
        similar = OptionReversal.objects.filter(
            index=signal.index,
            momentum_bias=signal.momentum_bias,
            backtest_status="COMPLETED",
            result="PASS",
        ).count()

        similar_total = OptionReversal.objects.filter(
            index=signal.index,
            momentum_bias=signal.momentum_bias,
            backtest_status="COMPLETED",
        ).count()

        if similar_total >= 3:
            hist_success = (similar / similar_total) * 100
        else:
            hist_success = 50.0  # Default neutral

    # 3. Live drawdown calculation
    ltp = market_data.get("ltp", 0)
    entry_price = float(signal.entry_price_max or signal.entry_price_min or 0)

    if entry_price > 0 and ltp > 0:
        drawdown_pct, distance_pct = calculate_live_drawdown(
            entry_price, ltp, signal.momentum_bias
        )
    else:
        drawdown_pct = float(signal.drawdown_pct or 0)
        distance_pct = 0.0

    # Drawdown risk factor (0-1, where 1 is no risk)
    drawdown_risk = 1 - (min(drawdown_pct, 100) / 100)
    drawdown_risk = max(0, min(drawdown_risk, 1))

    # 4. Calculate live PRI
    pri = (
        (hist_success * LIVE_WEIGHT_HISTORICAL)
        + (adjusted_conf * LIVE_WEIGHT_CONFIDENCE)
        + (drawdown_risk * 100 * LIVE_WEIGHT_DRAWDOWN)
    )

    pri = round(pri, 2)
    pri = max(0, min(pri, 100))  # Clamp to 0-100

    # 5. Save history snapshot
    if save_history:
        # Get previous snapshot for change calculation
        prev_snapshot = (
            ReliabilityHistory.objects.filter(signal=signal)
            .order_by("-timestamp")
            .first()
        )

        pri_change = None
        ltp_change = None

        if prev_snapshot:
            pri_change = pri - float(prev_snapshot.pri)
            if prev_snapshot.ltp > 0:
                ltp_change = (
                    (ltp - float(prev_snapshot.ltp)) / float(prev_snapshot.ltp)
                ) * 100

        ReliabilityHistory.objects.create(
            signal=signal,
            pri=Decimal(str(pri)),
            confidence_score=Decimal(str(adjusted_conf)),
            historical_success=Decimal(str(hist_success)),
            ltp=Decimal(str(ltp)),
            iv=Decimal(str(iv)) if iv else None,
            spot_price=Decimal(str(spot)) if spot else None,
            drawdown=Decimal(str(drawdown_pct)),
            distance_from_entry=Decimal(str(distance_pct)),
            pri_change=Decimal(str(pri_change)) if pri_change is not None else None,
            ltp_change_pct=Decimal(str(ltp_change)) if ltp_change is not None else None,
            snapshot_type="AUTO",
        )

    # 6. Update signal
    signal.prediction_reliability = Decimal(str(pri))
    signal.drawdown_pct = Decimal(str(drawdown_pct))

    return Decimal(str(pri))


def update_live_reliability_all(
    index: Optional[str] = None, max_age_days: int = 7, save_to_db: bool = True
) -> Dict:
    """
    Update PRI for all active signals

    Args:
        index: Filter by index (NIFTY, SENSEX)
        max_age_days: Only update signals from last N days
        save_to_db: Whether to save changes to database

    Returns:
        Statistics dict with update counts and summary
    """

    # Build query for active signals
    query = OptionReversal.objects.filter(
        reversal_date__gte=date.today() - timedelta(days=max_age_days)
    )

    if index:
        query = query.filter(index=index)

    # Statistics
    stats = {
        "total_signals": query.count(),
        "updated": 0,
        "skipped": 0,
        "errors": 0,
        "pri_rising": 0,
        "pri_declining": 0,
        "pri_stable": 0,
        "avg_pri_before": 0,
        "avg_pri_after": 0,
        "data_sources": {"LIVE": 0, "THEORETICAL": 0, "NONE": 0},
    }

    # Calculate average before
    pri_values_before = []
    pri_values_after = []

    for signal in query:
        if signal.prediction_reliability:
            pri_values_before.append(float(signal.prediction_reliability))

        try:
            # Get live market data
            market_data = get_live_option_data(signal)

            if not market_data:
                stats["skipped"] += 1
                stats["data_sources"]["NONE"] += 1
                continue

            stats["data_sources"][market_data.get("source", "NONE")] += 1

            # Calculate new PRI
            old_pri = float(signal.prediction_reliability or 0)
            new_pri = compute_live_reliability(signal, market_data, save_history=True)

            # Save if requested
            if save_to_db:
                signal.save(
                    update_fields=[
                        "prediction_reliability",
                        "drawdown_pct",
                        "updated_at",
                    ]
                )

            pri_values_after.append(float(new_pri))

            # Track trend
            pri_change = float(new_pri) - old_pri
            if pri_change > 2:
                stats["pri_rising"] += 1
            elif pri_change < -2:
                stats["pri_declining"] += 1
            else:
                stats["pri_stable"] += 1

            stats["updated"] += 1

        except Exception as e:
            print(f"Error updating signal {signal.id}: {e}")
            stats["errors"] += 1
            continue

    # Calculate averages
    if pri_values_before:
        stats["avg_pri_before"] = round(
            sum(pri_values_before) / len(pri_values_before), 2
        )
    if pri_values_after:
        stats["avg_pri_after"] = round(sum(pri_values_after) / len(pri_values_after), 2)

    return stats


def get_reliability_trends(index: Optional[str] = None, hours_back: int = 24) -> Dict:
    """
    Analyze PRI trends over time

    Args:
        index: Filter by index
        hours_back: How many hours to look back

    Returns:
        Dict with trend statistics
    """

    cutoff_time = timezone.now() - timedelta(hours=hours_back)

    query = ReliabilityHistory.objects.filter(timestamp__gte=cutoff_time)

    if index:
        query = query.filter(signal__index=index)

    total_snapshots = query.count()

    if total_snapshots == 0:
        return {
            "total_snapshots": 0,
            "unique_signals": 0,
            "avg_pri": 0,
            "avg_pri_change": 0,
            "rising_count": 0,
            "declining_count": 0,
            "stable_count": 0,
        }

    # Calculate statistics
    rising = query.filter(pri_change__gt=2).count()
    declining = query.filter(pri_change__lt=-2).count()
    stable = total_snapshots - rising - declining

    avg_pri = query.aggregate(Avg("pri"))["pri__avg"] or 0
    avg_change = (
        query.filter(pri_change__isnull=False).aggregate(Avg("pri_change"))[
            "pri_change__avg"
        ]
        or 0
    )

    unique_signals = query.values("signal").distinct().count()

    return {
        "total_snapshots": total_snapshots,
        "unique_signals": unique_signals,
        "avg_pri": round(float(avg_pri), 2),
        "avg_pri_change": round(float(avg_change), 2),
        "rising_count": rising,
        "declining_count": declining,
        "stable_count": stable,
        "rising_pct": (
            round((rising / total_snapshots * 100), 1) if total_snapshots > 0 else 0
        ),
        "declining_pct": (
            round((declining / total_snapshots * 100), 1) if total_snapshots > 0 else 0
        ),
        "stable_pct": (
            round((stable / total_snapshots * 100), 1) if total_snapshots > 0 else 0
        ),
    }
