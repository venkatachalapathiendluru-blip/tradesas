# trade_plans/daily_insights_views.py
"""
Daily Trading Insights Views
"""

from datetime import date, timedelta
from django.shortcuts import render

from .daily_insights_api import get_daily_market_summary


def daily_insights_index(request):
    """
    Daily Trading Insights Dashboard
    Shows what happened each day and how to trade today
    """
    # Get parameters
    days = int(request.GET.get('days', 7))
    instrument = request.GET.get('instrument', 'NIFTY')
    
    # Get insights for last N days
    daily_insights = []
    today = date.today()
    
    for i in range(days):
        day = today - timedelta(days=i)
        summary = get_daily_market_summary(day, instrument)
        daily_insights.append(summary)
    
    # Highlight today's strategy (from yesterday's analysis)
    today_strategy = []
    if len(daily_insights) > 1:
        yesterday_summary = daily_insights[1]  # Yesterday's data
        today_strategy = yesterday_summary.get("today_strategy", [])
    
    context = {
        "daily_insights": daily_insights,
        "today_strategy": today_strategy,
        "instrument": instrument,
        "days_param": days,
    }
    
    return render(request, 'daily_insights/index.html', context)
