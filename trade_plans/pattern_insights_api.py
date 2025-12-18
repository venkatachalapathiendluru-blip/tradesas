# trade_plans/pattern_insights_api.py
"""
Pattern Insights API
Provides endpoints for analyzing candlestick patterns and their historical performance
"""

from datetime import date, timedelta
from collections import defaultdict
from typing import Dict, List

from django.db.models import Count, Avg, Q
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status

from marketdata.models import CandlestickPattern


def get_pattern_emoji(pattern_type: str) -> str:
    """Return emoji for pattern type"""
    emoji_map = {
        'Doji': '🎯',
        'Hammer': '🔨',
        'Shooting Star': '⭐',
        'Bullish Engulfing': '📈',
        'Bearish Engulfing': '📉',
        'Morning Star': '🌅',
        'Evening Star': '🌆',
        'Three White Soldiers': '⬆️',
        'Three Black Crows': '⬇️',
        'Harami': '🤰',
        'Piercing Line': '🗡️',
        'Dark Cloud Cover': '☁️',
        'Hanging Man': '🧍',
        'Inverted Hammer': '🔧',
    }
    return emoji_map.get(pattern_type, '📊')


def compute_pattern_statistics(patterns_qs) -> Dict:
    """
    Compute statistics for each pattern type
    
    Returns:
        {
            "pattern_name": {
                "count": int,
                "success_rate": float,
                "reversal_rate": float,
                "avg_confidence": float,
                "tendency": str,
                "emoji": str
            }
        }
    """
    stats = {}
    
    # Group patterns by type
    pattern_groups = defaultdict(list)
    for pattern in patterns_qs:
        pattern_groups[pattern.pattern_type].append(pattern)
    
    for pattern_type, pattern_list in pattern_groups.items():
        total = len(pattern_list)
        
        # Success rate (patterns where success=True)
        success_count = sum(1 for p in pattern_list if p.success is True)
        success_rate = (success_count / total * 100) if total > 0 else 0
        
        # Reversal rate (patterns where reaction_direction matches expected)
        reversal_count = sum(1 for p in pattern_list if p.reaction_direction in ['rise', 'fall'])
        reversal_rate = (reversal_count / total * 100) if total > 0 else 0
        
        # Average confidence
        confidences = [p.confidence for p in pattern_list if p.confidence]
        avg_confidence = sum(confidences) / len(confidences) if confidences else 50.0
        
        # Tendency (based on latest 5 occurrences)
        latest_5 = sorted(pattern_list, key=lambda x: x.detected_at, reverse=True)[:5]
        rise_count = sum(1 for p in latest_5 if p.reaction_direction == 'rise')
        fall_count = sum(1 for p in latest_5 if p.reaction_direction == 'fall')
        
        if rise_count > fall_count:
            tendency = "Likely bullish follow-through next time"
        elif fall_count > rise_count:
            tendency = "Likely reversal next time"
        else:
            tendency = "Mixed signals - wait for confirmation"
        
        stats[pattern_type] = {
            "count": total,
            "success_rate": round(success_rate, 2),
            "reversal_rate": round(reversal_rate, 2),
            "avg_confidence": round(avg_confidence, 2),
            "tendency": tendency,
            "emoji": get_pattern_emoji(pattern_type),
            "latest_5_rise": rise_count,
            "latest_5_fall": fall_count,
        }
    
    return stats


@api_view(['GET'])
def pattern_insights_api(request):
    """
    GET /market-intelligence/api/pattern-insights/?days=30&instrument=NIFTY
    
    Returns:
        - Daily grouped patterns
        - Pattern statistics
        - Success rates
        - Future expectations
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
    daily_patterns = defaultdict(list)
    for pattern in patterns_qs:
        pattern_date = pattern.record.date
        daily_patterns[pattern_date].append({
            "pattern": pattern.pattern_type,
            "timeframe": pattern.timeframe,
            "confidence": pattern.confidence,
            "recommendation": pattern.trade_recommendation,
            "reaction_direction": pattern.reaction_direction,
            "reaction_magnitude": pattern.reaction_magnitude,
            "success": pattern.success,
            "notes": pattern.notes or "",
            "emoji": get_pattern_emoji(pattern.pattern_type),
        })
    
    # Convert to list format - include ALL days in range (even with no patterns)
    days_list = []
    current_date = end_date
    while current_date >= start_date:
        days_list.append({
            "date": current_date.isoformat(),
            "patterns": daily_patterns.get(current_date, []),  # Empty list if no patterns
            "has_patterns": current_date in daily_patterns,
            "pattern_count": len(daily_patterns.get(current_date, []))
        })
        current_date -= timedelta(days=1)
    
    # Compute pattern statistics
    pattern_counts = compute_pattern_statistics(patterns_qs)
    
    return Response({
        "days": days_list,
        "pattern_counts": pattern_counts,
        "total_patterns": patterns_qs.count(),
        "date_range": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
        },
        "instrument": instrument,
    })
