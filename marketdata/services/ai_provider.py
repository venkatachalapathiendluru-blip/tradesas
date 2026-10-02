"""
AI Provider Abstraction — swap between Claude, Gemini, OpenAI, DeepSeek, NVIDIA NIM,
or rule-based without touching any business logic.

Usage:
    from marketdata.services.ai_provider import get_provider
    provider = get_provider("nvidia")          # or "claude", "gemini", "openai", "deepseek", "rules"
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


# ── Ollama (local, OpenAI-compatible) ─────────────────────────────────────────

class OllamaProvider:
    """Local Ollama LLM served via the OpenAI-compatible endpoint.

    Only used when AI_FAST_PROVIDER=ollama (or explicitly requested) and an
    Ollama server is reachable at OLLAMA_BASE_URL. Never a hard dependency.
    """
    name = "ollama"

    def __init__(self, model: str | None = None):
        self.model = model or getattr(settings, "OLLAMA_MODEL", "llama3.1:8b")
        self._client = None

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI
            base_url = getattr(settings, "OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
            self._client = OpenAI(api_key="ollama", base_url=base_url,
                                  timeout=getattr(settings, "AI_TIMEOUT", 50))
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
            return {"text": text, "provider": "ollama", "model": self.model, "tokens": 0, "error": ""}
        except Exception as e:
            logger.warning("OllamaProvider error: %s", e)
            return {"text": "", "provider": "ollama", "model": self.model, "tokens": 0, "error": str(e)}

    def stream_many(self, system_prompt: str, messages: list, max_tokens: int = 1024):
        try:
            client = self._get_client()
            response = client.chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                messages=[{"role": "system", "content": system_prompt}, *messages],
                stream=True,
            )
            for chunk in response:
                if not getattr(chunk, "choices", None):
                    continue
                delta = chunk.choices[0].delta
                txt = (delta.content or "") if delta else ""
                if txt:
                    yield {"delta": txt, "done": False, "model": self.model,
                           "provider": self.name, "tokens": 0}
            yield {"delta": "", "done": True, "model": self.model,
                   "provider": self.name, "tokens": 0, "error": ""}
        except Exception as e:
            logger.warning("OllamaProvider stream error: %s", e)
            yield {"delta": "", "done": True, "model": self.model,
                   "provider": self.name, "tokens": 0, "error": str(e)}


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
            self._client = OpenAI(api_key=api_key,
                                  timeout=getattr(settings, "AI_TIMEOUT", 50))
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

    def stream_many(self, system_prompt: str, messages: list, max_tokens: int = 1024):
        try:
            client = self._get_client()
            response = client.chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                messages=[{"role": "system", "content": system_prompt}, *messages],
                stream=True,
            )
            for chunk in response:
                if not getattr(chunk, "choices", None):
                    continue
                delta = chunk.choices[0].delta
                txt = (delta.content or "") if delta else ""
                if txt:
                    yield {"delta": txt, "done": False, "model": self.model,
                           "provider": self.name, "tokens": 0}
            yield {"delta": "", "done": True, "model": self.model,
                   "provider": self.name, "tokens": 0, "error": ""}
        except Exception as e:
            logger.warning("OpenAIProvider stream error: %s", e)
            yield {"delta": "", "done": True, "model": self.model,
                   "provider": self.name, "tokens": 0, "error": str(e)}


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
            self._client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com",
                                  timeout=getattr(settings, "AI_TIMEOUT", 50))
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

    def stream_many(self, system_prompt: str, messages: list, max_tokens: int = 1024):
        try:
            client = self._get_client()
            response = client.chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                messages=[{"role": "system", "content": system_prompt}, *messages],
                stream=True,
            )
            for chunk in response:
                if not getattr(chunk, "choices", None):
                    continue
                delta = chunk.choices[0].delta
                txt = (delta.content or "") if delta else ""
                if txt:
                    yield {"delta": txt, "done": False, "model": self.model,
                           "provider": self.name, "tokens": 0}
            yield {"delta": "", "done": True, "model": self.model,
                   "provider": self.name, "tokens": 0, "error": ""}
        except Exception as e:
            logger.warning("DeepSeekProvider stream error: %s", e)
            yield {"delta": "", "done": True, "model": self.model,
                   "provider": self.name, "tokens": 0, "error": str(e)}


# ── NVIDIA NIM (OpenAI-compatible, build.nvidia.com) ─────────────────────────

class NVIDIAProvider:
    """NVIDIA NIM chat models served via an OpenAI-compatible endpoint.

    Free self-service API key: https://build.nvidia.com (sign in → Get API Key).
    Endpoint: https://integrate.api.nvidia.com/v1
    """
    name = "nvidia"

    def __init__(self, model: str | None = None):
        self.model = model or getattr(settings, "NVIDIA_MODEL", "meta/llama-3.1-405b-instruct")
        self._client = None

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI
            api_key = getattr(settings, "NVIDIA_API_KEY", "")
            if not api_key:
                raise RuntimeError("NVIDIA_API_KEY not configured")
            base_url = getattr(
                settings, "NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"
            )
            self._client = OpenAI(api_key=api_key, base_url=base_url,
                                  timeout=getattr(settings, "AI_TIMEOUT", 50))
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
            return {"text": text, "provider": "nvidia", "model": self.model, "tokens": tokens, "error": ""}
        except Exception as e:
            logger.warning("NVIDIAProvider error: %s", e)
            return {"text": "", "provider": "nvidia", "model": self.model, "tokens": 0, "error": str(e)}

    def stream_many(self, system_prompt: str, messages: list, max_tokens: int = 1024):
        try:
            client = self._get_client()
            response = client.chat.completions.create(
                model=self.model,
                max_tokens=max_tokens,
                messages=[{"role": "system", "content": system_prompt}, *messages],
                stream=True,
            )
            for chunk in response:
                if not getattr(chunk, "choices", None):
                    continue
                delta = chunk.choices[0].delta
                txt = (delta.content or "") if delta else ""
                if txt:
                    yield {"delta": txt, "done": False, "model": self.model,
                           "provider": self.name, "tokens": 0}
            yield {"delta": "", "done": True, "model": self.model,
                   "provider": self.name, "tokens": 0, "error": ""}
        except Exception as e:
            logger.warning("NVIDIAProvider stream error: %s", e)
            yield {"delta": "", "done": True, "model": self.model,
                   "provider": self.name, "tokens": 0, "error": str(e)}


# ── Factory ───────────────────────────────────────────────────────────────────

_PROVIDER_MAP = {
    "claude":   ClaudeProvider,
    "gemini":   GeminiProvider,
    "openai":   OpenAIProvider,
    "deepseek": DeepSeekProvider,
    "nvidia":   NVIDIAProvider,
    "ollama":   OllamaProvider,
    "rules":    RuleBasedProvider,
}


def get_provider(name: str | None = None, model: str | None = None) -> AIProvider:
    """
    Return the configured AI provider.
    Falls back gracefully:  configured provider → RuleBasedProvider on any import/key error.

    name: "claude" | "gemini" | "openai" | "deepseek" | "nvidia" | "ollama" | "rules" | None (reads settings)
    model: optional provider-specific model override (used for fast/complex routing).
    """
    if name is None:
        name = getattr(settings, "AI_PROVIDER", "claude")

    name = name.lower()
    cls = _PROVIDER_MAP.get(name)
    if cls is None:
        logger.warning("Unknown AI provider '%s'; falling back to rules", name)
        return RuleBasedProvider()

    try:
        if model:
            try:
                return cls(model=model)
            except (TypeError, AttributeError):
                pass  # provider does not accept a model override
        return cls()
    except Exception as e:
        logger.warning("Could not instantiate %s provider: %s; using rules fallback", name, e)
        return RuleBasedProvider()


def explain_trade(trade: dict) -> str:
    """
    Generate a plain-English explanation of why a trade won, lost, or expired.

    Parameters:
        trade: dict with keys matching AutoTrade model fields:
            index, option_type, strike, entry_price, exit_price, sl_price,
            pnl, pnl_pct, outcome, exit_reason, created_at,
            signal_ref (optional TradeSignal dict or None)

    Returns:
        A 3-5 sentence narrative string (rule-based if AI key unavailable).
    """
    index       = trade.get("index", "NIFTY")
    opt         = trade.get("option_type", "CE")
    strike      = trade.get("strike", 0)
    entry       = float(trade.get("entry_price") or 0)
    exit_p      = float(trade.get("exit_price") or 0)
    sl          = float(trade.get("sl_price") or 0)
    pnl_pct     = float(trade.get("pnl_pct") or 0)
    outcome     = trade.get("outcome", "CLOSED")
    exit_reason = trade.get("exit_reason", "")

    system = (
        "You are a concise Indian F&O trade analyst. "
        "Explain in 3-5 plain-English sentences what happened in this trade, "
        "why it won/lost, and one lesson for next time. "
        "Use simple language. No markdown. No bullet points."
    )
    user = (
        f"Trade: {index} {opt} {strike}\n"
        f"Entry: ₹{entry:.2f}  |  Exit: ₹{exit_p:.2f}  |  SL: ₹{sl:.2f}\n"
        f"Outcome: {outcome}  |  P&L: {pnl_pct:+.1f}%  |  Exit reason: {exit_reason}\n"
        "Explain what happened and the key lesson."
    )

    result = analyze_with_fallback(system, user, max_tokens=300)
    text = result.get("text", "")
    # Only use AI text if a real provider answered (not the rule-based keyword fallback)
    if text and not result.get("error") and result.get("provider", "rules") != "rules":
        return text.strip()

    # Rule-based fallback narrative
    if outcome in ("TARGET", "WIN_T1", "WIN_T2"):
        return (
            f"The {index} {opt} {strike} trade closed at a profit of {pnl_pct:+.1f}%. "
            f"Entry was ₹{entry:.0f} and the position exited at ₹{exit_p:.0f} on target. "
            "The signal direction aligned with market momentum. "
            "Key lesson: let winners run to the second target next time."
        )
    elif outcome in ("SL", "LOSS"):
        return (
            f"The {index} {opt} {strike} trade hit the stop-loss at ₹{sl:.0f}, "
            f"resulting in a {pnl_pct:+.1f}% loss. "
            "The market moved against the expected direction. "
            "Key lesson: respect the SL — it protected from a larger loss."
        )
    elif outcome == "EOD":
        return (
            f"The {index} {opt} {strike} trade was force-closed at market end "
            f"with {pnl_pct:+.1f}% P&L. "
            "Intraday MIS positions are squared off by 3:28 PM regardless of direction. "
            "Key lesson: exit at T1 if approached before EOD to lock profits."
        )
    return (
        f"The {index} {opt} {strike} trade closed with {pnl_pct:+.1f}% P&L "
        f"(outcome: {outcome}). Review the entry conditions and signal grade for insights."
    )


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


_DONE = {"done": True}


def stream_chat(
    provider_name: str,
    system_prompt: str,
    messages: list,
    max_tokens: int = 1024,
    model: str | None = None,
):
    """
    Stream a chat completion token-by-token.

    messages: list of {"role": "user"|"assistant", "content": str} (no system).

    Yields dicts:
        {"delta": str, "done": False, "model": ..., "provider": ..., "tokens": int}
        {"delta": "", "done": True, "model": ..., "provider": ..., "tokens": int, "error": str}

    Providers that implement `stream_many` stream; everything else falls back
    to a full `analyze` result (still delivered on the same generator, so the
    caller always sees incremental events).
    """
    provider = get_provider(provider_name, model=model)
    stream_fn = getattr(provider, "stream_many", None)
    if stream_fn is not None:
        yield from stream_fn(system_prompt, messages, max_tokens)
        return

    # ── Non-streaming fallback (Claude / Gemini / rules) ──
    user_text = "\n".join(f"{m['role'].upper()}: {m['content']}" for m in messages)
    result = provider.analyze(system_prompt, user_text, max_tokens)
    if result.get("text"):
        yield {
            "delta": result["text"],
            "done": False,
            "model": result.get("model", ""),
            "provider": result.get("provider", provider_name),
            "tokens": result.get("tokens", 0),
        }
    yield {
        "delta": "",
        "done": True,
        "model": result.get("model", ""),
        "provider": result.get("provider", provider_name),
        "tokens": result.get("tokens", 0),
        "error": result.get("error", ""),
    }
