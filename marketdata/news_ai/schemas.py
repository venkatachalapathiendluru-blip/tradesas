"""Validate and normalise UNTRUSTED model output.

Everything the provider returns is treated as hostile external data: it is
parsed defensively, clamped to controlled enums and length bounds, and rejected
outright when it is not usable.  Nothing in this module executes, formats or
resolves anything from the model text — no SQL, no shell, no template tags, no
tool calls.  The result is a plain dict of validated primitives.
"""
from __future__ import annotations

import json
import re

from marketdata.news_ai import config


class ModelOutputError(ValueError):
    """Raised when the provider response cannot be turned into a briefing."""


def extract_json_object(text: str):
    """Return the first balanced JSON object in *text*, or ``None``.

    Reasoning models routinely wrap their answer in prose or markdown fences,
    so the first ``{`` is not necessarily the answer.  A full scanner with
    string/escape awareness is used rather than a regex so that a ``}`` inside
    a string literal cannot truncate the object.
    """
    if not text:
        return None
    body = str(text).strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", body, flags=re.DOTALL)
    if fence:
        body = fence.group(1).strip()

    start = body.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escaped = False
        for idx in range(start, len(body)):
            ch = body[idx]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(body[start:idx + 1])
                    except ValueError:
                        break
                    if isinstance(parsed, dict):
                        return parsed
                    break
        start = body.find("{", start + 1)
    return None


def _enum(value, allowed, default: str) -> str:
    """Uppercase-match *value* against *allowed*; fall back to *default*.

    Exact match first, then a containment match so a model answering
    ``"bullish sentiment"`` still lands on ``BULLISH`` rather than UNKNOWN.
    """
    if not isinstance(value, str):
        return default
    token = value.strip().upper()
    if token in allowed:
        return token
    for option in allowed:
        if option in token:
            return option
    return default


def _text(value, limit: int) -> str:
    """Collapse whitespace and clamp to *limit* characters."""
    if not isinstance(value, str):
        return ""
    flat = " ".join(value.split())
    return flat[:limit].strip()


def _assets(value) -> list:
    """Coerce to a short, de-duplicated, upper-cased list of asset names."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for raw in value[: config.MAX_AFFECTED_ASSETS * 3]:
        if not isinstance(raw, str):
            continue
        token = " ".join(raw.strip().upper().split())[: config.MAX_AFFECTED_ASSET_CHARS]
        if not token or len(token) < 2:
            continue
        if token not in out:
            out.append(token)
        if len(out) >= config.MAX_AFFECTED_ASSETS:
            break
    return out


def normalise(payload: dict) -> dict:
    """Validate one decoded briefing object.

    Raises :class:`ModelOutputError` when the required summary is missing —
    a briefing without a summary is not worth persisting.
    """
    if not isinstance(payload, dict):
        raise ModelOutputError("response is not a JSON object")

    summary = _text(payload.get("summary"), config.SUMMARY_MAX_CHARS)
    if not summary:
        raise ModelOutputError("missing summary")

    relevance = _enum(payload.get("market_relevance"), config.MARKET_RELEVANCE, "UNKNOWN")
    impact = _enum(payload.get("market_impact"), config.MARKET_IMPACT, "UNKNOWN")

    # A directional verdict is only meaningful when the story is market
    # relevant. Anything else is forced to NEUTRAL/UNKNOWN so the UI can never
    # show "BEARISH" next to an irrelevant political story.
    if relevance in ("NONE", "LOW", "UNKNOWN") and impact in ("BULLISH", "BEARISH", "MIXED"):
        impact = "UNKNOWN" if relevance == "UNKNOWN" else "NEUTRAL"

    why = _text(payload.get("why_it_matters"), config.WHY_MAX_CHARS)
    if not why:
        why = ""

    return {
        "summary_en": summary,
        "why_it_matters": why,
        "category": _enum(payload.get("category"), config.CATEGORIES, "OTHER"),
        "market_relevance": relevance,
        "market_impact": impact,
        "confidence": _enum(payload.get("confidence"), config.CONFIDENCE_LEVELS, "UNKNOWN"),
        "affected_assets": _assets(payload.get("affected_assets")),
    }


def parse_briefing(text: str) -> dict:
    """Parse + validate a provider response. Raises :class:`ModelOutputError`."""
    payload = extract_json_object(text)
    if payload is None:
        raise ModelOutputError("no parsable JSON object in response")
    return normalise(payload)
