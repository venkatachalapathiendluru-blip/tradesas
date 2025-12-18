# trade_plans/daily_market_patterns_api.py
"""
Daily Market Patterns API
Shows daily market movement patterns and expectations
"""

from datetime import date, timedelta
from collections import Counter
from django.db.models import Count, Avg
from rest_framework.decorators import api_view
from rest_framework.response import Response

from marketdata.models_daily_patterns import DailyMarketPattern


@api_view(['GET'])
def daily_market_patterns_api(request):
    """
    GET /market-intelligence/api/daily-patterns/?days=30&instrument=NIFTY
    
    Returns daily market patterns with historical expectations
    """
    days = int(request.GET.get('days', 30))
    instrument = request.GET.get('instrument', 'NIFTY')
    
    end_date = date.today()
    start_date = end_date - timedelta(days=days)
    
    # Get patterns
    patterns_qs = DailyMarketPattern.objects.filter(
        instrument=instrument,
        date__gte=start_date,
        date__lte=end_date
    ).order_by('-date')
    
    # Convert to list
    patterns_list = []
    for pattern in patterns_qs:
        # Get historical expectation for this pattern type
        historical = DailyMarketPattern.objects.filter(
            pattern_type=pattern.pattern_type,
            instrument=instrument,
            date__lt=pattern.date,
            date__gte=pattern.date - timedelta(days=90)
        ).exclude(next_day_result='PENDING')
        
        total = historical.count()
        if total > 0:
            up_count = historical.filter(next_day_result='UP').count()
            down_count = historical.filter(next_day_result='DOWN').count()
            up_pct = (up_count / total) * 100
            down_pct = (down_count / total) * 100
            
            if up_pct > 60:
                expectation = 'BULLISH'
                confidence = up_pct
            elif down_pct > 60:
                expectation = 'BEARISH'
                confidence = down_pct
            elif up_pct > down_pct:
                expectation = 'SLIGHTLY_BULLISH'
                confidence = up_pct
            elif down_pct > up_pct:
                expectation = 'SLIGHTLY_BEARISH'
                confidence = down_pct
            else:
                expectation = 'NEUTRAL'
                confidence = 50
        else:
            expectation = 'UNKNOWN'
            confidence = 0
            up_count = 0
            down_count = 0
            total = 0
        
        patterns_list.append({
            'date': pattern.date.isoformat(),
            'pattern_type': pattern.pattern_type,
            'pattern_emoji': pattern.pattern_emoji,
            'trend': pattern.trend,
            'volatility': pattern.volatility,
            'strength': pattern.strength,
            'description': pattern.description,
            'body_pct': pattern.body_pct,
            'range_pct': pattern.range_pct,
            'next_day_result': pattern.next_day_result,
            'next_day_change_pct': pattern.next_day_change_pct,
            'expectation': expectation,
            'expectation_confidence': round(confidence, 1),
            'historical_sample': total,
            'historical_up': up_count,
            'historical_down': down_count,
        })
    
    # Pattern statistics
    pattern_counts = Counter()
    trend_counts = Counter()
    
    for p in patterns_qs:
        pattern_counts[p.pattern_type] += 1
        trend_counts[p.trend] += 1
    
    return Response({
        'patterns': patterns_list,
        'total_days': len(patterns_list),
        'pattern_distribution': dict(pattern_counts),
        'trend_distribution': dict(trend_counts),
        'date_range': {
            'start': start_date.isoformat(),
            'end': end_date.isoformat(),
        },
        'instrument': instrument,
    })


@api_view(['GET'])
def today_market_expectation_api(request):
    """
    GET /market-intelligence/api/today-expectation/?instrument=NIFTY
    
    Returns today's expected market behavior based on yesterday's pattern
    """
    instrument = request.GET.get('instrument', 'NIFTY')
    
    # Get yesterday's pattern
    yesterday = date.today() - timedelta(days=1)
    
    try:
        yesterday_pattern = DailyMarketPattern.objects.get(
            date=yesterday,
            instrument=instrument
        )
    except DailyMarketPattern.DoesNotExist:
        return Response({
            'error': 'No pattern data for yesterday',
            'date': yesterday.isoformat()
        }, status=404)
    
    # Get historical patterns of same type
    historical = DailyMarketPattern.objects.filter(
        pattern_type=yesterday_pattern.pattern_type,
        instrument=instrument,
        date__lt=yesterday,
        date__gte=yesterday - timedelta(days=90)
    ).exclude(next_day_result='PENDING')
    
    total = historical.count()
    
    if total == 0:
        return Response({
            'yesterday_pattern': yesterday_pattern.pattern_type,
            'yesterday_emoji': yesterday_pattern.pattern_emoji,
            'yesterday_description': yesterday_pattern.description,
            'expectation': 'UNKNOWN',
            'confidence': 0,
            'message': 'Not enough historical data for this pattern'
        })
    
    up_count = historical.filter(next_day_result='UP').count()
    down_count = historical.filter(next_day_result='DOWN').count()
    flat_count = historical.filter(next_day_result='FLAT').count()
    
    up_pct = (up_count / total) * 100
    down_pct = (down_count / total) * 100
    
    # Determine expectation
    if up_pct > 60:
        expectation = 'BULLISH'
        confidence = up_pct
        message = f"Strong bullish expectation. This pattern led to UP moves {up_pct:.0f}% of the time."
        recommendation = "Consider CALL options or long positions"
    elif down_pct > 60:
        expectation = 'BEARISH'
        confidence = down_pct
        message = f"Strong bearish expectation. This pattern led to DOWN moves {down_pct:.0f}% of the time."
        recommendation = "Consider PUT options or short positions"
    elif up_pct > down_pct:
        expectation = 'SLIGHTLY_BULLISH'
        confidence = up_pct
        message = f"Slight bullish bias. UP {up_pct:.0f}% vs DOWN {down_pct:.0f}%."
        recommendation = "Cautiously bullish. Use smaller position sizes"
    elif down_pct > up_pct:
        expectation = 'SLIGHTLY_BEARISH'
        confidence = down_pct
        message = f"Slight bearish bias. DOWN {down_pct:.0f}% vs UP {up_pct:.0f}%."
        recommendation = "Cautiously bearish. Use smaller position sizes"
    else:
        expectation = 'NEUTRAL'
        confidence = 50
        message = f"No clear direction. UP {up_pct:.0f}%, DOWN {down_pct:.0f}%."
        recommendation = "Stay on sidelines or use range-bound strategies"
    
    return Response({
        'date': date.today().isoformat(),
        'yesterday_date': yesterday.isoformat(),
        'yesterday_pattern': yesterday_pattern.pattern_type,
        'yesterday_emoji': yesterday_pattern.pattern_emoji,
        'yesterday_description': yesterday_pattern.description,
        'yesterday_trend': yesterday_pattern.trend,
        'yesterday_volatility': yesterday_pattern.volatility,
        'expectation': expectation,
        'confidence': round(confidence, 1),
        'message': message,
        'recommendation': recommendation,
        'historical_data': {
            'total_samples': total,
            'up_count': up_count,
            'down_count': down_count,
            'flat_count': flat_count,
            'up_percentage': round(up_pct, 1),
            'down_percentage': round(down_pct, 1),
        }
    })
