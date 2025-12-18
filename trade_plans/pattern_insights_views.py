# trade_plans/pattern_insights_views.py
"""
Pattern Insights Views
Django template views for pattern analysis dashboard
"""

from datetime import date, timedelta
from django.shortcuts import render
from django.http import JsonResponse

from marketdata.models import CandlestickPattern
from .pattern_insights_api import compute_pattern_statistics, get_pattern_emoji


def pattern_insights_index(request):
    """
    Pattern Insights Dashboard
    Shows candlestick patterns from last N days with statistics
    """
    # Get query parameters
    days = int(request.GET.get('days', 30))
    instrument = request.GET.get('instrument', 'NIFTY')
    
    # Calculate date range
    end_date = date.today()
    start_date = end_date - timedelta(days=days)
    
    # Query patterns
    patterns_qs = CandlestickPattern.objects.filter(
        record__index=instrument,
        record__date__gte=start_date,
        record__date__lte=end_date
    ).select_related('record').order_by('-record__date', '-detected_at')
    
    # Group by date
    from collections import defaultdict
    daily_patterns = defaultdict(list)
    
    for pattern in patterns_qs:
        pattern_date = pattern.record.date
        daily_patterns[pattern_date].append({
            "id": pattern.id,
            "pattern": pattern.pattern_type,
            "timeframe": pattern.timeframe,
            "confidence": pattern.confidence,
            "recommendation": pattern.trade_recommendation,
            "reaction_direction": pattern.reaction_direction,
            "reaction_magnitude": pattern.reaction_magnitude,
            "success": pattern.success,
            "notes": pattern.notes or "",
            "emoji": get_pattern_emoji(pattern.pattern_type),
            "detected_at": pattern.detected_at,
        })
    
    # Convert to sorted list - include ALL days in range
    days_list = []
    current_date = end_date
    while current_date >= start_date:
        patterns_for_day = daily_patterns.get(current_date, [])
        days_list.append({
            "date": current_date,
            "patterns": patterns_for_day,
            "count": len(patterns_for_day),
            "has_patterns": len(patterns_for_day) > 0
        })
        current_date -= timedelta(days=1)
    
    # Compute statistics
    pattern_stats = compute_pattern_statistics(patterns_qs)
    
    # Sort stats by count (most frequent first)
    sorted_stats = sorted(
        pattern_stats.items(),
        key=lambda x: x[1]['count'],
        reverse=True
    )
    
    context = {
        "days_list": days_list,
        "pattern_stats": sorted_stats,
        "total_patterns": patterns_qs.count(),
        "date_range": {
            "start": start_date,
            "end": end_date,
        },
        "instrument": instrument,
        "days_param": days,
    }
    
    return render(request, 'pattern_insights/index.html', context)
