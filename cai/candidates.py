"""
cai.candidates — deterministic candidate corrections (Pattern → Lesson → Candidate).

Pure and query-free: reads the Phase 2C pattern bundle plus the already-loaded
episode population and returns candidate dicts.  Nothing is persisted here.

What a candidate may propose
----------------------------
No numeric trading parameter is ever invented (no SL, target, sizing,
confidence, NEWS or risk value).  Two classes exist:

``RESEARCH_CANDIDATE``
    Every recurring pattern yields one, naming what to investigate
    (e.g. ``INVESTIGATE_EXIT_CAPTURE``).  ``proposed_change`` is ``None`` and it
    is not replayable: there is no deterministic mapping from the pattern to a
    concrete change.

``ENTRY_COHORT_EXCLUSION`` (replayable)
    When EVERY supporting episode of a recurring pattern shares one
    entry-time-knowable attribute value (side, signal family, signal
    confidence, channel, entry hour), the counterfactual "do not enter trades
    in that cohort" is proposed.  The rule is structural — the failure occurred
    only inside that cohort — not a threshold.  Only attributes known at or
    before entry are eligible, so replaying it cannot use future information.

Pattern membership is re-derived with the Phase 2C family probes
(``cai.patterns.FAMILIES``), because the pattern's reference list is a capped
display sample.  No second classifier exists.

Identity
--------
``candidate_id`` = hash(index, pattern_id, correction_type, proposed_change);
``evidence_digest`` = hash of the sorted full supporting set.  The same evidence
always yields the same id and digest.
"""
from __future__ import annotations

import hashlib
import json

from cai.patterns import FAMILIES, MATCH

ENGINE_VERSION = "cai.candidates/1"

CLASS_RESEARCH = "RESEARCH_CANDIDATE"
CLASS_REPLAYABLE = "REPLAYABLE"
TYPE_COHORT_EXCLUSION = "ENTRY_COHORT_EXCLUSION"

#: Pattern family → what to investigate.  Names only; no parameters.
RESEARCH_TYPE = {
    "REPEATED_FAVORABLE_MOVE_NOT_CAPTURED": "INVESTIGATE_EXIT_CAPTURE",
    "REPEATED_EXIT_DIVERGENCE": "INVESTIGATE_EXIT_CAPTURE",
    "REPEATED_DIRECTION_RIGHT_OPTION_WRONG": "INVESTIGATE_OPTION_RESPONSE",
    "REPEATED_DIRECTION_WIN_LOSS": "INVESTIGATE_OPTION_RESPONSE",
    "REPEATED_OPTION_PREMIUM_RESPONSE_DIVERGENCE": "INVESTIGATE_OPTION_RESPONSE",
    "REPEATED_IV_DIVERGENCE": "INVESTIGATE_OPTION_RESPONSE",
    "REPEATED_ENTRY_AFTER_MOVE_POSSIBLE": "INVESTIGATE_ENTRY_TIMING",
    "REPEATED_ENTRY_TIMING_DIVERGENCE": "INVESTIGATE_ENTRY_TIMING",
    "REPEATED_EARLY_STOP_POSSIBLE": "INVESTIGATE_STOP_PLACEMENT",
    "REPEATED_HIGH_ADVERSE_EXCURSION": "INVESTIGATE_STOP_PLACEMENT",
    "REPEATED_NO_FAVORABLE_EXCURSION": "INVESTIGATE_SIGNAL_DIRECTION",
    "REPEATED_DIRECTION_FAILURE": "INVESTIGATE_SIGNAL_DIRECTION",
    "REPEATED_SIGNAL_DIRECTION_DIVERGENCE": "INVESTIGATE_SIGNAL_DIRECTION",
    "REPEATED_BAD_DECISION": "INVESTIGATE_SIGNAL_DIRECTION",
    "REPEATED_POSSIBLE_BAD_DECISION": "INVESTIGATE_SIGNAL_DIRECTION",
    "REPEATED_POSSIBLE_BAD_LUCK": "INVESTIGATE_OPTION_RESPONSE",
    "REPEATED_EXECUTION_DIVERGENCE": "INVESTIGATE_EXECUTION",
    "REPEATED_NEWS_LINKED": "INVESTIGATE_CONTEXT_LINKAGE",
    "REPEATED_TRAP_LINKED": "INVESTIGATE_CONTEXT_LINKAGE",
    "REPEATED_DATA_QUALITY_DEFECT": "INVESTIGATE_DATA_QUALITY",
    "REPEATED_DATA_QUALITY_DIVERGENCE": "INVESTIGATE_DATA_QUALITY",
}
RESEARCH_FALLBACK = CLASS_RESEARCH

#: Pattern families whose evidence is about data quality or timestamp linkage.
#: Excluding trades on that basis would act on missing data / coincidence, so
#: these never yield a replayable candidate.
NON_ACTIONABLE_FAMILIES = frozenset({
    "REPEATED_DATA_QUALITY_DEFECT", "REPEATED_DATA_QUALITY_DIVERGENCE",
    "REPEATED_NEWS_LINKED", "REPEATED_TRAP_LINKED",
})

UNKNOWN = "UNKNOWN"


def _entry_hour(ep):
    hhmm = ((ep.get("identity") or {}).get("t_executed") or "")
    return hhmm[:2] if len(hhmm) >= 2 and hhmm[:2].isdigit() else UNKNOWN


#: Entry-time-knowable cohort dimensions (dimension → extractor).  Nothing here
#: may read an outcome, exit, excursion or divergence field.
ENTRY_DIMENSIONS = {
    "trade_direction": lambda ep: (ep.get("identity") or {}).get("trade_direction") or UNKNOWN,
    "signal_family": lambda ep: (ep.get("expectation") or {}).get("signal_family") or UNKNOWN,
    "signal_confidence": lambda ep: (ep.get("expectation") or {}).get("signal_confidence") or UNKNOWN,
    "channel": lambda ep: (ep.get("identity") or {}).get("channel") or UNKNOWN,
    "entry_hour": _entry_hour,
}

#: Canonical backtest knob that expresses the same exclusion, where one exists
#: (``cai.validation.KNOWN_KNOBS``).  Used only to route a request into the
#: existing human-gated validation bridge.
CANONICAL_EQUIVALENT = {("trade_direction", "PE"): {"ce_only": True}}


def cohort_value(ep, dimension):
    return str(ENTRY_DIMENSIONS[dimension](ep))


def _digest(obj, n=12):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:n]


def candidate_identity(index, pattern_id, correction_type, proposed_change):
    return "CAND-" + _digest({
        "index": index, "pattern_id": pattern_id,
        "correction_type": correction_type, "proposed_change": proposed_change,
    })


def pattern_members(pattern_type, episodes):
    """Full supporting set for a family, via the Phase 2C probe itself."""
    family = next((f for f in FAMILIES if f["pattern_type"] == pattern_type), None)
    if family is None:
        return []
    out = []
    for ep in episodes:
        try:
            if family["probe"](ep) is MATCH:
                out.append(ep)
        except Exception:  # noqa: BLE001 — mirrors the engine: bad episode ≠ match
            continue
    return out


def _base(pattern, index, members, window):
    refs = sorted(ep["episode_id"] for ep in members)
    return {
        "source_pattern_id": pattern["pattern_id"],
        "source_pattern_type": pattern["pattern_type"],
        "source_lesson": pattern.get("lesson") or "",
        "index": index,
        "supporting_episode_refs": refs,
        "supporting_count": len(refs),
        "evidence_digest": "EVD-" + _digest(refs),
        "evidence_basis": {
            "episode_population": pattern.get("episode_population"),
            "episode_count": pattern.get("episode_count"),
            "unknown_count": pattern.get("unknown_count"),
            "causal_status": pattern.get("causal_status"),
            "causality": "not_established",
            "evidence_kind": pattern.get("evidence_kind"),
            "evidence_quality": pattern.get("evidence_quality"),
            "stale_episode_count": pattern.get("stale_episode_count", 0),
            "synthetic_episode_count": pattern.get("synthetic_episode_count", 0),
            "first_seen": pattern.get("first_seen"),
            "last_seen": pattern.get("last_seen"),
        },
        "validation_required": True,
        "status": "DISCOVERED",
        "provenance": {
            "engine": ENGINE_VERSION,
            "pattern_engine": "cai.patterns",
            "window": window,
            "authority": "evidence_only",
        },
    }


def generate_candidates(pattern_bundle, episodes, index, window=None):
    """Deterministic candidates from recurring patterns.  Zero queries.

    Research candidates are one per recurring pattern.  A replayable exclusion
    is keyed on the correction itself, so the same exclusion reached from
    several patterns is ONE candidate listing every source pattern.  A cohort
    value shared by the whole population is skipped: excluding it would mean
    "take no trades", which discriminates nothing.
    """
    episodes = list(episodes or [])
    population_values = {
        dim: {cohort_value(ep, dim) for ep in episodes} for dim in ENTRY_DIMENSIONS
    }
    out = []
    merged = {}
    for pattern in pattern_bundle.get("patterns") or []:
        if not pattern.get("recurring"):
            continue
        ptype = pattern["pattern_type"]
        members = pattern_members(ptype, episodes)
        if len(members) < 2:  # recurrence must hold on the full population too
            continue

        rtype = RESEARCH_TYPE.get(ptype, RESEARCH_FALLBACK)
        research = _base(pattern, index, members, window)
        research.update({
            "candidate_id": candidate_identity(index, pattern["pattern_id"], rtype, None),
            "correction_class": CLASS_RESEARCH,
            "correction_type": rtype,
            "proposed_change": None,
            "replayable": False,
            "validation_mode": "ORDINARY",
            "expected_effect": (
                "None claimed. No deterministic mapping from this pattern to a concrete "
                "change exists; the pattern is routed to research."
            ),
            "canonical_equivalent": None,
        })
        out.append(research)

        if ptype in NON_ACTIONABLE_FAMILIES:
            continue
        for dimension in sorted(ENTRY_DIMENSIONS):
            values = {cohort_value(ep, dimension) for ep in members}
            if len(values) != 1:
                continue
            (value,) = values
            if value == UNKNOWN or population_values[dimension] == {value}:
                continue
            change = {
                "kind": "ENTRY_FILTER",
                "exclude": {"dimension": dimension, "value": value},
                "entry_time_knowable": True,
            }
            cid = candidate_identity(index, None, TYPE_COHORT_EXCLUSION, change)
            if cid in merged:
                _merge_source(merged[cid], pattern, members)
                continue
            cand = _base(pattern, index, members, window)
            cand.update({
                "candidate_id": cid,
                "correction_class": CLASS_REPLAYABLE,
                "correction_type": TYPE_COHORT_EXCLUSION,
                "proposed_change": change,
                "replayable": True,
                "validation_mode": "FILTER",
                "expected_effect": (
                    f"All {len(members)} supporting episodes had {dimension}={value}. "
                    f"Skipping entries with {dimension}={value} removes those trades; "
                    "whether results improve over the whole population is what "
                    "validation measures."
                ),
                "canonical_equivalent": CANONICAL_EQUIVALENT.get((dimension, value)),
                "source_patterns": [_source_ref(pattern, members)],
            })
            merged[cid] = cand
            out.append(cand)
    for cand in merged.values():
        _finalise_merged(cand)
    out.sort(key=lambda c: c["candidate_id"])
    return out


def _source_ref(pattern, members):
    return {"pattern_id": pattern["pattern_id"], "pattern_type": pattern["pattern_type"],
            "episode_count": len(members), "lesson": pattern.get("lesson") or ""}


def _merge_source(cand, pattern, members):
    cand["source_patterns"].append(_source_ref(pattern, members))
    cand["supporting_episode_refs"] = sorted(
        set(cand["supporting_episode_refs"]) | {ep["episode_id"] for ep in members})


def _finalise_merged(cand):
    """Stable ordering + evidence fields derived from ALL source patterns."""
    cand["source_patterns"].sort(key=lambda r: r["pattern_id"])
    first = cand["source_patterns"][0]
    cand["source_pattern_id"] = first["pattern_id"]
    cand["source_pattern_type"] = first["pattern_type"]
    cand["source_lesson"] = first["lesson"]
    cand["supporting_count"] = len(cand["supporting_episode_refs"])
    cand["evidence_digest"] = "EVD-" + _digest(
        [cand["supporting_episode_refs"], [r["pattern_id"] for r in cand["source_patterns"]]])
    dim = cand["proposed_change"]["exclude"]["dimension"]
    value = cand["proposed_change"]["exclude"]["value"]
    cand["expected_effect"] = (
        f"Every supporting episode of {len(cand['source_patterns'])} recurring pattern(s) had "
        f"{dim}={value} ({cand['supporting_count']} episode(s)). Skipping entries with "
        f"{dim}={value} removes those trades; whether results improve over the whole "
        "population is what validation measures."
    )
