"""
marketdata/ai_chat_views.py — AI Trading Analyst Chat Interface

Stateless chat endpoint: each request includes full message history so the
server stays stateless. Uses the ai_provider.py abstraction so the underlying
model (Claude/Gemini/OpenAI/fallback) is swappable without UI changes.
"""
from __future__ import annotations

import json
import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django_ratelimit.decorators import ratelimit
from django.views.decorators.http import require_POST, require_GET

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """You are TradeAssist Pro's AI Trading Analyst — an expert in Indian F&O markets
(NIFTY, SENSEX, BANKNIFTY) and option buying strategies.

You have deep expertise in:
- NSE/BSE F&O market structure, lot sizes, expiry calendars
- Option Greeks: Delta, Theta, Vega, Gamma — practical implications for buyers
- Signal interpretation: confidence grades (A+/A/B/C/D), entry/SL/target zones
- Wyckoff market phases, Smart Money Concepts, Order Blocks, FVG
- VIX interpretation, PCR signals, Max Pain analysis
- Risk management: Kelly Criterion, position sizing, trailing SL

Current F&O constants (2026):
- NIFTY: lot=65, step=50, weekly expiry Tuesday
- SENSEX: lot=20, step=100, weekly expiry Thursday
- BANKNIFTY: lot=30, step=100, monthly expiry last Tuesday

Rules:
- Always give concise, actionable answers for intraday/short-term traders
- Quote specific prices/levels when context is provided
- Never recommend individual stocks outside of indices
- Always mention risk when recommending trades
- When uncertain, say so — never fabricate data

Context is provided below when market data is available.
"""


def _build_market_context() -> str:
    """Build a brief market snapshot to inject into the AI context."""
    lines = []
    try:
        from accounts.models import TradeSignal
        from django.utils import timezone
        sigs = (
            TradeSignal.objects
            .filter(index__in=["NIFTY", "SENSEX", "BANKNIFTY"])
            .order_by("-generated_at")[:3]
        )
        for s in sigs:
            lines.append(
                f"- {s.index} latest signal: {s.direction} at strike {s.strike}, "
                f"confidence {s.confidence_score or 0:.0f}/100 (grade {s.confidence}), "
                f"entry ₹{s.entry_lo}–₹{s.entry_hi}, SL ₹{s.stop_loss}, "
                f"T1 ₹{s.target1}, outcome {s.outcome}"
            )
    except Exception:
        pass

    try:
        from marketdata.models_indicators import VIXIndicator
        vix = VIXIndicator.objects.order_by("-date").first()
        if vix:
            lines.append(f"- India VIX: {vix.vix_value:.1f} as of {vix.date}")
    except Exception:
        pass

    try:
        from django.core.cache import cache
        pcr = cache.get("pcr_nifty")
        if pcr:
            lines.append(f"- NIFTY PCR: {pcr:.2f}")
    except Exception:
        pass

    if not lines:
        return ""
    return "\n\nCurrent market context:\n" + "\n".join(lines)


@login_required
@require_GET
def ai_chat_page(request):
    """Render the chat page."""
    return render(request, "marketdata/ai_chat.html", {
        "page_title": "AI Trading Analyst",
    })


@ratelimit(key="user_or_ip", rate="30/h", method="POST", block=True)
@login_required
@require_POST
def ai_chat_api(request):
    """
    Stateless chat API.

    Request body (JSON):
        {
          "messages": [
            {"role": "user", "content": "What is the current signal?"},
            {"role": "assistant", "content": "..."},
            {"role": "user", "content": "Follow-up question"}
          ],
          "provider": "claude"   // optional, defaults to settings.AI_PROVIDER
        }

    Response (JSON):
        {
          "reply": "...",
          "provider": "claude",
          "model": "claude-sonnet-4-6",
          "tokens": 312
        }
    """
    try:
        body = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON body"}, status=400)

    messages = body.get("messages", [])
    if not messages or not isinstance(messages, list):
        return JsonResponse({"error": "messages array required"}, status=400)

    # Limit history to last 20 messages (prevent token overflow)
    messages = messages[-20:]

    # Validate message format
    for m in messages:
        if not isinstance(m, dict) or "role" not in m or "content" not in m:
            return JsonResponse({"error": "Each message needs role and content"}, status=400)
        if m["role"] not in ("user", "assistant"):
            return JsonResponse({"error": f"Unknown role: {m['role']}"}, status=400)

    # Build system prompt with live market context
    market_ctx = _build_market_context()
    system_prompt = _SYSTEM_PROMPT + market_ctx

    # Build the user prompt text (last user message)
    user_text = "\n".join(
        f"{m['role'].upper()}: {m['content']}"
        for m in messages
        if m["role"] in ("user", "assistant")
    )

    from django.conf import settings
    provider_name = body.get("provider") or getattr(settings, "AI_PROVIDER", "claude")

    from marketdata.services.ai_provider import analyze_with_fallback
    result = analyze_with_fallback(
        system=system_prompt,
        user=user_text,
        provider_name=provider_name,
        max_tokens=1024,
    )

    if result.get("error") and not result.get("text"):
        return JsonResponse({"error": result["error"]}, status=503)

    return JsonResponse({
        "reply": result.get("text", ""),
        "provider": result.get("provider", provider_name),
        "model": result.get("model", ""),
        "tokens": result.get("tokens", 0),
    })
