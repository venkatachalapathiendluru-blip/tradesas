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
        # django-ratelimit counters live in this (persistent) cache. Without a
        # reset they carry over between pytest runs: after a few full-suite runs
        # in the same hour the 120/h AI-chat limit is spent and ~40 tests get a
        # 403 page instead of JSON.
        from django.core.cache import cache

        try:
            cache.delete_pattern("rl:*")
            # Same-day contract claims (quote_gate.claim_daily_contract) also
            # persist: a second run on the same day saw every test contract as
            # "already claimed" and the live-order idempotency tests failed.
            cache.delete_pattern("execution:daily-contract:*")
        except Exception:
            pass
        yield


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    """Drop the test DB cleanly even when a background thread leaked a session.

    WS-trigger / fast-exit code runs in plain threads that open their own DB
    connection and never close it, so DROP DATABASE at teardown failed with
    "test_tradeassist is being accessed by other users" and the test DB was
    left behind. Only sessions on the *test* database are terminated.
    """
    yield
    from django.db import connection

    if connection.vendor != "postgresql":
        return
    with django_db_blocker.unblock():
        try:
            with connection.cursor() as cur:
                cur.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                )
        except Exception:
            pass


@pytest.fixture(autouse=True)
def _fresh_telegram_caches():
    """Telegram entitlement / mute lists are cached for a minute in production;
    tests must never see another test's copy."""
    from django.core.cache import cache

    for k in ("tg_entitled_ids", "tg_muted_chat_ids"):
        cache.delete(k)
    yield


@pytest.fixture(autouse=True)
def _trading_day_for_order_paths(request, monkeypatch):
    """Order paths refuse new trades on weekends / exchange holidays
    (marketdata.holidays.closed_day_reason). Tests must not depend on the date
    the suite happens to run on, so the closed-day gate reports "open" unless
    a test opts in with @pytest.mark.real_calendar."""
    if request.node.get_closest_marker("real_calendar"):
        yield
        return
    monkeypatch.setattr("marketdata.holidays.closed_day_reason", lambda day=None: "")
    monkeypatch.setattr("marketdata.holidays.holiday_name", lambda d: "")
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


@pytest.fixture(autouse=True)
def _paper_fills_exact_by_default(request):
    """Accounting tests assert exact LTP-based P&L; realistic paper fills
    (autotrade/services/paper_fill.py, bid/ask + stop slippage) are tested
    explicitly with @pytest.mark.paper_fill_realism."""
    if request.node.get_closest_marker("paper_fill_realism"):
        yield
        return
    from django.test import override_settings

    with override_settings(PAPER_FILL_REALISM=False):
        yield


@pytest.fixture(autouse=True)
def _engine_stages_open_by_default(request):
    """Execution tests exercise order plumbing for every engine; the engine
    stage rules (autotrade/services/engine_stage.py) are tested explicitly
    with @pytest.mark.engine_stage."""
    if request.node.get_closest_marker("engine_stage"):
        yield
        return
    from unittest.mock import patch

    with patch("autotrade.services.engine_stage.allows", return_value=(True, "test: stages open")):
        yield


@pytest.fixture(autouse=True)
def _opening_window_open_by_default(request):
    """Execution tests run at any clock time; the 09:15–09:55 automated-entry
    block (buyer_protection.opening_window_gate, 21 Oct 2026) and the matching
    official-call exclusion are tested with @pytest.mark.opening_window."""
    if request.node.get_closest_marker("opening_window"):
        yield
        return
    from unittest.mock import patch

    with patch("autotrade.services.buyer_protection.opening_window_gate", return_value=(True, "")), \
         patch("accounts.official_call._in_opening_window", return_value=False):
        yield


@pytest.fixture(autouse=True)
def _paper_entry_gate_open_by_default(request):
    """Paper fan-out tests are not about the entry-time gate added 21 Oct 2026
    (autotrade.tasks._paper_entry_gate: chase + resistance room) — it reads live
    chain data, which tests must not depend on. Tested with
    @pytest.mark.paper_entry_gate."""
    if request.node.get_closest_marker("paper_entry_gate"):
        yield
        return
    from unittest.mock import patch

    with patch("autotrade.tasks._paper_entry_gate", return_value=None):
        yield


@pytest.fixture(autouse=True)
def _order_egress_gate_open_by_default(request):
    """Tests run with DEBUG off, i.e. as production; live-entry tests are not
    about the order-IP verification (live_policy.order_egress_block, 25 Oct
    2026). Tested with @pytest.mark.order_egress_gate."""
    if request.node.get_closest_marker("order_egress_gate"):
        yield
        return
    from unittest.mock import patch

    with patch("autotrade.services.live_policy.order_egress_block", return_value=""):
        yield


@pytest.fixture(autouse=True)
def _calibration_gate_open_by_default(request):
    """Execution tests are not about the calibration gate
    (accounts/confidence_calibration.py); it is tested with @pytest.mark.calibration."""
    if request.node.get_closest_marker("calibration"):
        yield
        return
    from unittest.mock import patch

    with patch("accounts.confidence_calibration.should_block", return_value=(False, "test: gate open")):
        yield


@pytest.fixture(autouse=True)
def _exit_monitor_alive_by_default(request):
    """Entry tests assume the SL/target checker is running; the liveness gate
    (execution_guard.check_exit_monitor) is tested with @pytest.mark.exit_monitor."""
    if request.node.get_closest_marker("exit_monitor"):
        yield
        return
    from unittest.mock import patch

    with patch("autotrade.services.execution_guard.check_exit_monitor", return_value=(True, "")):
        yield


@pytest.fixture(autouse=True)
def _event_gate_clear_by_default(request):
    """Entry tests must not depend on the seeded event calendar for the day
    the suite runs; the shared event gate (buyer_protection.event_gate_status)
    is tested with @pytest.mark.event_gate."""
    if request.node.get_closest_marker("event_gate"):
        yield
        return
    from unittest.mock import patch

    with patch("autotrade.services.buyer_protection.event_gate_status", return_value=("clear", "")):
        yield
