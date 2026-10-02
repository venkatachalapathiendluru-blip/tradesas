"""
MBIE P12 -- Meta-Labeling.

Uses MBIE as a quality filter for the existing signal engine.

Architecture:
    EXISTING SIGNAL → MBIE → TAKE / WAIT / REJECT / INVALIDATE

This module is **read-only** and **shadow-only**: it never alters broker execution,
never automatically rejects existing signals in live trading, and never modifies
the existing signal engine.  It merely records decisions and subsequent outcomes
for audit and analysis.

Record fields (stored per evaluation):
    timestamp           — when the evaluation was performed
    index               — the index symbol (SENSEX, NIFTY, BANKNIFTY)
    market_state        — current market state snapshot (regime, phase, etc.)
    existing_signal     — the existing signal under review (direction, strike, etc.)
    MBIE_scenario       — which MBIE scenario/corpus was used
    historical_matches  — corpus members selected by feature-similarity score
                          (mbie.similarity.score_target_vs_sample), ranked
                          descending, capped at top_k and filtered by
                          similarity_min_score
    similarity_scores   — the per-member scores behind historical_matches
    match_method        — "feature_similarity" (phase/regime are tie-breaks
                          and reported context, not the selection criterion)
    signal_missing_dims — feature dimensions absent from the signal under review
    confidence          — always None / "NOT_COMPUTED"; never fabricated
    sample_size         — number of members in the similarity match
    historical_outcomes — P6 outcome aggregate for the matched members
    expectancy          — expected return per trade, GROSS, as
                          E[R] = mean(usable return_pct) = Σ_b P(b)·avg(b)
                          over b ∈ {WIN, LOSS, TIMEOUT}.  None when no outcome
                          is usable or fewer than MIN_EXPECTANCY_SAMPLE are.
    expectancy_net      — the same measure after the repository cost model,
                          in its own unit (percent_of_entry_premium_net)
    expectancy_detail /
    expectancy_net_detail — per-bucket decomposition, reconciliation check,
                          excluded rows, unit, formula and the applied guard
    risk                — risk metric (e.g. max loss, VAR)
    invalidation        — explicit invalidation code(s) if applicable
    MBIE_decision       — TAKE / WAIT / REJECT / INVALIDATE
    actual_future_outcome — actual realised outcome after the signal period

Decision states (advisory only):
    TAKE          — MBIE recommends taking the signal
    WAIT          — MBIE recommends waiting / not trading now
    REJECT        — MBIE recommends rejecting the signal
    INVALIDATE    — MBIE recommends invalidating the signal (data/quality issues)

ABSOLUTE RULE:
    MBIE MUST NOT:
        • place orders
        • modify orders
        • cancel orders
        • modify positions
        • bypass risk controls
        • change existing signal generation
        • become execution authority

The existing trading system remains unchanged.  Do not automatically reject
existing signals in live trading; this module is advisory/shadow only.

Record both:
    EXISTING_SIGNAL
    MBIE_DECISION

Then record actual subsequent outcome.

Typical usage:
    from mbie.meta_labeling import evaluate_signal

    result = evaluate_signal(
        existing_signal=signal,
        market_state=current_state,
    )
    # result contains all fields above; decisions are advisory only.
"""

from __future__ import annotations
from datetime import timedelta

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .outcome import (
    EXPECTANCY_UNIT,
    HORIZONS,
    classify_outcome,
    expectancy_detail,
    outcome_summary,
    outcome_table_for_day,
)
from .costs import (
    DEFAULT_COST_MODEL,
    apply_cost_model,
    entry_premium_from_outcome,
    net_outcome_label,
)
from .reconstruction import load_day_bars
from .similarity import (
    MATCH_DIM_THRESHOLD,
    SIM_TOP_K,
    SIM_VERSION,
    matching_dimensions,
    score_target_vs_sample,
)
from .patterns import (
    K_DEFAULT,
    MIN_PATTERN_SAMPLES,
    REGIME_SCORE,
    SAMPLE_TIERS,
    _feature_vector,
    _load_corpus_decisions,
    _regime_score,
    _session_phase,
    _regime_distribution,
    _tod_distribution,
    _outcome_aggregate,
    _recent_frequency,
    _decay_status,
    _pattern_id,
)

IST = timezone(timedelta(hours=5, minutes=30))

# ── Expectancy inputs ───────────────────────────────────────────────────────

#: Unit label for the after-cost figure. Kept distinct from the gross unit so
#: the two numbers can never be compared without saying which is which.
EXPECTANCY_UNIT_NET = "percent_of_entry_premium_net"

#: Withheld below this many usable outcomes (F-8 guard). Same threshold the
#: decision already uses for MINIMAL_SAMPLE: a 1-trade expectancy is
#: indistinguishable from a real one once the figure is printed.
MIN_EXPECTANCY_SAMPLE = MIN_PATTERN_SAMPLES


def _gross_expectancy_rows(members: List[Dict]) -> List[Tuple[str, Optional[float]]]:
    """``(class, return_pct)`` pairs for the gross decomposition.

    Every member appears exactly once and carries its own return; a member with
    no return is passed through as ``None`` so :func:`expectancy_detail`
    excludes and names it rather than having it silently disappear.
    """
    rows = []
    for member in members or []:
        outcome = (member or {}).get("outcome") or {}
        rows.append((classify_outcome(outcome.get("label")),
                     outcome.get("return_pct")))
    return rows


def _net_expectancy_rows(members: List[Dict],
                         cost_model=None) -> List[Tuple[str, float]]:
    """``(class, net_return_pct)`` pairs after the repository cost model.

    The class is re-derived from the *net* return, not inherited from the gross
    label, so a trade whose 2.55pp of cost turned a marginal gross timeout into
    a net stop is counted as a loss.  Members without a usable gross return are
    left out here because there is nothing to charge costs against.
    """
    model = cost_model or DEFAULT_COST_MODEL
    rows = []
    for member in members or []:
        outcome = (member or {}).get("outcome") or {}
        raw = outcome.get("return_pct")
        if raw is None:
            continue
        try:
            gross = float(raw)
        except (TypeError, ValueError):
            continue
        applied = apply_cost_model(
            gross, model, entry_premium=entry_premium_from_outcome(outcome))
        net = applied["NET_return_pct"]
        # ``net_outcome_label`` emits the raw P6 events (TARGET_FIRST /
        # STOP_FIRST), not the CLASS_* vocabulary ``expectancy_detail`` buckets
        # on.  Only the plain "TIMEOUT" string coincides between the two, so
        # without this classification every target and stop would be rejected as
        # an unclassified bucket and silently drop out of the sample.
        rows.append((classify_outcome(net_outcome_label(net)), net))
    return rows

# ── Decision states ───────────────────────────────────────────────────────

DECISION_TAKE = "TAKE"
DECISION_WAIT = "WAIT"
DECISION_REJECT = "REJECT"
DECISION_INVALIDATE = "INVALIDATE"

DECISION_CHOICES = (
    (DECISION_TAKE, "Take the signal"),
    (DECISION_WAIT, "Wait / do not trade now"),
    (DECISION_REJECT, "Reject the signal"),
    (DECISION_INVALIDATE, "Invalidate — data/quality issues"),
)

# Flat tuple of the *values* only.  ``DECISION_CHOICES`` is (value, label) pairs
# for Django-style choice fields, so ``x in DECISION_CHOICES`` is always False.
# Membership tests must use this instead.
DECISION_VALUES = tuple(v for v, _ in DECISION_CHOICES)


def _default_corpus_days(index: str, count: int = 3) -> List[str]:
    """Most recent ``count`` trading days that actually have 5m bars.

    Replaces a hardcoded placeholder date list (which pointed at Indian market
    holidays and therefore always produced an empty corpus).  Read-only.
    """
    from marketdata.models import MarketRecord

    qs = (
        MarketRecord.objects.filter(index=index.upper(), interval="5m")
        .exclude(date__isnull=True)
        .order_by("-date")
        .values_list("date", flat=True)
        .distinct()
    )
    days: List[str] = []
    for d in qs:
        if d is None:
            continue
        iso = d.isoformat() if hasattr(d, "isoformat") else str(d)
        if iso not in days:
            days.append(iso)
        if len(days) >= count:
            break
    return list(reversed(days))  # chronological order


# ── Feature-dimension gate ────────────────────────────────────────────────
#
# ``patterns.NUMERIC_DIMS`` are the P5 leak-safe numeric keys.  Two of the dims
# the gate used to require are NOT stored on a decision record:
#   * ``regime_score`` is *derived* from the ``regime`` label via
#     ``patterns._regime_score``;
#   * ``cvd_net_z`` only exists on days the order-flow tape actually covered.
# Requiring them verbatim made the gate vacuous (or permanently unsatisfiable),
# so they are resolved/reported instead of demanded.
REQUIRED_DIMS = ("session_minute", "vwap_offset_pct", "volatility_pct",
                 "level_distance_pct")
OPTIONAL_DIMS = ("volume_z", "cvd_net_z")

# NSE session open in minutes-of-day (IST).  P5 stores ``session_minute`` as
# minutes elapsed since this instant, so any wall-clock time must be rebased
# on it before being passed to ``patterns._session_phase``.
SESSION_OPEN_MINUTE = 9 * 60 + 15

# ── Feature-similarity matching ────────────────────────────────────────────
#
# The meta-labeler must match on *feature* similarity, not only on session
# phase + regime.  ``mbie.similarity.score_target_vs_sample`` is the existing,
# already-audited weighted per-dimension scorer (16 dimensions, inactive dims
# excluded from the denominator), so it is reused verbatim rather than
# reimplemented.  These are the knobs around it, not a second engine.
#
# ``META_SIMILARITY_VERSION`` is emitted on every result so a consumer can tell
# which matching contract produced a decision.  It changes whenever the
# matching mechanism changes, so a verdict can never be silently attributed to
# feature similarity when it was not.
META_SIMILARITY_VERSION = "mbie.meta_labeling.sim_v1"

# Optional absolute floor on the weighted similarity score.  Deliberately 0.0:
# ``MATCH_DIM_THRESHOLD`` (0.8) is the engine's *per-dimension* match
# threshold, not an overall-score floor, and reusing it here rejected every real
# candidate (the best overall score observed over a 142-sample corpus was
# 0.7587).  Selection is therefore rank-based on the score, exactly as
# ``similarity.similar_states_from_features`` does, with comparability gated on
# active dimension weight instead (see ``META_MIN_ACTIVE_WEIGHT``).  A caller
# may raise this to demand an absolute quality bar.
META_MIN_SIMILARITY = 0.0

# Cap on how many comparable members the outcome aggregate is computed from.
# Ranking is by descending score, so truncating cannot change *which* members
# are most similar -- only how many of them vote on the aggregate.
META_TOP_K = SIM_TOP_K


def _required_active_weight() -> float:
    """Minimum summed dimension weight for a comparison to mean anything.

    Derived from the similarity engine's own weight table rather than chosen by
    hand: a target/sample pair is only comparable when both sides carry at least
    the dimensions MBIE declares required (``REQUIRED_DIMS``) plus the derived
    regime score.  This is what makes a 3-dimension signal and a full signal
    resolve to *different* candidate sets -- a partial vector simply cannot
    activate enough weight, instead of silently matching on the dimensions it
    happens to have.

    Computed at import time from ``SIM_DIMENSION_WEIGHTS``; if the engine's
    dimension names ever change, this follows them rather than going stale.
    """
    from .similarity import SIM_DIMENSION_WEIGHTS

    # ``patterns`` REQUIRED_DIMS are P5 feature keys; the similarity engine
    # names the same dimensions in its own vocabulary.
    key_for_dim = {
        "session_minute": "time",
        "vwap_offset_pct": "vwap_offset_pct",
        "volatility_pct": "volatility_pct",
        "level_distance_pct": "level_distance_pct",
        "regime_score": "regime",
    }
    total = 0.0
    for dim in REQUIRED_DIMS:
        total += float(SIM_DIMENSION_WEIGHTS.get(key_for_dim.get(dim, dim), 0.0))
    # ``regime_score`` is derived from the ``regime`` label, not stored.
    total += float(SIM_DIMENSION_WEIGHTS.get(key_for_dim["regime_score"], 0.0))
    return round(total, 4)


#: Minimum ``active_weight`` reported by ``score_target_vs_sample`` for a
#: candidate to be considered comparable.  Derived, not invented.
META_MIN_ACTIVE_WEIGHT = _required_active_weight()


def _member_is_usable(decision: Dict) -> Tuple[bool, List[str]]:
    """True when a corpus member carries a complete leak-safe feature vector.

    ``decision_features`` on a P6 record is the **flat** P5 feature dict (see
    ``mbie.outcome.decision_outcomes``), not a ``{"features": {...}}`` wrapper.
    Reading it as a wrapper yields an empty dict, which silently disqualifies
    every member -- so the read is flat and the dims are checked individually.
    """
    feats = decision.get("decision_features") or {}
    if not isinstance(feats, dict):
        return False, ["MALFORMED_DECISION_FEATURES"]
    absent = [d for d in REQUIRED_DIMS if feats.get(d) is None]
    if _regime_score(feats) is None:
        absent.append("regime_score")
    return (not absent), absent


# ── Helper: classify market state from feature vector ─────────────────────

def _regime_ordinal(value: Any) -> Optional[float]:
    """Normalise a regime *label or score* to the ordinal 0..1 used by P8.

    The auto-built market state and a caller-supplied one disagree about
    whether ``regime`` holds a label or a score; comparing them directly meant
    the regime term of the match could never be true.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().upper()
    if text in REGIME_SCORE:
        return REGIME_SCORE[text]
    return _regime_score({"regime": text})


def _market_state_from_features(feats: Dict) -> Dict:
    """Build a compact market-state summary from the P5 feature vector."""
    regime = _regime_score(feats)
    phase = _session_phase(feats.get("session_minute"))
    return {
        "regime": regime if regime is not None else "UNKNOWN",
        "time_of_day": phase if phase is not None else "UNKNOWN",
        "vwap_offset_pct": feats.get("vwap_offset_pct"),
        "volatility_pct": feats.get("volatility_pct"),
        "volume_z": feats.get("volume_z"),
        "cvd_net_z": feats.get("cvd_net_z"),
    }

# ── Core evaluation ───────────────────────────────────────────────────────

def evaluate_signal(
    index: str,
    existing_signal: Dict,
    market_state: Optional[Dict] = None,
    days=None,
    option_type: str = "CE",
    horizons: Tuple = HORIZONS,
    interval: str = "5m",
    top_k: int = META_TOP_K,
) -> Dict:
    """
    Evaluate an existing signal through the MBIE lens.

    Parameters
    ----------
    index : str
        The index symbol (e.g. "SENSEX", "NIFTY", "BANKNIFTY").
    existing_signal : Dict
        The existing signal under review.  Expected keys:
            "direction"     — "CE" or "PUT"
            "strike"        — strike price
            "entry_time"    — datetime or ISO string
            "entry_premium" — premium at entry
            "horizon"       — str or int from HORIZONS
            any other keys are passed through.
    market_state : Dict, optional
        Current market state.  If None, it is built from the existing_signal's
        entry time and a simple regime/phase inference.  Expected keys:
            "regime"        — regime label or score
            "time_of_day"   — session phase
            any other keys are informative only.
    days : list of str, optional
        Chronological list of days for corpus-based matching.  If None, the
        function will try a minimal default (may result in fewer matches).
    option_type : str, optional
        "CE" or "PUT".  Default "CE".
    horizons : tuple, optional
        Allowed horizon labels.  Default HORIZONS from P6.
    interval : str, optional
        Bar interval of the corpus.  Default "5m".
    top_k : int, optional
        Maximum number of comparable historical members, ranked by descending
        feature-similarity score.  Default ``META_TOP_K``.

    Returns
    -------
    Dict with the following keys:
        match_method        — "feature_similarity": the selection mechanism.
                               ``historical_matches`` are the highest-scoring
                               corpus members under
                               ``similarity.score_target_vs_sample``, filtered
                               by ``similarity_min_score``.  Session phase and
                               regime are reported (``phase_aligned_matches``,
                               ``regime_aligned_matches``) and used as tie-breaks
                               only.
        similarity_scores   — per-member scores, descending, parallel to
                               ``historical_matches``.
        signal_missing_dims — required/optional feature dimensions absent from
                               the signal under review (explicit, not implied).
        confidence          — always ``None`` with ``confidence_status``
                               "NOT_COMPUTED".  No calibrated confidence model
                               exists; see ``confidence_note``.
        timestamp            — ISO-ish UTC string when the evaluation occurred
        index                — uppercased index
        market_state         — Dict from _market_state_from_features (or the
                               supplied market_state)
        existing_signal      — the existing_signal dict (unchanged)
        MBIE_scenario       — str describing the corpus used (e.g.
                               "chronological train / OOS split").  Emitted
                               under both "mbie_scenario" (canonical) and the
                               legacy "MBIe_scenario" alias.
        historical_matches   — list of "matching" day records (as returned by
                               the corpus loader).  May be empty if no corpus
                               days satisfied the feature‑vector gating.
        sample_size          — int  — number of members that contributed to
                                 the MBIE decision (may be 0 if no corpus match)
        historical_outcomes  — Dict from _outcome_aggregate (may be empty dict)
        expectancy           — float  — expected value per trade from the
                                 historical outcomes (win‑rate–weighted expected
                                 return; None if no outcomes)
        risk                 — Dict with keys "max_loss", "var_95" (or None)
        invalidation       — list of invalidation code strings (empty if none)
        MBIE_decision        — one of DECISION_TAKE, DECISION_WAIT,
                               DECISION_REJECT, DECISION_INVALIDATE
        corpus_days / corpus_size / usable_members / excluded_dims /
        data_gaps            — provenance for the match: which days were read,
                               how many decisions they produced, how many
                               passed the feature gate, which dimensions were
                               absent, and any reconstruction gaps.
        actual_future_outcome — Dict with keys "outcome" ("WIN"/
                                               "LOSS""/"EXPIRED"/"UNKNOWN")
                                               and "realised_pct" (float or None).
                                 This is the *actual* realised outcome that would
                                 have occurred had the signal been taken; it is
                                 provided for audit and later analysis.  In a
                                 real deployment this would come from the broker
                                 or a data‑provider mark‑up; here we set it to
                                 None and note the limitation.

    The function never writes to the database, never modifies the existing
    signal, and never places an order.  All returned values are advisory.
"""
    from datetime import datetime as _dt

    idx = index.upper()
    now = _dt.now(IST)

    # ── Signal type guard (first thing, before anything reads it) ────────
    # Every read of the signal below assumes a mapping.  A public entry point
    # must report a verdict for a malformed caller rather than raise, and the
    # market-state build -- the first consumer -- is where a non-dict used to
    # blow up with ``'str' object has no attribute 'get'``.
    signal_input_invalid: Optional[str] = None
    if not isinstance(existing_signal, dict):
        signal_input_invalid = "NON_DICT_SIGNAL"
        signal = {}
    else:
        signal = existing_signal

    # ── Build market state ──────────────────────────────────────────────
    if market_state is None:
        # Build a minimal market state from the signal's entry time.
        # In a full deployment this would use real-time market data.
        entry_time = signal.get("entry_time")
        if entry_time is not None:
            if isinstance(entry_time, str):
                try:
                    et = _dt.fromisoformat(entry_time)
                except Exception:
                    et = None
            else:
                et = entry_time
        else:
            et = None
        if et is not None:
            # Ensure IST
            if et.tzinfo is None:
                et = et.replace(tzinfo=IST)
            else:
                et = et.astimezone(IST)
            # Session phase from the IST wall clock of the entry time.
            # ``_session_phase`` expects minutes-since-session-open, which is
            # the unit P5 stores in ``session_minute`` (see
            # ``mbie.similarity.extract_features``).  Feeding it minutes-of-day
            # made every auto-built state read "CLOSE" and match nothing.
            h = et.hour * 60 + et.minute
            phase = _session_phase(h - SESSION_OPEN_MINUTE)
            # The regime genuinely is not knowable from an entry timestamp
            # alone.  Report it as UNKNOWN (an explicit label) rather than as
            # ``None``, which the P8 ordinal map uses to mean "unmappable".
            market_state = {
                "regime": "UNKNOWN",
                "time_of_day": phase,
                "entry_time_ist": et.isoformat(),
            }
        else:
            market_state = {"regime": "UNKNOWN", "time_of_day": "UNKNOWN"}

    # ── Corpus ──────────────────────────────────────────────────────────
    # Reuse the P8 corpus loader rather than re-deriving the P6 table here.
    # It is the single place that loads bars + P3/P4 context, normalises the
    # FLAT feature dict, and projects the primary horizon into ``outcome`` --
    # which is exactly the shape ``_outcome_aggregate`` and the dimension gate
    # below expect.  Calling the raw P6 table left every member without an
    # ``outcome`` key, so ``_outcome_aggregate`` always reported an empty
    # aggregate and every decision was a hardcoded INVALIDATE.
    if days is None:
        days = _default_corpus_days(index)
    days = [str(d) for d in (days or [])]
    data_gaps: List[Dict] = []
    if not days:
        decisions = []
        data_gaps.append({
            "code": "NO_CORPUS_DAYS",
            "detail": f"No 5m {index} days available for corpus matching.",
        })
    else:
        loaded = _load_corpus_decisions(index, days, option_type, horizons, interval)
        decisions = loaded.get("corpus") or []
        data_gaps.extend(loaded.get("gaps") or [])

    # ── Feature vector of the signal under review ──────────────────────────
    # ``features`` on a signal is the FLAT P5 dict; a nested ``{"features": ...}``
    # wrapper is tolerated so either producer shape works.  ``signal`` is
    # guaranteed to be a mapping by the guard at the top of the function.
    raw_signal_feats = signal.get("features")
    if isinstance(raw_signal_feats, dict) and isinstance(raw_signal_feats.get("features"), dict):
        signal_feats = raw_signal_feats["features"]
    elif isinstance(raw_signal_feats, dict):
        signal_feats = raw_signal_feats
    else:
        signal_feats = {}

    vec = _feature_vector(signal_feats)

    # Missing dimensions on the *signal* are reported explicitly.  Previously
    # only corpus-side gaps were counted, so a signal carrying 3 of the
    # required dimensions produced no diagnostic at all and was scored on the
    # same footing as a complete one.
    signal_missing_dims: List[str] = [
        d for d in REQUIRED_DIMS if signal_feats.get(d) is None
    ]
    if _regime_score(signal_feats) is None:
        signal_missing_dims.append("regime_score")
    for dim in OPTIONAL_DIMS:
        if signal_feats.get(dim) is None:
            signal_missing_dims.append(dim)

    # Count how many corpus decisions have a usable leak-safe feature vector.
    # The decision object and the feature dimension are distinct names, so the
    # iteration cannot rebind one into the other.
    valid_members = []
    absent_dims: Dict[str, int] = {}
    for decision in decisions:
        usable, absent = _member_is_usable(decision)
        if usable:
            valid_members.append(decision)
        else:
            for dim in absent:
                absent_dims[dim] = absent_dims.get(dim, 0) + 1
    for dim in OPTIONAL_DIMS:
        dropped = sum(
            1 for d in decisions
            if (d.get("decision_features") or {}).get(dim) is None
        )
        if dropped and dropped == len(decisions):
            data_gaps.append({
                "code": "DROPPED_DIMENSION",
                "detail": f"{dim} absent on all {dropped} corpus members; "
                          f"excluded from matching.",
            })

    # ── Feature-similarity matching ──────────────────────────────────────
    #
    # Session phase and regime are retained as *reported context* and as a
    # tie-break, but they are no longer the selection criterion.  A member is
    # comparable only when the shared, active feature dimensions score at or
    # above ``META_MIN_SIMILARITY`` under the existing similarity engine.
    #
    # Regime source (F-9): the signal's own ``features.regime`` is the
    # documented shape, so it wins; ``market_state`` is the legacy /
    # caller-supplied fallback (e.g. the snapshot context the shadow consumer
    # builds at T).  When neither carries a regime -- or both carry one that
    # does not parse -- the ordinal is None and ``REGIME_UNKNOWN`` fails
    # closed.  A malformed ``market_state`` (non-dict) degrades the same way
    # rather than raising mid-evaluation.
    target_regime: Optional[float] = None
    regime_source = "UNKNOWN"
    ms = market_state if isinstance(market_state, dict) else {}
    signal_regime = signal_feats.get("regime") if isinstance(signal_feats, dict) else None
    if signal_regime is not None:
        target_regime = _regime_ordinal(signal_regime)
        if target_regime is not None:
            regime_source = "signal_features"
    if target_regime is None:
        target_regime = _regime_ordinal(ms.get("regime"))
        if target_regime is not None:
            regime_source = "market_state"
    target_phase = ms.get("time_of_day")
    regime_known = target_regime is not None

    scored: List[Dict[str, Any]] = []
    below_active_weight = 0
    for member in valid_members:
        member_feats = member.get("decision_features") or {}
        result = score_target_vs_sample(signal_feats, member_feats)
        score = float(result.get("score") or 0.0)
        active_weight = float(result.get("active_weight") or 0.0)
        # Comparability gate: both sides must carry enough dimension weight for
        # the score to mean something.  A target with almost no active dims can
        # never clear this, so a partial signal cannot match on the handful of
        # dimensions it happens to have.
        if active_weight < META_MIN_ACTIVE_WEIGHT:
            below_active_weight += 1
            continue
        if score < META_MIN_SIMILARITY:
            continue
        member_regime = _regime_ordinal(member_feats.get("regime"))
        member_phase = _session_phase(member_feats.get("session_minute"))
        scored.append({
            "score": score,
            "active_weight": active_weight,
            "phase_match": member_phase == target_phase,
            "regime_match": (
                None if not regime_known or member_regime is None
                else member_regime == target_regime
            ),
            "matching_dimensions": matching_dimensions(result.get("per_dim") or {}),
            "member": member,
        })

    # Rank by similarity, descending.  The remaining keys only break exact ties
    # so repeated calls over the same corpus return the same members in the
    # same order.
    scored.sort(key=lambda r: (
        -r["score"],
        -(1 if r["phase_match"] else 0),
        -(1 if r["regime_match"] else 0),
        str(r["member"].get("sample_id") or ""),
        str(r["member"].get("decision_time") or ""),
    ))
    considered = scored[:max(1, int(top_k))]
    matched = [r["member"] for r in considered]

    similarity_scores = [r["score"] for r in considered]
    match_record = [
        {
            "sample_id": r["member"].get("sample_id"),
            "day": r["member"].get("day"),
            "decision_time": r["member"].get("decision_time"),
            "similarity_score": r["score"],
            "matching_dimensions": r["matching_dimensions"],
            "phase_match": r["phase_match"],
            "regime_match": r["regime_match"],
        }
        for r in considered
    ]
    phase_aligned = sum(1 for r in considered if r["phase_match"])
    regime_aligned = sum(1 for r in considered if r["regime_match"] is True)

    sample_size = len(matched)

    # ── Historical outcomes ───────────────────────────────────────────────
    if matched:
        hist = _outcome_aggregate(matched)
    else:
        hist = {"n": 0, "win_rate": None, "avg_return_pct": None}

    # ── Expectancy ───────────────────────────────────────────────────────
    # E[R] = mean(usable return_pct) = Σ_b P(b)·avg(b) over WIN/LOSS/TIMEOUT.
    #
    # This used to be ``win_rate * avg_return_pct``, which is not an expectancy:
    # it multiplies a hit-rate by an all-outcome mean, so the winning returns
    # get discounted once inside the mean and again by the 2.4% hit-rate, and
    # the losing trades contribute nothing at all.  On the recorded NIFTY corpus
    # that reported -0.1374% per trade for a book that actually loses 5.70% --
    # a 41x understatement, in the optimistic direction.
    #
    # Timeouts are bucketed rather than dropped or zeroed: they carry a real
    # return, and a two-term P(win)·avg_win + P(loss)·avg_loss only equals E[R]
    # when P(win) + P(loss) = 1, which is false on a barrier book.
    exp_detail = expectancy_detail(
        _gross_expectancy_rows(matched), min_sample=MIN_EXPECTANCY_SAMPLE)
    expectancy = exp_detail["expectancy_pct"]

    # The same decomposition after the repository's own cost model, so the
    # reported edge is the one a trade would actually have kept.  Costs are
    # applied per trade and the label is re-derived from the net return, so a
    # trade that grossed a small timeout but netted a stop lands in LOSS.
    exp_net_detail = expectancy_detail(
        _net_expectancy_rows(matched), unit=EXPECTANCY_UNIT_NET,
        cost_note=DEFAULT_COST_MODEL.to_dict().get("provenance"),
        min_sample=MIN_EXPECTANCY_SAMPLE)
    expectancy_net = exp_net_detail["expectancy_pct"]

    # ── Invalidation ──────────────────────────────────────────────────────
    invalidation: List[str] = []
    if sample_size < MIN_PATTERN_SAMPLES:
        invalidation.append("MINIMAL_SAMPLE")
    if hist["n"] == 0:
        invalidation.append("NO_OUTCOME_DATA")
    if exp_detail["below_min_sample"]:
        # The figure is withheld, not published with a caveat, so this code is
        # the only way a caller learns why ``expectancy`` is None while
        # ``sample_size`` looks plausible.
        invalidation.append("EXPECTANCY_MINIMAL_SAMPLE")
    # If the existing signal has missing essential fields, flag it.
    if signal_input_invalid:
        invalidation.append(signal_input_invalid)
    if not signal.get("direction"):
        invalidation.append("MISSING_DIRECTION")
    if all(v is None for v in vec):
        invalidation.append("NO_SIGNAL_FEATURES")
    elif signal_missing_dims:
        # A partial vector still produces a similarity score, but only on the
        # dimensions both sides carry, so the comparison is narrower than the
        # contract implies.  Said out loud rather than left implicit.
        invalidation.append("SIGNAL_MISSING_FEATURE_DIMENSIONS")
    if not regime_known:
        invalidation.append("REGIME_UNKNOWN")

    # ── MBIE decision ─────────────────────────────────────────────────────
    # Very simple rule‑based decision; in a full system this would be a
    # learnt policy or a more elaborate optimisation.
    if invalidation:
        decision = DECISION_INVALIDATE
    elif sample_size >= MIN_PATTERN_SAMPLES and hist["win_rate"] is not None and hist["win_rate"] >= 0.55:
        decision = DECISION_TAKE
    elif sample_size >= MIN_PATTERN_SAMPLES and hist["win_rate"] is not None and hist["win_rate"] >= 0.45:
        decision = DECISION_WAIT
    else:
        decision = DECISION_REJECT

    # ── Actual future outcome (audit only) ───────────────────────────────
    # In a real deployment this would be the broker‑confirmed result after
    # the signal period.  Here we set it to None and note the limitation.
    # The caller is expected to fill this in from real trade data.
    actual_future_outcome: Optional[Dict] = None
    # If the caller later provides the real outcome, they may update the
    # returned dict in-place; the function itself does not persist.

    # ── Build the result dict ─────────────────────────────────────────────
    scenario = f"corpus_{sample_size}_members"
    if not regime_known:
        scenario += "_regime_unspecified"
    result: Dict[str, Any] = {
        "timestamp": now.isoformat(),
        "index": idx,
        "market_state": market_state,
        "existing_signal": signal,
        "mbie_scenario": scenario,
        "MBIe_scenario": scenario,  # legacy alias (typo preserved for compat)
        "historical_matches": matched,
        "sample_size": sample_size,
        "historical_outcomes": hist,
        # Expectancy, gross. Mean return per trade over usable matched outcomes
        # (see ``mbie.outcome.expectancy_detail`` for the single definition).
        # ``None`` when no outcome is usable, or when fewer than
        # ``MIN_EXPECTANCY_SAMPLE`` are.
        "expectancy": expectancy,
        # The same measure after the repository cost model, with its own unit so
        # the two are never silently compared.
        "expectancy_net": expectancy_net,
        # Full audit record: per-bucket decomposition, the reconciliation check,
        # excluded rows and their reasons, unit, formula, and the guard that was
        # applied. Both gross and net.
        "expectancy_detail": exp_detail,
        "expectancy_net_detail": exp_net_detail,
        "risk": {
            "max_loss": None,  # would be computed from P&L histogram in full system
            "var_95": None,
        },
        "invalidation": invalidation,
        "MBIE_decision": decision,
        "actual_future_outcome": actual_future_outcome,
        "corpus_days": days,
        "corpus_size": len(decisions),
        "usable_members": len(valid_members),
        "excluded_dims": absent_dims,
        "data_gaps": data_gaps,
        # ── Match provenance ────────────────────────────────────────────
        # Which mechanism actually selected ``historical_matches``.  Without
        # this a reader cannot tell feature-similarity matching from the
        # phase/regime bucket it replaced.
        "match_method": "feature_similarity",
        "similarity_version": META_SIMILARITY_VERSION,
        "similarity_engine_version": SIM_VERSION,
        "similarity_min_score": META_MIN_SIMILARITY,
        "similarity_top_k": top_k,
        "similarity_scores": similarity_scores,
        "similarity_min_matched": min(similarity_scores) if similarity_scores else None,
        "similarity_max_matched": max(similarity_scores) if similarity_scores else None,
        "matched_dimensions": (
            sorted({d for r in considered for d in r["matching_dimensions"]})
            if considered else []
        ),
        "matches": match_record,
        "phase_aligned_matches": phase_aligned,
        "regime_aligned_matches": regime_aligned,
        "regime_source": regime_source,
        "regime_ordinal": target_regime,
        "candidates_scored": len(valid_members),
        "candidates_above_threshold": len(scored),
        "candidates_below_active_weight": below_active_weight,
        "min_active_weight_required": META_MIN_ACTIVE_WEIGHT,
        "signal_missing_dims": signal_missing_dims,
        # Confidence is NOT computed.  It is declared explicitly rather than
        # omitted, so a consumer reading ``confidence`` sees a stated absence
        # instead of a KeyError or a hardcoded number.  Deriving it from the
        # evidence would need a calibration set this corpus does not contain.
        "confidence": None,
        "confidence_status": "NOT_COMPUTED",
        "confidence_note": (
            "MBIE does not publish a confidence value. No calibrated "
            "confidence model exists in this codebase, and deriving one from "
            "an uncalibrated similarity score would fabricate precision."
        ),
    }

    return result


# ── Convenience helper ─────────────────────────────────────────────────────

def decision_to_label(decision: str) -> str:
    """Return a human‑readable label for a decision code."""
    return {
        DECISION_TAKE: "TAKE",
        DECISION_WAIT: "WAIT",
        DECISION_REJECT: "REJECT",
        DECISION_INVALIDATE: "INVALIDATE",
    }.get(decision, "UNKNOWN")


def record_evaluation(result: Dict) -> Dict:
    """
    Convenience wrapper: ensure the result dict contains all expected keys
    and return it.  In a real system this would also persist the record
    (e.g. to a database) for audit trails.  Here we merely validate and return.
    """
    required = [
        "timestamp", "index", "market_state", "existing_signal",
        "MBIE_scenario", "historical_matches", "sample_size",
        "historical_outcomes", "expectancy", "risk", "invalidation",
        "MBIE_decision", "actual_future_outcome",
        # F-8 additions.  Checked alongside the originals so a caller that
        # validates an older payload learns it is missing the corrected
        # expectancy rather than silently accepting the old number.
        "expectancy_net", "expectancy_detail", "expectancy_net_detail",
    ]
    for key in required:
        if key not in result:
            result[key] = None if key != "existing_signal" else {}
    return result


# ── Exported symbols ──────────────────────────────────────────────────────

__all__ = [
    "evaluate_signal",
    "decision_to_label",
    "record_evaluation",
    "DECISION_TAKE",
    "DECISION_WAIT",
    "DECISION_REJECT",
    "DECISION_INVALIDATE",
    "DECISION_CHOICES",
    "DECISION_VALUES",
]
