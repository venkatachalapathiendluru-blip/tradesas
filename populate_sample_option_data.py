#!/usr/bin/env python
"""
Populate sample OptionChain data for testing historical plan generation
"""

import os
import django
from datetime import datetime, timedelta
from decimal import Decimal

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
django.setup()

from marketdata.models import OptionChain, MarketRecord

print("="*60)
print("Populating Sample OptionChain Data")
print("="*60)

# Get dates with market data
market_dates = MarketRecord.objects.filter(
    index="NIFTY"
).values_list('date', flat=True).distinct().order_by('-date')[:7]  # Last 7 days

if not market_dates:
    print("\n❌ No MarketRecord data found!")
    print("   Cannot generate sample option data without market data.")
    exit(1)

print(f"\nFound {len(market_dates)} days with market data")
print(f"Date range: {min(market_dates)} to {max(market_dates)}")

created_count = 0
skipped_count = 0

for target_date in market_dates:
    print(f"\nProcessing {target_date}...")
    
    # Get spot price for that date
    record = MarketRecord.objects.filter(
        index="NIFTY",
        date=target_date
    ).order_by("-hour").first()
    
    if not record:
        print(f"  ⚠️  No intraday data for {target_date}, skipping")
        skipped_count += 1
        continue
    
    spot = float(record.close)
    atm = int(round(spot / 50) * 50)
    
    print(f"  Spot: {spot:.2f}, ATM: {atm}")
    
    # Calculate expiry (next Thursday)
    days_to_thursday = (3 - target_date.weekday()) % 7
    if days_to_thursday == 0:
        days_to_thursday = 7
    expiry = target_date + timedelta(days=days_to_thursday)
    
    print(f"  Expiry: {expiry}")
    
    # Create option chain for ATM and nearby strikes
    strikes_created = 0
    for strike_offset in [-200, -150, -100, -50, 0, 50, 100, 150, 200]:
        strike = atm + strike_offset
        
        # Estimate premiums (rough approximation based on moneyness)
        # For CE: more valuable when spot > strike
        # For PE: more valuable when strike > spot
        distance = spot - strike
        
        if distance > 0:  # ITM Call, OTM Put
            call_premium = abs(distance) + 50  # Intrinsic + time value
            put_premium = 50 - (distance / 10)  # Time value only
        else:  # OTM Call, ITM Put
            call_premium = 50 + (distance / 10)  # Time value only
            put_premium = abs(distance) + 50  # Intrinsic + time value
        
        # Ensure minimum premium
        call_premium = max(10, call_premium)
        put_premium = max(10, put_premium)
        
        # Use get_or_create to avoid duplicates
        obj, created = OptionChain.objects.get_or_create(
            index="NIFTY",
            strike_price=strike,
            expiry_date=expiry,
            defaults={
                'call_ltp': Decimal(str(round(call_premium, 2))),
                'put_ltp': Decimal(str(round(put_premium, 2))),
                'call_oi': 100000,
                'put_oi': 100000,
                'timestamp': datetime.combine(target_date, datetime.min.time().replace(hour=10))
            }
        )
        
        if created:
            strikes_created += 1
    
    print(f"  ✓ Created {strikes_created} option chain entries")
    created_count += strikes_created

print("\n" + "="*60)
print(f"Summary: Created {created_count} option chain records")
print(f"Skipped {skipped_count} dates")
print("="*60)

# Verify
total_options = OptionChain.objects.filter(index="NIFTY").count()
print(f"\nTotal OptionChain records in database: {total_options}")
print("\n✓ Sample data populated successfully!")
print("\nNext step: Run historical plan generation")
print("python manage.py generate_past_trade_plans --days 7 --instrument NIFTY")
