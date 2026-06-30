"""
AI Provider Abstraction — swap between Claude, Gemini, OpenAI, DeepSeek, or rule-based
without touching any business logic.

Usage:
    from marketdata.services.ai_provider import get_provider
    provider = get_provider("claude")          # or "gemini", "openai", "deepseek", "rules"
    result = provider.analyze(system_prompt, user_prompt)
    print(result["text"], result["provider"])
"""

from __future__ import annotations

import logging
from typing import Protocol, runtime_checkable

from django.conf import settings

logger = logging.getLogger(__name__)

# ── Return-value contract ─────────────────────────────────────────────────────
# Every provider returns this shape. Callers can always count on these keys.
# {
#   "text":     str   — the assistant response
#   "provider": str   — "claude" | "gemini" | "openai" | "deepseek" | "rules"
#   "model":    str   — exact model ID used
#   "tokens":   int   — approximate token count (0 if unknown)
#   "error":    str   — "" on success, error message on failure
# }


@runtime_checkable
class AIProvider(Protocol):
    def analyze(self, system_prompt: str, user_prompt: str, max_tokens: int = 1024) -> dict:
        ...

    @property
    def name(self) -> str:
        ...


# ── Rule-based fallback (always available, no API key needed) ─────────────────

class RuleBasedProvider:
    """
    Zero-dependency fallback. Returns a structured analysis built from
    keyword signals in the prompt. Used when no API key is configured
    or when upstream AI providers are down.
    """

    name = "rules"

    def analyze(self, system_prompt: str, user_prompt: str, max_tokens: int = 1024) -> dict:
        prompt_lower = user_prompt.lower()

        bull_keywords = ["bullish", "call", "buy ce", "uptrend", "above ema", "positive pcr",
                         "fii buying", "bounce", "breakout", "recovery"]
        bear_keywords = ["bearish", "put", "buy pe", "downtrend", "below ema", "negative pcr",
                         "fii selling", "breakdown", "fall", "correction"]

        bull_score = sum(1 for k in bull_keywords if k in prompt_lower)
        bear_score = sum(1 for k in bear_keywords if k in prompt_lower)

        if bull_score > bear_score:
            bias = "BULLISH"
            confidence = min(60 + (bull_score - bear_score) * 5, 85)
        elif bear_score > bull_score:
            bias = "BEARISH"
            confidence = min(60 + (bear_score - bull_score) * 5, 85)
        else:
            bias = "NEUTRAL"
            confidence = 50

        text = (
            f"Rule-based analysis (no AI provider configured):\n"
            f"Market bias: {bias} (confidence: {confidence}%)\n"
            f"Bullish signals detected: {bull_score}\n"
            f"Bearish signals detected: {bear_score}\n"
            f"Recommendation: {'BUY CALL options on dips' if bias == 'BULLISH' else 'BUY PUT options on rallies' if bias == 'BEARISH' else 'Wait for clearer direction'}"
        )
        return {"text": text, "provider": "rules", "model": "rules-v1", "tokens": 0, "error": ""}


# ── Claude (Anthropic) ────────────────────────────────────────────────────────

class ClaudeProvider:
    name = "claude"

    def __init__(self, model: str | None = None):
        self.model = model or getattr(settings, "ANALYST_MODEL", "claude-haiku-4-5-20251001")
        self._client = None

    def _get_client(self):
        if self._client is None:
            import anthropic
            api_key = getattr(settings, "ANTHROPIC_API_KEY", "")
            if not api_key:
                raise RuntimeError("ANTHROPIC_API_KEY not configured")
            self._client = anthropic.Anthropic(api_key=api_key)
        return self._client

    def analyze(self, system_prompt: str, user_prompt: str, max_tokens: int = 1024) -> dict:
        try:
            client = self._get_client()
            msg = client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system_prompt,
                messages=[{"role": "user", "content": user_prompt}],
            )
            text = msg.content[0].text if msg.content else ""
            tokens = getattr(msg.usage, "output_tokens", 0)
            return {"text": text, "provider": "claude", "model": self.model, "tokens": tokens, "error": ""}
        except Exception as e:
            logger.warning("ClaudeProvider error: %s", e)
            return {"text": "", "provider": "claude", "model": self.model, "tokens": 0, "error": str(e)}


# ── Google Gemini ─────────────────────────────────────────────────────────────

class GeminiProvider:
    name = "gemini"

    def __init__(self, model: str = "gemini-2.0-flash"):
        self.model = model
        self._configured = False

    def _ensure_configured(self):
        if not self._configured:
            import google.generativeai as genai
            api_key = getattr(settings, "GEMINI_API_KEY", "") or getattr(settings, "GOOGLE_AI_API_KEY", "")
            if not api_key:
                raise RuntimeError("GEMINI_API_KEY not configured")
            genai.configure(api_key=api_key)
            self._configured = True

    def analyze(self, system_prompt: str, user_prompt: str, max_tokens: int = 1024) -> dict:
        try:
            self._ensure_configured()
            import google.generativeai as genai
            model = genai.GenerativeModel(
                self.model,
                system_instruction=system_prompt,
            )
            response = model.generate_content(
                user_prompt,
                generation_config={"max_output_tokens": max_tokens},
            )
            text = response.text or ""
            return {"text": text, "provider": "gemini", "model": self.model, "tokens": 0, "error": ""}
        except Exception as e:
            logger.warning("GeminiProvider error: %s", e)
            return {"text": "", "provider": "gemini", "model": self.model, "tokens": 0, "error": str(e)}


# ── OpenAI ────────────────────────────────────────────────────────────────────

class OpenAIProvider:
    name = "openai"

    def __init__(self, model: str = "gpt-4o-mini"):
        self.model = model
        self._client = None

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI
            api_key = getattr(settings, "OPENAI_API_KEY", "")
            if not api_key:
                raise RuntimeError("OPENAI_API_KEY not configured")
            self._client = OpenAI(api_key=api_key)
        return self._client

    def analyze(self, system_prompt: str, user_prompt: str, max_tokens: int = 1024) -> dict:
        try:
            client = self._get_client()
            response = client.chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
            text = response.choices[0].message.content or ""
            tokens = getattr(response.usage, "completion_tokens", 0)
            return {"text": text, "provider": "openai", "model": self.model, "tokens": tokens, "error": ""}
        except Exception as e:
            logger.warning("OpenAIProvider error: %s", e)
            return {"text": "", "provider": "openai", "model": self.model, "tokens": 0, "error": str(e)}


# ── DeepSeek ──────────────────────────────────────────────────────────────────

class DeepSeekProvider:
    """DeepSeek uses an OpenAI-compatible API."""
    name = "deepseek"

    def __init__(self, model: str = "deepseek-chat"):
        self.model = model
        self._client = None

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI
            api_key = getattr(settings, "DEEPSEEK_API_KEY", "")
            if not api_key:
                raise RuntimeError("DEEPSEEK_API_KEY not configured")
            self._client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
        return self._client

    def analyze(self, system_prompt: str, user_prompt: str, max_tokens: int = 1024) -> dict:
        try:
            client = self._get_client()
            response = client.chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
            text = response.choices[0].message.content or ""
            tokens = getattr(response.usage, "completion_tokens", 0)
            return {"text": text, "provider": "deepseek", "model": self.model, "tokens": tokens, "error": ""}
        except Exception as e:
            logger.warning("DeepSeekProvider error: %s", e)
            return {"text": "", "provider": "deepseek", "model": self.model, "tokens": 0, "error": str(e)}


# ── Factory ───────────────────────────────────────────────────────────────────

_PROVIDER_MAP = {
    "claude":   ClaudeProvider,
    "gemini":   GeminiProvider,
    "openai":   OpenAIProvider,
    "deepseek": DeepSeekProvider,
    "rules":    RuleBasedProvider,
}


def get_provider(name: str | None = None) -> AIProvider:
    """
    Return the configured AI provider.
    Falls back gracefully:  configured provider → RuleBasedProvider on any import/key error.

    name: "claude" | "gemini" | "openai" | "deepseek" | "rules" | None (reads settings)
    """
    if name is None:
        name = getattr(settings, "AI_PROVIDER", "claude")

    name = name.lower()
    cls = _PROVIDER_MAP.get(name)
    if cls is None:
        logger.warning("Unknown AI provider '%s'; falling back to rules", name)
        return RuleBasedProvider()

    try:
        return cls()
    except Exception as e:
        logger.warning("Could not instantiate %s provider: %s; using rules fallback", name, e)
        return RuleBasedProvider()


def analyze_with_fallback(
    system_prompt: str,
    user_prompt: str,
    provider_name: str | None = None,
    max_tokens: int = 1024,
) -> dict:
    """
    Convenience wrapper: try the configured provider, fall back to rules on error.
    Always returns a valid result dict — never raises.
    """
    provider = get_provider(provider_name)
    result = provider.analyze(system_prompt, user_prompt, max_tokens)
    if result.get("error") and not result.get("text"):
        logger.warning("Primary provider failed (%s), using rule-based fallback", result["error"])
        result = RuleBasedProvider().analyze(system_prompt, user_prompt, max_tokens)
    return result
