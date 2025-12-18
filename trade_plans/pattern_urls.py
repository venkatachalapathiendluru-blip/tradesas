# trade_plans/pattern_urls.py
"""
URL routing for Pattern Insights module
"""

from django.urls import path
from .pattern_insights_views import pattern_insights_index
from .pattern_insights_api import pattern_insights_api

app_name = 'pattern_insights'

urlpatterns = [
    # Web view
    path('', pattern_insights_index, name='index'),
    
    # API endpoint
    path('api/', pattern_insights_api, name='api'),
]
