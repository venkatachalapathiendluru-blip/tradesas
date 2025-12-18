#!/usr/bin/env python
"""Check if historical plans exist and why they might not be showing"""

import os
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
django.setup()

from trade_plans.models import TradePlan

print("="*60)
print("Historical Plans Diagnostic Check")
print("="*60)

# Check total plans
total_plans = TradePlan.objects.count()
print(f"\n1. Total plans in database: {total_plans}")

# Check historical plans
historical_plans = TradePlan.objects.filter(plan_origin="HISTORICAL")
historical_count = historical_plans.count()
print(f"2. Historical plans (plan_origin='HISTORICAL'): {historical_count}")

# Check live plans
live_plans = TradePlan.objects.filter(plan_origin="LIVE")
live_count = live_plans.count()
print(f"3. Live plans (plan_origin='LIVE'): {live_count}")

# Check plans by status
print("\n4. Plans by status:")
for status, label in TradePlan._meta.get_field("status").choices:
    count = TradePlan.objects.filter(status=status).count()
    if count > 0:
        print(f"   {status}: {count}")

# Show sample historical plans if they exist
if historical_count > 0:
    print(f"\n5. Sample historical plans (showing first 5):")
    for plan in historical_plans[:5]:
        print(f"   ID: {plan.id} | Date: {plan.predicted_at.strftime('%Y-%m-%d %H:%M')} | "
              f"{plan.instrument} {plan.side}@{plan.strike} | "
              f"Status: {plan.status} | Result: {plan.result or 'N/A'}")
else:
    print("\n5. ❌ No historical plans found!")
    print("\n   Possible reasons:")
    print("   - Plans were not successfully created")
    print("   - Command encountered errors during generation")
    print("   - No historical data available for the date range")
    
    print("\n   To generate historical plans, run:")
    print("   python manage.py generate_past_trade_plans --days 7 --instrument NIFTY")

# Check if there are any plans at all
if total_plans == 0:
    print("\n❌ No plans exist in the database at all!")
    print("   Generate some plans first.")
elif historical_count == 0 and live_count > 0:
    print(f"\n✓ You have {live_count} live plans but no historical plans yet.")
    print("   Click the 'Generate Historical (30d)' button or run the command.")

# Check recent generation attempts
print("\n6. Recent plans (last 10):")
recent = TradePlan.objects.all().order_by("-created_at")[:10]
if recent.exists():
    for plan in recent:
        print(f"   {plan.created_at.strftime('%Y-%m-%d %H:%M')} | "
              f"Origin: {plan.plan_origin} | {plan.instrument} {plan.side}@{plan.strike}")
else:
    print("   No plans found")

print("\n" + "="*60)
print("Diagnostic Complete")
print("="*60)
