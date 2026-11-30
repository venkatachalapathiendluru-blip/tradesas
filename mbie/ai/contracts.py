"""
mbie.ai.contracts — Typed request / response / error contracts for the AI Gateway.

These are the *only* types callers ever see.  Provider-specific details
(API headers, SDK objects, retry state) never leak past the Gateway.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# ── Failure categories ────────────────────────────────────────────────────────

class FailureCategory(str, Enum):
    """Machine-readable failure classification."""

    TIMEOUT = "timeout"
    AUTH = "auth"
    RATE_LIMIT = "rate_limit"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    INVALID_RESPONSE = "invalid_response"
    STRUCTURED_OUTPUT = "structured_output"
    CONFIG_ERROR = "config_error"
    UNKNOWN = "unknown"


# ── Structured output spec ────────────────────────────────────────────────────

@dataclass(frozen=True)
class StructuredOutputSpec:
    """Hints for providers that support JSON / structured responses.

    This is *generic* — not trading-specific.  Callers can supply a JSON
    schema dict later when the project adds trading-specific AI schemas.
    """

    response_format: str = "text"  # "text" | "json_object" | "json_schema"
    json_schema: dict[str, Any] | None = None
    strict: bool = False


# ── Request ────────────────────────────────────────────────────────────────────

@dataclass
class AIRequest:
    """All parameters for a single AI generation call."""

    model: str | None = None
    system_instruction: str = ""
    user_input: str = ""
    temperature: float | None = None
    max_tokens: int | None = None
    timeout: float | None = None
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    structured_output: StructuredOutputSpec | None = None
    # Reasoning models (e.g. Nemotron 3): None = provider default; False turns
    # hidden "thinking" off so short tasks don't spend the whole token budget
    # reasoning and return empty content.
    enable_thinking: bool | None = None


# ── Response ───────────────────────────────────────────────────────────────────

@dataclass
class AIResponse:
    """Stable internal response structure.  Never leaks provider secrets."""

    text: str
    provider: str
    model: str
    request_id: str
    latency_ms: float
    success: bool
    structured_output_valid: bool | None = None
    error_category: FailureCategory | None = None
    error_detail: str = ""


# ── Health ─────────────────────────────────────────────────────────────────────

@dataclass
class HealthStatus:
    """Lightweight provider-health probe result."""

    provider: str
    model: str | None = None
    available: bool = False
    circuit_open: bool = False
    last_error_category: FailureCategory | None = None
    last_error_detail: str = ""  # redacted — never contains secrets
    latency_ms: float | None = None
