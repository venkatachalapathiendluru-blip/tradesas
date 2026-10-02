"""
mbie.ai — Provider-independent AI Gateway (Phase 1 foundation).

This package provides a clean abstraction layer between the application and
AI providers.  The application calls ``generate()`` or ``health()`` through
the ``AIGateway``; the gateway delegates to the configured provider adapter
(NVIDIA, local Ollama, or a rule-based fallback).

Phase 1 scope:
- Typed request / response contracts
- Provider adapter protocol
- NVIDIA provider adapter (via env config)
- Rule-based fallback provider
- Circuit breaker (conservative, infrastructure-level)
- Failure categorisation + secret-safe error handling
- Structured-output validation stub (generic, not trading-specific)

Phase 1 does NOT:
- Connect to trading execution
- Connect to every realtime tick
- Implement RAG, LangGraph, embeddings, or similarity
- Install Ollama or other large runtimes
"""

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
    get_gateway,
)
from mbie.ai.providers import (
    LocalProvider,
    NVIDIAProvider,
    RuleBasedProvider,
)

__all__ = [
    "AIRequest",
    "AIResponse",
    "FailureCategory",
    "HealthStatus",
    "StructuredOutputSpec",
    "AIGateway",
    "CircuitBreaker",
    "GatewayError",
    "get_gateway",
    "NVIDIAProvider",
    "LocalProvider",
    "RuleBasedProvider",
]
