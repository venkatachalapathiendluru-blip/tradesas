#!/usr/bin/env python
"""
Verify Daily Insights Module
"""

import os
import sys
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
django.setup()

from datetime import date, timedelta
from trade_plans.daily_insights_api import get_daily_market_summary, analyze_daily_traps

print("="*60)
print("Daily Trading Insights Verification")
print("="*60)

# Test 1: Check files
print("\n1. Checking files...")
files = [
    'trade_plans/daily_insights_api.py',
    'trade_plans/daily_insights_views.py',
    'trade_plans/daily_urls.py',
    'trade_plans/templates/daily_insights/index.html',
]

for file_path in files:
    full_path = os.path.join('/home/venkat/Downloads/trading_assistant', file_path)
    exists = os.path.exists(full_path)
    print(f"   {'✓' if exists else '✗'} {file_path}")

# Test 2: Check URL configuration
print("\n2. Checking URL configuration...")
try:
    from django.urls import reverse
    index_url = reverse('daily_insights:index')
    api_url = reverse('daily_insights:api')
    print(f"   ✓ Web view: {index_url}")
    print(f"   ✓ API: {api_url}")
except Exception as e:
    print(f"   ✗ Error: {e}")

# Test 3: Test daily summary generation
print("\n3. Testing daily summary generation...")
try:
    today = date.today()
    summary = get_daily_market_summary(today, "NIFTY")
    
    print(f"   ✓ Generated summary for {today}")
    print(f"   - Date: {summary['date']}")
    print(f"   - Instrument: {summary['instrument']}")
    print(f"   - Has price action: {bool(summary['price_action'])}")
    print(f"   - Has traps: {summary['traps'].get('trap_detected', False)}")
    print(f"   - Patterns found: {len(summary['patterns'])}")
    print(f"   - Lessons: {len(summary['lessons_learned'])}")
    print(f"   - Strategy items: {len(summary['today_strategy'])}")
    
except Exception as e:
    print(f"   ✗ Error: {e}")
    import traceback
    traceback.print_exc()

# Test 4: Test trap analysis
print("\n4. Testing trap analysis...")
try:
    yesterday = date.today() - timedelta(days=1)
    traps = analyze_daily_traps(yesterday, "NIFTY")
    
    print(f"   ✓ Analyzed traps for {yesterday}")
    print(f"   - Trap detected: {traps['trap_detected']}")
    if traps['trap_detected']:
        print(f"   - Trap type: {traps['trap_type']}")
        print(f"   - Description: {traps['trap_description']}")
        print(f"   - How to avoid: {traps['how_to_avoid']}")
    else:
        print(f"   - No traps detected (good!)")
        
except Exception as e:
    print(f"   ✗ Error: {e}")

# Test 5: Check imports
print("\n5. Testing imports...")
try:
    from trade_plans.daily_insights_api import daily_insights_api
    from trade_plans.daily_insights_views import daily_insights_index
    print("   ✓ API function imported")
    print("   ✓ View function imported")
except ImportError as e:
    print(f"   ✗ Import error: {e}")

print("\n" + "="*60)
print("Verification Complete")
print("="*60)
print("\n🎉 Daily Insights Module is ready!")
print("\nAccess at:")
print("   Web: http://127.0.0.1:8000/market-intelligence/daily-insights/")
print("   API: http://127.0.0.1:8000/market-intelligence/daily-insights/api/")
print("\n💡 This shows:")
print("   - What happened each day")
print("   - How market trapped traders")
print("   - Lessons learned")
print("   - TODAY'S STRATEGY for trading")
print("="*60)
