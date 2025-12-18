# trade_plans/daily_market_patterns_views.py
"""
Daily Market Patterns Views
Django template views for daily market pattern listing
"""

from datetime import date, timedelta
from django.shortcuts import render
from collections import Counter

from marketdata.models_daily_patterns import DailyMarketPattern


def daily_patterns_list(request):
    """
    Daily Market Patterns Listing Page
    Shows all patterns with historical expectations
    """
    # Get query parameters
    days = int(request.GET.get('days', 30))
    instrument = request.GET.get('instrument', 'NIFTY')
    pattern_filter = request.GET.get('pattern', '')
    trend_filter = request.GET.get('trend', '')
    
    # Calculate date range
    end_date = date.today()
    start_date = end_date - timedelta(days=days)
    
    # Query patterns
    patterns_qs = DailyMarketPattern.objects.filter(
        instrument=instrument,
        date__gte=start_date,
        date__lte=end_date
    )
    
    # Apply filters
    if pattern_filter:
        patterns_qs = patterns_qs.filter(pattern_type=pattern_filter)
    if trend_filter:
        patterns_qs = patterns_qs.filter(trend=trend_filter)
    
    patterns_qs = patterns_qs.order_by('-date')
    
    # Get pattern statistics
    all_patterns = DailyMarketPattern.objects.filter(
        instrument=instrument,
        date__gte=start_date
    )
    
    pattern_counts = Counter()
    trend_counts = Counter()
    next_day_results = Counter()
    
    for p in all_patterns:
        pattern_counts[p.pattern_type] += 1
        trend_counts[p.trend] += 1
        if p.next_day_result != 'PENDING':
            next_day_results[p.next_day_result] += 1
    
    # Calculate success rates for each pattern type
    pattern_success_rates = {}
    for pattern_type in pattern_counts.keys():
        pattern_records = all_patterns.filter(pattern_type=pattern_type).exclude(next_day_result='PENDING')
        total = pattern_records.count()
        if total > 0:
            up_count = pattern_records.filter(next_day_result='UP').count()
            down_count = pattern_records.filter(next_day_result='DOWN').count()
            up_pct = (up_count / total) * 100
            down_pct = (down_count / total) * 100
            
            pattern_success_rates[pattern_type] = {
                'total': total,
                'up_count': up_count,
                'down_count': down_count,
                'up_pct': round(up_pct, 1),
                'down_pct': round(down_pct, 1),
                'tendency': 'BULLISH' if up_pct > 55 else ('BEARISH' if down_pct > 55 else 'NEUTRAL')
            }
    
    # Enrich patterns with expectations
    patterns_list = []
    for pattern in patterns_qs:
        # Get historical expectation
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
            else:
                expectation = 'SLIGHTLY_BEARISH'
                confidence = down_pct
        else:
            expectation = 'UNKNOWN'
            confidence = 0
            up_count = 0
            down_count = 0
        
        patterns_list.append({
            'pattern': pattern,
            'expectation': expectation,
            'confidence': round(confidence, 1),
            'historical_up': up_count,
            'historical_down': down_count,
            'historical_total': total,
        })
    
    # Get today's expectation (based on yesterday)
    yesterday = end_date - timedelta(days=1)
    today_expectation = None
    
    try:
        yesterday_pattern = DailyMarketPattern.objects.get(
            date=yesterday,
            instrument=instrument
        )
        
        # Get historical for yesterday's pattern
        hist = DailyMarketPattern.objects.filter(
            pattern_type=yesterday_pattern.pattern_type,
            instrument=instrument,
            date__lt=yesterday,
            date__gte=yesterday - timedelta(days=90)
        ).exclude(next_day_result='PENDING')
        
        total = hist.count()
        if total > 0:
            up_count = hist.filter(next_day_result='UP').count()
            down_count = hist.filter(next_day_result='DOWN').count()
            up_pct = (up_count / total) * 100
            down_pct = (down_count / total) * 100
            
            if up_pct > 60:
                exp = 'BULLISH'
                conf = up_pct
                msg = f"Strong bullish expectation ({up_pct:.0f}% historically up)"
            elif down_pct > 60:
                exp = 'BEARISH'
                conf = down_pct
                msg = f"Strong bearish expectation ({down_pct:.0f}% historically down)"
            elif up_pct > down_pct:
                exp = 'SLIGHTLY_BULLISH'
                conf = up_pct
                msg = f"Slight bullish bias (UP {up_pct:.0f}% vs DOWN {down_pct:.0f}%)"
            else:
                exp = 'SLIGHTLY_BEARISH'
                conf = down_pct
                msg = f"Slight bearish bias (DOWN {down_pct:.0f}% vs UP {up_pct:.0f}%)"
            
            today_expectation = {
                'yesterday_pattern': yesterday_pattern,
                'expectation': exp,
                'confidence': round(conf, 1),
                'message': msg,
                'up_count': up_count,
                'down_count': down_count,
                'total': total,
            }
    except DailyMarketPattern.DoesNotExist:
        pass
    
    # Get unique pattern types and trends for filters
    unique_patterns = sorted(set(all_patterns.values_list('pattern_type', flat=True)))
    unique_trends = sorted(set(all_patterns.values_list('trend', flat=True)))
    
    context = {
        'patterns_list': patterns_list,
        'total_patterns': patterns_qs.count(),
        'pattern_counts': dict(pattern_counts.most_common()),
        'trend_counts': dict(trend_counts),
        'next_day_results': dict(next_day_results),
        'pattern_success_rates': pattern_success_rates,
        'today_expectation': today_expectation,
        'date_range': {
            'start': start_date,
            'end': end_date,
        },
        'instrument': instrument,
        'days_param': days,
        'pattern_filter': pattern_filter,
        'trend_filter': trend_filter,
        'unique_patterns': unique_patterns,
        'unique_trends': unique_trends,
        'instruments': ['NIFTY', 'BANKNIFTY', 'SENSEX'],
    }
    
    return render(request, 'daily_patterns/list.html', context)
