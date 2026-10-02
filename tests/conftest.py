import copy
import os

import pytest
from decimal import Decimal


@pytest.fixture(autouse=True, scope="session")
def _isolated_test_cache():
    """Run every test against a separate Redis DB, never the live app cache.

    Several tests call ``cache.clear()``. With the default settings that hit
    redis db 2 — the same cache the running app uses — which wiped the live
    Upstox access token (and every cached quote) whenever the suite ran, so a
    freshly connected feed silently fell back to synthetic data. Same backend
    (django-redis) so Redis-only helpers still work; different DB + prefix.
    """
    from django.conf import settings
    from django.test import override_settings

    caches = copy.deepcopy(settings.CACHES)
    caches["default"]["LOCATION"] = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15")
    caches["default"]["KEY_PREFIX"] = "ta_test"
    with override_settings(CACHES=caches):
        yield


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
