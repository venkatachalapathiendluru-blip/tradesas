"""NVIDIA NIM second opinion on stored news (relevance, direction, horizon).

Advisory display/analysis only.  Results are cached on ``NewsFlowItem`` so each
article is sent at most once; failures leave rows unanalysed and never affect
the keyword pipeline, signals or execution.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from marketdata.models import NewsFlowItem

logger = logging.getLogger(__name__)

# Chosen by live test: fast enough (~25s/8 headlines) and returns clean JSON.
# (Older llama/nemotron NIM ids are end-of-life; the default env model is a
# very slow reasoning model that times out on batches.)
DEFAULT_MODEL = "nvidia/nemotron-3-super-120b-a12b"
BATCH = 8
MAX_PER_RUN = 8
LOOKBACK_H = 72

_SYSTEM = (
    "You are a market-news triage analyst for an Indian index OPTION BUYER "
    "(NIFTY, BANKNIFTY, SENSEX; intraday to 3 days). For each numbered headline decide "
    "ONLY from the text given; do not invent facts. Output ONLY a JSON array, no prose."
)
_USER = (
    "For each headline return an object: "
    '{"i": <number>, "relevant": true|false (does it plausibly move Indian index options?), '
    '"direction": "BULLISH"|"BEARISH"|"NEUTRAL" (for Indian indices), '
    '"horizon_days": <0.25-7, how many days the effect plausibly lasts>, '
    '"indices": ["NIFTY"|"BANKNIFTY"|"SENSEX"...], "reason": "<=20 words"}.\n'
    "Unrelated (celebrity, sports, foreign local politics with no market link, "
    "single-stock trivia) => relevant=false.\n\nHEADLINES:\n%s"
)


def _extract_json_array(text: str):
    """Reasoning models emit prose (and small arrays like ["NIFTY"]) around the
    answer; return the LARGEST balanced JSON array made of objects."""
    best = None
    for m in re.finditer(r"\[", text or ""):
        depth = 0
        for j in range(m.start(), len(text)):
            depth += text[j] == "["
            depth -= text[j] == "]"
            if depth == 0:
                try:
                    data = json.loads(text[m.start():j + 1])
                except ValueError:
                    break
                if (isinstance(data, list) and data
                        and all(isinstance(x, dict) for x in data)
                        and (best is None or len(data) > len(best))):
                    best = data
                break
    return best


def _valid(row) -> bool:
    return (
        isinstance(row, dict) and isinstance(row.get("i"), int)
        and isinstance(row.get("relevant"), bool)
        and row.get("direction") in ("BULLISH", "BEARISH", "NEUTRAL")
        and isinstance(row.get("horizon_days"), (int, float))
    )


def classify_pending(limit: int = MAX_PER_RUN, provider=None) -> dict:
    """Analyse up to ``limit`` unanalysed recent articles. Returns counters."""
    from django.conf import settings
    from marketdata.services.ai_provider import NVIDIAProvider

    since = timezone.now() - timedelta(hours=LOOKBACK_H)
    pending = list(
        NewsFlowItem.objects.filter(llm_at__isnull=True)
        .filter(Q(published_at__gte=since) | Q(published_at__isnull=True, first_seen__gte=since))
        .order_by("-impact", "-first_seen")[:limit]
    )
    out = {"pending": len(pending), "analysed": 0, "failed": 0}
    provider = provider or NVIDIAProvider(
        model=getattr(settings, "NEWS_LLM_MODEL", DEFAULT_MODEL)
    )
    for s in range(0, len(pending), BATCH):
        chunk = pending[s:s + BATCH]
        listing = "\n".join(f"{n}. {it.title} ({it.source})" for n, it in enumerate(chunk, 1))
        res = provider.analyze(_SYSTEM, _USER % listing, max_tokens=2500)
        rows = _extract_json_array(res.get("text", "")) if not res.get("error") else None
        if not rows:
            out["failed"] += len(chunk)
            logger.warning("news_llm: no parsable result (%s)", (res.get("error") or "bad json")[:120])
            continue
        by_i = {r["i"]: r for r in rows if _valid(r)}
        for n, it in enumerate(chunk, 1):
            r = by_i.get(n)
            if not r:
                out["failed"] += 1
                continue
            it.llm_relevant = r["relevant"]
            it.llm_direction = r["direction"]
            it.llm_horizon_days = max(0.1, min(float(r["horizon_days"]), 14.0))
            it.llm_indices = [x for x in (r.get("indices") or []) if x in ("NIFTY", "BANKNIFTY", "SENSEX")]
            it.llm_reason = str(r.get("reason") or "")[:300]
            it.llm_model = res.get("model", "")[:80]
            it.llm_at = timezone.now()
            it.horizon_basis = "LLM"
            it.save(update_fields=[
                "llm_relevant", "llm_direction", "llm_horizon_days", "llm_indices",
                "llm_reason", "llm_model", "llm_at", "horizon_basis",
            ])
            out["analysed"] += 1
    return out
