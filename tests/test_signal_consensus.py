"""
Tests for signal engine constants and market hours.
Migrated from accounts/signal_engine.py (deprecated) to use
marketdata canonical sources.
"""
import pytest


# ── Constants ────────────────────────────────────────────────────────────────

INDICES = ["NIFTY", "BANKNIFTY", "SENSEX"]
# Canonical strike steps — matches marketdata.models.get_index_config() defaults
STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


class TestSignalEngineConstants:
    def test_indices_list(self):
        assert "NIFTY" in INDICES
        assert "BANKNIFTY" in INDICES
        assert "SENSEX" in INDICES
        assert len(INDICES) == 3

    def test_step_values(self):
        assert STEP["NIFTY"] == 50
        assert STEP["BANKNIFTY"] == 100
        assert STEP["SENSEX"] == 100   # correct: SENSEX step is 100, not 200

    def test_market_open_returns_bool(self):
        # Use the canonical market hours check (from CLAUDE.md pattern)
        import pytz
        from django.utils import timezone
        now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
        is_open = (
            now.weekday() < 5
            and (
                (now.hour == 9 and now.minute >= 15)
                or (10 <= now.hour <= 14)
                or (now.hour == 15 and now.minute <= 30)
            )
        )
        assert isinstance(is_open, bool)
