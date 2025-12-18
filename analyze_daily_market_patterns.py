#!/usr/bin/env python
"""
Daily Market Pattern Analyzer
Analyzes market movement patterns for every day and categorizes them
"""

import os
import sys
import django

# Setup Django
sys.path.append('/home/venkat/Downloads/trading_assistant')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
django.setup()

from datetime import date, timedelta
from marketdata.models import MarketRecord, DailyMarketPattern
from django.db import transaction


def analyze_market_movement(record):
    """
    Analyze a single day's market movement and categorize it
    
    Returns:
        {
            'pattern_type': str,
            'trend': str,
            'volatility': str,
            'strength': float,
            'description': str
        }
    """
    open_price = float(record.open)
    high = float(record.high)
    low = float(record.low)
    close = float(record.close)
    
    # Calculate metrics
    body = close - open_price
    body_pct = (body / open_price) * 100
    range_size = high - low
    range_pct = (range_size / open_price) * 100
    
    upper_wick = high - max(open_price, close)
    lower_wick = min(open_price, close) - low
    
    # Determine pattern type
    pattern_type = "UNKNOWN"
    trend = "NEUTRAL"
    volatility = "LOW"
    strength = 0.0
    description = ""
    
    # 1. Strong Uptrend
    if body_pct > 1.5:
        pattern_type = "STRONG_UPTREND"
        trend = "BULLISH"
        volatility = "HIGH" if range_pct > 2.5 else "MEDIUM"
        strength = min(body_pct, 5.0)
        description = f"Strong bullish day with {body_pct:.2f}% gain. Market showed strong buying interest."
    
    # 2. Moderate Uptrend
    elif body_pct > 0.5:
        pattern_type = "MODERATE_UPTREND"
        trend = "BULLISH"
        volatility = "MEDIUM" if range_pct > 1.5 else "LOW"
        strength = body_pct
        description = f"Moderate uptrend with {body_pct:.2f}% gain. Buyers in control."
    
    # 3. Strong Downtrend
    elif body_pct < -1.5:
        pattern_type = "STRONG_DOWNTREND"
        trend = "BEARISH"
        volatility = "HIGH" if range_pct > 2.5 else "MEDIUM"
        strength = min(abs(body_pct), 5.0)
        description = f"Strong bearish day with {abs(body_pct):.2f}% loss. Heavy selling pressure."
    
    # 4. Moderate Downtrend
    elif body_pct < -0.5:
        pattern_type = "MODERATE_DOWNTREND"
        trend = "BEARISH"
        volatility = "MEDIUM" if range_pct > 1.5 else "LOW"
        strength = abs(body_pct)
        description = f"Moderate downtrend with {abs(body_pct):.2f}% loss. Sellers in control."
    
    # 5. Consolidation (small body, small range)
    elif abs(body_pct) < 0.3 and range_pct < 1.0:
        pattern_type = "TIGHT_CONSOLIDATION"
        trend = "NEUTRAL"
        volatility = "LOW"
        strength = 0.5
        description = f"Tight consolidation with {range_pct:.2f}% range. Market indecisive, low volatility."
    
    # 6. Wide Consolidation (small body, large range)
    elif abs(body_pct) < 0.5 and range_pct > 2.0:
        pattern_type = "WIDE_CONSOLIDATION"
        trend = "NEUTRAL"
        volatility = "HIGH"
        strength = range_pct / 2
        description = f"Wide range consolidation ({range_pct:.2f}%). High volatility but no clear direction."
    
    # 7. Bullish Reversal (opened down, closed up)
    elif open_price < record.prev_close and close > open_price and body_pct > 0.5:
        pattern_type = "BULLISH_REVERSAL"
        trend = "BULLISH"
        volatility = "MEDIUM"
        strength = body_pct
        description = f"Bullish reversal. Opened weak but recovered {body_pct:.2f}%. Buyers stepped in."
    
    # 8. Bearish Reversal (opened up, closed down)
    elif open_price > record.prev_close and close < open_price and body_pct < -0.5:
        pattern_type = "BEARISH_REVERSAL"
        trend = "BEARISH"
        volatility = "MEDIUM"
        strength = abs(body_pct)
        description = f"Bearish reversal. Opened strong but fell {abs(body_pct):.2f}%. Sellers took control."
    
    # 9. Breakout Up (new high with strong close)
    elif high > record.prev_high and close > (high - range_size * 0.3):
        pattern_type = "BREAKOUT_UP"
        trend = "BULLISH"
        volatility = "HIGH"
        strength = body_pct if body_pct > 0 else range_pct / 2
        description = f"Upside breakout. Made new high and closed strong. Bullish momentum."
    
    # 10. Breakout Down (new low with weak close)
    elif low < record.prev_low and close < (low + range_size * 0.3):
        pattern_type = "BREAKOUT_DOWN"
        trend = "BEARISH"
        volatility = "HIGH"
        strength = abs(body_pct) if body_pct < 0 else range_pct / 2
        description = f"Downside breakdown. Made new low and closed weak. Bearish momentum."
    
    # 11. Default consolidation
    else:
        pattern_type = "CONSOLIDATION"
        trend = "NEUTRAL"
        volatility = "LOW" if range_pct < 1.5 else "MEDIUM"
        strength = range_pct / 3
        description = f"Consolidation day with {range_pct:.2f}% range. No clear trend."
    
    return {
        'pattern_type': pattern_type,
        'trend': trend,
        'volatility': volatility,
        'strength': round(strength, 2),
        'description': description,
        'body_pct': round(body_pct, 2),
        'range_pct': round(range_pct, 2),
    }


def get_expectation_from_history(pattern_type, instrument, lookback_days=90):
    """
    Based on historical occurrences of this pattern, what happened next?
    """
    from django.db.models import Avg, Count
    
    # Get historical patterns of this type
    historical = DailyMarketPattern.objects.filter(
        pattern_type=pattern_type,
        instrument=instrument,
        date__gte=date.today() - timedelta(days=lookback_days)
    ).exclude(next_day_result='PENDING')
    
    total = historical.count()
    if total == 0:
        return {
            'expectation': 'UNKNOWN',
            'confidence': 0,
            'description': 'Not enough historical data for this pattern.'
        }
    
    # Count outcomes
    up_count = historical.filter(next_day_result='UP').count()
    down_count = historical.filter(next_day_result='DOWN').count()
    flat_count = historical.filter(next_day_result='FLAT').count()
    
    up_pct = (up_count / total) * 100
    down_pct = (down_count / total) * 100
    
    # Determine expectation
    if up_pct > 60:
        expectation = 'BULLISH'
        confidence = up_pct
        description = f"Historically, this pattern led to UP move {up_pct:.0f}% of the time ({up_count}/{total})."
    elif down_pct > 60:
        expectation = 'BEARISH'
        confidence = down_pct
        description = f"Historically, this pattern led to DOWN move {down_pct:.0f}% of the time ({down_count}/{total})."
    elif up_pct > 45 and up_pct > down_pct:
        expectation = 'SLIGHTLY_BULLISH'
        confidence = up_pct
        description = f"Slightly bullish tendency. UP {up_pct:.0f}% vs DOWN {down_pct:.0f}% ({total} occurrences)."
    elif down_pct > 45 and down_pct > up_pct:
        expectation = 'SLIGHTLY_BEARISH'
        confidence = down_pct
        description = f"Slightly bearish tendency. DOWN {down_pct:.0f}% vs UP {up_pct:.0f}% ({total} occurrences)."
    else:
        expectation = 'NEUTRAL'
        confidence = 50
        description = f"Mixed signals. UP {up_pct:.0f}%, DOWN {down_pct:.0f}%, FLAT {flat_count} ({total} occurrences)."
    
    return {
        'expectation': expectation,
        'confidence': round(confidence, 1),
        'description': description,
        'sample_size': total,
        'up_count': up_count,
        'down_count': down_count,
        'flat_count': flat_count,
    }


@transaction.atomic
def analyze_and_store(days=90, instrument='NIFTY'):
    """
    Analyze market patterns for the last N days and store them
    """
    end_date = date.today()
    start_date = end_date - timedelta(days=days)
    
    # Get market records
    records = MarketRecord.objects.filter(
        index=instrument,
        date__gte=start_date,
        date__lte=end_date
    ).order_by('date')
    
    print(f"\n{'='*60}")
    print(f"Analyzing Daily Market Patterns")
    print(f"{'='*60}")
    print(f"Instrument: {instrument}")
    print(f"Date Range: {start_date} to {end_date}")
    print(f"Records Found: {records.count()}")
    print(f"{'='*60}\n")
    
    analyzed_count = 0
    updated_count = 0
    
    # Add prev_close, prev_high, prev_low to records
    records_list = list(records)
    for i, record in enumerate(records_list):
        if i > 0:
            record.prev_close = records_list[i-1].close
            record.prev_high = records_list[i-1].high
            record.prev_low = records_list[i-1].low
        else:
            record.prev_close = record.open
            record.prev_high = record.high
            record.prev_low = record.low
    
    for i, record in enumerate(records_list):
        # Analyze this day
        analysis = analyze_market_movement(record)
        
        # Determine next day result (if available)
        next_day_result = 'PENDING'
        next_day_change_pct = None
        
        if i < len(records_list) - 1:
            next_record = records_list[i + 1]
            next_change = float(next_record.close) - float(record.close)
            next_day_change_pct = (next_change / float(record.close)) * 100
            
            if next_day_change_pct > 0.3:
                next_day_result = 'UP'
            elif next_day_change_pct < -0.3:
                next_day_result = 'DOWN'
            else:
                next_day_result = 'FLAT'
        
        # Get or create pattern record
        pattern, created = DailyMarketPattern.objects.get_or_create(
            date=record.date,
            instrument=instrument,
            defaults={
                'pattern_type': analysis['pattern_type'],
                'trend': analysis['trend'],
                'volatility': analysis['volatility'],
                'strength': analysis['strength'],
                'description': analysis['description'],
                'body_pct': analysis['body_pct'],
                'range_pct': analysis['range_pct'],
                'next_day_result': next_day_result,
                'next_day_change_pct': next_day_change_pct,
            }
        )
        
        if not created:
            # Update existing
            pattern.pattern_type = analysis['pattern_type']
            pattern.trend = analysis['trend']
            pattern.volatility = analysis['volatility']
            pattern.strength = analysis['strength']
            pattern.description = analysis['description']
            pattern.body_pct = analysis['body_pct']
            pattern.range_pct = analysis['range_pct']
            pattern.next_day_result = next_day_result
            pattern.next_day_change_pct = next_day_change_pct
            pattern.save()
            updated_count += 1
        
        analyzed_count += 1
        
        # Print progress
        if analyzed_count % 10 == 0:
            print(f"✓ Analyzed {analyzed_count} days...")
    
    print(f"\n{'='*60}")
    print(f"Analysis Complete")
    print(f"  Total Analyzed: {analyzed_count}")
    print(f"  New Records: {analyzed_count - updated_count}")
    print(f"  Updated Records: {updated_count}")
    print(f"{'='*60}\n")
    
    # Show pattern distribution
    from collections import Counter
    pattern_counts = Counter()
    for record in records_list:
        analysis = analyze_market_movement(record)
        pattern_counts[analysis['pattern_type']] += 1
    
    print("Pattern Distribution:")
    print("-" * 60)
    for pattern, count in pattern_counts.most_common():
        pct = (count / len(records_list)) * 100
        print(f"  {pattern:25s}: {count:3d} ({pct:5.1f}%)")
    print("-" * 60)


if __name__ == '__main__':
    import argparse
    
    parser = argparse.ArgumentParser(description='Analyze daily market patterns')
    parser.add_argument('--days', type=int, default=90, help='Number of days to analyze')
    parser.add_argument('--instrument', type=str, default='NIFTY', help='Instrument to analyze')
    
    args = parser.parse_args()
    
    analyze_and_store(days=args.days, instrument=args.instrument)
