#!/usr/bin/env python
"""
Test script for Historical Market Memory implementation.
"""
import os
import sys
import django
from datetime import datetime

# Setup Django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
sys.path.append('/home/venkat/trade/trading_assistant')
django.setup()

# Now test the imports
from mbie.models import HistoricalMarketState
from mbie.schemas import MarketState, Identity, Price, FieldMeta, Provenance
from mbie.services import persist_market_state, get_latest_market_states

def test_basic_functionality():
    """Test basic persistence and retrieval functionality."""
    print("Testing Historical Market Memory implementation...")

    # Create a simple MarketState for testing
    identity = Identity(
        index="NIFTY",
        timestamp="2026-09-10T10:30:00+05:30",
        trading_date="2026-09-10"
    )

    price = Price(
        ltp=FieldMeta(
            value=23500.50,
            provenance=Provenance(
                source="upstox",
                observed_at="2026-09-10T10:30:00+05:30",
                freshness="FRESH"
            )
        )
    )

    # Create a minimal MarketState
    market_state = MarketState(
        identity=identity,
        price=price,
        market_structure=None,
        vwap_profile=None,
        options=None,
        orderflow=None,
        traps=None,
        institutional=None,
        signal_context=None,
        data_quality=None
    )

    # Test persistence
    print("Testing persistence...")
    obj, created = persist_market_state(market_state)
    print(f"Persisted state: {obj}")
    print(f"Created: {created}")

    # Test retrieval
    print("\nTesting retrieval...")
    latest_states = get_latest_market_states("NIFTY", limit=5)
    print(f"Retrieved {len(latest_states)} states")
    for state in latest_states:
        print(f"  - {state.index} @ {state.timestamp}")

    # Test round-trip
    print("\nTesting round-trip reconstruction...")
    if latest_states:
        latest = latest_states[0]
        print(f"Latest state state_json type: {type(latest.state_json)}")
        print(f"Latest state state_json keys: {list(latest.state_json.keys()) if isinstance(latest.state_json, dict) else 'Not a dict'}")
        reconstructed = latest.get_market_state()
        print(f"Reconstructed type: {type(reconstructed)}")
        if hasattr(reconstructed, 'identity'):
            print(f"Reconstructed index: {reconstructed.identity.index}")
            print(f"Reconstructed timestamp: {reconstructed.identity.timestamp}")
            if reconstructed.price.ltp:
                print(f"Reconstructed LTP: {reconstructed.price.ltp.value}")
        else:
            print(f"Reconstructed object: {reconstructed}")

    print("\nAll tests completed successfully!")

if __name__ == "__main__":
    test_basic_functionality()