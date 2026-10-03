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


def _normalise_endpoint(url: str) -> str:
    """Normalise either a base URL or a full endpoint to the chat/completions URL.

    ``https://integrate.api.nvidia.com/v1`` (base) and
    ``https://integrate.api.nvidia.com/v1/chat/completions`` (full) both map to
    the full chat/completions URL so the adapter accepts either form.
    """
    url = (url or "").strip()
    if not url:
        return ""
    url = url.rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


# ── NVIDIA Provider ────────────────────────────────────────────────────────────

class NVIDIAProvider:
    """NVIDIA NIM / chat-completions-compatible API adapter.

    Configuration (all via environment variables — never hardcoded).

    Two compatible env-var namespaces are supported and are resolved in
    priority order (``AI_NVIDIA_*`` first, then the legacy ``NVIDIA_*``
    namespace used by the rest of the project / ``.env``):

        AI_NVIDIA_API_KEY | NVIDIA_API_KEY   — API key (required)
        AI_NVIDIA_ENDPOINT | NVIDIA_BASE_URL — endpoint or base URL
        AI_NVIDIA_MODEL    | NVIDIA_MODEL    — model name
        AI_NVIDIA_TIMEOUT                     — per-request timeout in seconds

    The adapter uses the OpenAI-compatible chat/completions format that
    NVIDIA NIM endpoints expose.  API keys are never logged.
    """

    def __init__(self) -> None:
        self._api_key = os.environ.get("AI_NVIDIA_API_KEY") or os.environ.get(
            "NVIDIA_API_KEY", ""
        )
        endpoint = (
            os.environ.get("AI_NVIDIA_ENDPOINT")
            or os.environ.get("NVIDIA_BASE_URL")
            or "https://integrate.api.nvidia.com/v1"
        )
        self._endpoint = _normalise_endpoint(endpoint)
        self._model = (
            os.environ.get("AI_NVIDIA_MODEL")
            or os.environ.get("NVIDIA_MODEL")
            or "meta/llama-3.1-8b-instruct"
        )
        self._timeout = float(
            os.environ.get("AI_NVIDIA_TIMEOUT") or os.environ.get("NVIDIA_TIMEOUT", "30")
        )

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
        if getattr(request, "enable_thinking", None) is not None:
            payload["chat_template_kwargs"] = {"enable_thinking": bool(request.enable_thinking)}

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

    def probe(self) -> HealthStatus:
        """Reachability probe — lists serving models from the endpoint.

        Performs a real network call (``GET {base}/models``).  Used only by
        admin / status pages; never by the hot path.  Exceptions are always
        collapsed into a ``HealthStatus`` — keys are never surfaced.
        """
        import requests

        base = self._endpoint.rsplit("/chat/completions", 1)[0]
        try:
            resp = requests.get(
                f"{base}/models",
                headers={"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"},
                timeout=min(self._timeout, 10.0),
            )
        except Exception as exc:
            cat, detail = classify_error(exc)
            return HealthStatus(
                provider="nvidia",
                model=self._model,
                available=False,
                last_error_category=cat,
                last_error_detail=detail,
            )
        if resp.status_code == 200:
            try:
                models = sorted(
                    m.get("id", "?") for m in resp.json().get("data", [])
                )
                return HealthStatus(
                    provider="nvidia",
                    model=self._model,
                    available=True,
                    last_error_detail="; ".join(models[:8]) or "",
                )
            except Exception:
                return HealthStatus(
                    provider="nvidia", model=self._model, available=True
                )
        return HealthStatus(
            provider="nvidia",
            model=self._model,
            available=False,
            last_error_category=classify_error(
                RuntimeError(f"HTTP {resp.status_code}")
            )[0],
            last_error_detail=f"HTTP {resp.status_code}",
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


# ── Local Provider (Ollama / self-hosted) ─────────────────────────────────────

class LocalProvider:
    """Ollama / self-hosted local-runtime adapter (Phase 2, now live).

    Talks to an Ollama server over its OpenAI-compatible ``/v1/chat/completions``
    endpoint (Ollama exposes this natively since v0.1.34).  If only
    ``OLLAMA_HOST`` is given the adapter appends ``/v1/chat/completions``; a
    full ``AI_OLLAMA_ENDPOINT`` / ``AI_LOCAL_ENDPOINT`` overrides it entirely.

    Configuration (all via environment variables — never hardcoded):

        OLLAMA_HOST            — server base (default: http://localhost:11434)
        OLLAMA_MODEL           — model name (default: llama3.1)
        AI_OLLAMA_ENDPOINT     — full OpenAI-compatible chat URL (optional)
        AI_LOCAL_ENDPOINT      — legacy alias for AI_OLLAMA_ENDPOINT
        AI_LOCAL_MODEL         — legacy alias for OLLAMA_MODEL
        AI_OLLAMA_TIMEOUT      — per-request timeout in seconds (default: 60)

    A local runtime never holds secrets, so no auth header is sent.
    """

    def __init__(self) -> None:
        self._host = os.environ.get("OLLAMA_HOST", "").strip().rstrip("/")
        endpoint = (
            os.environ.get("AI_OLLAMA_ENDPOINT")
            or os.environ.get("AI_LOCAL_ENDPOINT")
            or ""
        )
        self._endpoint = _normalise_endpoint(
            endpoint if endpoint else f"{self._host}/v1"
        )
        self._model = (
            os.environ.get("OLLAMA_MODEL")
            or os.environ.get("AI_LOCAL_MODEL")
            or "llama3.1"
        )
        self._timeout = float(os.environ.get("AI_OLLAMA_TIMEOUT", "60"))

    @property
    def name(self) -> str:
        return "local"

    def generate(self, request: AIRequest) -> AIResponse:
        """Send a generation request to the local Ollama server.

        Raises on network / parse errors.  The gateway catches these and
        wraps them into controlled ``AIResponse`` objects.
        """
        import requests

        model = request.model or self._model
        timeout = request.timeout or self._timeout

        messages: list[dict[str, str]] = []
        if request.system_instruction:
            messages.append({"role": "system", "content": request.system_instruction})
        messages.append({"role": "user", "content": request.user_input})

        payload: dict[str, Any] = {"model": model, "messages": messages}
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens

        headers = {"Content-Type": "application/json", "Accept": "application/json"}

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
        if resp.status_code >= 500:
            raise RuntimeError(f"{resp.status_code} Server error")
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")

        body = resp.json()
        text = body.get("choices", [{}])[0].get("message", {}).get("content", "")

        return AIResponse(
            text=text,
            provider="local",
            model=model,
            request_id=request.request_id,
            latency_ms=0.0,  # filled by gateway
            success=True,
        )

    def health(self) -> HealthStatus:
        """Lightweight health check — configuration only (no network)."""
        has_host = bool(self._host or os.environ.get("AI_OLLAMA_ENDPOINT"))
        return HealthStatus(
            provider="local",
            model=self._model,
            available=has_host,
            last_error_category=(
                None if has_host else FailureCategory.CONFIG_ERROR
            ),
            last_error_detail=(
                "" if has_host else "OLLAMA_HOST not configured"
            ),
        )

    def probe(self) -> HealthStatus:
        """Reachability probe — lists installed models from the server.

        Performs a real network call (``GET {host}/api/tags``).  Used only by
        admin / status pages; never by the hot path.
        """
        if not self._host:
            return HealthStatus(
                provider="local",
                model=self._model,
                available=False,
                last_error_category=FailureCategory.CONFIG_ERROR,
                last_error_detail="OLLAMA_HOST not configured",
            )
        import requests

        try:
            resp = requests.get(f"{self._host}/api/tags", timeout=min(self._timeout, 10.0))
        except Exception as exc:
            cat, detail = classify_error(exc)
            return HealthStatus(
                provider="local",
                model=self._model,
                available=False,
                last_error_category=cat,
                last_error_detail=detail,
            )
        if resp.status_code == 200:
            try:
                models = sorted(
                    m.get("name", "?") for m in resp.json().get("models", [])
                )
                return HealthStatus(
                    provider="local",
                    model=self._model,
                    available=True,
                    last_error_detail="; ".join(models[:8]) or "",
                )
            except Exception:
                return HealthStatus(
                    provider="local", model=self._model, available=True
                )
        return HealthStatus(
            provider="local",
            model=self._model,
            available=False,
            last_error_category=classify_error(
                RuntimeError(f"HTTP {resp.status_code}")
            )[0],
            last_error_detail=f"HTTP {resp.status_code}",
        )
