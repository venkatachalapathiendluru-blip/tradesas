"""
Unit tests for the Execution Guard infrastructure.

All tests are pure / offline — no Redis, no Django DB, no external APIs.
Mock objects replace Redis client, UpstoxOrderService, and Django cache.

Run with:
  DJANGO_SETTINGS_MODULE=trading_assistant.settings PYTEST_CURRENT_TEST=1 \
    .venv/bin/pytest tests/test_execution_guard.py -v
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

# ─────────────────────────────────────────────────────────────────────────────
# Helpers / stubs
# ─────────────────────────────────────────────────────────────────────────────


class _FakeRedis:
    """In-memory Redis stub: supports get/set/delete/ping."""

    def __init__(self):
        self._store: dict = {}

    def get(self, key):
        val = self._store.get(key)
        return val.encode() if isinstance(val, str) else val

    def set(self, key, value, ex=None):
        self._store[key] = str(value)

    def delete(self, key):
        self._store.pop(key, None)

    def ping(self):
        return True


def _make_fake_order_resp(status: str, filled_qty: int = 0, avg_price: float = 0.0):
    return {
        "status": "success",
        "data": {
            "status": status,
            "filled_quantity": filled_qty,
            "average_price": avg_price,
            "status_message": "",
        },
    }


@dataclass
class _FakeTrade:
    id: int = 1
    instrument_token: str = "NSE_FO|46341"
    quantity: int = 65
    buy_order_id: str = "BUY_123"
    sl_order_id: str = "SL_456"
    sl_price: float = 79.0
    trailing_sl_price: Optional[float] = None
    entry_price: float = 105.0
    half_exited: bool = False
    paper_trade: bool = False
    sl_recreated_count: int = 0
    product_type: str = "MIS"  # sl_protector reads this for NRML routing
    sl_verified: bool = False
    fill_verified: bool = False
    fill_price_actual: Optional[float] = None
    fill_qty_actual: Optional[int] = None
    is_partial_fill: bool = False
    notes: str = ""

    def save(self, update_fields=None):
        pass  # no-op in tests


# ─────────────────────────────────────────────────────────────────────────────
# execution_guard — circuit breakers
# ─────────────────────────────────────────────────────────────────────────────


class TestCircuitBreakers:
    def setup_method(self):
        self.r = _FakeRedis()

    def _patch_redis(self):
        return patch("autotrade.services.execution_guard._redis", return_value=self.r)

    def test_trip_sets_open_state(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import (
                trip_circuit_breaker,
                is_circuit_open,
            )

            trip_circuit_breaker("broker", "test failure")
            open_, reason = is_circuit_open("broker")
        assert open_ is True
        assert "broker" in reason

    def test_reset_clears_breaker(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import (
                trip_circuit_breaker,
                reset_circuit_breaker,
                is_circuit_open,
            )

            trip_circuit_breaker("broker", "test")
            reset_circuit_breaker("broker")
            open_, _ = is_circuit_open("broker")
        assert open_ is False

    def test_closed_breaker_returns_false(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import is_circuit_open

            open_, reason = is_circuit_open("redis")
        assert open_ is False
        assert reason == ""

    def test_any_circuit_open_detects_any_trip(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import (
                trip_circuit_breaker,
                any_circuit_open,
            )

            trip_circuit_breaker("ws", "WS disconnected")
            any_open, reason = any_circuit_open()
        assert any_open is True
        assert "ws" in reason.lower()

    def test_any_circuit_open_false_when_none_tripped(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import any_circuit_open

            any_open, _ = any_circuit_open()
        assert any_open is False

    def test_trip_count_increments(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import trip_circuit_breaker

            trip_circuit_breaker("broker", "first")
            trip_circuit_breaker("broker", "second")
            raw = self.r.get("exguard:cb:broker")
            state = json.loads(raw)
        assert state["trips"] == 2

    def test_unknown_breaker_name_is_ignored(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import (
                trip_circuit_breaker,
                is_circuit_open,
            )

            trip_circuit_breaker("nonexistent", "test")
            open_, _ = is_circuit_open("nonexistent")
        assert open_ is False

    def test_get_circuit_breaker_status_returns_all_names(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import (
                get_circuit_breaker_status,
                ALL_BREAKERS,
            )

            status = get_circuit_breaker_status()
        assert set(status.keys()) == set(ALL_BREAKERS)

    def test_get_circuit_breaker_status_shows_open(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import (
                trip_circuit_breaker,
                get_circuit_breaker_status,
            )

            trip_circuit_breaker("redis", "disk full")
            status = get_circuit_breaker_status()
        assert status["redis"]["state"] == "OPEN"
        assert "disk full" in status["redis"]["reason"]


# ─────────────────────────────────────────────────────────────────────────────
# execution_guard — freshness checks
# ─────────────────────────────────────────────────────────────────────────────


class TestWsFreshness:
    def setup_method(self):
        self.r = _FakeRedis()

    def _patch_redis(self):
        return patch("autotrade.services.execution_guard._redis", return_value=self.r)

    def test_ok_when_recent_tick(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import check_ws_freshness, _K_HB

            self.r.set(_K_HB.format("NIFTY"), time.time())
            ok, reason = check_ws_freshness("NIFTY")
        assert ok is True
        assert reason == ""

    def test_fail_when_no_heartbeat(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import check_ws_freshness

            ok, reason = check_ws_freshness("NIFTY")
        assert ok is False
        assert "missing" in reason.lower() or "disconnected" in reason.lower()

    def test_fail_when_tick_is_stale(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import (
                check_ws_freshness,
                _K_HB,
                WS_STALE_S,
            )

            self.r.set(_K_HB.format("NIFTY"), time.time() - WS_STALE_S - 10)
            ok, reason = check_ws_freshness("NIFTY")
        assert ok is False
        assert "stale" in reason.lower()

    def test_fail_closed_on_redis_error(self):
        with patch(
            "autotrade.services.execution_guard._redis",
            side_effect=Exception("Redis down"),
        ):
            from autotrade.services.execution_guard import check_ws_freshness

            ok, _ = check_ws_freshness("NIFTY")
        assert ok is False


class TestRedisAndChainFreshness:
    def test_redis_ok_when_key_exists(self):
        with patch("django.core.cache.cache") as mock_cache:
            mock_cache.get.return_value = {"chain": {}}
            from autotrade.services.execution_guard import check_redis_freshness

            ok, reason = check_redis_freshness("NIFTY")
        assert ok is True

    def test_redis_fail_when_key_expired(self):
        with patch("django.core.cache.cache") as mock_cache:
            mock_cache.get.return_value = None
            from autotrade.services.execution_guard import check_redis_freshness

            ok, reason = check_redis_freshness("NIFTY")
        assert ok is False
        assert "missing" in reason.lower() or "key" in reason.lower()

    def test_chain_ok_when_enough_strikes(self):
        fake_chain = {i: {"ce": 100, "pe": 90} for i in range(10)}
        fake_cache = {"chain": fake_chain}
        with patch(
            "autotrade.services.execution_guard.dc_get",
            return_value=fake_cache,
            create=True,
        ):
            from autotrade.services import execution_guard as eg

            with patch.object(
                eg,
                "check_option_chain_freshness",
                wraps=eg.check_option_chain_freshness,
            ):
                # Call directly with a patched data_cache
                with patch("optionchain.data_cache.get", return_value=fake_cache):
                    ok, _ = eg.check_option_chain_freshness("NIFTY")
        assert ok is True

    def test_chain_fail_when_empty(self):
        with patch("optionchain.data_cache.get", return_value=None):
            from autotrade.services.execution_guard import check_option_chain_freshness

            ok, reason = check_option_chain_freshness("NIFTY")
        assert ok is False


# ─────────────────────────────────────────────────────────────────────────────
# execution_guard — pre_trade_gate
# ─────────────────────────────────────────────────────────────────────────────


class TestPreTradeGate:
    def setup_method(self):
        self.r = _FakeRedis()

    def _patch_redis(self):
        return patch("autotrade.services.execution_guard._redis", return_value=self.r)

    def test_gate_passes_when_guard_disabled(self):
        with patch(
            "autotrade.services.execution_guard._is_enabled", return_value=False
        ):
            from autotrade.services.execution_guard import pre_trade_gate

            ok, reason = pre_trade_gate("NIFTY")
        assert ok is True
        assert reason == ""

    def test_gate_blocks_when_circuit_open(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import (
                trip_circuit_breaker,
                pre_trade_gate,
            )

            trip_circuit_breaker("broker", "API down")
            with patch(
                "autotrade.services.execution_guard.check_redis_freshness",
                return_value=(True, ""),
            ):
                with patch(
                    "autotrade.services.execution_guard.check_ws_freshness",
                    return_value=(True, ""),
                ):
                    with patch(
                        "autotrade.services.execution_guard.check_option_chain_freshness",
                        return_value=(True, ""),
                    ):
                        ok, reason = pre_trade_gate("NIFTY", paper_trade=False)
        assert ok is False
        assert "broker" in reason.lower()

    def test_gate_blocks_when_ws_stale(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import pre_trade_gate

            with patch(
                "autotrade.services.execution_guard.any_circuit_open",
                return_value=(False, ""),
            ):
                with patch(
                    "autotrade.services.execution_guard.check_redis_freshness",
                    return_value=(True, ""),
                ):
                    with patch(
                        "autotrade.services.execution_guard.check_ws_freshness",
                        return_value=(False, "WS stale: 90s"),
                    ):
                        with patch(
                            "autotrade.services.execution_guard.check_option_chain_freshness",
                            return_value=(True, ""),
                        ):
                            ok, reason = pre_trade_gate("NIFTY", paper_trade=False)
        assert ok is False
        assert "stale" in reason.lower()

    def test_gate_passes_when_all_healthy(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import pre_trade_gate

            with patch(
                "autotrade.services.execution_guard.any_circuit_open",
                return_value=(False, ""),
            ):
                with patch(
                    "autotrade.services.execution_guard.check_redis_freshness",
                    return_value=(True, ""),
                ):
                    with patch(
                        "autotrade.services.execution_guard.check_ws_freshness",
                        return_value=(True, ""),
                    ):
                        with patch(
                            "autotrade.services.execution_guard.check_option_chain_freshness",
                            return_value=(True, ""),
                        ):
                            ok, reason = pre_trade_gate("NIFTY", paper_trade=False)
        assert ok is True
        assert reason == ""

    def test_gate_allows_paper_trade_even_when_chain_thin(self):
        with self._patch_redis():
            from autotrade.services.execution_guard import pre_trade_gate

            with patch(
                "autotrade.services.execution_guard.any_circuit_open",
                return_value=(False, ""),
            ):
                with patch(
                    "autotrade.services.execution_guard.check_redis_freshness",
                    return_value=(True, ""),
                ):
                    with patch(
                        "autotrade.services.execution_guard.check_ws_freshness",
                        return_value=(True, ""),
                    ):
                        with patch(
                            "autotrade.services.execution_guard.check_option_chain_freshness",
                            return_value=(False, "Only 2 strikes"),
                        ):
                            ok, reason = pre_trade_gate("NIFTY", paper_trade=True)
        assert ok is True  # paper trade allowed even with thin chain


# ─────────────────────────────────────────────────────────────────────────────
# order_fill_verifier — FillResult logic
# ─────────────────────────────────────────────────────────────────────────────


class TestOrderFillVerifier:
    def _make_svc(self, responses: list):
        """Build a mock UpstoxOrderService that returns responses in sequence."""
        svc = MagicMock()
        svc.get_order_status.side_effect = responses
        return svc

    def test_fully_filled_order(self):
        from autotrade.services.order_fill_verifier import verify_fill

        svc = self._make_svc(
            [_make_fake_order_resp("complete", filled_qty=65, avg_price=107.5)]
        )
        result = verify_fill(svc, "ORDER_1", expected_qty=65)
        assert result.status == "FILLED"
        assert result.fill_price == 107.5
        assert result.filled_qty == 65

    def test_partial_fill_detected(self):
        from autotrade.services.order_fill_verifier import verify_fill

        svc = self._make_svc(
            [
                _make_fake_order_resp("open", filled_qty=30),  # polling
                _make_fake_order_resp("open", filled_qty=30),  # polling
                _make_fake_order_resp(
                    "partially filled", filled_qty=30, avg_price=105.0
                ),
            ]
        )
        result = verify_fill(svc, "ORDER_2", expected_qty=65)
        assert result.status == "PARTIAL"
        assert result.is_partial is True
        assert result.filled_qty == 30
        assert result.remaining_qty == 35

    def test_rejected_order(self):
        from autotrade.services.order_fill_verifier import verify_fill

        resp = {
            "status": "success",
            "data": {
                "status": "rejected",
                "filled_quantity": 0,
                "average_price": 0,
                "status_message": "Insufficient margin",
            },
        }
        svc = self._make_svc([resp])
        result = verify_fill(svc, "ORDER_3", expected_qty=65)
        assert result.status == "REJECTED"
        assert "margin" in result.reject_reason.lower()

    def test_timeout_after_max_polls(self):
        from autotrade.services.order_fill_verifier import (
            verify_fill,
            MAX_POLL_ATTEMPTS,
        )

        pending = _make_fake_order_resp("open", filled_qty=0)
        svc = self._make_svc([pending] * MAX_POLL_ATTEMPTS)
        with patch("autotrade.services.order_fill_verifier.time") as mock_time:
            mock_time.sleep = MagicMock()
            mock_time.time = time.time
            result = verify_fill(svc, "ORDER_4", expected_qty=65)
        assert result.status == "TIMEOUT"

    def test_no_order_id_returns_error(self):
        from autotrade.services.order_fill_verifier import verify_fill

        result = verify_fill(MagicMock(), "", expected_qty=65)
        assert result.status == "ERROR"

    def test_implicit_partial_via_qty(self):
        """Filled quantity > 0 but < expected should be detected as PARTIAL."""
        from autotrade.services.order_fill_verifier import verify_fill

        resp = {
            "status": "success",
            "data": {
                "status": "open",
                "filled_quantity": 30,
                "average_price": 105.0,
                "status_message": "",
            },
        }
        svc = self._make_svc([resp])
        result = verify_fill(svc, "ORDER_5", expected_qty=65)
        assert result.status == "PARTIAL"
        assert result.remaining_qty == 35

    def test_handle_partial_fill_places_order(self):
        from autotrade.services.order_fill_verifier import handle_partial_fill

        svc = MagicMock()
        svc.place_market_buy.return_value = {
            "status": "success",
            "data": {"order_id": "RETRY_789"},
        }
        result = handle_partial_fill(svc, "NSE_FO|46341", 35)
        assert result == "RETRY_789"
        svc.place_market_buy.assert_called_once_with("NSE_FO|46341", 35)

    def test_handle_partial_fill_zero_qty_returns_none(self):
        from autotrade.services.order_fill_verifier import handle_partial_fill

        result = handle_partial_fill(MagicMock(), "NSE_FO|46341", 0)
        assert result is None


# ─────────────────────────────────────────────────────────────────────────────
# sl_protector — SL order status checks and recreation
# ─────────────────────────────────────────────────────────────────────────────


class TestSLProtector:
    @pytest.fixture(autouse=True)
    def _no_other_trades(self, monkeypatch):
        # The stand-in trade has no DB row; the stop guard's lookup of the
        # user's other open trades fails closed without this.
        monkeypatch.setattr(
            "autotrade.services.live_protection._other_open_trades", lambda trade: (set(), set())
        )

    def _make_svc(self, order_status_resp=None, place_sl_resp=None, cancel_resp=None):
        svc = MagicMock()
        svc.get_positions_checked.return_value = (True, [{"instrument_token": "NSE_FO|46341", "quantity": 65}])
        svc.get_order_book_checked.return_value = (True, [])
        if order_status_resp is not None:
            svc.get_order_status.return_value = order_status_resp
        if place_sl_resp is not None:
            svc.place_sl_sell.return_value = place_sl_resp
        # A stop is replaced only after the broker confirms the old one's
        # cancel (live_protection.replace_stop): default to a success reply.
        svc.cancel_order.return_value = cancel_resp if cancel_resp is not None else {"status": "success"}
        return svc

    def _active_sl_resp(self):
        return {
            "status": "success",
            "data": {"status": "trigger pending", "filled_quantity": 0},
        }

    def _cancelled_sl_resp(self):
        return {
            "status": "success",
            "data": {"status": "cancelled", "filled_quantity": 0},
        }

    def _triggered_sl_resp(self):
        return {
            "status": "success",
            "data": {"status": "complete", "filled_quantity": 65},
        }

    def _successful_place_resp(self, order_id="NEW_SL_999"):
        return {"status": "success", "data": {"order_id": order_id}}

    def test_active_sl_returns_verified(self):
        from autotrade.services.sl_protector import protect_trade

        svc = self._make_svc(order_status_resp=self._active_sl_resp())
        trade = _FakeTrade(sl_order_id="SL_456")
        result = protect_trade(svc, trade)
        assert result.action == "VERIFIED"

    def test_cancelled_sl_triggers_recreate(self):
        from autotrade.services.sl_protector import protect_trade

        svc = self._make_svc(
            order_status_resp=self._cancelled_sl_resp(),
            place_sl_resp=self._successful_place_resp(),
        )
        trade = _FakeTrade(sl_order_id="SL_456")
        result = protect_trade(svc, trade)
        assert result.action == "RECREATED"
        assert trade.sl_recreated_count == 1

    def test_triggered_sl_returns_skipped(self):
        from autotrade.services.sl_protector import protect_trade

        svc = self._make_svc(order_status_resp=self._triggered_sl_resp())
        trade = _FakeTrade(sl_order_id="SL_456")
        result = protect_trade(svc, trade)
        assert result.action == "SKIPPED"
        assert "triggered" in result.detail.lower()

    def test_missing_sl_order_id_triggers_create(self):
        from autotrade.services.sl_protector import protect_trade

        svc = self._make_svc(place_sl_resp=self._successful_place_resp())
        trade = _FakeTrade(sl_order_id="")
        result = protect_trade(svc, trade)
        assert result.action == "RECREATED"

    def test_max_recreations_blocks_further_attempts(self):
        from autotrade.services.sl_protector import protect_trade, MAX_SL_RECREATIONS

        svc = MagicMock()
        trade = _FakeTrade(sl_recreated_count=MAX_SL_RECREATIONS)
        result = protect_trade(svc, trade)
        assert result.action == "MAX_HIT"
        svc.place_sl_sell.assert_not_called()

    def test_paper_trade_is_skipped(self):
        from autotrade.services.sl_protector import protect_trade

        svc = MagicMock()
        trade = _FakeTrade(paper_trade=True)
        result = protect_trade(svc, trade)
        assert result.action == "SKIPPED"
        svc.get_order_status.assert_not_called()

    def test_trailing_sl_promotes_when_t1_hit(self):
        from autotrade.services.sl_protector import protect_trade

        svc = self._make_svc(place_sl_resp=self._successful_place_resp("TSL_001"))
        trade = _FakeTrade(
            sl_order_id="SL_456",
            sl_price=79.0,
            trailing_sl_price=105.0,  # cost = entry (T1 hit moves SL to entry)
            half_exited=True,
        )
        result = protect_trade(svc, trade)
        assert result.action == "RECREATED"
        assert "trail" in result.detail.lower() or "recreated" in result.detail.lower()

    def test_recreate_sl_order_updates_trade(self):
        from autotrade.services.sl_protector import recreate_sl_order

        svc = self._make_svc(place_sl_resp=self._successful_place_resp("NEW_SL_777"))
        trade = _FakeTrade(sl_order_id="OLD_SL")
        ok, detail = recreate_sl_order(svc, trade, "test recreation")
        assert ok is True
        assert trade.sl_order_id == "NEW_SL_777"
        assert trade.sl_recreated_count == 1
        assert trade.sl_verified is False      # rev6: verified only when the book lists it working

    def test_check_sl_order_status_active(self):
        from autotrade.services.sl_protector import check_sl_order_status

        svc = self._make_svc(order_status_resp=self._active_sl_resp())
        status = check_sl_order_status(svc, "SL_999")
        assert status.is_active is True
        assert status.status == "ACTIVE"

    def test_check_sl_order_status_missing_order_id(self):
        from autotrade.services.sl_protector import check_sl_order_status

        status = check_sl_order_status(MagicMock(), "")
        assert status.status == "MISSING"
        assert status.is_active is False


# ─────────────────────────────────────────────────────────────────────────────
# position_reconciler — parse broker positions
# ─────────────────────────────────────────────────────────────────────────────


class TestPositionReconciler:
    def _broker_rows(self, instrument_key="NSE_FO|46341", qty=65, product="I"):
        return [
            {
                "instrument_token": instrument_key,
                "quantity": qty,
                "product": product,
                "average_price": 105.0,
                "last_price": 115.0,
                "pnl": 650.0,
            }
        ]

    def test_parse_intraday_positions(self):
        from autotrade.services.position_reconciler import _parse_broker_positions

        rows = self._broker_rows(qty=65)
        result = _parse_broker_positions(rows)
        # Keys keep the exchange (NSE_FO|46341 must never equal BSE_FO|46341)
        assert "NSE_FO|46341" in result
        assert result["NSE_FO|46341"].quantity == 65

    def test_parse_filters_out_non_mis(self):
        from autotrade.services.position_reconciler import _parse_broker_positions

        rows = self._broker_rows(product="NRML")
        result = _parse_broker_positions(rows)
        assert len(result) == 0

    def test_parse_empty_rows(self):
        from autotrade.services.position_reconciler import _parse_broker_positions

        assert _parse_broker_positions([]) == {}
        assert _parse_broker_positions(None) == {}

    def test_parse_handles_missing_instrument_key(self):
        from autotrade.services.position_reconciler import _parse_broker_positions

        rows = [
            {
                "instrument_token": "",
                "quantity": 65,
                "product": "I",
                "average_price": 105.0,
                "last_price": 115.0,
                "pnl": 0,
            }
        ]
        result = _parse_broker_positions(rows)
        assert len(result) == 0

    def test_parse_qty_zero_is_included(self):
        """qty=0 is a squared-off position — must be included so reconciler can detect it."""
        from autotrade.services.position_reconciler import _parse_broker_positions

        rows = self._broker_rows(qty=0)
        result = _parse_broker_positions(rows)
        # Keys keep the exchange (NSE_FO|46341 must never equal BSE_FO|46341)
        assert "NSE_FO|46341" in result
        assert result["NSE_FO|46341"].quantity == 0
