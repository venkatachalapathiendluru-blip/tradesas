#!/usr/bin/env python
"""
Enrich Candlestick Pattern Data
Analyzes past patterns and adds success/failure and reaction data
"""

import os
import sys
import django
from datetime import timedelta

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
django.setup()

from marketdata.models import CandlestickPattern, MarketRecord

print("="*60)
print("Enriching Candlestick Pattern Data")
print("="*60)

# Get all patterns without success data
patterns = CandlestickPattern.objects.filter(success__isnull=True)
total = patterns.count()

print(f"\nFound {total} patterns to enrich")

if total == 0:
    print("No patterns need enrichment!")
    sys.exit(0)

enriched = 0
failed = 0

for pattern in patterns:
    try:
        # Get the pattern's date and price
        pattern_date = pattern.record.date
        pattern_close = float(pattern.record.close)
        
        # Look for market data 1-3 days after the pattern
        future_records = MarketRecord.objects.filter(
            index=pattern.record.index,
            date__gt=pattern_date,
            date__lte=pattern_date + timedelta(days=3),
            interval="1d"
        ).order_by("date")
        
        if not future_records.exists():
            # No future data yet
            continue
        
        # Get the next day's data
        next_day = future_records.first()
        next_close = float(next_day.close)
        
        # Calculate reaction
        change_pct = ((next_close - pattern_close) / pattern_close) * 100
        
        # Determine reaction direction
        if change_pct > 0.5:
            pattern.reaction_direction = "rise"
        elif change_pct < -0.5:
            pattern.reaction_direction = "fall"
        else:
            pattern.reaction_direction = "sideways"
        
        pattern.reaction_magnitude = abs(change_pct)
        
        # Determine success based on pattern type and reaction
        bullish_patterns = [
            'Hammer', 'Bullish Engulfing', 'Morning Star', 
            'Three White Soldiers', 'Piercing Line', 'Inverted Hammer'
        ]
        bearish_patterns = [
            'Shooting Star', 'Bearish Engulfing', 'Evening Star',
            'Three Black Crows', 'Dark Cloud Cover', 'Hanging Man'
        ]
        
        if pattern.pattern_type in bullish_patterns:
            # Bullish pattern should lead to rise
            pattern.success = (pattern.reaction_direction == "rise")
            pattern.trade_recommendation = "TAKE" if pattern.confidence > 65 else "WAIT"
        elif pattern.pattern_type in bearish_patterns:
            # Bearish pattern should lead to fall
            pattern.success = (pattern.reaction_direction == "fall")
            pattern.trade_recommendation = "AVOID" if pattern.confidence > 65 else "WAIT"
        else:
            # Neutral patterns (Doji, Harami)
            # Success if there's a clear move (not sideways)
            pattern.success = (pattern.reaction_direction != "sideways")
            pattern.trade_recommendation = "WAIT"
        
        # Add notes
        if pattern.success:
            pattern.notes = f"Pattern worked: {pattern.reaction_direction} {change_pct:.1f}%"
        else:
            pattern.notes = f"Pattern failed: Expected {'rise' if pattern.pattern_type in bullish_patterns else 'fall'}, got {pattern.reaction_direction}"
        
        pattern.save()
        enriched += 1
        
        print(f"✓ {pattern.pattern_type} on {pattern_date}: {pattern.reaction_direction} {change_pct:+.1f}% - {'Success' if pattern.success else 'Failed'}")
        
    except Exception as e:
        failed += 1
        print(f"✗ Error processing pattern {pattern.id}: {e}")

print("\n" + "="*60)
print(f"Enrichment Complete")
print(f"  Enriched: {enriched}")
print(f"  Failed: {failed}")
print(f"  Pending: {total - enriched - failed} (no future data yet)")
print("="*60)

print("\n💡 Now refresh the Pattern Insights page to see:")
print("   - Success rates (green/yellow/red)")
print("   - Reaction data (↑ rise, ↓ fall)")
print("   - Actionable recommendations (TAKE/AVOID/WAIT)")
print("   - Useful tendency analysis")
