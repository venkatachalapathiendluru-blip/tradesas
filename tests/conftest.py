import pytest
from decimal import Decimal


@pytest.fixture
def sample_strike_params():
    return {
        "spot_price": 18500.0,
        "index": "NIFTY",
        "signal_type": "BUY_CE",
    }


@pytest.fixture
def sample_pe_strike_params():
    return {
        "spot_price": 18500.0,
        "index": "NIFTY",
        "signal_type": "BUY_PE",
    }


@pytest.fixture
def sample_banknifty_strike_params():
    return {
        "spot_price": 44000.0,
        "index": "BANKNIFTY",
        "signal_type": "BUY_CE",
    }


@pytest.fixture
def sample_sensex_strike_params():
    return {
        "spot_price": 62000.0,
        "index": "SENSEX",
        "signal_type": "BUY_PE",
    }


@pytest.fixture
def sample_targets():
    return [150.0, 200.0, 300.0]


@pytest.fixture
def sample_signal_kwargs():
    from datetime import date

    return {
        "index": "NIFTY",
        "from_trend": "Bearish",
        "to_trend": "Bullish",
        "confidence_score": 75,
        "predicted_success_rate": Decimal("65.0"),
        "drawdown_pct": Decimal("15.0"),
        "reversal_date": date.today(),
    }
