#!/usr/bin/env python
"""
Test Identity dataclass construction from dict.
"""
import os
import sys
import django

# Setup Django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
sys.path.append('/home/venkat/trade/trading_assistant')
django.setup()

from mbie.schemas import Identity

def test_identity_construction():
    """Test constructing Identity from dict."""
    print("Testing Identity construction from dict...")

    identity_dict = {
        'index': 'NIFTY',
        'timestamp': '2026-09-10T10:30:00+05:30',
        'trading_date': '2026-09-10',
        'session_phase': None
    }

    print(f"Input dict: {identity_dict}")

    try:
        identity = Identity(**identity_dict)
        print(f"Constructed Identity: {identity}")
        print(f"Type: {type(identity)}")
        print(f"Index: {identity.index}")
        print(f"Timestamp: {identity.timestamp}")
        print(f"Trading date: {identity.trading_date}")
        print(f"Session phase: {identity.session_phase}")
    except Exception as e:
        print(f"Error constructing Identity: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    test_identity_construction()