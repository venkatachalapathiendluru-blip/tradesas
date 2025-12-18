#!/usr/bin/env python
"""Check if historical market data exists"""

import os
import django
from datetime import date, timedelta

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
django.setup()

from marketdata.models import MarketRecord, OptionChain, SniperLevel, FiiDiiRecord

print("="*60)
print("Historical Market Data Check")
print("="*60)

# Check date range
end_date = date.today()
start_date = end_date - timedelta(days=30)

print(f"\nChecking data from {start_date} to {end_date}")

# Check MarketRecord
print("\n1. MarketRecord (price data):")
market_records = MarketRecord.objects.filter(
    index="NIFTY",
    date__gte=start_date,
    date__lte=end_date
)
print(f"   Total records: {market_records.count()}")
if market_records.exists():
    print(f"   Date range: {market_records.first().date} to {market_records.last().date}")
    print(f"   Intervals available: {list(market_records.values_list('interval', flat=True).distinct())}")
else:
    print("   ❌ No MarketRecord data found!")

# Check OptionChain
print("\n2. OptionChain (option prices):")
option_chain = OptionChain.objects.filter(
    index="NIFTY",
    timestamp__date__gte=start_date,
    timestamp__date__lte=end_date
)
print(f"   Total records: {option_chain.count()}")
if option_chain.exists():
    print(f"   Date range: {option_chain.first().timestamp.date()} to {option_chain.last().timestamp.date()}")
else:
    print("   ❌ No OptionChain data found!")

# Check SniperLevel
print("\n3. SniperLevel (breakout levels):")
sniper = SniperLevel.objects.filter(
    index="NIFTY",
    date__gte=start_date,
    date__lte=end_date
)
print(f"   Total records: {sniper.count()}")
if sniper.exists():
    print(f"   Date range: {sniper.first().date} to {sniper.last().date}")
else:
    print("   ⚠️  No SniperLevel data (optional)")

# Check FiiDiiRecord
print("\n4. FiiDiiRecord (institutional flow):")
fii_dii = FiiDiiRecord.objects.filter(
    date__gte=start_date,
    date__lte=end_date
)
print(f"   Total records: {fii_dii.count()}")
if fii_dii.exists():
    print(f"   Date range: {fii_dii.first().date} to {fii_dii.last().date}")
else:
    print("   ⚠️  No FiiDiiRecord data (optional)")

# Summary
print("\n" + "="*60)
print("Summary")
print("="*60)

has_market_data = market_records.exists()
has_option_data = option_chain.exists()

if has_market_data and has_option_data:
    print("✓ You have the minimum required data to generate historical plans!")
    print("\nRun this command:")
    print("python manage.py generate_past_trade_plans --days 7 --instrument NIFTY")
elif has_market_data and not has_option_data:
    print("⚠️  You have MarketRecord data but NO OptionChain data")
    print("   Historical plan generation needs option prices to work properly.")
    print("\n   The command will run but may skip days without option data.")
elif not has_market_data:
    print("❌ No MarketRecord data found!")
    print("   You need to populate historical market data first.")
    print("\n   Steps:")
    print("   1. Run your market data collection scripts")
    print("   2. Ensure data exists for NIFTY index")
    print("   3. Then run: python manage.py generate_past_trade_plans")

print("="*60)
