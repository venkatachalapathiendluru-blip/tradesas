#!/usr/bin/env python
"""
Debug script for MarketState.from_dict method.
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
from mbie.schemas import MarketState, Identity, Price, FieldMeta, Provenance

def test_simple_from_dict():
    """Test from_dict with a simple MarketState."""
    print("Testing simple MarketState.from_dict...")

    # Create a simple MarketState manually
    identity = Identity(
        index="NIFTY",
        timestamp="2026-09-10T10:30:00+05:30",
        trading_date="2026-09-10"
    )

    price_ltp = FieldMeta(
        value=23500.50,
        provenance=Provenance(
            source="upstox",
            observed_at="2026-09-10T10:30:00+05:30",
            freshness="FRESH"
        )
    )

    price = Price(ltp=price_ltp)

    # Create MarketState
    original_state = MarketState(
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

    # Convert to dict
    state_dict = original_state.to_dict()
    print(f"Original state type: {type(original_state)}")
    print(f"State dict keys: {list(state_dict.keys())}")

    # Convert back from dict
    reconstructed_state = MarketState.from_dict(state_dict)
    print(f"Reconstructed state type: {type(reconstructed_state)}")
    print(f"Reconstructed state: {reconstructed_state}")

    # Check if it's actually a MarketState instance
    print(f"Is instance of MarketState: {isinstance(reconstructed_state, MarketState)}")

    # Try to access fields
    try:
        print(f"Index: {reconstructed_state.identity.index}")
        print(f"Price LTP: {reconstructed_state.price.ltp.value if reconstructed_state.price.ltp else 'None'}")
    except Exception as e:
        print(f"Error accessing fields: {e}")
        print(f"Reconstructed state dict: {reconstructed_state}")

if __name__ == "__main__":
    test_simple_from_dict()