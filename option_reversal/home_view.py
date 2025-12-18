# option_reversal/home_view.py
"""
Home Page Dashboard View
Central hub for accessing all option reversal features
"""

from django.shortcuts import render
from django.db.models import Count, Avg, Q
from django.utils import timezone
from datetime import date, timedelta

from .models import OptionReversal
from marketdata.models import MarketRecord


def home_dashboard(request):
    """
    Main home page with overview and quick access to all features
    """
    # Calculate summary statistics
    cutoff_date = date.today() - timedelta(days=30)

    # All signals in last 30 days
    recent_signals = OptionReversal.objects.filter(
        reversal_date__gte=cutoff_date
    ).exclude(backtest_status='SKIP')

    total_signals = recent_signals.count()

    # Breakdown by index
    nifty_count = recent_signals.filter(index='NIFTY').count()
    banknifty_count = recent_signals.filter(index='BANKNIFTY').count()
    sensex_count = recent_signals.filter(index='SENSEX').count()

    # Bullish vs Bearish
    bullish_count = recent_signals.filter(momentum_bias__contains='CE').count()
    bearish_count = recent_signals.filter(momentum_bias__contains='PE').count()

    # PRI Statistics
    signals_with_pri = recent_signals.exclude(prediction_reliability__isnull=True)
    avg_pri = signals_with_pri.aggregate(Avg('prediction_reliability'))['prediction_reliability__avg'] or 0
    high_pri_count = signals_with_pri.filter(prediction_reliability__gte=70).count()

    # Recent market activity
    latest_market_records = MarketRecord.objects.filter(
        date__gte=cutoff_date,
        interval='1d'
    ).order_by('-date')[:5]

    # Quick stats for dashboard cards
    stats = {
        'total_signals': total_signals,
        'nifty_count': nifty_count,
        'banknifty_count': banknifty_count,
        'sensex_count': sensex_count,
        'bullish_count': bullish_count,
        'bearish_count': bearish_count,
        'avg_pri': round(avg_pri, 1),
        'high_pri_count': high_pri_count,
        'last_updated': timezone.now(),
    }

    # Recent high-quality signals (top 5)
    top_signals = recent_signals.filter(
        prediction_reliability__gte=60
    ).order_by('-prediction_reliability', '-reversal_date')[:5]

    context = {
        'stats': stats,
        'top_signals': top_signals,
        'latest_market_records': latest_market_records,
    }

    return render(request, 'option_reversal/home_dashboard.html', context)
