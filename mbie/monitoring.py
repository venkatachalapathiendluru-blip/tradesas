"""
MBIE P13 -- Monitoring.

Monitors MBIE-deployed patterns in production, reusing existing
infrastructure where possible.  No duplicate monitoring systems.

Every decision is traceable through the full chain:

    RAW DATA
      → FEATURE  (P5 feature vector frozen at T)
      → EVENT    (P4 event-path detection)
      → SCENARIO (P6 outcome_table_for_day assessment)
      → HISTORICAL MATCH  (corpus match via discover_patterns)
      → OUTCOME   (P6 outcome_summary, strictly after T)
      → STATISTICS  (expectancy, MFE, MAE, calibration)
      → EVIDENCE  (provenance flags, gap codes)
      → DECISION  (TAKE / WAIT / REJECT / INVALIDATE)

All monitoring is read-only; no duplicate systems are created.

Traceability chain is enforced:

    RAW DATA
      → FEATURE  (mbie.similarity.extract_features, frozen at T)
      → EVENT    (mbie.reconstruction event-path detection)
      → SCENARIO (mbie.outcome.outcome_table_for_day assessment)
      → HISTORICAL MATCH  (corpus match via mbie.patterns discover_patterns)
      → OUTCOME   (mbie.outcome.outcome_summary, after T)
      → STATISTICS  (expectancy, MFE, MAE, calibration from P6 outcomes)
      → EVIDENCE  (provenance flags, gap codes from P6/P5)
      → DECISION  (mbie.meta_labeling decision: TAKE/WAIT/REJECT/INVALIDATE)
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from mbie.outcome import (
    CLASS_LOSS,
    CLASS_TIMEOUT,
    CLASS_UNKNOWN,
    CLASS_WIN,
    HORIZONS,
    classify_outcome,
    outcome_summary,
)
from mbie.patterns import discover_patterns, MIN_PATTERN_SAMPLES, SAMPLE_TIERS
from mbie.meta_labeling import (
    DECISION_CHOICES,
    DECISION_TAKE,
    DECISION_VALUES,
    DECISION_WAIT,
    DECISION_REJECT,
    DECISION_INVALIDATE,
)

IST = timezone(timedelta(hours=5, minutes=30))

# ── Monitoring configuration ───────────────────────────────────────────────

MONITORING_INTERVAL_SECONDS = 300  # 5 minutes
DECISION_DISTRIBUTION_WINDOW = 100  # last N decisions to track
MAX_FEATURE_HISTORY = 50
MAX_REGIME_HISTORY = 50
MAX_DECISION_HISTORY = 100
PRECENT_DRIFT_THRESHOLD = 5.0  # 5% change threshold for feature drift

# Evidence codes (reused from P6/P5 evidence system)
EVIDENCE_CODES = (
    "FEATURE_COMPLETE",
    "FEATURE_MISSING",
    "REGIME_UNKNOWN",
    "TIME_UNKNOWN",
    "CORPUS_EMPTY",
    "CORPUS_MATCH",
    "CORPUS_NOMATCH",
    "INSUFFICIENT_SAMPLE",
    "VALID_OUTCOME",
    "UNKNOWN_OUTCOME",
)

# Feature names for drift reporting
FEATURE_NAMES = [
    "session_minute", "regime_score", "vwap_offset_pct",
    "volatility_pct", "volume_z", "cvd_net_z", "level_distance_pct", "or_break"
]

# Global tracking state (in-memory; persisted by caller / deployment)
decision_distribution: Dict[str, int] = {
    "TAKE": 0,
    "WAIT": 0,
    "REJECT": 0,
    "INVALIDATE": 0,
}
feature_history: List[Dict] = []
regime_history: List[str] = []
decision_history: List[str] = []
last_data_freshness_check: float = 0.0


# ── Feature drift detection ───────────────────────────────────────────────

def _get_feature_vector(signal_data: Dict) -> Optional[List[float]]:
    """Extract the leak-safe feature vector from signal data."""
    feats = signal_data.get("features") or {}
    return [
        _fm_feature(feats, "session_minute"),
        _fm_feature(feats, "regime_score"),
        _fm_feature(feats, "vwap_offset_pct"),
        _fm_feature(feats, "volatility_pct"),
        _fm_feature(feats, "volume_z"),
        _fm_feature(feats, "cvd_net_z"),
        _fm_feature(feats, "level_distance_pct"),
        _fm_feature(feats, "or_break"),
    ]


def _fm_feature(v: Any) -> Optional[float]:
    """Safely convert to float; return None if not possible."""
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def check_feature_drift(current_vector: List[float], history: List[List[float]]) -> Optional[Dict]:
    """Check if the current feature vector has drifted from history."""
    if not history or len(current_vector) != len(history[0]):
        return None

    drifts = []
    for i in range(len(current_vector)):
        current = current_vector[i]
        if current is None:
            # No current observation for this dim -- drift is undefined, not zero.
            # Skip rather than coerce (coercing would fabricate a drift signal).
            continue
        history_vals = [v[i] for v in history if v[i] is not None]
        if not history_vals:
            continue
        history_mean = sum(history_vals) / len(history_vals)
        if history_mean == 0 and current == 0:
            change_pct = 0.0
        elif history_mean != 0:
            change_pct = abs(current - history_mean) / abs(history_mean) * 100.0
        else:
            change_pct = abs(current)

        if change_pct > PRECENT_DRIFT_THRESHOLD:
            drifts.append({
                "feature_index": i,
                "feature_name": FEATURE_NAMES[i] if i < len(FEATURE_NAMES) else f"feature_{i}",
                "current_value": current,
                "history_mean": history_mean,
                "change_pct": round(change_pct, 2),
                "drift_status": "HIGH" if change_pct > 2 * PRECENT_DRIFT_THRESHOLD else "MODERATE",
            })

    if not drifts:
        return None

    high_drift = any(d["drift_status"] == "HIGH" for d in drifts)
    return {
        "drift_detected": True,
        "drifts": drifts,
        "high_drift": high_drift,
        "affected_features": len(drifts),
        "total_features": len(current_vector),
    }


# ── Regime drift detection ───────────────────────────────────────────────

def check_regime_drift(current_regime: str, history: List[str]) -> Optional[Dict]:
    """Check if the current regime has drifted from history."""
    if not history:
        return None

    changes = 0
    for i in range(len(history) - 1):
        if history[i] != history[i + 1]:
            changes += 1

    current_changed = history and history[-1] != current_regime
    total_changes = changes + (1 if current_changed else 0)

    if changes >= 3 or current_changed:
        return {
            "drift_detected": True,
            "regime_changes_in_history": changes,
            "current_regime_changed": current_changed,
            "total_changes": total_changes,
            "regime_history": history[-10:],
            "current_regime": current_regime,
            "drift_status": "HIGH" if changes >= 3 else "MODERATE",
        }

    return None


# ── Pattern frequency monitoring ──────────────────────────────────────────

def update_pattern_frequency(sample_size: int, pattern_id: str = "default") -> Dict:
    """Update and return pattern frequency monitoring info."""
    if sample_size >= 100:
        tier = "EXTENSIVE"
    elif sample_size >= 30:
        tier = "SOLID"
    elif sample_size >= 12:
        tier = "MODERATE"
    elif sample_size >= 6:
        tier = "SMALL"
    else:
        tier = "MINIMAL"

    return {
        "pattern_id": pattern_id,
        "sample_size": sample_size,
        "tier": tier,
        "frequency_status": "ACTIVE" if sample_size >= MIN_PATTERN_SAMPLES else "INSUFFICIENT",
    }


# ── Decay monitoring ──────────────────────────────────────────────────────

def check_pattern_decay(decay_status: Dict, sample_size: int) -> Dict:
    """Check and report pattern decay status."""
    if decay_status.get("status") == "INSUFFICIENT_RECENT":
        return {
            "decay_status": "INSUFFICIENT_DATA",
            "detail": "Recent sample too small to assess decay",
            "recent_n": 0,
            "sample_size": sample_size,
        }

    # ``patterns._decay_status`` always supplies a human-readable detail, but a
    # caller can hand this function an ad-hoc dict.  Returning "" there made a
    # real measurement look like nothing was assessed, so the numbers that are
    # present are rendered instead of dropped.
    detail = decay_status.get("detail") or _describe_decay(decay_status)
    return {
        "decay_status": decay_status.get("label", "UNKNOWN"),
        "detail": detail,
        "recent_n": decay_status.get("recent_n", 0),
        "sample_size": sample_size,
    }


def _describe_decay(decay_status: Dict) -> str:
    """Render a decay detail from whatever numbers the dict does carry."""
    label = decay_status.get("label")
    recent_n = decay_status.get("recent_n", 0)
    recent_wr = decay_status.get("recent_win_rate")
    whole_wr = decay_status.get("whole_win_rate")
    if recent_wr is None or whole_wr is None:
        return (f"{label or 'UNKNOWN'}: no win-rate pair supplied "
                f"(recent_n={recent_n})")
    return (f"{label or 'UNKNOWN'}: recent {recent_wr} vs whole {whole_wr} "
            f"over {recent_n} recent member(s)")


# ── Expectancy from outcomes ──────────────────────────────────────────────

EXPECTANCY_EXCLUSION_REASONS = (
    "NOT_A_MAPPING",
    "UNKNOWN_CLASS",
    "MISSING_RETURN_PCT",
    "NON_NUMERIC_RETURN_PCT",
)


def _pair_outcomes(outcomes: List[Dict]) -> Tuple[List[Tuple[str, float]], List[Dict]]:
    """Single-pass classification that keeps every label glued to its own return.

    Each outcome is processed **exactly once**.  A ``(class, return_pct)`` pair
    is emitted only when *that* row has a usable numeric return, so a single
    missing ``return_pct`` can never shift a later label onto an earlier
    row's return.  Rows that cannot be used are returned in the second element
    as explicit exclusion records (never silently dropped, never folded into a
    win or a loss).
    """
    pairs: List[Tuple[str, float]] = []
    excluded: List[Dict] = []
    for position, row in enumerate(outcomes):
        if not isinstance(row, dict):
            excluded.append({
                "position": position,
                "reason": "NOT_A_MAPPING",
                "class": CLASS_UNKNOWN,
                "label": None,
            })
            continue

        raw_label = row.get("label", row.get("outcome"))
        outcome_class = classify_outcome(raw_label)
        if outcome_class == CLASS_UNKNOWN:
            excluded.append({
                "position": position,
                "reason": "UNKNOWN_CLASS",
                "class": CLASS_UNKNOWN,
                "label": raw_label,
            })
            continue

        raw_return = row.get("return_pct")
        if raw_return is None:
            excluded.append({
                "position": position,
                "reason": "MISSING_RETURN_PCT",
                "class": outcome_class,
                "label": raw_label,
            })
            continue

        try:
            value = float(raw_return)
        except (TypeError, ValueError):
            excluded.append({
                "position": position,
                "reason": "NON_NUMERIC_RETURN_PCT",
                "class": outcome_class,
                "label": raw_label,
            })
            continue

        pairs.append((outcome_class, value))

    return pairs, excluded


def compute_expectancy_from_outcomes(
    outcomes: List[Dict],
    *,
    return_detail: bool = False,
):
    """Compute expectancy from a list of outcome dicts (P6 format).

    ``label`` is the canonical P6 field; ``outcome`` is accepted as a legacy
    alias.  Rollup goes through :func:`mbie.outcome.classify_outcome` so P6's
    physical first-touch events (TARGET_FIRST / STOP_FIRST / TIMEOUT) and
    legacy TradeSignal labels (WIN_T1 / LOSS / EXPIRED) are both understood.

    Expectancy is E[R], the mean return per decision over *usable* outcomes:

        E[R] = (wins*avg_win + losses*avg_loss + timeouts*avg_timeout) / usable

    TIMEOUT rows carry their **real** return and are summed in, never zeroed:
    the textbook two-term ``P(win)*avg_win + P(loss)*avg_loss`` equals E[R]
    only when P(win)+P(loss)=1, which is false whenever a TIMEOUT exists.
    This is the same definition :func:`mbie.outcome.expectancy_detail` uses
    (F-8 / F-12); the two functions differ only in how they accept rows.

    A row is usable only when its class is known **and** it carries its own
    numeric ``return_pct``.  Unclassifiable labels and rows missing a return
    are excluded explicitly (see ``return_detail``) rather than counted as
    losses or silently re-paired with a neighbour's return.  When the formula
    above is evaluated denominators are the bucket sizes, `0.0` where a bucket
    is empty, so a timeout-heavy losing book is reported as it was, not as a
    win-free drawdown.

    ``return_detail=True`` returns the full audit record instead of a bare
    float; the default return type is unchanged.
    """
    if not outcomes:
        detail = {
            "expectancy": None,
            "usable": 0,
            "wins": 0,
            "losses": 0,
            "timeouts": 0,
            "excluded": [],
            "excluded_counts": {},
            "note": "No outcomes supplied.",
        }
        return detail if return_detail else None

    pairs, excluded = _pair_outcomes(outcomes)

    win_rets = [r for c, r in pairs if c == CLASS_WIN]
    loss_rets = [r for c, r in pairs if c == CLASS_LOSS]
    timeout_rets = [r for c, r in pairs if c == CLASS_TIMEOUT]
    wins = sum(1 for c, _ in pairs if c == CLASS_WIN)
    losses = sum(1 for c, _ in pairs if c == CLASS_LOSS)
    timeouts = sum(1 for c, _ in pairs if c == CLASS_TIMEOUT)
    known = len(pairs)

    expectancy: Optional[float] = None
    if known:
        avg_win = sum(win_rets) / len(win_rets) if win_rets else 0.0
        avg_loss = sum(loss_rets) / len(loss_rets) if loss_rets else 0.0
        avg_timeout = (sum(timeout_rets) / len(timeout_rets)
                       if timeout_rets else 0.0)
        # E[R] = mean of usable returns, timeouts included at their real value.
        # Identical to mbie.outcome.expectancy_detail (F-12), so the two
        # "expectancy" figures in the research artifact can never diverge.
        expectancy = round((wins * avg_win + losses * avg_loss
                            + timeouts * avg_timeout) / known, 4)

    if not return_detail:
        return expectancy

    excluded_counts: Dict[str, int] = {}
    for item in excluded:
        excluded_counts[item["reason"]] = excluded_counts.get(item["reason"], 0) + 1
    return {
        "expectancy": expectancy,
        "usable": known,
        "wins": wins,
        "losses": losses,
        "timeouts": timeouts,
        "excluded": excluded,
        "excluded_counts": excluded_counts,
        "note": (
            "Excluded rows are reported, never re-paired. Expectancy is the "
            "mean of usable returns; TIMEOUT rows are summed at their real "
            "return, not zeroed (same definition as mbie.outcome."
            "expectancy_detail)."
        ),
    }


# ── Decision distribution tracking ─────────────────────────────────────────

def track_decision(decision: str) -> None:
    """Track a decision for distribution analysis."""
    global decision_distribution, decision_history

    if decision in DECISION_VALUES:
        decision_distribution[decision] = decision_distribution.get(decision, 0) + 1

    decision_history.append(decision)
    if len(decision_history) > MAX_DECISION_HISTORY:
        decision_history = decision_history[-MAX_DECISION_HISTORY:]


# ── Data freshness monitoring ─────────────────────────────────────────────

def check_data_freshness(last_bar_time: float) -> Dict:
    """Check how fresh the most recent data is (timestamp in seconds)."""
    global last_data_freshness_check

    now_ts = datetime.now(IST).timestamp()
    age_seconds = now_ts - last_bar_time
    age_minutes = age_seconds / 60.0

    last_data_freshness_check = now_ts

    if age_seconds < 300:  # 5 minutes
        freshness = "FRESH"
    elif age_seconds < 1800:  # 30 minutes
        freshness = "RECENT"
    elif age_seconds < 3600:  # 1 hour
        freshness = "STALE"
    else:
        freshness = "OLD"

    return {
        "freshness": freshness,
        "age_minutes": round(age_minutes, 1),
        "age_seconds": round(age_seconds, 1),
        "within_threshold": age_seconds < 300,
    }


# ── Execution difference monitoring ───────────────────────────────────────

def check_execution_difference(
    shadow_outcome: str,
    actual_outcome: str,
    shadow_pct: Optional[float],
    actual_pct: Optional[float],
) -> Optional[Dict]:
    """Check for differences between shadow prediction and actual execution."""
    if shadow_outcome == actual_outcome:
        return None

    return {
        "shadow_outcome": shadow_outcome,
        "actual_outcome": actual_outcome,
        "shadow_pct": shadow_pct,
        "actual_pct": actual_pct,
        "difference": abs((shadow_pct or 0.0) - (actual_pct or 0.0)),
        "significant": abs((shadow_pct or 0.0) - (actual_pct or 0.0)) > 5.0,
    }


# ── MBIE error monitoring ────────────────────────────────────────────────

def record_mbie_error(error_type: str, error_message: str, context: Dict = None) -> Dict:
    """Record an MBIE pipeline error for monitoring."""
    return {
        "error_type": error_type,
        "error_message": error_message,
        "context": context or {},
        "timestamp": datetime.now(IST).isoformat(),
    }


# ── Traceability chain helper ─────────────────────────────────────────────

def build_traceability_chain(
    raw_data: Dict,
    feature_vector: Optional[List[float]],
    event_path: List[str],
    scenario: str,
    historical_match: Optional[Dict],
    outcome: Dict,
    statistics: Dict,
    evidence: List[str],
    decision: str,
) -> Dict:
    """Build the full traceability chain:

    RAW DATA
      → FEATURE
      → EVENT
      → SCENARIO
      → HISTORICAL MATCH
      → OUTCOME
      → STATISTICS
      → EVIDENCE
      → DECISION
    """
    return {
        "raw_data": raw_data,
        "feature_vector": feature_vector,
        "event_path": event_path,
        "scenario": scenario,
        "historical_match": historical_match,
        "outcome": outcome,
        "statistics": statistics,
        "evidence": evidence,
        "decision": decision,
    }


# ── Export symbols ───────────────────────────────────────────────────────

__all__ = [
    "check_feature_drift",
    "check_regime_drift",
    "update_pattern_frequency",
    "check_pattern_decay",
    "compute_expectancy_from_outcomes",
    "track_decision",
    "check_data_freshness",
    "check_execution_difference",
    "record_mbie_error",
    "build_traceability_chain",
]