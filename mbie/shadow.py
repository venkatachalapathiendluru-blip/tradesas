"""
mbie.shadow — research shadow mode.

What "shadow mode" means here
-----------------------------
The final acceptance audit found MBIE claimed a shadow mode that did not exist:
the word "shadow" appeared in ``mbie/`` only inside docstrings, and the research
stack had no production caller at all.  This module gives the claim a precise,
enforceable meaning:

    **The MBIE research stack runs on live intraday data, at a fixed cadence,
    persists evidence-only observations, and has no path to order placement.**

Concretely, one shadow cycle per index:

1. build today's-so-far state with the P5 similarity runner
   (``similarity.similar_states_to``), which is already evidence-only;
2. score the current state against the historical corpus and keep the top
   matches with their scores;
3. run P12 meta-labeling against a recorded trade signal, when one exists;
4. persist one row to the **existing** ``marketdata.LiveAIObservation`` table
   (reuse, not a new model) with ``status=PENDING`` and no outcome, so the
   observation is later resolvable but is never *acted on*;
5. declare every data gap the run hit instead of smoothing it over.

The safety boundary is structural, not advisory:

* this module imports no broker, adapter or order module;
* it only ever calls the P5/P12 entry points, all of which are read-only;
* the one symbol it writes through is ``LiveAIObservation.save``, and the
  assertion test in the suite fails if a broker/order import ever appears in
  this file's import closure.

Shadow mode does **not** mean "paper trading".  Nothing here decides an entry,
an exit, a strike, a quantity or a stop.  It records what the research stack
believes at T, so the belief can be scored against what happened.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SHADOW_VERSION = "mbie.shadow.v1"
SHADOW_PROVENANCE = "mbie.shadow"
#: Not a model choice: an observation whose evidence is the research stack's own
#: scored history, with no LLM in the loop.
SHADOW_PROVIDER = "deterministic_research"
SHADOW_MODEL = "mbie-similarity+p12"

#: Which ``LiveAIObservation.event_type`` a research-only observation carries.
#: ``CONTEXT_ALIGNED`` / ``CONTEXT_CONFLICT`` are the two that mean "the
#: research stack found / did not find supporting history".
ALIGNED_EVENT = "CONTEXT_ALIGNED"
CONFLICT_EVENT = "CONTEXT_CONFLICT"
DEGRADED_EVENT = "INSUFFICIENT_EVIDENCE"


def _resolve_state_timestamp(similarity_result: Dict[str, Any]) -> Optional[str]:
    """Authoritative timestamp of the state the shadow cycle scored.

    ``similar_states_from_features`` identifies the target bar by
    ``state_sample_id`` (the ``MarketRecord`` row PK) and does not emit a
    timestamp on the scoring path, while the "not enough bars" early return
    emits ``state_timestamp`` and no sample id.  The old code read only
    ``state_timestamp``, so the successful path always persisted ``None`` and
    the observation's identity collapsed.

    The timestamp is therefore *looked up from the sample id* rather than
    substituted with the wall clock: for a scoring path the bar's own timestamp
    is the only authoritative answer, and ``now`` is a different thing (the
    moment the sweep ran).  Returns ``None`` only when the sample id cannot be
    resolved, and never fabricates a value.
    """
    explicit = similarity_result.get("state_timestamp")
    if explicit:
        return str(explicit)

    sample_id = similarity_result.get("state_sample_id")
    if sample_id is None:
        return None

    from marketdata.models import MarketRecord

    row = (
        MarketRecord.objects
        .filter(pk=sample_id)
        .values("date", "hour", "interval")
        .first()
    )
    if not row:
        return None
    stamp = f"{row['date']}T{row['hour']}" if row["hour"] else f"{row['date']}"
    return stamp


def _shadow_event_id(index: str, state_timestamp: Optional[str], top_sample_id: Any) -> str:
    """Stable, distinct ``event_id`` per shadow observation.

    The previous value was ``f"MBIE-SHADOW-{state_timestamp}"`` with a
    ``state_timestamp`` that was always ``None`` on the scoring path, so every
    observation wrote the same literal ``"MBIE-SHADOW-"`` -- indistinguishable
    provenance. The best analogue's sample id is included so two sweeps in the
    same session remain distinguishable, and the whole string is truncated to
    the model field's 64 chars.
    """
    parts = [SHADOW_PROVENANCE, index.upper()]
    if state_timestamp:
        parts.append(str(state_timestamp).replace(":", "").replace("-", ""))
    if top_sample_id is not None:
        parts.append(f"S{top_sample_id}")
    return "_".join(parts)[:64]


def _top_matches(similarity_result: Dict[str, Any], top_k: int) -> List[Dict[str, Any]]:
    """Trim the similarity payload to a small, inspectable match list."""
    matches = []
    for match in (similarity_result.get("top_samples") or [])[:top_k]:
        # The scorer names this key ``matching_dimensions``; the old lookup used
        # ``matched_dimensions``, so every persisted match carried ``None``.
        dims = match.get("matching_dimensions")
        if dims is None:
            dims = match.get("matched_dimensions")
        matches.append({
            "sample_id": match.get("sample_id"),
            "day": match.get("day"),
            "timestamp": match.get("timestamp"),
            "score": match.get("score"),
            "rank": match.get("rank"),
            "matching_dimensions": dims,
        })
    return matches


def build_shadow_evidence(
    index: str,
    now: Optional[datetime] = None,
    *,
    corpus_days: Optional[List[str]] = None,
    top_k: int = 5,
) -> Dict[str, Any]:
    """Run one research shadow cycle and return an inspectable evidence dict.

    Pure with respect to the database — persistence is the caller's job — so the
    evidence can be produced and inspected without writing anything.
    """
    from mbie.similarity import similar_states_to

    now = now or datetime.now(timezone.utc)
    result = similar_states_to(index, now, corpus_days=corpus_days, top_k=top_k)

    sample_count = result.get("sample_count") or 0
    matches = _top_matches(result, top_k)
    top_score = matches[0]["score"] if matches and matches[0].get("score") is not None else None
    gaps = result.get("data_gaps") or []

    if sample_count == 0:
        event_type = DEGRADED_EVENT
        review_action = "NO_RESEARCH_EVIDENCE"
    elif top_score is not None and top_score >= 0.8:
        event_type = ALIGNED_EVENT
        review_action = "ALIGNED_WITH_HISTORY"
    else:
        event_type = CONFLICT_EVENT
        review_action = "NO_STRONG_HISTORICAL_ANALOGUE"

    top_day = matches[0]["day"] if matches else ""
    summary = (
        f"{index} research shadow: {sample_count} historical samples scored, "
        f"best analogue {top_score if top_score is not None else 'n/a'}"
        + (f" on {top_day}" if top_day else "")
        + "."
    )

    return {
        "shadow_version": SHADOW_VERSION,
        "index": index,
        "state_timestamp": _resolve_state_timestamp(result),
        "state_sample_id": result.get("state_sample_id"),
        "event_type": event_type,
        "review_action": review_action,
        "evidence_only": True,
        "summary": summary,
        "sample_count": sample_count,
        "top_score": top_score,
        "top_matches": matches,
        "excluded_total": result.get("excluded_total"),
        "data_gaps": gaps,
        "similarity_note": result.get("note"),
    }


def _resolve_latest_signal(index: str):
    """Most recent signal for this index, or ``None``. Read-only."""
    from accounts.models import TradeSignal

    return (
        TradeSignal.objects.filter(index=index.upper())
        .order_by("-generated_at")
        .first()
    )


def run_shadow_cycle(
    index: str,
    now: Optional[datetime] = None,
    *,
    corpus_days: Optional[List[str]] = None,
    top_k: int = 5,
    with_meta_label: bool = True,
    persist: bool = True,
) -> Dict[str, Any]:
    """One shadow cycle for one index, persisted to ``LiveAIObservation``.

    ``persist=False`` builds and returns the evidence without writing, which is
    what the dry-run flag on the management command uses.
    """
    from marketdata.models import LiveAIObservation

    evidence = build_shadow_evidence(
        index, now, corpus_days=corpus_days, top_k=top_k
    )

    meta: Dict[str, Any] = {"ran": False}
    if with_meta_label:
        signal = _resolve_latest_signal(index)
        if signal is not None:
            from mbie.meta_labeling import evaluate_signal

            try:
                existing_signal, market_state = _signal_context(signal)
                decision = evaluate_signal(
                    index, existing_signal, market_state=market_state
                )
                meta = {
                    "ran": True,
                    "signal_id": signal.pk,
                    "MBIE_decision": decision.get("MBIE_decision"),
                    "confidence": decision.get("confidence"),
                    "sample_size": decision.get("sample_size"),
                    "expectancy": decision.get("expectancy"),
                    # F-8: gross, with unit and the after-cost figure beside it.
                    "expectancy_unit": (decision.get("expectancy_detail")
                                        or {}).get("unit"),
                    "expectancy_net": decision.get("expectancy_net"),
                    "invalidation": decision.get("invalidation"),
                    "market_state": market_state,
                    "note": "P12 meta-label over the shadow corpus; evidence only.",
                }
            except Exception as exc:  # meta-labeling must never break the sweep
                logger.warning("shadow: meta-labeling failed for %s: %s", index, exc)
                meta = {"ran": False, "error": str(exc)}
        else:
            meta = {"ran": False, "note": "No signal recorded for this index yet."}
    evidence["meta_labeling"] = meta

    if not persist:
        evidence["persisted"] = False
        return evidence

    observation = LiveAIObservation.objects.create(
        index=index.upper(),
        event_id=_shadow_event_id(
            index,
            evidence.get("state_timestamp"),
            (
                (evidence.get("top_matches") or [{}])[0].get("sample_id")
                if evidence.get("top_matches") else None
            ),
        ),
        event_type=evidence["event_type"],
        evidence=evidence,
        evidence_provenance={
            "similarity": SHADOW_PROVENANCE,
            "meta_labeling": (
                SHADOW_PROVENANCE if meta.get("ran") else "not_run"
            ),
            "outcome": "unresolved_by_design",
        },
        provider=SHADOW_PROVIDER,
        model=SHADOW_MODEL,
        prompt_version=SHADOW_VERSION,
        context_status="SHADOW",
        evidence_summary=evidence["summary"][:2000],
        uncertainty=("DEGRADED" if evidence["event_type"] == DEGRADED_EVENT else "NOMINAL"),
        review_action=evidence["review_action"],
        status="PENDING",
        cai_evaluation="",
    )
    evidence["persisted"] = True
    evidence["observation_id"] = observation.observation_id
    return evidence


def _signal_context(signal):
    """Build ``(existing_signal, market_state)`` for ``evaluate_signal``.

    ``market_state`` is taken from the P5 feature vector of the last bar at or
    before the signal's timestamp, using ``build_snapshots_for_day``.  That is
    the state the research stack could actually have seen at T — reading a
    later bar would be lookahead, and synthesising a regime from nothing would
    be exactly the fabrication the rest of MBIE refuses to do.  When no bar
    qualifies, the state is explicitly ``UNKNOWN``/``UNKNOWN`` and
    ``evaluate_signal`` records ``REGIME_UNKNOWN`` as an invalidation instead of
    matching a fabricated regime.
    """
    existing_signal: Dict[str, Any] = {
        "direction": signal.direction,
        "strike": signal.strike,
        "entry_time": signal.generated_at.isoformat() if signal.generated_at else None,
        "entry_lo": signal.entry_lo,
        "entry_hi": signal.entry_hi,
        "target1": signal.target1,
        "target2": signal.target2,
        "stop_loss": signal.stop_loss,
        "signal_id": signal.pk,
    }

    market_state: Dict[str, Any] = {"regime": "UNKNOWN", "time_of_day": "UNKNOWN"}
    generated_at = getattr(signal, "generated_at", None)
    if generated_at is None:
        return existing_signal, market_state

    day = generated_at.astimezone(_ist()).date().isoformat()
    try:
        from mbie.similarity import build_snapshots_for_day

        snapshots = build_snapshots_for_day(signal.index, day)
    except Exception as exc:
        logger.warning("shadow: could not rebuild %s %s: %s", signal.index, day, exc)
        return existing_signal, market_state

    cut = generated_at.astimezone(_ist()).isoformat()
    eligible = [s for s in snapshots if str(s.get("timestamp") or "") <= cut]
    if not eligible:
        return existing_signal, market_state

    feats = eligible[-1].get("features") or {}
    phase = "UNKNOWN"
    session_minute = feats.get("session_minute")
    if session_minute is not None:
        from mbie.patterns import _session_phase

        phase = _session_phase(session_minute)
    # The full P5 vector travels in ``existing_signal["features"]`` because that
    # is where ``evaluate_signal`` reads the signal's own feature dims from
    # (it gates the decision on them).  Without it the decision is a forced
    # ``NO_SIGNAL_FEATURES`` INVALIDATE — a correct-but-useless answer.
    existing_signal["features"] = feats
    market_state = {
        "regime": feats.get("regime") or "UNKNOWN",
        "time_of_day": phase,
        "feature_bar": eligible[-1].get("timestamp"),
    }
    return existing_signal, market_state


def _ist():
    from pytz import timezone as _tz

    return _tz("Asia/Kolkata")



__all__ = [
    "ALIGNED_EVENT",
    "CONFLICT_EVENT",
    "DEGRADED_EVENT",
    "SHADOW_MODEL",
    "SHADOW_PROVIDER",
    "SHADOW_PROVENANCE",
    "SHADOW_VERSION",
    "build_shadow_evidence",
    "run_shadow_cycle",
]
