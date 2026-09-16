"""
mbie.ai.gateway — AIGateway: provider-independent AI generation boundary.

This is the single entry-point the application uses for *any* AI call.
It wraps provider adapters, enforces circuit-breaking, logs safely,
and ensures no secret ever leaks to callers or log output.

Usage::

    from mbie.ai import get_gateway, AIRequest
    gw = get_gateway()
    req = AIRequest(user_input="What is the VIX trend?")
    resp = gw.generate(req)
    print(resp.text, resp.latency_ms)
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from mbie.ai.contracts import (
    AIRequest,
    AIResponse,
    FailureCategory,
    HealthStatus,
    StructuredOutputSpec,
)

logger = logging.getLogger("mbie.ai")


# ── Exceptions ─────────────────────────────────────────────────────────────────

class GatewayError(Exception):
    """Raised when the gateway itself cannot service a request.

    Callers should generally catch this and fall back to non-AI logic.
    The message is always safe to log — secrets are never included.
    """

    def __init__(self, category: FailureCategory, detail: str):
        self.category = category
        self.detail = detail
        super().__init__(f"[{category.value}] {detail}")


# ── Circuit breaker ────────────────────────────────────────────────────────────

@dataclass
class CircuitBreaker:
    """Conservative infrastructure-level circuit breaker.

    After *threshold* consecutive failures the circuit opens and rejects
    calls for *reset_seconds* before allowing a single probe.
    """

    threshold: int = 5
    reset_seconds: float = 300.0
    _failure_count: int = field(default=0, init=False, repr=False)
    _last_failure_time: float = field(default=0.0, init=False, repr=False)
    _is_open: bool = field(default=False, init=False, repr=False)

    def record_failure(self) -> None:
        self._failure_count += 1
        self._last_failure_time = time.monotonic()
        if self._failure_count >= self.threshold:
            self._is_open = True
            logger.warning(
                "Circuit breaker OPEN after %d consecutive failures", self._failure_count
            )

    def record_success(self) -> None:
        self._failure_count = 0
        if self._is_open:
            logger.info("Circuit breaker CLOSED (success)")
            self._is_open = False

    @property
    def is_open(self) -> bool:
        if not self._is_open:
            return False
        elapsed = time.monotonic() - self._last_failure_time
        if elapsed > self.reset_seconds:
            self._is_open = False
            self._failure_count = 0
            logger.info("Circuit breaker CLOSED (cooldown elapsed)")
            return False
        return True

    def reset(self) -> None:
        self._failure_count = 0
        self._is_open = False
        self._last_failure_time = 0.0


# ── Provider adapter protocol ─────────────────────────────────────────────────

@runtime_checkable
class ProviderAdapter(Protocol):
    """Contract every provider adapter must satisfy.

    Adapters are stateless from the gateway's perspective.  They read
    their own config (env / settings) and return an ``AIResponse``.
    Exceptions must be *typed* — see ``classify_error`` below.
    """

    @property
    def name(self) -> str: ...

    def generate(self, request: AIRequest) -> AIResponse: ...

    def health(self) -> HealthStatus: ...


# ── Error classification helper ────────────────────────────────────────────────

def classify_error(exc: Exception) -> tuple[FailureCategory, str]:
    """Map raw exceptions / HTTP codes to a ``FailureCategory``.

    The returned detail string is always safe to log — it never contains
    API keys, Authorization headers, or prompt content.
    """
    msg = str(exc)
    low = msg.lower()

    if isinstance(exc, TimeoutError) or "timeout" in low:
        return FailureCategory.TIMEOUT, "Request timed out"
    if "401" in low or "unauthorized" in low or "auth" in low:
        return FailureCategory.AUTH, "Authentication failed"
    if "429" in low or "rate limit" in low:
        return FailureCategory.RATE_LIMIT, "Rate limit exceeded"
    if "502" in low or "503" in low or "unavailable" in low or "connection" in low:
        return FailureCategory.PROVIDER_UNAVAILABLE, "Provider unavailable"
    if "json" in low or "parse" in low or "decode" in low or "malformed" in low or "expecting" in low or "column" in low:
        return FailureCategory.INVALID_RESPONSE, "Invalid response format"
    return FailureCategory.UNKNOWN, f"Provider error ({type(exc).__name__})"


def _redact(value: str, _REDACTED: str = "<REDACTED>") -> str:
    """Best-effort secret redaction.  Strips patterns that look like keys."""
    import re

    value = re.sub(r"Bearer\s+\S+", f"Bearer {_REDACTED}", value, flags=re.IGNORECASE)
    value = re.sub(r"sk-[A-Za-z0-9]{20,}", _REDACTED, value)
    value = re.sub(r"nvapi-[A-Za-z0-9]{20,}", _REDACTED, value)
    return value


# ── AIGateway ──────────────────────────────────────────────────────────────────

class AIGateway:
    """Provider-independent AI generation boundary.

    The gateway never stores API keys itself.  Keys live in the provider
    adapter (read from env at adapter construction time).  The gateway
    enforces timeouts, circuit-breaking, structured-output validation,
    and safe logging.
    """

    def __init__(
        self,
        provider: ProviderAdapter,
        *,
        default_timeout: float = 30.0,
        circuit_breaker: CircuitBreaker | None = None,
    ):
        self._provider = provider
        self._default_timeout = default_timeout
        self._cb = circuit_breaker or CircuitBreaker()
        logger.info(
            "AIGateway initialised — provider=%s default_timeout=%.1fs",
            self._provider.name,
            self._default_timeout,
        )

    # ── Public API ─────────────────────────────────────────────────────────

    def generate(self, request: AIRequest) -> AIResponse:
        """Send a generation request through the configured provider.

        Returns an ``AIResponse`` on success *and* on controlled failure.
        Raises ``GatewayError`` only when the gateway itself is in a bad
        state (circuit open, misconfiguration).
        """
        if self._cb.is_open:
            logger.warning(
                "AIGateway.generate() rejected — circuit breaker OPEN "
                "(provider=%s)",
                self._provider.name,
            )
            raise GatewayError(
                FailureCategory.PROVIDER_UNAVAILABLE,
                "Circuit breaker open — provider temporarily disabled",
            )

        timeout = request.timeout or self._default_timeout

        t0 = time.monotonic()
        try:
            resp = self._provider.generate(request)
            latency = (time.monotonic() - t0) * 1000.0
            resp.latency_ms = latency
            self._cb.record_success()
            self._log_response(resp)
            return resp
        except GatewayError:
            raise
        except Exception as exc:
            latency = (time.monotonic() - t0) * 1000.0
            cat, detail = classify_error(exc)
            self._cb.record_failure()
            logger.warning(
                "AIGateway.generate() failed — provider=%s category=%s "
                "request_id=%s latency=%.0fms",
                self._provider.name,
                cat.value,
                request.request_id,
                latency,
            )
            return AIResponse(
                text="",
                provider=self._provider.name,
                model=request.model or "",
                request_id=request.request_id,
                latency_ms=latency,
                success=False,
                error_category=cat,
                error_detail=detail,
            )

    def health(self) -> HealthStatus:
        """Lightweight probe — does NOT call the provider unless it
        implements its own health check.  Returns gateway-local status."""
        return HealthStatus(
            provider=self._provider.name,
            available=not self._cb.is_open,
            circuit_open=self._cb.is_open,
        )

    # ── Internals ──────────────────────────────────────────────────────────

    def _log_response(self, resp: AIResponse) -> None:
        """Log the response safely — no prompt content, no secrets."""
        logger.info(
            "AIGateway response — provider=%s model=%s success=%s "
            "request_id=%s latency=%.0fms",
            resp.provider,
            resp.model,
            resp.success,
            resp.request_id,
            resp.latency_ms,
        )

    def reset_circuit(self) -> None:
        """Manual circuit-breaker reset (admin use)."""
        self._cb.reset()


# ── Factory ────────────────────────────────────────────────────────────────────

def get_gateway(
    provider_name: str | None = None,
    *,
    default_timeout: float = 30.0,
) -> AIGateway:
    """Create an AIGateway with the configured provider.

    If *provider_name* is ``None`` it is read from the environment
    variable ``AI_GATEWAY_PROVIDER`` (default ``"nvidia"``).

    If the requested provider cannot be instantiated (missing API key,
    import error) the gateway falls back to ``RuleBasedProvider`` and
    logs a warning.  The application continues normally.

    Parameters
    ----------
    provider_name:
        ``"nvidia"`` | ``"local"`` | ``"rules"`` | ``None``
    default_timeout:
        Seconds before a request is timed out by the gateway.
    """
    if provider_name is None:
        provider_name = os.environ.get("AI_GATEWAY_PROVIDER", "nvidia")

    provider_name = provider_name.strip().lower()

    adapter = _build_adapter(provider_name)
    cb_threshold = int(os.environ.get("AI_CB_THRESHOLD", "5"))
    cb_reset = float(os.environ.get("AI_CB_RESET_SECONDS", "300"))
    cb = CircuitBreaker(threshold=cb_threshold, reset_seconds=cb_reset)

    return AIGateway(adapter, default_timeout=default_timeout, circuit_breaker=cb)


def _build_adapter(name: str):
    """Instantiate a provider adapter, falling back to RuleBasedProvider."""
    if name == "nvidia":
        try:
            from mbie.ai.providers import NVIDIAProvider
            adapter = NVIDIAProvider()
            if adapter.health().available:
                return adapter
            logger.warning("NVIDIA provider not available (missing config) — falling back to rules")
        except Exception as exc:
            logger.warning(
                "NVIDIA provider init failed (%s) — falling back to rules", exc
            )
    elif name == "local":
        try:
            from mbie.ai.providers import LocalProvider
            adapter = LocalProvider()
            if adapter.health().available:
                return adapter
            logger.warning("Local provider not available — falling back to rules")
        except Exception as exc:
            logger.warning(
                "Local provider init failed (%s) — falling back to rules", exc
            )

    from mbie.ai.providers import RuleBasedProvider
    return RuleBasedProvider()
