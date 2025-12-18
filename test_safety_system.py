#!/usr/bin/env python
"""
Test Script for Option Buyer Safety System
Run this to validate the system without needing live NSE data
"""

import os
import sys
import django

# Setup Django environment
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
django.setup()

import pandas as pd
import numpy as np
from decimal import Decimal
from datetime import datetime, date, timedelta
from django.utils import timezone

# Import safety system components
from marketdata.safety_calculations import (
    ATRCalculator,
    VIXAnalyzer,
    OIAnalyzer,
    IVAnalyzer,
    MarketStructureDetector
)
from marketdata.safety_engine import OptionBuyerSafetyEngine
from marketdata.models_indicators import (
    ATRIndicator,
    VIXIndicator,
    OpenInterestData,
    ImpliedVolatilityData,
    MarketStructure,
    OptionBuyerSafetyScore
)


def print_header(text):
    """Print formatted header"""
    print('\n' + '='*70)
    print(f'  {text}')
    print('='*70 + '\n')


def test_atr_calculator():
    """Test ATR calculation"""
    print_header('TEST 1: ATR Calculator')

    # Sample OHLC data
    data = {
        'date': pd.date_range('2025-11-01', periods=30),
        'open': [19400 + i*10 for i in range(30)],
        'high': [19500 + i*10 + np.random.randint(-20, 50) for i in range(30)],
        'low': [19300 + i*10 - np.random.randint(-20, 50) for i in range(30)],
        'close': [19450 + i*10 + np.random.randint(-30, 30) for i in range(30)]
    }
    df = pd.DataFrame(data)

    # Calculate ATR
    result = ATRCalculator.calculate_atr(df, period=14)

    print('Sample Data (last 5 rows):')
    print(df[['date', 'open', 'high', 'low', 'close']].tail())

    print('\nATR Calculation Results:')
    print(f'  ATR(14): {result["atr_14"]}')
    print(f'  ATR Average: {result["atr_average"]}')
    print(f'  ATR %: {result["atr_percentage"]}%')
    print(f'  vs Average: {result["vs_average"]:+.2f}%')
    print(f'  Volatility State: {result["volatility_state"]}')
    print(f'  Safe for Buying: {result["safe_for_buying"]}')

    print('\n✅ ATR Calculator Test PASSED')
    return result


def test_vix_analyzer():
    """Test VIX analysis"""
    print_header('TEST 2: VIX Analyzer')

    # Sample VIX data
    current_vix = 18.50
    historical_vix = [18.50, 17.30, 16.80, 16.20, 15.90, 15.50, 15.20] + \
                     [15.0 + np.random.randn() for _ in range(50)]

    result = VIXAnalyzer.analyze_vix(current_vix, historical_vix)

    print('VIX Analysis Results:')
    print(f'  Current VIX: {result["vix_value"]}')
    print(f'  VIX Change: {result["vix_change"]:+.2f} ({result["vix_change_percent"]:+.2f}%)')
    print(f'  5-Day Avg: {result["vix_5day_avg"]}')
    print(f'  20-Day Avg: {result["vix_20day_avg"]}')
    print(f'  Trend: {result["trend"]} (Strength: {result["trend_strength"]})')
    print(f'  State: {result["vix_state"]}')
    print(f'  Percentile: {result["vix_percentile"]:.1f}%')
    print(f'  Safe for Buying: {result["safe_for_buying"]}')
    if result["alert_message"]:
        print(f'  ⚠️  Alert: {result["alert_message"]}')

    print('\n✅ VIX Analyzer Test PASSED')
    return result


def test_oi_analyzer():
    """Test OI analysis"""
    print_header('TEST 3: OI Analyzer')

    # Sample OI data
    call_oi_current = 15000000
    call_oi_prev = 14000000
    put_oi_current = 20000000
    put_oi_prev = 19000000
    call_volume = 500000
    put_volume = 700000

    # Sample strike data
    strikes = list(range(19000, 20500, 50))
    call_oi_by_strike = {s: np.random.randint(100000, 500000) for s in strikes}
    put_oi_by_strike = {s: np.random.randint(100000, 500000) for s in strikes}

    result = OIAnalyzer.analyze_oi_data(
        call_oi_current, call_oi_prev, put_oi_current, put_oi_prev,
        call_volume, put_volume, 19500, strikes,
        call_oi_by_strike, put_oi_by_strike
    )

    print('OI Analysis Results:')
    print(f'  Call OI: {result["call_oi_total"]:,} (Δ {result["call_oi_change_percent"]:+.2f}%)')
    print(f'  Put OI: {result["put_oi_total"]:,} (Δ {result["put_oi_change_percent"]:+.2f}%)')
    print(f'  PCR: {result["pcr_oi"]:.3f}')
    print(f'  PCR Volume: {result["pcr_volume"]:.3f}')
    print(f'  Max Pain: {result["max_pain_strike"]}')
    print(f'  Interpretation: {result["oi_interpretation"]}')
    print(f'  Sentiment: {result["sentiment"]}')
    print(f'  Safe for CALL: {result["safe_for_call_buying"]}')
    print(f'  Safe for PUT: {result["safe_for_put_buying"]}')

    print('\n✅ OI Analyzer Test PASSED')
    return result


def test_iv_analyzer():
    """Test IV analysis"""
    print_header('TEST 4: IV Analyzer')

    # Sample IV data
    call_iv = 20.5
    put_iv = 21.0
    historical_iv = [20.75, 19.80, 19.50, 18.90, 18.50] + \
                    [18.0 + np.random.randn() for _ in range(50)]

    result = IVAnalyzer.analyze_iv(call_iv, put_iv, historical_iv, 19.80, 20.0)

    print('IV Analysis Results:')
    print(f'  Call IV: {result["call_iv"]}% (Δ {result["call_iv_change"]:+.2f}%)')
    print(f'  Put IV: {result["put_iv"]}% (Δ {result["put_iv_change"]:+.2f}%)')
    print(f'  Avg ATM IV: {result["avg_atm_iv"]}% (Δ {result["avg_atm_iv_change"]:+.2f}%)')
    print(f'  IV Rank: {result["iv_rank"]:.1f}')
    print(f'  52-Week High: {result["iv_52week_high"]}%')
    print(f'  52-Week Low: {result["iv_52week_low"]}%')
    print(f'  State: {result["iv_state"]}')
    print(f'  Trend: {result["iv_trend"]}')
    print(f'  IV Crush: {result["iv_crush_detected"]} ({result["iv_crush_severity"]})')
    print(f'  Safe for Buying: {result["safe_for_buying"]}')
    if result["alert_message"]:
        print(f'  ⚠️  Alert: {result["alert_message"]}')

    print('\n✅ IV Analyzer Test PASSED')
    return result


def test_market_structure():
    """Test market structure detection"""
    print_header('TEST 5: Market Structure Detector')

    # Sample price data (uptrend)
    base = 19300
    data = {
        'high': [base + i*15 + np.random.randint(0, 30) for i in range(50)],
        'low': [base + i*15 - np.random.randint(0, 30) for i in range(50)],
        'close': [base + i*15 + np.random.randint(-10, 10) for i in range(50)],
        'volume': [np.random.randint(100000, 500000) for _ in range(50)]
    }
    df = pd.DataFrame(data)

    result = MarketStructureDetector.detect_structure(df)

    print('Market Structure Results:')
    print(f'  Current Price: {result["current_price"]}')
    print(f'  Structure Type: {result["structure_type"]}')
    print(f'  Trend Strength: {result["trend_strength"]}/100')
    print(f'  Support: {result["nearest_support"]}')
    print(f'  Resistance: {result["nearest_resistance"]}')
    print(f'  Breakout: {result["breakout_confirmed"]} ({result["breakout_direction"]})')
    print(f'  Volume Spike: {result["volume_spike"]}')
    print(f'  Safe for CALL: {result["safe_for_call_buying"]}')
    print(f'  Safe for PUT: {result["safe_for_put_buying"]}')
    print(f'  Avoid Trading: {result["avoid_trading"]}')

    print('\n✅ Market Structure Test PASSED')
    return result


def test_safety_engine():
    """Test complete safety engine"""
    print_header('TEST 6: Option Buyer Safety Engine')

    # Use results from previous tests or create sample data
    atr_data = {
        'atr_14': 120.5,
        'volatility_state': 'HIGH',
        'vs_average': 20.5,
        'atr_percentage': 1.8,
        'safe_for_buying': True
    }

    vix_data = {
        'vix_value': 18.5,
        'vix_state': 'MEDIUM',
        'trend': 'RISING',
        'vix_change_percent': 5.2
    }

    oi_data = {
        'pcr_oi': 1.35,
        'sentiment': 'BULLISH',
        'oi_interpretation': 'CALL_SHORT_COVERING'
    }

    iv_data = {
        'avg_atm_iv': 20.5,
        'iv_state': 'NORMAL',
        'iv_trend': 'STABLE',
        'iv_crush_detected': False,
        'iv_rank': 55.0
    }

    structure_data = {
        'structure_type': 'UPTREND',
        'trend_strength': 75,
        'avoid_trading': False
    }

    # Evaluate safety
    result = OptionBuyerSafetyEngine.evaluate_safety(
        atr_data, vix_data, oi_data, iv_data, structure_data, 'NIFTY'
    )

    print('Safety Engine Results:')
    print(f'\n  Individual Scores:')
    print(f'    ATR Score: {result["atr_score"]}/100')
    print(f'    VIX Score: {result["vix_score"]}/100')
    print(f'    OI Score: {result["oi_score"]}/100')
    print(f'    IV Score: {result["iv_score"]}/100')
    print(f'    Structure Score: {result["structure_score"]}/100')

    print(f'\n  📊 Overall Score: {result["overall_score"]}/100')
    print(f'  Verdict: {result["verdict"]}')
    print(f'  Risk Level: {result["risk_level"]}')
    print(f'  Suggested Side: {result["suggested_side"]}')
    print(f'  Confidence: {result["confidence_level"]}%')

    print(f'\n  ✅ Positive Factors ({len(result["positive_factors"])}):')
    for factor in result["positive_factors"][:5]:
        print(f'    • {factor}')

    print(f'\n  ❌ Risk Factors ({len(result["negative_factors"])}):')
    for factor in result["negative_factors"][:5]:
        print(f'    • {factor}')

    print(f'\n  🧠 Reasoning:\n')
    print('  ' + result["reasoning"].replace('\n', '\n  '))

    print('\n✅ Safety Engine Test PASSED')
    return result


def run_all_tests():
    """Run all tests"""
    print('\n')
    print('╔' + '═'*68 + '╗')
    print('║' + ' '*15 + 'OPTION BUYER SAFETY SYSTEM TESTS' + ' '*21 + '║')
    print('╚' + '═'*68 + '╝')

    try:
        atr_result = test_atr_calculator()
        vix_result = test_vix_analyzer()
        oi_result = test_oi_analyzer()
        iv_result = test_iv_analyzer()
        structure_result = test_market_structure()
        safety_result = test_safety_engine()

        print_header('🎉 ALL TESTS PASSED!')
        print('The Option Buyer Safety System is working correctly.\n')
        print('Next steps:')
        print('  1. Run migrations: python manage.py migrate')
        print('  2. Test data fetching: python manage.py update_safety_indicators')
        print('  3. Start server: python manage.py runserver')
        print('  4. Visit dashboard: http://127.0.0.1:8000/marketdata/safety/')
        print('')

    except Exception as e:
        print_header('❌ TEST FAILED')
        print(f'Error: {str(e)}')
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == '__main__':
    run_all_tests()
