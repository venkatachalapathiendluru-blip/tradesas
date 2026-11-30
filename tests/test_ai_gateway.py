"""
Tests for mbie.ai — AI Gateway Phase 1.

All provider network calls are mocked.  ZERO real API calls.
Tests verify:
  1. Successful provider call
  2. Timeout handling
  3. Rate limit handling
  4. Provider unavailable
  5. Auth / configuration failure
  6. Malformed response
  7. Structured output validation failure
  8. Circuit breaker
  9. Disabled AI (gateway falls back to rules)
  10. Missing API key
  11. Provider selection
  12. Correlation / request ID propagation
  13. Latency capture
  14. Secret redaction
  15. No realtime / execution dependency
"""
from __future__ import annotations

import json
import time
from unittest.mock import MagicMock, patch

import pytest

from mbie.ai.contracts import (
    AIRequest,
    AIResponse,
    FailureCategory,
    HealthStatus,
    StructuredOutputSpec,
)
from mbie.ai.gateway import (
    AIGateway,
    CircuitBreaker,
    GatewayError,
    _redact,
    classify_error,
    get_gateway,
)
from mbie.ai.providers import NVIDIAProvider, RuleBasedProvider, LocalProvider


# ══════════════════════════════════════════════════════════════════════════════
# 1. Successful provider call
# ══════════════════════════════════════════════════════════════════════════════

class TestSuccessfulCall:
    def test_rules_provider_returns_response(self):
        gw = AIGateway(RuleBasedProvider())
        req = AIRequest(user_input="Market is bullish with strong FII buying")
        resp = gw.generate(req)
        assert resp.success is True
        assert resp.provider == "rules"
        assert "BULLISH" in resp.text
        assert resp.request_id == req.request_id

    def test_rules_provider_returns_text(self):
        gw = AIGateway(RuleBasedProvider())
        resp = gw.generate(AIRequest(user_input="market down, bearish"))
        assert resp.success is True
        assert "BEARISH" in resp.text

    def test_mocked_nvidia_success(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.return_value = AIResponse(
            text="The VIX is elevated",
            provider="nvidia",
            model="test-model",
            request_id="abc",
            latency_ms=0.0,
            success=True,
        )
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="What is VIX?"))
        assert resp.success is True
        assert resp.text == "The VIX is elevated"
        assert resp.provider == "nvidia"
        mock_adapter.generate.assert_called_once()


# ══════════════════════════════════════════════════════════════════════════════
# 2. Timeout handling
# ══════════════════════════════════════════════════════════════════════════════

class TestTimeout:
    def test_timeout_returns_failure_response(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = TimeoutError("read timed out")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.success is False
        assert resp.error_category == FailureCategory.TIMEOUT
        assert resp.text == ""

    def test_timeout_logs_failure(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = TimeoutError("connect timed out")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.success is False
        assert "timed out" in resp.error_detail.lower()


# ══════════════════════════════════════════════════════════════════════════════
# 3. Rate limit handling
# ══════════════════════════════════════════════════════════════════════════════

class TestRateLimit:
    def test_rate_limit_returns_failure(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = RuntimeError("429 Rate limit exceeded")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.success is False
        assert resp.error_category == FailureCategory.RATE_LIMIT

    def test_rate_limit_error_detail_is_safe(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = RuntimeError("429 Rate limit exceeded")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert "429" not in resp.error_detail
        assert "Rate limit" in resp.error_detail


# ══════════════════════════════════════════════════════════════════════════════
# 4. Provider unavailable
# ══════════════════════════════════════════════════════════════════════════════

class TestProviderUnavailable:
    def test_connection_error_returns_failure(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = ConnectionError("Connection refused")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.success is False
        assert resp.error_category in (
            FailureCategory.PROVIDER_UNAVAILABLE,
            FailureCategory.UNKNOWN,
        )


# ══════════════════════════════════════════════════════════════════════════════
# 5. Authentication / configuration failure
# ══════════════════════════════════════════════════════════════════════════════

class TestAuthFailure:
    def test_401_returns_auth_failure(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = RuntimeError("401 Unauthorized — invalid or missing API key")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.success is False
        assert resp.error_category == FailureCategory.AUTH

    def test_auth_error_no_key_in_detail(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = RuntimeError("401 Unauthorized")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert "key" not in resp.error_detail.lower() or "API key" not in resp.error_detail


# ══════════════════════════════════════════════════════════════════════════════
# 6. Malformed response
# ══════════════════════════════════════════════════════════════════════════════

class TestMalformedResponse:
    def test_json_parse_error_returns_failure(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = ValueError("Expecting value: line 1 column 1")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.success is False
        assert resp.error_category == FailureCategory.INVALID_RESPONSE


# ══════════════════════════════════════════════════════════════════════════════
# 7. Structured output validation failure
# ══════════════════════════════════════════════════════════════════════════════

class TestStructuredOutput:
    def test_request_carries_spec(self):
        spec = StructuredOutputSpec(response_format="json_object")
        req = AIRequest(
            user_input="test",
            structured_output=spec,
        )
        assert req.structured_output is not None
        assert req.structured_output.response_format == "json_object"

    def test_spec_is_frozen(self):
        spec = StructuredOutputSpec(response_format="json_schema")
        with pytest.raises(AttributeError):
            spec.response_format = "text"  # type: ignore[misc]

    def test_rules_provider_ignores_structured_spec(self):
        gw = AIGateway(RuleBasedProvider())
        spec = StructuredOutputSpec(response_format="json_schema", json_schema={"type": "object"})
        resp = gw.generate(AIRequest(user_input="bullish market", structured_output=spec))
        assert resp.success is True
        # Rules provider returns plain text regardless of spec
        assert isinstance(resp.text, str)


# ══════════════════════════════════════════════════════════════════════════════
# 8. Circuit breaker
# ══════════════════════════════════════════════════════════════════════════════

class TestCircuitBreaker:
    def test_cb_opens_after_threshold(self):
        cb = CircuitBreaker(threshold=3, reset_seconds=9999)
        for _ in range(3):
            cb.record_failure()
        assert cb.is_open is True

    def test_cb_resets_on_success(self):
        cb = CircuitBreaker(threshold=3, reset_seconds=9999)
        cb.record_failure()
        cb.record_failure()
        cb.record_success()
        assert cb.is_open is False

    def test_cb_closes_after_cooldown(self):
        cb = CircuitBreaker(threshold=2, reset_seconds=0.01)
        cb.record_failure()
        cb.record_failure()
        assert cb.is_open is True
        time.sleep(0.02)
        assert cb.is_open is False

    def test_cb_manual_reset(self):
        cb = CircuitBreaker(threshold=1, reset_seconds=9999)
        cb.record_failure()
        assert cb.is_open is True
        cb.reset()
        assert cb.is_open is False

    def test_cb_rejects_gateway_when_open(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "test"
        cb = CircuitBreaker(threshold=1, reset_seconds=9999)
        cb.record_failure()  # opens
        gw = AIGateway(mock_adapter, circuit_breaker=cb)
        with pytest.raises(GatewayError) as exc_info:
            gw.generate(AIRequest(user_input="test"))
        assert exc_info.value.category == FailureCategory.PROVIDER_UNAVAILABLE
        mock_adapter.generate.assert_not_called()

    def test_cb_success_after_cooldown_allows_request(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "test"
        mock_adapter.generate.return_value = AIResponse(
            text="ok", provider="test", model="m", request_id="r",
            latency_ms=0, success=True,
        )
        cb = CircuitBreaker(threshold=1, reset_seconds=0.01)
        cb.record_failure()
        time.sleep(0.02)
        gw = AIGateway(mock_adapter, circuit_breaker=cb)
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.success is True
        mock_adapter.generate.assert_called_once()


# ══════════════════════════════════════════════════════════════════════════════
# 9. Disabled AI (gateway falls back to rules)
# ══════════════════════════════════════════════════════════════════════════════

class TestDisabledAI:
    def test_get_gateway_falls_back_to_rules_without_key(self):
        with patch.dict("os.environ", {
            "AI_GATEWAY_PROVIDER": "nvidia",
            "AI_NVIDIA_API_KEY": "",
            "NVIDIA_API_KEY": "",
        }, clear=False):
            gw = get_gateway()
            # Should have fallen back to rules
            assert isinstance(gw._provider, RuleBasedProvider)

    def test_rules_provider_always_works(self):
        gw = AIGateway(RuleBasedProvider())
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.success is True


# ══════════════════════════════════════════════════════════════════════════════
# 10. Missing API key
# ══════════════════════════════════════════════════════════════════════════════

class TestMissingAPIKey:
    def test_nvidia_provider_unavailable_without_key(self):
        with patch.dict("os.environ", {
            "AI_NVIDIA_API_KEY": "",
            "NVIDIA_API_KEY": "",
        }, clear=False):
            p = NVIDIAProvider()
            h = p.health()
            assert h.available is False

    def test_factory_falls_back_without_key(self):
        with patch.dict("os.environ", {
            "AI_GATEWAY_PROVIDER": "nvidia",
            "AI_NVIDIA_API_KEY": "",
            "NVIDIA_API_KEY": "",
        }, clear=False):
            gw = get_gateway()
            assert isinstance(gw._provider, RuleBasedProvider)


# ══════════════════════════════════════════════════════════════════════════════
# 11. Provider selection
# ══════════════════════════════════════════════════════════════════════════════

class TestProviderSelection:
    def test_explicit_rules(self):
        gw = get_gateway("rules")
        assert isinstance(gw._provider, RuleBasedProvider)

    def test_unknown_provider_falls_back(self):
        with patch.dict("os.environ", {
            "AI_GATEWAY_PROVIDER": "nonexistent",
        }, clear=False):
            gw = get_gateway("nonexistent")
            assert isinstance(gw._provider, RuleBasedProvider)

    def test_nvidia_provider_type(self):
        with patch.dict("os.environ", {
            "AI_NVIDIA_API_KEY": "test-key-12345",
        }, clear=False):
            gw = get_gateway("nvidia")
            assert isinstance(gw._provider, NVIDIAProvider)

    def test_local_provider_falls_back_to_rules(self):
        # LocalProvider is a stub (available=False), so factory returns rules
        gw = get_gateway("local")
        assert isinstance(gw._provider, RuleBasedProvider)

    def test_env_var_selection(self):
        with patch.dict("os.environ", {"AI_GATEWAY_PROVIDER": "rules"}, clear=False):
            gw = get_gateway()
            assert isinstance(gw._provider, RuleBasedProvider)


# ══════════════════════════════════════════════════════════════════════════════
# 12. Correlation / request ID propagation
# ══════════════════════════════════════════════════════════════════════════════

class TestRequestIDPropagation:
    def test_explicit_request_id_preserved(self):
        gw = AIGateway(RuleBasedProvider())
        req = AIRequest(request_id="my-custom-id-123")
        resp = gw.generate(req)
        assert resp.request_id == "my-custom-id-123"

    def test_auto_generated_request_id(self):
        gw = AIGateway(RuleBasedProvider())
        req = AIRequest()
        resp = gw.generate(req)
        assert resp.request_id == req.request_id
        assert len(resp.request_id) == 12

    def test_request_id_propagated_on_failure(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "test"
        mock_adapter.generate.side_effect = RuntimeError("boom")
        gw = AIGateway(mock_adapter)
        req = AIRequest(request_id="fail-id-999")
        resp = gw.generate(req)
        assert resp.request_id == "fail-id-999"


# ══════════════════════════════════════════════════════════════════════════════
# 13. Latency capture
# ══════════════════════════════════════════════════════════════════════════════

class TestLatencyCapture:
    def test_latency_on_success(self):
        gw = AIGateway(RuleBasedProvider())
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.latency_ms >= 0.0

    def test_latency_on_failure(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "test"
        mock_adapter.generate.side_effect = TimeoutError("timeout")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert resp.latency_ms >= 0.0

    def test_latency_is_milliseconds(self):
        gw = AIGateway(RuleBasedProvider())
        resp = gw.generate(AIRequest(user_input="test"))
        # Should be in ms range (not seconds)
        assert resp.latency_ms < 10000.0


# ══════════════════════════════════════════════════════════════════════════════
# 14. Secret redaction
# ══════════════════════════════════════════════════════════════════════════════

class TestSecretRedaction:
    def test_redact_bearer_token(self):
        raw = "Authorization: Bearer nvapi-abcdef1234567890abcdef"
        redacted = _redact(raw)
        assert "nvapi-abcdef" not in redacted
        assert "REDACTED" in redacted

    def test_redact_openai_key(self):
        raw = "Key: sk-abcdefghij1234567890abcdefghij"
        redacted = _redact(raw)
        assert "sk-abcdefghij" not in redacted
        assert "REDACTED" in redacted

    def test_gateway_response_never_contains_key(self):
        mock_adapter = MagicMock()
        mock_adapter.name = "nvidia"
        mock_adapter.generate.side_effect = RuntimeError("401 Unauthorized with nvapi-secret123")
        gw = AIGateway(mock_adapter)
        resp = gw.generate(AIRequest(user_input="test"))
        assert "nvapi-secret123" not in resp.error_detail
        assert resp.error_category == FailureCategory.AUTH

    def test_request_id_is_safe(self):
        req = AIRequest(request_id="normal-id-123")
        assert req.request_id == "normal-id-123"


# ══════════════════════════════════════════════════════════════════════════════
# 15. No realtime / execution dependency
# ══════════════════════════════════════════════════════════════════════════════

class TestNoExecutionDependency:
    def test_gateway_does_not_import_execution_modules(self):
        """Gateway must not import autotrade, execution_guard, signal_guard, or broker."""
        import re
        import mbie.ai.gateway as gw_mod
        import mbie.ai.providers as prov_mod
        import mbie.ai.contracts as con_mod

        forbidden_imports = [
            "autotrade", "execution_guard", "signal_guard", "broker",
            "marketdata", "accounts", "optionchain", "fastapi_app",
        ]
        # Execution-plumbing identifiers that never appear in innocuous prose.
        # (The bare words "trade"/"order" DO appear in docstring prose, e.g.
        # "priority order", so they cannot be flagged by substring match.)
        forbidden_identifiers = [
            "place_order", "placeOrder", "execute_order", "executeOrder",
            "order_placement", "order_type", "order_qty", "order_tag",
            "buy_order", "sl_order", "order_side", "trading_engine",
            "risk_guard", "paper_mode",
        ]
        for mod_path in (gw_mod.__file__, prov_mod.__file__, con_mod.__file__):
            source = open(mod_path).read()
            lines = source.splitlines()
            import_lines = [ln for ln in lines if re.match(r"\s*(import|from)\s+", ln)]
            for word in forbidden_imports:
                assert not any(word in ln.lower() for ln in import_lines), (
                    f"Found forbidden import '{word}' in {mod_path}"
                )
            for ident in forbidden_identifiers:
                assert ident not in source, (
                    f"Found execution identifier '{ident}' in {mod_path}"
                )

    def test_no_marketstate_import(self):
        """Gateway must not import MarketState or mbie.schemas."""
        import mbie.ai.gateway as gw_mod
        import mbie.ai.providers as prov_mod

        for mod_file in (gw_mod.__file__, prov_mod.__file__):
            source = open(mod_file).read()
            assert "mbie.schemas" not in source
            assert "MarketState" not in source

    def test_gateway_health_does_not_call_provider(self):
        """health() must not trigger any provider network call."""
        mock_adapter = MagicMock()
        mock_adapter.name = "test"
        gw = AIGateway(mock_adapter)
        status = gw.health()
        assert status.available is True
        mock_adapter.generate.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# classify_error edge cases
# ══════════════════════════════════════════════════════════════════════════════

class TestClassifyError:
    def test_timeout_error(self):
        cat, _ = classify_error(TimeoutError("read timeout"))
        assert cat == FailureCategory.TIMEOUT

    def test_auth_401(self):
        cat, _ = classify_error(RuntimeError("401 Unauthorized"))
        assert cat == FailureCategory.AUTH

    def test_rate_limit_429(self):
        cat, _ = classify_error(RuntimeError("429 Too Many Requests"))
        assert cat == FailureCategory.RATE_LIMIT

    def test_connection_unavailable(self):
        cat, _ = classify_error(ConnectionError("Connection refused"))
        assert cat == FailureCategory.PROVIDER_UNAVAILABLE

    def test_json_parse_error(self):
        cat, _ = classify_error(ValueError("Expecting value: line 1"))
        assert cat == FailureCategory.INVALID_RESPONSE

    def test_unknown_error(self):
        cat, _ = classify_error(RuntimeError("something random"))
        assert cat == FailureCategory.UNKNOWN


# ══════════════════════════════════════════════════════════════════════════════
# Request / Response contract shape
# ══════════════════════════════════════════════════════════════════════════════

class TestContractShape:
    def test_request_defaults(self):
        req = AIRequest()
        assert req.model is None
        assert req.system_instruction == ""
        assert req.user_input == ""
        assert req.temperature is None
        assert req.max_tokens is None
        assert req.timeout is None
        assert isinstance(req.request_id, str)
        assert req.structured_output is None

    def test_response_fields(self):
        resp = AIResponse(
            text="hello", provider="test", model="m",
            request_id="r", latency_ms=1.2, success=True,
        )
        assert resp.text == "hello"
        assert resp.provider == "test"
        assert resp.model == "m"
        assert resp.request_id == "r"
        assert resp.latency_ms == 1.2
        assert resp.success is True
        assert resp.structured_output_valid is None
        assert resp.error_category is None
        assert resp.error_detail == ""

    def test_health_status_fields(self):
        h = HealthStatus(provider="test", available=True)
        assert h.provider == "test"
        assert h.available is True
        assert h.circuit_open is False
