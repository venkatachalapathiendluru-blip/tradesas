"""
marketdata/signal_quality_gate.py

Second-opinion quality check on a proposed trade setup, right before it's
persisted as a TradeSignal. Uses the same Claude model/pattern already
established in marketdata/market_analyst_engine.py.

Design: advisory + fail-open. A flaky LLM call must never stop the trading
pipeline, so any error (no API key, package missing, network, bad JSON)
defaults to APPROVE — the signal saves exactly as it would have without
this gate. Only an explicit, successfully-parsed REJECT verdict from
Claude itself blocks the save; CAUTION still saves but tags the reason
field with the concern so it's visible in the signal log / admin.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Dict

logger = logging.getLogger(__name__)

_MODEL = "claude-haiku-4-5-20251001"

_SYSTEM_PROMPT = (
    "You are a risk-review second opinion for an Indian NIFTY/SENSEX/BANKNIFTY "
    "options-buying signal engine. You are given ONE proposed trade setup. "
    'Reply with strict JSON only, no other text: '
    '{"verdict": "APPROVE"|"CAUTION"|"REJECT", "note": "<one short sentence, max 20 words>"}. '
    "REJECT only for a clearly broken or nonsensical setup (e.g. stop-loss on the wrong "
    "side of entry for a long option buy, entry price outside a sane range, direction "
    "flatly contradicted by both VIX and PCR context together). "
    "CAUTION for a plausible but risky setup (very tight or inverted risk:reward, VIX in a "
    "dangerous zone, PCR strongly opposing the direction, DTE=0 with low confidence). "
    "APPROVE otherwise. Be decisive — do not hedge or ask questions."
)


def confirm_signal_quality(
    index: str,
    strategy_label: str,
    side: str,
    strike: int,
    entry_lo: float,
    entry_hi: float,
    sl: float,
    target1: float,
    vix: float,
    pcr: float,
    reason: str,
) -> Dict:
    """
    Returns {"verdict": "APPROVE"|"CAUTION"|"REJECT", "note": str, "used_llm": bool}.
    Never raises.
    """
    fallback = {"verdict": "APPROVE", "note": "", "used_llm": False}
    try:
        from django.conf import settings as dj_settings

        api_key = getattr(dj_settings, "ANTHROPIC_API_KEY", "") or ""
        if not api_key:
            return fallback

        import anthropic

        # Hard timeout + no retries: this runs synchronously inside the
        # daily-setup page render (up to 5 signal saves on one request).
        # The SDK default is a 600s timeout with 2 retries — a hung API
        # call would stall the page for minutes. Fail-open handles the
        # timeout exception exactly like any other error: APPROVE.
        client = anthropic.Anthropic(api_key=api_key, timeout=8.0, max_retries=0)
        user_prompt = (
            f"Index: {index}\n"
            f"Strategy: {strategy_label}\n"
            f"Direction: BUY {side}\n"
            f"Strike: {strike}\n"
            f"Entry zone: {entry_lo}-{entry_hi}\n"
            f"Stop loss: {sl}\n"
            f"Target 1: {target1}\n"
            f"VIX: {vix}\n"
            f"PCR: {pcr}\n"
            f"Engine's own reason: {reason}"
        )
        message = client.messages.create(
            model=_MODEL,
            max_tokens=120,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
        )
        raw_text = message.content[0].text if message.content else ""
        match = re.search(r"\{.*\}", raw_text, re.DOTALL)
        if not match:
            return fallback
        data = json.loads(match.group(0))
        verdict = data.get("verdict", "APPROVE")
        if verdict not in ("APPROVE", "CAUTION", "REJECT"):
            verdict = "APPROVE"
        return {
            "verdict": verdict,
            "note": str(data.get("note", ""))[:150],
            "used_llm": True,
        }
    except Exception as e:
        logger.debug("Signal quality gate failed, defaulting to APPROVE: %s", e)
        return fallback
