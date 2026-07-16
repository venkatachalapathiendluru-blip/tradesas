# option_reversal/signals_listing.py
"""
Clean Option Signals Listing View
Designed for professional option buyers - shows only essential information
"""

from django.shortcuts import render
from django.core.paginator import Paginator
from django.db.models import Q, Max, Min, Avg
from django.utils import timezone
from datetime import date, timedelta, datetime
from decimal import Decimal

from .models import OptionReversal, OptionTrade
from marketdata.models import MarketRecord
from .expiry_helper import get_auto_expiry_for_view


def find_market_change_points(index, reversal_date, interval="2m"):
    """
    Find key market change points from 2min/hourly data

    Returns:
    - support_levels: List of support prices
    - resistance_levels: List of resistance prices
    - trend_change_times: Times when trend changed
    - key_levels: Dict with important price levels
    """
    # Get market data for the reversal date
    records = MarketRecord.objects.filter(
        index=index, date=reversal_date, interval=interval
    ).order_by("hour")

    if not records.exists():
        return {
            "support_levels": [],
            "resistance_levels": [],
            "trend_changes": [],
            "key_levels": {},
        }

    # Calculate support and resistance
    prices = [float(r.close) for r in records]
    highs = [float(r.high) for r in records]
    lows = [float(r.low) for r in records]

    support_levels = []
    resistance_levels = []
    trend_changes = []

    # Find local minimums (support) and maximums (resistance)
    for i in range(1, len(records) - 1):
        curr_record = records[i]
        prev_low = lows[i - 1]
        curr_low = lows[i]
        next_low = lows[i + 1]

        prev_high = highs[i - 1]
        curr_high = highs[i]
        next_high = highs[i + 1]

        # Support: local minimum
        if curr_low < prev_low and curr_low < next_low:
            support_levels.append(
                {
                    "price": curr_low,
                    "time": (
                        curr_record.hour.strftime("%H:%M") if curr_record.hour else ""
                    ),
                    "strength": (
                        "strong" if curr_low < min(lows) * 1.002 else "moderate"
                    ),
                }
            )

        # Resistance: local maximum
        if curr_high > prev_high and curr_high > next_high:
            resistance_levels.append(
                {
                    "price": curr_high,
                    "time": (
                        curr_record.hour.strftime("%H:%M") if curr_record.hour else ""
                    ),
                    "strength": (
                        "strong" if curr_high > max(highs) * 0.998 else "moderate"
                    ),
                }
            )

        # Trend change detection: significant direction reversal
        if i > 2:
            prev_change = prices[i - 1] - prices[i - 2]
            curr_change = prices[i] - prices[i - 1]

            # Bullish to Bearish
            if (
                prev_change > 0
                and curr_change < 0
                and abs(curr_change) > abs(prev_change) * 0.5
            ):
                trend_changes.append(
                    {
                        "time": (
                            curr_record.hour.strftime("%H:%M")
                            if curr_record.hour
                            else ""
                        ),
                        "from": "Bullish",
                        "to": "Bearish",
                        "price": prices[i],
                    }
                )

            # Bearish to Bullish
            elif (
                prev_change < 0
                and curr_change > 0
                and curr_change > abs(prev_change) * 0.5
            ):
                trend_changes.append(
                    {
                        "time": (
                            curr_record.hour.strftime("%H:%M")
                            if curr_record.hour
                            else ""
                        ),
                        "from": "Bearish",
                        "to": "Bullish",
                        "price": prices[i],
                    }
                )

    # Sort and limit to top 3 levels
    support_levels.sort(key=lambda x: x["price"])
    resistance_levels.sort(key=lambda x: x["price"], reverse=True)

    # Key price levels
    key_levels = {
        "day_high": max(highs) if highs else 0,
        "day_low": min(lows) if lows else 0,
        "day_open": float(records.first().open) if records.first() else 0,
        "day_close": float(records.last().close) if records.last() else 0,
        "avg_price": sum(prices) / len(prices) if prices else 0,
        "volatility": (max(highs) - min(lows)) if highs and lows else 0,
    }

    return {
        "support_levels": support_levels[:3],  # Top 3 support
        "resistance_levels": resistance_levels[:3],  # Top 3 resistance
        "trend_changes": trend_changes[-5:],  # Last 5 trend changes
        "key_levels": key_levels,
    }


def signals_listing_view(request):
    """
    Clean listing page for option signals
    Shows only essential information with search, filter, and pagination
    """
    # Get filters from request
    search_query = request.GET.get("search", "").strip()
    index_filter = request.GET.get("index", "").upper()
    bias_filter = request.GET.get("bias", "")
    pri_min = request.GET.get("pri_min", "")
    pri_max = request.GET.get("pri_max", "")
    days_back = int(request.GET.get("days", 30))  # Default to 30 days
    page_number = request.GET.get("page", 1)

    # Base queryset - all signals from last N days (excluding SKIP if you want)
    cutoff_date = date.today() - timedelta(days=days_back)
    signals = (
        OptionReversal.objects.filter(reversal_date__gte=cutoff_date)
        .exclude(backtest_status="SKIP")
        .select_related()
        .order_by("-reversal_date", "-confidence_score")
    )

    # Apply filters
    if index_filter and index_filter in ["NIFTY", "SENSEX"]:
        signals = signals.filter(index=index_filter)

    if bias_filter:
        if bias_filter == "BULLISH":
            signals = signals.filter(momentum_bias__contains="CE")
        elif bias_filter == "BEARISH":
            signals = signals.filter(momentum_bias__contains="PE")

    if pri_min:
        try:
            signals = signals.filter(prediction_reliability__gte=Decimal(pri_min))
        except (decimal.InvalidOperation, TypeError):
            pass

    if pri_max:
        try:
            signals = signals.filter(prediction_reliability__lte=Decimal(pri_max))
        except (decimal.InvalidOperation, TypeError):
            pass

    # Search across multiple fields
    if search_query:
        signals = signals.filter(
            Q(index__icontains=search_query)
            | Q(momentum_bias__icontains=search_query)
            | Q(from_trend__icontains=search_query)
            | Q(to_trend__icontains=search_query)
        )

    # Enrich signals with essential data
    enriched_signals = []
    for signal in signals:
        # Calculate days in trend
        days_in_trend = (date.today() - signal.reversal_date).days

        # Determine trend direction and duration
        trend_direction = "Bullish" if "CE" in signal.momentum_bias else "Bearish"
        trend_from_to = f"{signal.from_trend} → {signal.to_trend}"

        # PRI badge color
        pri_score = float(signal.prediction_reliability or 0)
        if pri_score >= 75:
            pri_badge = "success"
        elif pri_score >= 60:
            pri_badge = "warning"
        elif pri_score >= 40:
            pri_badge = "orange"
        else:
            pri_badge = "danger"

        # Get strike - use spot_price if otm_strike not available
        strike = signal.otm_strike
        if not strike and signal.spot_price:
            strike = int(float(signal.spot_price))

        enriched_signals.append(
            {
                "id": signal.id,
                "index": signal.index,
                "strike": strike or 0,
                "bias": signal.momentum_bias,
                "trend_direction": trend_direction,
                "trend_from_to": trend_from_to,
                "days_in_trend": days_in_trend,
                "reversal_date": signal.reversal_date,
                "confidence": float(signal.confidence_score or 50),
                "pri_score": pri_score,
                "pri_badge": pri_badge,
                "entry_min": (
                    float(signal.entry_price_min) if signal.entry_price_min else 0
                ),
                "entry_max": (
                    float(signal.entry_price_max) if signal.entry_price_max else 0
                ),
                "current_premium": 0,  # Will be calculated from live data later
                "target_1": float(signal.target_1) if signal.target_1 else 0,
                "target_2": float(signal.target_2) if signal.target_2 else 0,
                "stop_loss": float(signal.stop_loss) if signal.stop_loss else 0,
                "prev_streak_days": signal.prev_streak_days or 0,
                "new_streak_days": signal.new_streak_days or 0,
            }
        )

    # Pagination
    paginator = Paginator(enriched_signals, 25)  # 25 signals per page
    page_obj = paginator.get_page(page_number)

    # Summary stats
    total_signals = len(enriched_signals)
    bullish_count = len(
        [s for s in enriched_signals if s["trend_direction"] == "Bullish"]
    )
    bearish_count = total_signals - bullish_count
    avg_pri = (
        sum([s["pri_score"] for s in enriched_signals]) / total_signals
        if total_signals > 0
        else 0
    )
    high_pri_count = len([s for s in enriched_signals if s["pri_score"] >= 70])

    context = {
        "signals": page_obj,
        "page_obj": page_obj,
        "total_signals": total_signals,
        "bullish_count": bullish_count,
        "bearish_count": bearish_count,
        "avg_pri": round(avg_pri, 1),
        "high_pri_count": high_pri_count,
        # Filters
        "search_query": search_query,
        "index_filter": index_filter,
        "bias_filter": bias_filter,
        "pri_min": pri_min,
        "pri_max": pri_max,
        "days_back": days_back,
        # Timestamp
        "last_updated": timezone.now(),
    }

    return render(request, "option_reversal/signals_listing.html", context)


def signal_detail_api(request, signal_id):
    """
    API endpoint for detailed signal information (for modal)

    Returns:
    - Full signal details
    - Support/Resistance levels from 2min data
    - Market change points
    - Entry/Exit strategy
    """
    from django.http import JsonResponse

    try:
        signal = OptionReversal.objects.get(id=signal_id)

        # Find market change points
        market_analysis = find_market_change_points(
            signal.index, signal.reversal_date, interval="2m"
        )

        # Prepare detailed response
        details = {
            "signal_id": signal.id,
            "index": signal.index,
            "strike": float(signal.otm_strike) if signal.otm_strike else 0,
            "bias": signal.momentum_bias,
            # Trend Information
            "from_trend": signal.from_trend,
            "to_trend": signal.to_trend,
            "prev_streak_days": signal.prev_streak_days,
            "new_streak_days": signal.new_streak_days,
            "reversal_date": signal.reversal_date.isoformat(),
            "days_in_trend": (date.today() - signal.reversal_date).days,
            # Confidence & Reliability
            "confidence": float(signal.confidence_score or 0),
            "pri_score": float(signal.prediction_reliability or 0),
            "success_rate": float(signal.predicted_success_rate or 0),
            # Entry/Exit Strategy
            "entry_min": float(signal.entry_price_min) if signal.entry_price_min else 0,
            "entry_max": float(signal.entry_price_max) if signal.entry_price_max else 0,
            "current_premium": 0,  # Calculate from live data later
            "target_1": float(signal.target_1) if signal.target_1 else 0,
            "target_2": float(signal.target_2) if signal.target_2 else 0,
            "stop_loss": float(signal.stop_loss) if signal.stop_loss else 0,
            # Market Analysis
            "support_levels": market_analysis["support_levels"],
            "resistance_levels": market_analysis["resistance_levels"],
            "trend_changes": market_analysis["trend_changes"],
            "key_levels": market_analysis["key_levels"],
            # Additional Info
            "remarks": signal.remarks or "",
            "interval": signal.interval,
        }

        return JsonResponse(details)

    except OptionReversal.DoesNotExist:
        return JsonResponse({"error": "Signal not found"}, status=404)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)
