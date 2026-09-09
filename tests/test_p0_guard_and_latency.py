"""
P0 fixes: legacy-path quote provenance gate, ACCEPTED->FILLED lifecycle, and
tick latency instrumentation (T3 publish / T5 stream deliver).

Offline — mocks replace Redis, Django cache, broker, and Celery world.
"""

from __future__ import annotations

import json
import time

import pytest

from unittest.mock import MagicMock, patch

from optionchain import live_ticks


# ── 1. execution_guard.check_redis_freshness: synthetic + age on optchain: ───


def _chain_payload(source: str) -> dict:
    return {
        "ts": "11:04:52",
        "status": "live",
        "spot": 23664.9,
        "change": 12.4,
        "change_pct": 0.05,
        "atm": 23650,
        "source": source,
        "data_source": source,
        "chain": {i: {"ce": 10, "pe": 12} for i in range(10)},
    }


class _CacheStub:
    """Maps canonical optchain key + :ts stamp to values."""

    def __init__(self, payload, ts):
        self._payload = payload
        self._ts = ts

    def get(self, key):
        if key == "optchain:NIFTY":
            return self._payload
        if key == "optchain:NIFTY:ts":
            return self._ts
        return None


@pytest.mark.parametrize(
    "source,expect_block",
    [("synthetic", True), ("upstox", False), ("angelone", False)],
)
def test_check_redis_freshness_rejects_synthetic_source(source, expect_block):
    from autotrade.services.execution_guard import check_redis_freshness

    stub = _CacheStub(_chain_payload(source), time.time())
    with patch("django.core.cache.cache", stub):
        ok, reason = check_redis_freshness("NIFTY")
    if expect_block:
        assert ok is False
        assert "synthetic" in reason.lower()
    else:
        assert ok is True


def test_check_redis_freshness_blocks_stale_stamp():
    from autotrade.services import execution_guard as eg

    old = time.time() - eg.REDIS_STALE_S - 10
    stub = _CacheStub(_chain_payload("upstox"), old)
    with patch("django.core.cache.cache", stub):
        ok, reason = eg.check_redis_freshness("NIFTY")
    assert ok is False
    assert "stale" in reason.lower()


def test_check_redis_freshness_passes_fresh_genuine():
    from autotrade.services import execution_guard as eg

    stub = _CacheStub(_chain_payload("upstox"), time.time())
    with patch("django.core.cache.cache", stub):
        ok, _ = eg.check_redis_freshness("NIFTY")
    assert ok is True


def test_check_redis_freshness_blocks_missing_key():
    from autotrade.services.execution_guard import check_redis_freshness

    with patch("django.core.cache.cache", _CacheStub(None, None)):
        ok, reason = check_redis_freshness("NIFTY")
    assert ok is False
    assert "missing" in reason.lower() or "down" in reason.lower()


# ── 2. verify_pending_fills: ACCEPTED -> FILLED / REJECTED / PARTIAL ─────────


class _FakeTrade:
    def __init__(self, **kw):
        self.id = kw.pop("id", 1)
        self.user = kw.pop("user", None)
        self.buy_order_id = kw.pop("buy_order_id", "BUY_1")
        self.quantity = kw.pop("quantity", 65)
        self.instrument_token = kw.pop("instrument_token", "NSE_FO|1")
        self.fill_verified = kw.pop("fill_verified", False)
        self.fill_price_actual = kw.pop("fill_price_actual", None)
        self.fill_qty_actual = kw.pop("fill_qty_actual", None)
        self.is_partial_fill = kw.pop("is_partial_fill", False)
        self.execution_state = kw.pop("execution_state", "ACCEPTED")
        self.status = kw.pop("status", "OPEN")
        self.notes = kw.pop("notes", "")
        self.saved_fields = []

    def save(self, update_fields=None):
        self.saved_fields = list(update_fields or [])


class _FakeProfile:
    upstox_access_token = "tok"


class _FakeUser:
    autotrade_profile = _FakeProfile()


def _run_verify_fill(result_status: str, **result_kw):
    from autotrade import execution_tasks as et

    trade = _FakeTrade(user=_FakeUser())

    class _Q:
        def exclude(self, *_a, **_k):
            return self

        def select_related(self, *_a, **_k):
            return self

        def __iter__(self):
            return iter([trade])

    class _Objects:
        def filter(self, *_a, **_k):
            return _Q()

    with (
        patch.object(et, "_is_market_hours", return_value=True),
        patch.object(et, "_guard_enabled", return_value=True),
        patch("autotrade.models.AutoTrade") as m_auto,
        patch(
            "autotrade.services.order_fill_verifier.verify_fill",
            return_value=MagicMock(status=result_status, **result_kw),
        ),
        patch(
            "autotrade.services.order_fill_verifier.handle_partial_fill",
            return_value=None,
        ),
    ):
        m_auto.objects = _Objects()
        et.verify_pending_fills()
    return trade


def test_verify_fill_escalates_accepted_to_filled():
    trade = _run_verify_fill("FILLED", fill_price=105.0, filled_qty=65)
    assert trade.execution_state == "FILLED"
    assert trade.fill_verified is True
    assert "execution_state" in trade.saved_fields


def test_verify_fill_marks_rejected():
    trade = _run_verify_fill("REJECTED", reject_reason="insufficient margin")
    assert trade.execution_state == "REJECTED"
    assert trade.status == "FAILED"
    assert "REJECTED" in trade.notes


def test_verify_fill_marks_partial():
    trade = _run_verify_fill(
        "PARTIAL", filled_qty=30, fill_price=105.0, remaining_qty=35, is_partial=True
    )
    assert trade.execution_state == "PARTIAL"
    assert trade.is_partial_fill is True


# ── 3. Latency instrumentation (T3 publish / T5 stream deliver) ──────────────


def test_latency_report_shape_after_marks():
    live_ticks._stage_latency.clear()
    with live_ticks._latency_lock:
        pass
    live_ticks.mark_delivery_ms(5.0)
    live_ticks.mark_delivery_ms(25.0)
    live_ticks.mark_delivery_ms(50.0)
    live_ticks.mark_delivery_ms(150.0)
    report = live_ticks.latency_report()
    stage = report["stream_deliver"]
    assert stage["count"] == 4
    assert stage["p50"] == 25.0
    assert stage["p95"] == 150.0
    assert stage["p99"] == 150.0
    assert stage["last_ms"] == 150.0


def test_publish_marks_latency():
    class FakeRedis:
        def __init__(self):
            self.values = {}
            self.messages = []

        def get(self, key):
            return None

        def set(self, key, value, ex=None):
            self.values[key] = value

        def publish(self, channel, value):
            self.messages.append(channel)

    fake = FakeRedis()
    with patch("django_redis.get_redis_connection", lambda _: fake):
        live_ticks._stage_latency.clear()
        tick = live_ticks.normalize_tick(
            instrument="NSE_FO|1", index="NIFTY", ltp=40.0, source="upstox"
        )
        assert live_ticks.publish_tick(tick) is True
    report = live_ticks.latency_report()
    assert "publish" in report
    assert report["publish"]["count"] == 1
    assert report["publish"]["last_ms"] >= 0.0