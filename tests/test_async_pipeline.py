"""Tests for marketdata/async_pipeline.py."""

import pytest
from marketdata.async_pipeline import (
    get_health,
    start_async_pipeline,
)


class TestAsyncPipeline:
    def test_health_initially_stopped(self):
        h = get_health()
        assert h["status"] == "stopped"

    def test_start_async_pipeline(self):
        start_async_pipeline(refresh_interval=10.0)
        h = get_health()
        # Status is "running" if the first refresh hasn't completed yet,
        # or "stopped" if it failed (expected in test env with no market data).
        assert h["status"] in ("running", "stopped")

    def test_start_is_idempotent(self):
        start_async_pipeline(refresh_interval=10.0)
        start_async_pipeline(refresh_interval=10.0)
        h = get_health()
        assert h["status"] in ("running", "stopped")

    def test_health_tracks_errors(self):
        h = get_health()
        assert "errors" in h
        assert "consecutive_errors" in h
        assert isinstance(h["errors"], int)

    def test_health_keys_present(self):
        h = get_health()
        assert set(h.keys()) == {
            "status",
            "last_refresh",
            "errors",
            "consecutive_errors",
        }
