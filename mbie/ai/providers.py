"""
mbie.ai.providers — Concrete provider adapters for the AI Gateway.

NVIDIAProvider talks to the NVIDIA NIM / chat-completions-compatible API.
RuleBasedProvider is a zero-dependency fallback.
LocalProvider is a stub for future Ollama / local-runtime integration.

All providers:
- Read configuration from environment variables (never hardcoded secrets)
- Return ``AIResponse`` on both success and controlled failure
- Never expose raw exceptions or API keys to callers
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from mbie.ai.contracts import (
    AIRequest,
    AIResponse,
    FailureCategory,
    HealthStatus,
)
from mbie.ai.gateway import classify_error

logger = logging.getLogger("mbie.ai.providers")


# ── NVIDIA Provider ────────────────────────────────────────────────────────────

class NVIDIAProvider:
    """NVIDIA NIM / chat-completions-compatible API adapter.

    Configuration (all via environment variables — never hardcoded):

        AI_NVIDIA_API_KEY      — API key (required)
        AI_NVIDIA_ENDPOINT     — endpoint URL (default: https://integrate.api.nvidia.com/v1/chat/completions)
        AI_NVIDIA_MODEL        — model name (default: meta/llama-3.1-8b-instruct)
        AI_NVIDIA_TIMEOUT      — per-request timeout in seconds (default: 30)

    The adapter uses the OpenAI-compatible chat/completions format that
    NVIDIA NIM endpoints expose.  API keys are never logged.
    """

    def __init__(self) -> None:
        self._api_key = os.environ.get("AI_NVIDIA_API_KEY", "")
        self._endpoint = os.environ.get(
            "AI_NVIDIA_ENDPOINT",
            "https://integrate.api.nvidia.com/v1/chat/completions",
        )
        self._model = os.environ.get("AI_NVIDIA_MODEL", "meta/llama-3.1-8b-instruct")
        self._timeout = float(os.environ.get("AI_NVIDIA_TIMEOUT", "30"))

    @property
    def name(self) -> str:
        return "nvidia"

    def generate(self, request: AIRequest) -> AIResponse:
        """Send a generation request to the NVIDIA endpoint.

        Raises on network / auth / parse errors.  The gateway catches
        these and wraps them into controlled ``AIResponse`` objects.
        """
        import requests

        model = request.model or self._model
        timeout = request.timeout or self._timeout

        messages: list[dict[str, str]] = []
        if request.system_instruction:
            messages.append({"role": "system", "content": request.system_instruction})
        messages.append({"role": "user", "content": request.user_input})

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        resp = requests.post(
            self._endpoint,
            json=payload,
            headers=headers,
            timeout=timeout,
        )

        if resp.status_code == 401:
            raise RuntimeError("401 Unauthorized — invalid or missing API key")
        if resp.status_code == 429:
            raise RuntimeError("429 Rate limit exceeded")
        if resp.status_code == 403:
            raise RuntimeError("403 Forbidden — API access denied")
        if resp.status_code >= 500:
            raise RuntimeError(f"{resp.status_code} Server error")
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")

        body = resp.json()
        text = body.get("choices", [{}])[0].get("message", {}).get("content", "")

        return AIResponse(
            text=text,
            provider="nvidia",
            model=model,
            request_id=request.request_id,
            latency_ms=0.0,  # filled by gateway
            success=True,
        )

    def health(self) -> HealthStatus:
        """Lightweight health probe — checks configuration only."""
        has_key = bool(self._api_key and self._api_key.strip())
        has_endpoint = bool(self._endpoint)
        return HealthStatus(
            provider="nvidia",
            model=self._model,
            available=has_key and has_endpoint,
            last_error_category=None,
        )


# ── Rule-based Fallback Provider ──────────────────────────────────────────────

class RuleBasedProvider:
    """Zero-dependency, zero-availability-barrier fallback provider.

    Extracts keyword signals from the prompt and returns a deterministic
    analysis.  Always available — no API key needed.
    """

    def __init__(self) -> None:
        self._model = "rules-v1"

    @property
    def name(self) -> str:
        return "rules"

    def generate(self, request: AIRequest) -> AIResponse:
        prompt = (request.system_instruction + " " + request.user_input).lower()

        bull = sum(
            1
            for k in (
                "bullish", "call", "buy ce", "uptrend", "above ema",
                "positive pcr", "fii buying", "bounce", "breakout",
            )
            if k in prompt
        )
        bear = sum(
            1
            for k in (
                "bearish", "put", "buy pe", "downtrend", "below ema",
                "negative pcr", "fii selling", "breakdown", "fall",
            )
            if k in prompt
        )

        if bull > bear:
            bias = "BULLISH"
        elif bear > bull:
            bias = "BEARISH"
        else:
            bias = "NEUTRAL"

        text = (
            f"Rule-based analysis (no AI provider configured):\n"
            f"Market bias: {bias}\n"
            f"Bullish signals: {bull}  |  Bearish signals: {bear}\n"
            f"Recommendation: "
            f"{'BUY CALL options on dips' if bias == 'BULLISH' else 'BUY PUT options on rallies' if bias == 'BEARISH' else 'Wait for clearer direction'}"
        )

        return AIResponse(
            text=text,
            provider="rules",
            model=self._model,
            request_id=request.request_id,
            latency_ms=0.0,
            success=True,
        )

    def health(self) -> HealthStatus:
        return HealthStatus(provider="rules", model=self._model, available=True)


# ── Local Provider (stub) ─────────────────────────────────────────────────────

class LocalProvider:
    """Stub for future Ollama / local-runtime integration.

    Phase 1 does NOT install Ollama.  This adapter boundary is created
    so that later phases can drop in a real implementation without
    changing the gateway contract.

    Configuration (future):

        AI_LOCAL_ENDPOINT  — Ollama or compatible endpoint (default: http://localhost:11434/v1/chat/completions)
        AI_LOCAL_MODEL     — model name (default: llama3.1)
    """

    def __init__(self) -> None:
        self._endpoint = os.environ.get(
            "AI_LOCAL_ENDPOINT", "http://localhost:11434/v1/chat/completions"
        )
        self._model = os.environ.get("AI_LOCAL_MODEL", "llama3.1")

    @property
    def name(self) -> str:
        return "local"

    def generate(self, request: AIRequest) -> AIResponse:
        """Not yet implemented — raises GatewayError via the gateway."""
        raise NotImplementedError(
            "Local provider is a Phase 1 stub. "
            "Install Ollama and implement this adapter in a later phase."
        )

    def health(self) -> HealthStatus:
        return HealthStatus(
            provider="local",
            model=self._model,
            available=False,
            last_error_category=FailureCategory.CONFIG_ERROR,
            last_error_detail="Local provider not yet implemented",
        )
