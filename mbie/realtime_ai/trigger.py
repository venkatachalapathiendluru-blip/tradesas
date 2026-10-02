"""
mbie.realtime_ai.trigger — material-change trigger (Phase 7).

The ONLY way the realtime intelligence plane decides to generate a new AI
insight is by reusing the Phase 2 material-change assessment
(``mbie.temporal.context.assess_material_change``). We do NOT invent any new
thresholds here — if ``assess_material_change`` says INFORMATIONAL or
NO_CHANGE, there is nothing to generate, and no LLM is called.

Safety guarantees:
  - A plain price/PCR/OI move with no structural/orderflow/data-quality change
    is INFORMATIONAL → no generation (no LLM-per-tick).
  - Same-change dedup: an identical trigger signature is coalesced for a
    cooldown window (infra hygiene, not a trading rule).
  - ``NO_HIGH_QUALITY_SETUP`` (no-LLM) path is decided here from the
    deterministic data-quality freshness; no invented thresholds.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from mbie.schemas import MarketState, _serialize
from mbie.temporal.context import (
    assess_material_change,
    compute_state_deltas,
    detect_temporal_events,
)
from mbie.temporal.models import MaterialChangeAssessment, StateDelta, TemporalEvent

FRESHNESS_MISSING = "MISSING"

# Cooldown for re-triggering the *same* change signature. Pure infra
# coalescing constant — it does not represent a trading opinion.
DEDUP_COOLDOWN_SECONDS = 300

# How many past cycles an insight must consider before refusing regressions.
STATE_TOLERANCE_SECONDS = 2


def evaluate_transition(
    previous: MarketState, current: MarketState
) -> Tuple[List[StateDelta], List[TemporalEvent], MaterialChangeAssessment]:
    """Compare two states using only the canonical Phase 2 machinery."""
    deltas = compute_state_deltas(previous, current)
    events = detect_temporal_events(previous, current)
    assessment = assess_material_change(deltas, previous, current)
    return deltas, events, assessment


def trigger_signature(assessment: MaterialChangeAssessment) -> str:
    """Stable signature of *which* material deltas fired, for dedup.

    Only the structural/orderflow/quality deltas that were judged MATERIAL
    participate, so a mere price tick does not retrigger generation.
    """
    parts = []
    for d in assessment.triggering_deltas:
        parts.append(f"{d.domain}.{d.field}:{d.previous}->{d.current}")
    if not parts:
        parts.append(assessment.change_type)
    raw = "\n".join(sorted(parts))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def should_trigger(
    assessment: MaterialChangeAssessment,
    last_trigger: Optional[Dict[str, Any]],
    now_epoch: float,
) -> bool:
    """Decide whether a material change warrants a fresh generation.

    Returns False when:
      - nothing material happened,
      - the same change signature fired within the dedup cooldown.
    """
    if not assessment.is_material:
        return False
    sig = trigger_signature(assessment)
    if last_trigger:
        if last_trigger.get("signature") == sig:
            last_at = float(last_trigger.get("at", 0.0))
            if now_epoch - last_at < DEDUP_COOLDOWN_SECONDS:
                return False
    return True


def trigger_metadata(assessment: MaterialChangeAssessment) -> Dict[str, Any]:
    """Deterministic trigger info stored on the insight metadata."""
    return {
        "change_type": assessment.change_type,
        "reason": assessment.reason,
        "triggering_deltas": [
            {
                "domain": d.domain,
                "field": d.field,
                "previous": _serialize(d.previous),
                "current": _serialize(d.current),
                "change_type": d.change_type,
            }
            for d in assessment.triggering_deltas
        ],
    }


def is_no_high_quality_state(current: MarketState) -> bool:
    """True when the snapshot is not trustworthy enough for ANY insight.

    Mirrors the deterministic freshness vocabulary from mbie.schemas — no new
    thresholds. A MISSING data quality means there is not enough signal to say
    anything meaningful, so we emit a valid no-LLM NO_HIGH_QUALITY_SETUP.
    """
    dq = current.data_quality
    if dq is None:
        return True
    freshness = getattr(dq, "overall_freshness", None)
    return freshness == FRESHNESS_MISSING


def is_synthetic_only(current: MarketState) -> bool:
    """Data came only from synthetic/stale sources — never double-counted."""
    dq = current.data_quality
    if dq is None:
        return False
    return getattr(dq, "overall_freshness", None) in ("DEGRADED", "STALE")
