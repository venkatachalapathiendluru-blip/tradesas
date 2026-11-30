"""Provider access for the News AI Intelligence layer.

REUSES the project's single AI boundary — ``mbie.ai`` / ``AIGateway`` with its
NVIDIA NIM adapter.  No second HTTP client, no hardcoded key: the adapter reads
``AI_NVIDIA_API_KEY``/``NVIDIA_API_KEY`` and the endpoint from the environment
exactly like every other AI consumer in the repo.

The gateway falls back to a deterministic ``RuleBasedProvider`` when NVIDIA is
not configured.  That is fine for chat, but useless as a "news explanation", so
this module detects the fallback and reports the layer as *unavailable* rather
than persisting a fake briefing.
"""
from __future__ import annotations

import logging

from django.conf import settings

from marketdata.news_ai import config

logger = logging.getLogger(__name__)


class NewsAIUnavailable(RuntimeError):
    """The configured AI provider cannot serve a briefing right now."""


def _setting(name: str, default):
    return getattr(settings, name, default)


def is_enabled() -> bool:
    return bool(_setting("NEWS_AI_ENABLED", True))


def get_model() -> str:
    return str(_setting("NEWS_AI_MODEL", config.DEFAULT_MODEL) or config.DEFAULT_MODEL)


def get_timeout() -> float:
    try:
        return float(_setting("NEWS_AI_TIMEOUT", 45))
    except (TypeError, ValueError):
        return 45.0


def get_gateway():
    """Return an ``AIGateway`` bound to the configured provider.

    Raises :class:`NewsAIUnavailable` when NVIDIA is not usable, so callers
    fail fast and cheaply instead of burning a request.
    """
    if not is_enabled():
        raise NewsAIUnavailable("NEWS_AI_ENABLED is false")

    provider_name = str(_setting("NEWS_AI_PROVIDER", "nvidia") or "nvidia").strip().lower()
    try:
        from mbie.ai import get_gateway as build_gateway
    except Exception as exc:  # pragma: no cover - import guard
        raise NewsAIUnavailable(f"AI gateway unavailable ({type(exc).__name__})") from exc

    try:
        gateway = build_gateway(provider_name, default_timeout=get_timeout())
    except Exception as exc:
        raise NewsAIUnavailable(f"AI gateway init failed ({type(exc).__name__})") from exc

    # mbie.ai falls back to a deterministic rules provider when the real one
    # is not configured.  Never persist that as an "AI explanation".
    if gateway.health().provider != provider_name:
        raise NewsAIUnavailable(f"provider '{provider_name}' not configured")
    return gateway


def generate(system: str, user: str, *, max_tokens: int = 700, thinking=None, timeout=None) -> tuple:
    """Run one completion. Returns ``(text, provider, model)``.

    Provider failures surface as :class:`NewsAIUnavailable` so the caller can
    mark the article FAILED and move on.  The error detail is deliberately the
    redacted category from the gateway — never the raw provider payload.
    """
    from mbie.ai import AIRequest

    gateway = get_gateway()
    request = AIRequest(
        model=get_model(),
        system_instruction=system,
        user_input=user,
        temperature=0.2,
        max_tokens=max_tokens,
        timeout=timeout or get_timeout(),
        enable_thinking=thinking,
    )
    try:
        response = gateway.generate(request)
    except Exception as exc:
        # GatewayError (circuit open / misconfiguration) — safe, already redacted.
        detail = str(getattr(exc, "detail", "") or type(exc).__name__)
        raise NewsAIUnavailable(detail[:200]) from exc

    if not getattr(response, "success", False):
        category = getattr(getattr(response, "error_category", None), "value", "unknown")
        raise NewsAIUnavailable(f"{category}")

    text = (getattr(response, "text", "") or "").strip()
    if not text:
        raise NewsAIUnavailable("empty_response")
    return text, getattr(response, "provider", "") or "", getattr(response, "model", "") or ""
