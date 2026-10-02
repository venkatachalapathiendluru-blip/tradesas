"""
cai.patterns — deterministic failure-pattern and lesson extraction (Phase 2C).

Phase 2A answers "what went wrong in THIS episode".  Phase 2B answers "how far
did it go, and when".  Phase 2C answers "does the SAME failure structure keep
happening" — across the historical TradeEpisode population, with no LLM
involved in deciding that it does.

Design constraints this module holds itself to
-----------------------------------------------

**Pure.**  :func:`extract_failure_patterns` reads episode dictionaries that
Phase 2A/2B already built and issues ZERO database queries.  It imports no
Django model, no broker adapter, no signal engine and no market-data provider
at module scope.  Grouping and statistics happen in memory.  A caller that
already has episodes pays nothing to get patterns.

**Reuses existing evidence only.**  Every pattern family is defined against a
field the deterministic engine already produces: the Phase 2B
``mfe_mae.diagnostics`` codes, the Phase 2A ``first_divergence.category``, the
Phase 2A ``decision_quality``, and the authoritative
``classify_trade_outcome()`` verdict carried on ``actual.outcome``.  No new
classifier, no new direction mapping, no new outcome vocabulary.  In
particular ``DIRECTION_WIN_LOSS`` is quoted from the classifier; this module
never re-derives it.

**Unknown stays unknown.**  Each family declares the evidence it needs.  An
episode that does not carry that evidence is counted in ``unknown_count`` and
in NEITHER ``supporting`` nor ``not_supporting``.  Absent evidence is never
promoted to a negative finding — "we could not evaluate this" is a third state,
not a "no".

**No invented thresholds.**  The only cut-offs are structural and countable:
``recurring`` means "more than one episode", and the display cap bounds how
many references are serialised.  No P&L size, no MAE magnitude, no win-rate
cut-off is applied anywhere.  There is deliberately no composite confidence
score: :data:`NO_CONFIDENCE_BASIS` explains why a number would be invented.

**Correlation is not causation.**  Every pattern carries a fixed
``causal_status`` drawn from the vocabulary the episode engine already uses
(``observed`` / ``possible`` / ``not_established``).  It is declared per family
and is never upgraded by repetition — seeing something five times does not make
it a proven cause.

**Output is inert.**  A pattern is evidence.  It sets no strategy, signal, risk,
stop, target, sizing, broker or AutoTrade state; it never writes TradeMemory.
``proposed_parameter_change`` is always ``None`` and the routed action is always
``RESEARCH``, so any correction still has to travel the existing
RESEARCH -> validation -> human approval -> monitoring lifecycle.

**Temporal safety.**  Patterns aggregate episodes that are ALREADY CLOSED, and
each episode's own evidence was bounded to that episode's close by Phase 2A/2B.
The engine reads no state, news or trap row directly, so it cannot pull in
anything from after an episode closed.  See :data:`TEMPORAL_BOUNDARY`.

**Determinism.**  Every emitted mapping is ``sorted``; no output depends on set
or dict iteration order.  Serialised output is byte-identical across
``PYTHONHASHSEED`` values.
"""
from __future__ import annotations

# ── vocabulary (all reused, none invented) ──────────────────────────────────

UNKNOWN = "UNKNOWN"
MATCH = "MATCH"
DIVERGENCE = "DIVERGENCE"

#: Outcome labels owned by ``mbie.trade_memory.outcomes.classify_trade_outcome``.
OUTCOME_WIN = "WIN"
OUTCOME_LOSS = "LOSS"
OUTCOME_DIRECTION_WIN_LOSS = "DIRECTION_WIN_LOSS"
OUTCOME_UNKNOWN = "UNKNOWN"

# Causal vocabulary already used by ``cai.episode`` candidates.
CAUSAL_OBSERVED = "observed"
CAUSAL_POSSIBLE = "possible"
CAUSAL_NOT_ESTABLISHED = "not_established"

# Evidence-strength vocabulary.  These name WHERE a reading came from; they are
# not scores and are never combined into one.
KIND_AUTHORITATIVE_OUTCOME = "AUTHORITATIVE_OUTCOME"
KIND_OBSERVED_DIVERGENCE = "OBSERVED_DIVERGENCE"
KIND_OBSERVED_EXCURSION = "OBSERVED_EXCURSION"
KIND_TIMESTAMP_LINKAGE = "TIMESTAMP_LINKAGE_ONLY"
KIND_DATA_QUALITY = "DATA_QUALITY_RECORD"

#: Why ``confidence`` is ``None`` on every pattern.  Stated in the payload so a
#: reader is never left wondering whether a number was forgotten.
NO_CONFIDENCE_BASIS = (
    "No confidence score is produced. A composite number would have to weight "
    "episode count against outcome mix against evidence quality, and those "
    "weights are not derivable from the canonical evidence. The raw counts the "
    "reading rests on are published instead, so a reader can weight them."
)

#: Documented temporal boundary, echoed into every bundle.
TEMPORAL_BOUNDARY = (
    "Patterns aggregate ALREADY-CLOSED historical TradeEpisodes. Each episode's "
    "own evidence was bounded to that episode's close by the Phase 2A/2B engine, "
    "and this module reads only those episode payloads — it queries no market "
    "state, news or trap row, so it cannot contribute information from after an "
    "episode closed. A pattern is a post-hoc audit artefact over closed sessions, "
    "never an input available to a live decision at the time."
)

#: Structural cap on how many episode references are serialised per pattern.
#: The COUNT beside it is always the full population — a capped list must never
#: be readable as "these are all of them".
MAX_SUPPORTING_REFS = 5

#: More than one supporting episode.  This is an occurrence count, not a
#: severity or magnitude threshold.
RECURRENCE_MIN_EPISODES = 2


# ── evidence probes ─────────────────────────────────────────────────────────

def _probe_literal(episode, container, key, expected):
    """Match a literal value, and require the evidence to actually be there.

    ``actual.outcome`` and ``first_divergence.category`` are always populated by
    the episode builder (defaulting to ``UNKNOWN``), so an ``UNKNOWN`` value
    means *not determinable*, not *no*.  That distinction is the whole point of
    returning ``None`` here: an unclassifiable episode must not be counted as
    evidence that the pattern did not occur.
    """
    node = episode if container is None else episode.get(container)
    if not isinstance(node, dict):
        return None
    value = node.get(key)
    if not value or value == UNKNOWN:
        return None
    return MATCH if value == expected else False


def _excursion_readable(episode, side) -> bool | None:
    """Whether ``side`` of this episode's excursion section is readable.

    Phase 2B gates every underlying-reading code on ``und_usable``: the
    underlying side must both be PARTIAL/COMPLETE (at least two genuine
    observations) AND have had its directional interpretation applied
    (``directional_interpretation == "APPLIED"``).  Readability is therefore
    per-side — an option-only episode is NOT readable for an underlying
    reading, and must stay UNKNOWN instead of being scored "did not occur".

    Returns ``None`` when there is no section at all, so a malformed episode
    is UNKNOWN rather than "no excursion".
    """
    mfe_mae = episode.get("mfe_mae")
    if not isinstance(mfe_mae, dict):
        return None
    block = mfe_mae.get(side)
    if not isinstance(block, dict):
        return None
    if block.get("status") not in ("PARTIAL", "COMPLETE"):
        return False
    if side == "underlying" and block.get("directional_interpretation") != "APPLIED":
        return False
    return True


def _probe_both_sides(episode, code):
    """Match a code that Phase 2B gates on BOTH the underlying and the option.

    A match requires both sides to be readable; an unreadable side makes the
    reading UNKNOWN rather than a negative observation.  Used for
    DIRECTION_RIGHT_OPTION_WRONG, which Phase 2B emits only when
    ``und_usable and opt_usable``.
    """
    sides = [_excursion_readable(episode, s) for s in ("underlying", "option")]
    if any(s is None for s in sides):
        return None
    if not all(sides):
        return None
    diagnostics = (episode.get("mfe_mae") or {}).get("diagnostics")
    if not isinstance(diagnostics, list):
        return None
    return MATCH if any(
        isinstance(d, dict) and d.get("code") == code for d in diagnostics
    ) else False


def _probe_diagnostic(episode, code, side="underlying"):
    """Match a Phase 2B MFE/MAE diagnostic code against one specific side.

    Three outcomes, not two:

    * ``MATCH``  — the excursion evidence is present and the reading holds.
    * ``False``  — the excursion evidence IS present and the reading does not
                   hold.  Only a readable side may produce this.
    * ``None``   — the evidence is missing or too thin to read, so the family
                   cannot be evaluated either way.  This case must never
                   collapse into ``False``.
    """
    readable = _excursion_readable(episode, side)
    if readable is None:
        return None
    if code == "DATA_INSUFFICIENT":
        # The gap IS the evidence here, so an unreadable side is a match, not
        # a reason to defer.
        return MATCH if readable is False else None
    if not readable:
        return None
    diagnostics = (episode.get("mfe_mae") or {}).get("diagnostics")
    if not isinstance(diagnostics, list):
        return None
    return MATCH if any(
        isinstance(d, dict) and d.get("code") == code for d in diagnostics
    ) else False


def _probe_data_gap(episode):
    """Match the ``DATA_INSUFFICIENT`` reading — a pattern about missing evidence.

    Distinct from :func:`_probe_diagnostic` because here the ABSENCE of a
    reading is the finding: an episode whose excursion evidence could not be
    measured is a data-quality pattern, not a clean bill of health.
    """
    mfe_mae = episode.get("mfe_mae")
    if not isinstance(mfe_mae, dict):
        return None
    diagnostics = mfe_mae.get("diagnostics")
    if not isinstance(diagnostics, list):
        return None
    return MATCH if any(
        isinstance(d, dict) and d.get("code") == "DATA_INSUFFICIENT"
        for d in diagnostics
    ) else False


# ── family definitions ───────────────────────────────────────────────────────
#
# Each family is a deterministic predicate over ONE already-computed episode
# field, plus the evidence that field requires.  ``probe`` returns:
#
#   MATCH          — the evidence is present and the family applies
#   None           — the evidence is absent, so the family cannot be evaluated
#   anything else  — the evidence is present and the family does not apply
#
# A family may never return a negative verdict on absent evidence: that is what
# keeps a missing record from being reported as a clean bill of health.

FAMILIES = (
    # ── outcome-layer families (authoritative classifier) ──────────────────
    {
        "pattern_type": "REPEATED_DIRECTION_WIN_LOSS",
        "title": "Direction came true but the option leg still lost",
        "evidence_kind": KIND_AUTHORITATIVE_OUTCOME,
        "causal_status": CAUSAL_OBSERVED,
        "field": "actual.outcome",
        "probe": lambda ep: _probe_literal(ep, "actual", "outcome", OUTCOME_DIRECTION_WIN_LOSS),
        "lesson": (
            "Observed in %(n)s closed episode(s) resolved DIRECTION_WIN_LOSS: the underlying moved in "
            "the traded direction and the option leg still closed at a loss after "
            "costs."
        ),
    },
    {
        "pattern_type": "REPEATED_DIRECTION_FAILURE",
        "title": "Underlying repeatedly failed to move the traded way",
        "evidence_kind": KIND_AUTHORITATIVE_OUTCOME,
        "causal_status": CAUSAL_OBSERVED,
        "field": "actual.outcome",
        "probe": lambda ep: _probe_literal(ep, "actual", "outcome", OUTCOME_LOSS),
        "lesson": (
            "Observed in %(n)s closed episode(s) resolved LOSS: the underlying did not move in the "
            "traded direction."
        ),
    },
    # ── excursion families (Phase 2B diagnostics) ───────────────────────────
    {
        "pattern_type": "REPEATED_DIRECTION_RIGHT_OPTION_WRONG",
        "title": "Favourable underlying move with adverse option-premium response",
        "evidence_kind": KIND_OBSERVED_EXCURSION,
        "causal_status": CAUSAL_POSSIBLE,
        "field": "mfe_mae.diagnostics",
        "probe": lambda ep: _probe_both_sides(ep, "DIRECTION_RIGHT_OPTION_WRONG"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show favourable underlying movement but adverse "
            "option-premium response."
        ),
    },
    {
        "pattern_type": "REPEATED_FAVORABLE_MOVE_NOT_CAPTURED",
        "title": "Favourable excursion followed by poor premium capture",
        "evidence_kind": KIND_OBSERVED_EXCURSION,
        "causal_status": CAUSAL_POSSIBLE,
        "field": "mfe_mae.diagnostics",
        "probe": lambda ep: _probe_diagnostic(ep, "FAVORABLE_MOVE_NOT_CAPTURED"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show a favourable excursion in the underlying that "
            "was not reflected in the option premium between entry and exit."
        ),
    },
    {
        "pattern_type": "REPEATED_NO_FAVORABLE_EXCURSION",
        "title": "Underlying never reached a favourable point",
        "evidence_kind": KIND_OBSERVED_EXCURSION,
        "causal_status": CAUSAL_OBSERVED,
        "field": "mfe_mae.diagnostics",
        "probe": lambda ep: _probe_diagnostic(ep, "NO_FAVORABLE_EXCURSION"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show the underlying never reaching a favourable point "
            "across the holding window."
        ),
    },
    {
        "pattern_type": "REPEATED_HIGH_ADVERSE_EXCURSION",
        "title": "Adverse excursion dominated the holding period",
        "evidence_kind": KIND_OBSERVED_EXCURSION,
        "causal_status": CAUSAL_POSSIBLE,
        "field": "mfe_mae.diagnostics",
        "probe": lambda ep: _probe_diagnostic(ep, "HIGH_ADVERSE_EXCURSION"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show the adverse excursion larger than the favourable "
            "one before exit."
        ),
    },
    {
        "pattern_type": "REPEATED_EARLY_STOP_POSSIBLE",
        "title": "Adverse excursion occurred before the exit",
        "evidence_kind": KIND_OBSERVED_EXCURSION,
        "causal_status": CAUSAL_POSSIBLE,
        "field": "mfe_mae.diagnostics",
        "probe": lambda ep: _probe_diagnostic(ep, "EARLY_STOP_POSSIBLE"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show the worst underlying point occurring before the "
            "position closed."
        ),
    },
    {
        "pattern_type": "REPEATED_ENTRY_AFTER_MOVE_POSSIBLE",
        "title": "Underlying's best point preceded execution",
        "evidence_kind": KIND_OBSERVED_EXCURSION,
        "causal_status": CAUSAL_POSSIBLE,
        "field": "mfe_mae.diagnostics",
        "probe": lambda ep: _probe_diagnostic(ep, "ENTRY_AFTER_MOVE_POSSIBLE"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show the underlying's most favourable point occurring "
            "before execution."
        ),
    },
    # ── divergence families (Phase 2A categories) ───────────────────────────
    {
        "pattern_type": "REPEATED_SIGNAL_DIRECTION_DIVERGENCE",
        "title": "Signal direction repeatedly failed for the traded side",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_OBSERVED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(ep, "first_divergence", "category", "SIGNAL_DIRECTION"),
        "lesson": (
            "Observed in %(n)s closed episode(s) first diverged on signal direction: the linked signal "
            "resolved LOSS for the side that was traded."
        ),
    },
    {
        "pattern_type": "REPEATED_ENTRY_TIMING_DIVERGENCE",
        "title": "Fills repeatedly landed outside the published entry band",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_OBSERVED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(ep, "first_divergence", "category", "ENTRY_TIMING"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show divergence at entry timing: the fill sat outside "
            "the entry band the signal published."
        ),
    },
    {
        "pattern_type": "REPEATED_EXECUTION_DIVERGENCE",
        "title": "Execution-level divergence repeated",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_OBSERVED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(ep, "first_divergence", "category", "EXECUTION"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show execution-level divergence: a partial fill or an "
            "unverified live exit fill."
        ),
    },
    {
        "pattern_type": "REPEATED_IV_DIVERGENCE",
        "title": "Implied volatility contracted across repeated episodes",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_OBSERVED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(ep, "first_divergence", "category", "IV"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show implied volatility lower at exit than at entry."
        ),
    },
    {
        "pattern_type": "REPEATED_EXIT_DIVERGENCE",
        "title": "Exit path repeatedly diverged from the plan",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_OBSERVED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(ep, "first_divergence", "category", "EXIT"),
        "lesson": (
            "Observed in %(n)s closed episode(s) show the exit diverging from the planned bracket exit."
        ),
    },
    {
        "pattern_type": "REPEATED_OPTION_PREMIUM_RESPONSE_DIVERGENCE",
        "title": "Option premium repeatedly moved against the traded side",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_OBSERVED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(
            ep, "first_divergence", "category", "OPTION_PREMIUM_RESPONSE"
        ),
        "lesson": (
            "Observed in %(n)s closed episode(s) show the option premium moving against the traded side."
        ),
    },
    # ── linkage-only families — never causal ────────────────────────────────
    {
        "pattern_type": "REPEATED_NEWS_LINKED",
        "title": "News items repeatedly inside the episode window",
        "evidence_kind": KIND_TIMESTAMP_LINKAGE,
        "causal_status": CAUSAL_NOT_ESTABLISHED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(ep, "first_divergence", "category", "NEWS"),
        "lesson": (
            "Observed in %(n)s closed episode(s) have a news item inside the episode time window. "
            "This is timestamp linkage only; no causal link to the outcome is "
            "established."
        ),
    },
    {
        "pattern_type": "REPEATED_TRAP_LINKED",
        "title": "Trap signals repeatedly inside the episode window",
        "evidence_kind": KIND_TIMESTAMP_LINKAGE,
        "causal_status": CAUSAL_NOT_ESTABLISHED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(ep, "first_divergence", "category", "TRAP"),
        "lesson": (
            "Observed in %(n)s closed episode(s) have a trap signal inside the episode time window. "
            "This is timestamp linkage only; no causal link to the outcome is "
            "established."
        ),
    },
    # ── decision-quality families (Phase 2A) ────────────────────────────────
    {
        "pattern_type": "REPEATED_BAD_DECISION",
        "title": "Execution and signal layers repeatedly agreed the direction failed",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_OBSERVED,
        "field": "decision_quality",
        "probe": lambda ep: _probe_literal(ep, None, "decision_quality", "BAD_DECISION"),
        "lesson": (
            "Observed in %(n)s closed episode(s) are classified BAD_DECISION, which requires the "
            "execution layer and the signal layer to independently agree the "
            "direction failed."
        ),
    },
    {
        "pattern_type": "REPEATED_POSSIBLE_BAD_DECISION",
        "title": "Direction failed without independent signal-layer agreement",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_POSSIBLE,
        "field": "decision_quality",
        "probe": lambda ep: _probe_literal(
            ep, None, "decision_quality", "POSSIBLE_BAD_DECISION"
        ),
        "lesson": (
            "Observed in %(n)s closed episode(s) are classified POSSIBLE_BAD_DECISION: the direction "
            "failed but the evidence does not separate a bad decision from an "
            "adverse regime."
        ),
    },
    {
        "pattern_type": "REPEATED_POSSIBLE_BAD_LUCK",
        "title": "Direction correct yet the leg lost, repeatedly",
        "evidence_kind": KIND_OBSERVED_DIVERGENCE,
        "causal_status": CAUSAL_POSSIBLE,
        "field": "decision_quality",
        "probe": lambda ep: _probe_literal(ep, None, "decision_quality", "POSSIBLE_BAD_LUCK"),
        "lesson": (
            "Observed in %(n)s closed episode(s) are classified POSSIBLE_BAD_LUCK: the direction came "
            "true while the option leg still lost."
        ),
    },
    # ── data-quality families ───────────────────────────────────────────────
    {
        "pattern_type": "REPEATED_DATA_QUALITY_DEFECT",
        "title": "Degraded or insufficient episode evidence, repeatedly",
        "evidence_kind": KIND_DATA_QUALITY,
        "causal_status": CAUSAL_NOT_ESTABLISHED,
        "field": "mfe_mae.diagnostics",
        "probe": _probe_data_gap,
        "lesson": (
            "Observed in %(n)s closed episode(s) lack genuine excursion evidence — entry premium, "
            "genuine underlying ltp, or a defined leg direction was unavailable. The "
            "gap is recorded; it is not read as a clean result."
        ),
    },
    {
        "pattern_type": "REPEATED_DATA_QUALITY_DIVERGENCE",
        "title": "Execution record data quality degraded, repeatedly",
        "evidence_kind": KIND_DATA_QUALITY,
        "causal_status": CAUSAL_OBSERVED,
        "field": "first_divergence.category",
        "probe": lambda ep: _probe_literal(ep, "first_divergence", "category", "DATA_QUALITY"),
        "lesson": (
            "Observed in %(n)s closed episode(s) carry a degraded execution record (data_quality "
            "STALE/MISSING). The divergence is observed; its cause is not."
        ),
    },
)

#: Stable emission order.  Families are declared in a deliberate reading order
#: (outcome -> excursion -> divergence -> linkage -> decision -> data quality)
#: and that order is part of the contract, so a reader can diff two bundles.
PATTERN_TYPE_ORDER = tuple(f["pattern_type"] for f in FAMILIES)
_PATTERN_BY_TYPE = {f["pattern_type"]: f for f in FAMILIES}


# ── deterministic helpers ───────────────────────────────────────────────────

def _get(episode, *path, default=None):
    node = episode
    for step in path:
        if not isinstance(node, dict):
            return default
        node = node.get(step)
        if node is None:
            return default
    return node


def _f(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _round(value, digits=4):
    number = _f(value)
    return None if number is None else round(number, digits)


def _tally(values) -> dict:
    """Counts keyed by value, emitted in sorted key order.

    Keys are always coerced to ``str``.  Booleans are raised to a distinct
    ``"ALIGNED"``/``"MISALIGNED"`` spelling rather than ``"True"``/``"False"``:
    JSON objects only have string keys, so a bare bool key would serialize as
    ``true``/``false`` and silently disagree with the in-memory dict.
    """
    out = {}
    for value in values:
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            key = "ALIGNED" if value else "MISALIGNED"
        else:
            key = str(value)
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items()))


def _episode_ref(episode) -> str:
    """The canonical MASKED episode reference.

    ``episode_id`` is ``EP-<sha256[:12]>`` — a digest, already the reference
    Phase 2A evidence and its ``_EPISODE_REF_RE`` recognise.  No user id,
    username, account id, broker id, order id, execution id, source-trade pk,
    instrument token or raw TradeSignal pk is ever read here, so none can leak
    into a pattern.
    """
    ref = episode.get("episode_id")
    return ref if isinstance(ref, str) and ref else ""


def _close_sort_key(episode, session_dates, default_session):
    """(sortable, display) close stamp for one episode.

    The episode records only ``HH:MM`` for its close, so the session date comes
    from the caller's ``session_dates`` mapping (per-episode for a cross-session
    window, or one shared date for a single session).  An episode with no
    recorded close yields ``None`` and is excluded from first/last-seen — an
    unknown timestamp must not be invented.
    """
    ref = _episode_ref(episode)
    day = (session_dates or {}).get(ref) or default_session
    hhmm = _get(episode, "identity", "t_closed", default="")
    if not day or not hhmm:
        return None
    stamp = f"{day} {hhmm}"
    return (str(day), str(hhmm), stamp)


def _is_stale(episode) -> bool:
    return int(_get(episode, "mfe_mae", "quality", "stale_observation_count", default=0) or 0) > 0


def _is_synthetic(episode) -> bool:
    return bool(_get(episode, "actual", "is_synthetic", default=False))


# ── pattern construction ────────────────────────────────────────────────────

def _pattern_id(index, pattern_type) -> str:
    """Stable, content-addressed pattern id.

    Derived from the index and the family name only — deliberately NOT from the
    episode refs — so the SAME family keeps ONE id as evidence accumulates.  A
    pattern that appeared in June and reappears in September is recognisably the
    same pattern, which is the entire point of tracking recurrence.
    """
    import hashlib

    digest = hashlib.sha256(f"{index or ''}|{pattern_type}".encode("utf-8")).hexdigest()[:12]
    return f"PAT-{digest}"


def _evidence_quality(supporting, stale_count, synthetic_count, unknown_eval) -> str:
    """Deterministic, explainable evidence-quality label for a pattern.

    Ordering matters and is not cosmetic: a pattern with no supporting episode
    but some UNKNOWN evaluations is INSUFFICIENT, not NO_EVIDENCE.  Collapsing
    those two would report "we have no observations" for a family that actually
    had episodes it could not read, which understates the known evidence gap.
    """
    if not supporting:
        return "INSUFFICIENT" if unknown_eval else "NO_EVIDENCE"
    if stale_count:
        return "DEGRADED_STALE_EVIDENCE"
    if synthetic_count:
        return "DEGRADED_SYNTHETIC_EVIDENCE"
    # Real support, but half or more of the population was unreadable.
    if unknown_eval and len(unknown_eval) >= len(supporting):
        return "INSUFFICIENT"
    return "COMPLETE"


def _mfe_mae_summary(supporting) -> dict:
    """Directional arithmetic over the supporting episodes.

    Means only — no threshold is applied and no verdict is derived.  A missing
    value is excluded from the mean rather than coerced to zero.
    """
    und_mfe, und_mae, opt_move = [], [], []
    und_positive = und_zero = und_negative = 0
    for ep in supporting:
        mfe = _f(_get(ep, "mfe_mae", "underlying", "mfe_absolute"))
        mae = _f(_get(ep, "mfe_mae", "underlying", "mae_absolute"))
        move = _f(_get(ep, "actual", "option_move_pct"))
        if mfe is not None:
            und_mfe.append(mfe)
            if mfe > 0:
                und_positive += 1
            elif mfe < 0:
                und_negative += 1
            else:
                und_zero += 1
        if mae is not None:
            und_mae.append(mae)
        if move is not None:
            opt_move.append(move)
    return {
        "underlying_mfe_positive": und_positive,
        "underlying_mfe_zero": und_zero,
        "underlying_mfe_negative": und_negative,
        "underlying_mfe_mean": _round(sum(und_mfe) / len(und_mfe)) if und_mfe else None,
        "underlying_mae_mean": _round(sum(und_mae) / len(und_mae)) if und_mae else None,
        "option_move_pct_mean": _round(sum(opt_move) / len(opt_move)) if opt_move else None,
        "measured_episodes": len(und_mfe),
    }


def _build_pattern(family, supporting, not_supporting, unknown_eval, index,
                   session_dates, default_session, population) -> dict:
    pattern_type = family["pattern_type"]
    episode_count = len(supporting)

    closes = [c for c in (_close_sort_key(ep, session_dates, default_session) for ep in supporting)
              if c]
    first_seen = min(closes)[2] if closes else None
    last_seen = max(closes)[2] if closes else None

    stale_count = sum(1 for ep in supporting if _is_stale(ep))
    synthetic_count = sum(1 for ep in supporting if _is_synthetic(ep))

    # Sorted by close stamp then ref, so a capped ref list is a stable prefix of
    # the chronological order rather than database order.
    ordered = sorted(
        supporting,
        key=lambda ep: ((_close_sort_key(ep, session_dates, default_session) or ("", "", "")),
                        _episode_ref(ep)),
    )
    refs = [_episode_ref(ep) for ep in ordered if _episode_ref(ep)]
    shown = refs[:MAX_SUPPORTING_REFS]
    truncated = episode_count > len(shown)

    outcomes = _tally(_get(ep, "actual", "outcome", default=UNKNOWN) for ep in supporting)
    # ``direction_correct`` is tri-state: True / False / None (undeterminable).
    # None is reported as UNKNOWN so an undeterminable direction is never
    # counted as agreement or as disagreement.
    directions = _tally(
        (v if isinstance(v, bool) else UNKNOWN)
        for v in (_get(ep, "actual", "direction_aligned") for ep in supporting)
    )
    divergence_dist = _tally(
        _get(ep, "first_divergence", "category", default=UNKNOWN) for ep in supporting
    )
    decision_dist = _tally(ep.get("decision_quality") or UNKNOWN for ep in supporting)

    # Excursion codes are counted once per episode per code, so one episode
    # carrying three diagnostics contributes 1 to each and cannot inflate a
    # count.  Same rule the Phase 2B recurrence rollup uses.
    diagnostic_dist = {}
    for ep in supporting:
        seen = set()
        for diagnostic in _get(ep, "mfe_mae", "diagnostics", default=()) or ():
            code = diagnostic.get("code") if isinstance(diagnostic, dict) else None
            if code and code not in seen:
                seen.add(code)
                diagnostic_dist[code] = diagnostic_dist.get(code, 0) + 1

    evaluable = episode_count + len(not_supporting)
    quality = _evidence_quality(supporting, stale_count, synthetic_count, unknown_eval)
    lesson = family["lesson"] % {"n": episode_count}

    return {
        "pattern_id": _pattern_id(index, pattern_type),
        "pattern_type": pattern_type,
        "title": family["title"],
        "index": index or "",
        # Population bookkeeping: the counts describe the FULL episode
        # population; the ref list is a capped display sample.  They are
        # reported separately so a capped list can never read as complete.
        "episode_population": population,
        "evaluable_episode_count": evaluable,
        "episode_count": episode_count,
        "not_supporting_count": len(not_supporting),
        "unknown_count": len(unknown_eval),
        "loss_count": outcomes.get(OUTCOME_LOSS, 0),
        "direction_win_loss_count": outcomes.get(OUTCOME_DIRECTION_WIN_LOSS, 0),
        "win_count": outcomes.get(OUTCOME_WIN, 0),
        "unknown_outcome_count": outcomes.get(OUTCOME_UNKNOWN, 0),
        "outcome_distribution": outcomes,
        "direction_alignment_distribution": directions,
        "first_divergence_distribution": divergence_dist,
        "decision_quality_distribution": decision_dist,
        "mfe_mae_distribution": dict(sorted(diagnostic_dist.items())),
        "mfe_mae_summary": _mfe_mae_summary(supporting),
        "supporting_episode_refs": shown,
        "supporting_episode_refs_shown": len(shown),
        "supporting_episode_refs_truncated": truncated,
        "first_seen": first_seen,
        "last_seen": last_seen,
        "unknown_close_time_count": episode_count - len(closes),
        "recurring": episode_count >= RECURRENCE_MIN_EPISODES,
        "evidence_kind": family["evidence_kind"],
        "evidence_quality": quality,
        "evidence_strength": (
            "MULTIPLE_EPISODES" if episode_count >= RECURRENCE_MIN_EPISODES
            else "SINGLE_EPISODE" if episode_count == 1
            else "NO_EVIDENCE"
        ),
        "evidence_strength_basis": (
            f"{episode_count} supporting episode(s) of {evaluable} evaluable "
            f"({len(unknown_eval)} not evaluable) across a population of {population}."
        ),
        "confidence": None,
        "confidence_basis": NO_CONFIDENCE_BASIS,
        "causal_status": family["causal_status"],
        "causality": "not_established",
        "source_field": family["field"],
        "synthetic_flag": synthetic_count > 0,
        "synthetic_episode_count": synthetic_count,
        "stale_flag": stale_count > 0,
        "stale_episode_count": stale_count,
        # ``%(n)s`` is substituted from the real supporting count, so a
        # single-episode pattern never claims recurrence it does not have.
        "lesson": lesson,
        "lesson_scope": "observed_evidence_only",
        "lesson_observed_window": {
            "first_seen": first_seen,
            "last_seen": last_seen,
        },
        "proposed_parameter_change": None,
        "proposed_action": {
            "action_type": "RESEARCH",
            "title": f"Research {pattern_type} across closed episodes",
            "hypothesis": lesson,
        },
        "authority": "evidence_only",
    }


# ── public API ──────────────────────────────────────────────────────────────

def extract_failure_patterns(episodes, index: str = "", session_dates=None,
                             default_session: str = "") -> dict:
    """Deterministic failure patterns over an already-built episode population.

    Pure and query-free: ``episodes`` are the JSON-safe dicts Phase 2A/2B
    produced.  Nothing is queried, nothing is written, and no input dict is
    mutated — grouping and every statistic are computed in memory.

    ``session_dates`` maps ``episode_id`` -> ``"YYYY-MM-DD"`` and is what lets a
    cross-session window produce a correct ``first_seen``/``last_seen``;
    ``default_session`` covers the single-session case.

    Every declared family is reported, including the ones with no supporting
    episode.  A family with no evidence is emitted as ``recurring: false`` with
    ``episode_count: 0`` and ``evidence_quality: NO_EVIDENCE`` rather than
    omitted, so "we looked and found nothing" is distinguishable from "we never
    looked".
    """
    population = list(episodes or [])

    per_family = {}
    for family in FAMILIES:
        supporting, not_supporting, unknown_eval = [], [], []
        for episode in population:
            try:
                verdict = family["probe"](episode)
            except Exception:  # noqa: BLE001 — a bad episode must not hide the rest
                verdict = None
            if verdict is MATCH:
                supporting.append(episode)
            elif verdict is None:
                unknown_eval.append(episode)
            else:
                not_supporting.append(episode)
        per_family[family["pattern_type"]] = (supporting, not_supporting, unknown_eval)

    patterns = []
    for family in FAMILIES:
        supporting, not_supporting, unknown_eval = per_family[family["pattern_type"]]
        patterns.append(
            _build_pattern(
                family, supporting, not_supporting, unknown_eval, index,
                session_dates, default_session, len(population),
            )
        )

    supported = [p for p in patterns if p["episode_count"]]
    recurring = [p for p in supported if p["recurring"]]
    degraded = [p for p in supported if p["evidence_quality"].startswith("DEGRADED")]

    return {
        "index": index or "",
        "counts": {
            "episode_population": len(population),
            "families_evaluated": len(FAMILIES),
            "families_with_support": len(supported),
            "families_recurring": len(recurring),
            "families_degraded_evidence": len(degraded),
            "families_without_evidence": len(patterns) - len(supported),
        },
        "recurring_pattern_types": [p["pattern_type"] for p in recurring],
        "patterns": patterns,
        "population_complete": True,
        "patterns_truncated": False,
        "display_cap": MAX_SUPPORTING_REFS,
        "temporal_boundary": TEMPORAL_BOUNDARY,
        "causality": "not_established",
        "authority": "evidence_only",
        "proposed_parameter_change": None,
    }


def build_pattern_bundle(session_date, index: str, episodes=None,
                         classifications=None) -> dict:
    """Session-scoped pattern bundle.

    When ``episodes`` is supplied the call is pure and costs ZERO queries — the
    normal path, because ``cai.episode.build_episode_bundle`` has already built
    and capped that population.  When it is not, the episodes are built here,
    which costs exactly one ``build_episode_bundle`` call: the same per-session
    ledger/state/news/trap reads the existing audit already performs, and no
    additional per-episode query.  Patterns are computed over the FULL
    population BEFORE the detail cap, so a capped episode list can never
    undercount a pattern.
    """
    supplied = episodes is not None
    built = None
    if episodes is None:
        from cai import episode as episode_module

        built = episode_module.build_episode_bundle(
            session_date, index, classifications=classifications
        )
        episodes = built.get("full_episode_population")
        if episodes is None:
            episodes = built.get("episodes") or []
    else:
        episodes = list(episodes)

    day = str(session_date) if session_date else ""
    # ``build_episode_bundle`` already extracted patterns over this same
    # population, so reuse them rather than recompute.  It is the identical
    # call and the identical input, so there is nothing to gain and a second
    # pass to drift out of sync.
    if built is not None and isinstance(built.get("failure_patterns"), dict):
        result = built["failure_patterns"]
    else:
        result = extract_failure_patterns(episodes, index=index, default_session=day)
    result["session_date"] = day
    result["episode_source"] = "caller_supplied" if supplied else "built_here"
    return result


# ── cross-session (historical) wiring ───────────────────────────────────────

#: Scope stamped on every cross-session result so it is never mistaken for a
#: single-session, episode-level reading.
HISTORICAL_SCOPE = "HISTORICAL_POST_SESSION"

#: Window convention: a session is the IST calendar day of ``timestamp_closed``
#: (the same rule ``cai.evidence.load_session_trade_memories`` uses), and the
#: window is inclusive at both ends.
HISTORICAL_WINDOW_CONVENTION = (
    "Sessions are IST calendar days of TradeMemory.timestamp_closed; the window "
    "is [end_date - (days - 1), end_date] inclusive; only closed rows are read."
)

HISTORICAL_TEMPORAL_BOUNDARY = (
    "Historical recurrence over closed sessions. Each episode is built by the "
    "per-session Phase 2A/2B builder from that session's rows only, exactly as a "
    "single-session audit builds it, so a later session cannot alter an earlier "
    "episode's MFE/MAE, first divergence, decision quality or root-cause "
    "evidence. Only the aggregate counts span sessions."
)

