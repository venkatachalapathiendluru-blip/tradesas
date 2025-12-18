# trade_plans/daily_urls.py
"""
URL routing for Daily Trading Insights module
"""

from django.urls import path
from .daily_insights_views import daily_insights_index
from .daily_insights_api import daily_insights_api

app_name = 'daily_insights'

urlpatterns = [
    # Web view
    path('', daily_insights_index, name='index'),
    
    # API endpoint
    path('api/', daily_insights_api, name='api'),
]
