# trade_plans/daily_pattern_urls.py
"""
URL Configuration for Daily Market Patterns
"""

from django.urls import path
from .daily_market_patterns_views import daily_patterns_list
from .daily_market_patterns_api import daily_market_patterns_api, today_market_expectation_api

app_name = 'daily_patterns'

urlpatterns = [
    # Web UI
    path('', daily_patterns_list, name='list'),
    
    # API Endpoints
    path('api/patterns/', daily_market_patterns_api, name='api_patterns'),
    path('api/today-expectation/', today_market_expectation_api, name='api_today_expectation'),
]
