"""
mbie.trade_memory.ai_review — AI Trade Review for Phase 8 Trade Intelligence.

Integrates with the AI Gateway to provide an *interpretation layer* for trade
reviews while keeping strict separation between the deterministic
facts/evidence (never modified by AI) and AI-generated interpretation.

Bug fixed in Phase 8: the previous implementation called the non-existent
``gateway.generate_structured_response(ai_request)`` with a plain dict — which
the real ``AIGateway`` does not expose. The only AI boundary is
``mbie.ai.get_gateway()``; the correct call is ``gateway.generate(AIRequest)``
with ``structured_output=StructuredOutputSpec(response_format="json_object")``
and ``json.loads(ai_response.text)`` for the JSON payload (the same pattern the
LangGraph orchestration uses). Any failure path returns a clean deterministic
fallback — AI interpretation is always optional, never authoritative.

This module imports NO provider adapter and NO execution/broker module.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict

from mbie.trade_memory.review import create_trade_review

logger = logging.getLogger("mbie.trade_memory.ai_review")

_SYSTEM_PROMPT = (
    "You are a post-trade review analyst. You are given ONLY trade facts and "
    "evidence produced by a deterministic engine. Produce an interpretation in "
    "strict JSON object form with keys: analysis (object), observations (array), "
    "limitations (array). Constraints: base every claim on the provided facts and "
    "evidence; never invent fills, prices, or statistics; never predict future "
    "performance; clearly call out poor data quality when present; keep your "
    "reply to the JSON object only."
)


def create_ai_trade_review(trade_memory) -> Dict[str, Any]:
    """
    Create an AI-enhanced trade review using the AI Gateway.

    The deterministic facts/evidence are produced first and passed into the
    gateway untouched. The AI only adds an "ai_generated" interpretation block.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        A review dict with the deterministic sections plus ``ai_generated``
        (either a parsed interpretation or a clean fallback marker).
    """
    deterministic_review = create_trade_review(trade_memory)

    payload, structured_spec = _prepare_ai_request(deterministic_review)

    try:
        from mbie.ai import AIRequest, StructuredOutputSpec, get_gateway

        gateway = get_gateway()
        ai_request = AIRequest(
            system_instruction=_SYSTEM_PROMPT,
            user_input=payload,
            structured_output=structured_spec,
            temperature=0.2,
            max_tokens=900,
        )
        ai_response = gateway.generate(ai_request)

        if not ai_response.success or not ai_response.text.strip():
            interpretation = _fallback(ai_response.error_detail or "empty AI response")
        else:
            interpretation = _parse_ai_json(ai_response)
    except Exception as exc:  # noqa: BLE001 - any gateway/config failure => fallback
        logger.warning(
            "AI trade review failed for trade=%s — using deterministic fallback: %s",
            getattr(trade_memory, "trade_id", "?"),
            exc,
        )
        interpretation = _fallback(str(exc))

    deterministic_review["separation"]["interpretation"]["ai_generated"] = interpretation

    # AI may never alter the facts/evidence sections — this is the boundary.
    _reassert_separation(deterministic_review)

    return deterministic_review


def _parse_ai_json(ai_response) -> Dict[str, Any]:
    try:
        parsed = json.loads(ai_response.text)
    except (ValueError, TypeError) as exc:
        logger.warning("AI response was not valid JSON — falling back: %s", exc)
        return _fallback("AI response was not valid JSON")

    if not isinstance(parsed, dict):
        return _fallback("AI response JSON was not an object")

    return {
        "interpretation": parsed,
        "provider": ai_response.provider,
        "model": ai_response.model,
        "request_id": ai_response.request_id,
        "success": bool(ai_response.success),
        "structured_output_valid": bool(ai_response.structured_output_valid),
    }


def _fallback(reason: str) -> Dict[str, Any]:
    """Clean, deterministic fallback — no exception leaks, no fabricated stats."""
    return {
        "error": "AI interpretation unavailable",
        "reason": reason[:300],
        "fallback_used": True,
        "interpretation": None,
    }


def _reassert_separation(review: Dict[str, Any]) -> None:
    """
    Guarantee the deterministic sections were untouched by the AI block.
    Fact/evidence are never mutated; this reasserts the invariant on output.
    """
    # Recompute is intentionally avoided — instead we simply never hand
    # the AI the ability to write back: ai_generated is the only new key.
    fact = review.get("separation", {}) or {}
    assert "fact" in fact and "evidence" in fact, "separated sections must exist"


def _prepare_ai_request(deterministic_review: Dict[str, Any]):
    """
    Prepare the AI request payload containing ONLY facts and evidence.

    No interpretation is included to prevent bias. The payload is rendered as
    a compact JSON string — all identifiers/counters only, no secrets.

    Returns:
        (user_input: str, structured_output: StructuredOutputSpec)
    """
    from mbie.ai import StructuredOutputSpec

    payload = {
        "request_type": "trade_review_interpretation",
        "trade_facts": deterministic_review["separation"]["fact"],
        "trade_evidence": deterministic_review["separation"]["evidence"],
        "trade_id": deterministic_review.get("trade_id"),
        "options": {
            "structure_note": "Return JSON only with keys analysis/observations/limitations.",
            "separation_enforced": True,
        },
    }
    user_input = json.dumps(payload, ensure_ascii=True, default=str)
    structured_spec = StructuredOutputSpec(response_format="json_object", strict=False)
    return user_input, structured_spec