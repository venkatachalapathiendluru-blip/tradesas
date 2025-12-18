#!/usr/bin/env python
"""
Quick script to populate test data for Option Buyer Safety System
Run this to see the dashboard in action with sample data
"""

import os
import sys
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
django.setup()

from decimal import Decimal
from datetime import date, datetime
from django.utils import timezone
from marketdata.models_indicators import *
from marketdata.safety_engine import OptionBuyerSafetyEngine

print("🔄 Populating test data for Option Buyer Safety System...")
print("="*70)

today = date.today()
now = timezone.now()

# 1. Create or update ATR data
print("\n1️⃣  Creating ATR data...")
atr, created = ATRIndicator.objects.update_or_create(
    index='NIFTY',
    date=today,
    interval='1d',
    defaults={
        'atr_value': Decimal('185.50'),
        'atr_14': Decimal('185.50'),
        'atr_average': Decimal('160.00'),
        'atr_percentage': Decimal('0.95'),
        'vs_average': Decimal('15.94'),  # 15.94% above average
        'current_day_movement': Decimal('120.50'),
        'movement_vs_atr': Decimal('64.96'),
        'volatility_state': 'NORMAL',
        'safe_for_buying': True
    }
)
print(f"   ✅ ATR: {atr.atr_14} ({atr.volatility_state})")

# 2. Create or update VIX data
print("\n2️⃣  Creating VIX data...")
vix, created = VIXIndicator.objects.update_or_create(
    date=today,
    defaults={
        'vix_value': Decimal('16.50'),
        'vix_change': Decimal('0.80'),
        'vix_change_percent': Decimal('5.10'),
        'vix_5day_avg': Decimal('15.80'),
        'vix_20day_avg': Decimal('15.20'),
        'vix_52week_high': Decimal('25.00'),
        'vix_52week_low': Decimal('10.50'),
        'vix_percentile': Decimal('45.00'),
        'trend': 'RISING',
        'trend_strength': 51,
        'vix_state': 'MEDIUM',
        'safe_for_buying': True,
        'alert_message': ''
    }
)
print(f"   ✅ VIX: {vix.vix_value} ({vix.trend}, {vix.vix_state})")

# 3. Create or update OI data
print("\n3️⃣  Creating Open Interest data...")
oi, created = OpenInterestData.objects.update_or_create(
    index='NIFTY',
    timestamp=now,
    expiry_date=date(2025, 12, 5),  # Next Thursday
    defaults={
        'date': today,
        'spot_price': Decimal('19500.00'),
        'atm_strike': 19500,
        'call_oi_total': 15000000,
        'call_oi_change': 500000,
        'call_oi_change_percent': Decimal('3.45'),
        'put_oi_total': 18000000,
        'put_oi_change': 800000,
        'put_oi_change_percent': Decimal('4.65'),
        'pcr_oi': Decimal('1.200'),
        'pcr_volume': Decimal('1.150'),
        'call_volume_total': 450000,
        'call_volume_change': 50000,
        'put_volume_total': 520000,
        'put_volume_change': 80000,
        'max_pain_strike': 19450,
        'oi_interpretation': 'PUT_BUILDUP',
        'sentiment': 'BULLISH',
        'safe_for_call_buying': True,
        'safe_for_put_buying': False,
        'notes': 'PCR above 1.2 indicates bullish sentiment'
    }
)
print(f"   ✅ OI: PCR={oi.pcr_oi}, Sentiment={oi.sentiment}")

# 4. Create or update IV data
print("\n4️⃣  Creating Implied Volatility data...")
iv, created = ImpliedVolatilityData.objects.update_or_create(
    index='NIFTY',
    timestamp=now,
    expiry_date=date(2025, 12, 5),
    defaults={
        'date': today,
        'spot_price': Decimal('19500.00'),
        'atm_strike': 19500,
        'call_iv': Decimal('18.50'),
        'call_iv_change': Decimal('1.20'),
        'call_iv_percentile': Decimal('52.00'),
        'put_iv': Decimal('19.00'),
        'put_iv_change': Decimal('1.50'),
        'put_iv_percentile': Decimal('55.00'),
        'avg_atm_iv': Decimal('18.75'),
        'avg_atm_iv_change': Decimal('1.35'),
        'iv_rank': Decimal('48.50'),
        'iv_52week_high': Decimal('28.00'),
        'iv_52week_low': Decimal('12.00'),
        'iv_state': 'NORMAL',
        'iv_trend': 'RISING',
        'iv_crush_detected': False,
        'iv_crush_severity': 'NONE',
        'safe_for_buying': True,
        'alert_message': ''
    }
)
print(f"   ✅ IV: {iv.avg_atm_iv}% ({iv.iv_trend}, {iv.iv_state})")

# 5. Create or update Market Structure
print("\n5️⃣  Creating Market Structure data...")
structure, created = MarketStructure.objects.update_or_create(
    index='NIFTY',
    date=today,
    interval='5m',
    defaults={
        'current_price': Decimal('19500.00'),
        'last_higher_high': Decimal('19550.00'),
        'last_higher_low': Decimal('19450.00'),
        'last_lower_high': None,
        'last_lower_low': None,
        'structure_type': 'UPTREND',
        'trend_strength': 70,
        'nearest_support': Decimal('19420.00'),
        'nearest_resistance': Decimal('19580.00'),
        'breakout_level': None,
        'breakout_confirmed': False,
        'breakout_direction': 'NONE',
        'consolidation_upper': None,
        'consolidation_lower': None,
        'consolidation_duration': 0,
        'volume_spike': False,
        'volume_vs_average': Decimal('1.15'),
        'safe_for_call_buying': True,
        'safe_for_put_buying': False,
        'avoid_trading': False,
        'structure_notes': 'Clear uptrend with higher highs and higher lows'
    }
)
print(f"   ✅ Structure: {structure.structure_type} (Strength: {structure.trend_strength}/100)")

# 6. Calculate Safety Score
print("\n6️⃣  Calculating Safety Score...")

atr_data = {
    'atr_14': float(atr.atr_14),
    'volatility_state': atr.volatility_state,
    'vs_average': float(atr.vs_average),
    'atr_percentage': float(atr.atr_percentage),
    'safe_for_buying': atr.safe_for_buying
}

vix_data = {
    'vix_value': float(vix.vix_value),
    'vix_state': vix.vix_state,
    'trend': vix.trend,
    'vix_change_percent': float(vix.vix_change_percent)
}

oi_data = {
    'pcr_oi': float(oi.pcr_oi),
    'sentiment': oi.sentiment,
    'oi_interpretation': oi.oi_interpretation
}

iv_data = {
    'avg_atm_iv': float(iv.avg_atm_iv),
    'iv_state': iv.iv_state,
    'iv_trend': iv.iv_trend,
    'iv_crush_detected': iv.iv_crush_detected,
    'iv_rank': float(iv.iv_rank)
}

structure_data = {
    'structure_type': structure.structure_type,
    'trend_strength': structure.trend_strength,
    'avoid_trading': structure.avoid_trading
}

# Calculate safety score
safety_result = OptionBuyerSafetyEngine.evaluate_safety(
    atr_data, vix_data, oi_data, iv_data, structure_data, 'NIFTY'
)

# Save safety score
safety_score = OptionBuyerSafetyScore.objects.create(
    index='NIFTY',
    timestamp=now,
    date=today,
    atr_score=safety_result['atr_score'],
    vix_score=safety_result['vix_score'],
    oi_score=safety_result['oi_score'],
    iv_score=safety_result['iv_score'],
    structure_score=safety_result['structure_score'],
    overall_score=safety_result['overall_score'],
    verdict=safety_result['verdict'],
    risk_level=safety_result['risk_level'],
    suggested_side=safety_result['suggested_side'],
    reasoning=safety_result['reasoning'],
    positive_factors=safety_result['positive_factors'],
    negative_factors=safety_result['negative_factors'],
    confidence_level=safety_result['confidence_level'],
    atr_data=atr,
    vix_data=vix,
    oi_data=oi,
    iv_data=iv,
    structure_data=structure
)

print(f"   ✅ Safety Score: {safety_score.overall_score}/100")
print(f"   Verdict: {safety_score.verdict}")
print(f"   Risk: {safety_score.risk_level}")
print(f"   Suggested: {safety_score.suggested_side}")

print("\n" + "="*70)
print("✅ Test data populated successfully!")
print("="*70)
print("\n🌐 Now visit:")
print("   Dashboard: http://127.0.0.1:8000/marketdata/safety/")
print("   API: http://127.0.0.1:8000/api/safety-dashboard/?index=NIFTY")
print("\n📊 Individual Scores:")
print(f"   ATR: {safety_score.atr_score}/100")
print(f"   VIX: {safety_score.vix_score}/100")
print(f"   OI: {safety_score.oi_score}/100")
print(f"   IV: {safety_score.iv_score}/100")
print(f"   Structure: {safety_score.structure_score}/100")
print("")
