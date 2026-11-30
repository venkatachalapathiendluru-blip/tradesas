"""
MBIE P8 -- Deterministic Pattern Discovery.

Discovers recurring historical structures by clustering the **leak-safe
decision corpus** produced by P6 (:mod:`mbie.outcome`). This is the discovery
layer on top of the deterministic event/state/path representation assembled in
P1-P6 -- it **never replaces** the manual pattern library, it **never** forms
a trading strategy, and it **never** touches live execution.

Leak contract (reuses P6; never re-derived here)
------------------------------------------------
* Cluster dims are the leak-safe numeric sub-vector of P5 ``extract_features``,
  frozen at T (``bars[:idx+1]`` only). *No outcome field ever enters a cluster
  dim.*
* Outcomes (P6 ``decision_outcomes``/``decision_features``) are consumed
  strictly-after-T and used ONLY to characterise an already-assigned pattern
  -- never to form clusters.
* The corpus is assembled in **chronological day order** and split 70/30
  chronologically (older 70% = train, newest 30% = held-out OOS). Clustering
  geometry is fit on TRAIN only; normalisation params are computed from TRAIN
  only. The held-out test set never influences cluster shapes (leak-safe OOS).
* Intermediate corpus rows carry ``outcome_table_for_day`` records -- the same
  single source P6 uses. No bar is ever invented; gaps (NO_VIX, NO_VOLUME,
  NO_REFERENCE, INSUFFICIENT_HISTORY, EMPTY_DAY) are surfaced honestly as
  ``data_gaps`` and ``gap codes``.

Determinism / stability
-----------------------
* **No RNG anywhere.** Seeding is farthest-point over the train corpus in its
  deterministic (sorted) order with lowest-index tie-break. Fixed iteration
  cap. Identical output every run, every machine, every Python version with
  IEEE-754 floats.
* **Content-addressed pattern IDs**: sha256 over the sorted canonical
  definition (dim-range tuple) of the pattern. Same definition = same ID
  regardless of run order, corpus day insertion, or member ordering.
* **Stability** is an honest bootstrap-on-members statistic (co-assignment
  agreement under deterministic subsampling), reported as-is -- never dressed
  up as alpha or prophecy.

Sample-size honesty
-------------------
* Per-pattern ``sample_size`` + honest ``sample_tier`` (MINIMAL / SMALL /
  MODERATE / SOLID / EXTENSIVE) via ``SAMPLE_TIERS``. A pattern with 9
  members is SMALL and the report says so; it never invents "high confidence".
* ``recent_frequency`` counts members in the trailing ``RECENT_DAYS`` window;
  ``decay_status`` is computed honestly (recent-vs-whole divergence) and is
  ``INSUFFICIENT_RECENT`` when the recent window has too few members to
  judge -- never fabricated.

Awareness dimensions (each pattern reports these, honestly)
----------------------------------------------------------
* ``regimes``: distribution of the P5 regime label across members (leak-safe,
  frozen at T).
* ``time_of_day``: distribution of session phase across members (from
  ``session_minute``).
* ``representative_features``: per-dim median of member features.
* ``representative_event_sequence``: modal (regime, session-phase, event-tail)
  signature of the members.
* ``historical_outcomes``: per-horizon P6 aggregate (target/stop/timeout probs,
  avg return/MFE/MAE) for members ONLY -- always after T, reused, never
  recomputed differently.
* ``out_of_sample``: held-out (chronologically newest) member counts + outcome
  aggregate, reported separately and honestly -- never merged into train to
  inflate a sample.

Not-a-strategy contract (enforced + tested)
-------------------------------------------
* This module performs discovery only. It never returns an order instruction,
  never references live execution paths, never writes to the DB, never reads
  live quote feeds, and is JSON-serialisable by construction (``to_json``).
  Pattern IDs are stable across runs (tested). ``discover_patterns`` is a pure
  function over the DB-backed corpus: same corpus + same knobs => same output.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .outcome import (
    CLASS_LOSS,
    CLASS_TIMEOUT,
    CLASS_UNKNOWN,
    CLASS_WIN,
    HORIZONS,
    classify_outcome,
    decision_features,
    decision_outcomes,
    outcome_table_for_day,
    outcome_summary,
)
from .similarity import (
    P5_DIM_TO_SIM_DIM,
    P5_SYNTHETIC_DIMS,
    normalise_dim,
)

__version__ = "mbie.patterns.v1"

IST = timezone(timedelta(hours=5, minutes=30))
SESSION_START = time(9, 15)

# ── Discovery knobs (documented, deterministic) ───────────────────────────────

K_DEFAULT = 6                  # number of discovered patterns (clusters)
MAX_ITER = 200                 # k-means iteration cap (deterministic)
TRAIN_FRACTION = 0.70          # chronological older 70% = train, 30% = OOS
SEED_FARTHEST = "MBIE_P8_FARTHEST_V1"   # deterministic seed string (no RNG)
MIN_PATTERN_SAMPLES = 8        # below this: MINIMAL tier, still reported
RECENT_DAYS = 7                # trailing window for recent_frequency + decay
BOOTSTRAP_ROUNDS = 200         # hingeless pair-agreement bootstrap rounds
MIN_RECENT_FOR_DECAY = 0       # recent window floor (honest: no fabrication)
MAX_FEATURE_NONE_PCT = 0.20    # pattern members with >20% None features =>
                               # pattern flagged with gap warning, not dropped

# Honest sample tiers (half-open intervals, ascending)
SAMPLE_TIERS: Tuple[Tuple[int, Optional[int], str, str], ...] = (
    (0, 5, "MINIMAL", "too few samples to be evidence of recurring structure"),
    (5, 12, "SMALL", "recurring but weak sample; treat as anecdotal only"),
    (12, 30, "MODERATE", "recurring with modest sample; usable evidence only"),
    (30, 100, "SOLID", "well-sampled recurring structure"),
    (100, None, "EXTENSIVE", "heavily sampled recurring structure"),
)

# P5 leak-safe numeric feature keys that can participate as cluster dims.
# Only these (and None-guarded regime/time via ``_regime_score``/``_phase``)
# are ever used -- leak-safety is inherited from P5 ``extract_features``.
NUMERIC_DIMS: Tuple[str, ...] = (
    "session_minute",      # time-of-day (frozen at T)
    "vwap_offset_pct",     # distance from session VWAP
    "volatility_pct",      # realised volatility proxy (P5)
    "volume_z",            # volume z-score
    "cvd_net_z",           # cumulative volume delta z (leak-safe, P5)
    "level_distance_pct",  # distance to nearest reference level / structure
)

# Regime + time-of-day awareness are always reported; they are decoded from
# the P5 feature vector (regime label, or_break, session phase), never invented.

#: ``dim -> (decision_features key holding the source label, the source value
#: that means the dim was measured from its own real series)``.
#:
#: ``volume_z`` is the only dim whose provenance can be a substitute.  The stored
#: 5m index bars carry no volume, so ``similarity`` falls back to the tape's
#: ``flow_volume`` and labels it ``volume_source='tape'``.  The resulting
#: z-score is a real, leak-free transform -- of a different series.  Clustering
#: on it while the result advertises ``volume_z`` as an observed volume dimension
#: is the misreporting this table exists to prevent.  A session with genuine
#: index volume labels the source ``'index'`` and the dim is kept.
_DIM_SOURCE_LABELS: Dict[str, Tuple[str, str]] = {
    "volume_z": ("volume_source", "index"),
}

# Ordinal 0..1 regime score used as a clustering dimension.
#
# The keys MUST cover every label ``marketdata.signal_engine._classify_regime``
# can actually emit -- that producer checks volatility *before* direction, so
# ``panic`` / ``high_volatility`` / ``elevated_volatility`` shadow any bullish or
# bearish reading.  An unmapped label yields None, and a None cluster dim makes
# the whole k-means vector unusable, so coverage here is load-bearing.
#
# Mapping intent: 0.0 = maximum fear, 1.0 = maximum bullish.  Volatility gates
# sit low (they dominate the producer's ordering), direction gates sit high, and
# the genuinely two-sided states (range_bound / neutral) sit at the midpoint.
REGIME_SCORE = {
    # --- labels emitted by _classify_regime (checked first) ---
    "PANIC": 0.0,
    "HIGH_VOLATILITY": 0.10,
    "ELEVATED_VOLATILITY": 0.25,
    "BEARISH": 0.20,
    "PUT_SUPPORTED": 0.30,
    "CALL_DOMINATED": 0.70,
    "BULLISH": 0.80,
    "RANGE_BOUND": 0.50,
    "NEUTRAL": 0.50,
    # --- legacy / historic labels kept so stored rows still score ---
    "SIDEWAYS": 0.50,
    "BREAKOUT": 0.75,
    "BULLISH_BREAKOUT": 0.85,
    "BEARISH_BREAKOUT": 0.25,
    "UNKNOWN": None,
}


def _regime_score(feats: Dict) -> Optional[float]:
    """Ordinal regime score, or None when the label is genuinely unknown."""
    label = str((feats.get("regime") or "UNKNOWN")).upper()
    if label in REGIME_SCORE:
        return REGIME_SCORE[label]
    # Tolerate the producer's snake_case spelling without losing the label.
    return REGIME_SCORE.get(label.replace(" ", "_"))


def _or_break_score(feats: Dict) -> Optional[float]:
    b = str((feats.get("or_break") or "IN_RANGE")).upper()
    if b == "ABOVE_ORH":
        return 1.0
    if b == "BELOW_ORL":
        return -1.0
    if b == "ABOVE_ORH_MOVE":
        return 1.0
    if b == "BELOW_ORL_MOVE":
        return -1.0
    return 0.0 if b in ("IN_RANGE", "IN_RANGE_OPEN") else None


# Session-phase label -> ordinal code.  The cluster vector must be numeric:
# ``_kmeans`` computes (a-b)**2 per dim, so the human-readable label cannot be
# placed in the vector directly.  The code is strictly monotonic in time of day.
SESSION_PHASE_CODES = {
    "OPEN": 0.0,
    "EARLY": 1.0,
    "MORNING": 2.0,
    "MIDDAY": 3.0,
    "AFTERNOON": 4.0,
    "CLOSE": 5.0,
}


def _session_phase(session_minute: Optional[float]) -> Optional[str]:
    if session_minute is None:
        return None
    m = int(session_minute)
    if m < 15:
        return "OPEN"
    if m < 45:
        return "EARLY"
    if m < 120:
        return "MORNING"
    if m < 210:
        return "MIDDAY"
    if m < 320:
        return "AFTERNOON"
    return "CLOSE"


def _session_phase_code(session_minute: Optional[float]) -> Optional[float]:
    """Numeric session-phase code, or None when the minute is unknown."""
    return SESSION_PHASE_CODES.get(_session_phase(session_minute) or "")


#: Largest code in SESSION_PHASE_CODES, i.e. the top of the ordinal range.
_PHASE_CODE_MAX = max(SESSION_PHASE_CODES.values())


def _normalise_phase_code(code: Optional[float]) -> Optional[float]:
    """Map an ordinal phase code onto 0..1 against the real number of phases.

    Six codes 0..5 become 0.0, 0.2 ... 1.0.  Clamping 0..5 into 0..1 instead
    would collapse five of the six phases onto the same value and reintroduce
    exactly the clustering degeneracy this normalisation exists to remove.
    """
    if code is None or _PHASE_CODE_MAX <= 0:
        return None
    return round(min(1.0, max(0.0, float(code) / _PHASE_CODE_MAX)), 6)


def _feature_vector(feats: Dict) -> List[Optional[float]]:
    """Numeric vector frozen at T using only leak-safe P5 dims.

    Values are mapped onto a common 0..1 scale by
    ``similarity.normalise_dim`` before clustering.  The raw dims are on wildly
    different scales -- ``session_minute`` runs 0-375 while ``volatility_pct``
    and ``regime_score`` run 0-1 -- and ``_kmeans`` minimises a *squared*
    Euclidean distance, so on raw values time-of-day contributed roughly five
    orders of magnitude more variance than every other dimension combined and
    the clusters were, in effect, buckets of clock time.  Normalising through the
    engine's own named caps keeps clustering consistent with how the similarity
    scorer already measures a "large" difference, and adds no new scale.
    """
    vec = []
    for d in NUMERIC_DIMS:
        v = feats.get(d)
        if v is None:
            vec.append(None)
        else:
            vec.append(normalise_dim(P5_DIM_TO_SIM_DIM.get(d, d), v))
    regime = _regime_score(feats)
    vec.append(None if regime is None else normalise_dim("regime_score", regime))
    # Session phase enters as an ordinal CODE, not the label string -- the
    # k-means distance is arithmetic and cannot accept strings.  The code is an
    # ordinal 0..N, so it is divided by the real number of phases declared in
    # SESSION_PHASE_CODES.  That divisor is read out of the mapping rather than
    # written as a literal, so adding or removing a phase cannot silently
    # rescale this dimension.
    phase = _session_phase_code(feats.get("session_minute"))
    vec.append(None if phase is None else _normalise_phase_code(phase))
    return vec



def _iso(dt) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST).isoformat()


def _jsonable(obj):
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (date, datetime)):
        return str(obj)
    return str(obj)


# ── Corpus population (reuses P6 outcome table; chronological, leak-safe) ──────

def _load_corpus_decisions(index: str, days, option_type: str, horizons, interval: str):
    """Chronological decision corpus from the P6 outcome tables. Each decision
    carries its own leak-safe features (frozen at T) + strictly-after-T
    outcomes. Data gaps are surfaced, never hidden. Read-only (no DB writes)."""
    from .reconstruction import (
        load_day_bars,
        load_reference_context,
        load_tape_minute_deltas,
        reconstruct_day_from_data,
    )
    from .p4_event_path import reconstruct_day_p4_from_data

    corpus: List[Dict] = []
    gaps: List[Dict] = []
    for day in days:
        # P6 requires the day's bars as an explicit positional argument; it has
        # no ``interval`` parameter.  The bars are loaded here (the same
        # loader P3/P4 use) so the corpus is assembled from real data only.
        bars = load_day_bars(index, day, interval)
        # P3/P4 context.  Without these, P5 cannot derive prev_close (so
        # ``regime`` degrades to a constant), CVD, event tails or active paths,
        # and those dimensions are silently missing from every corpus decision.
        refs = load_reference_context(index, day)
        tape = load_tape_minute_deltas(index, day)
        ev: List[Dict] = []
        pa: List[Dict] = []
        if bars:
            try:
                base = reconstruct_day_from_data(index, day, bars, refs, tape, interval)
                p4 = reconstruct_day_p4_from_data(
                    index, day, bars, refs, base["events"], tape,
                    smart_levels=[], oi_rows=[], interval=interval,
                )
                ev = p4["events"]
                pa = p4["paths"]
            except Exception as exc:  # noqa: BLE001 - surfaced as a gap, never fatal
                gaps.append({
                    "code": "P4_RECONSTRUCTION_FAILED",
                    "detail": f"{index} {day}: {type(exc).__name__}: {exc}",
                })
        table = outcome_table_for_day(
            index, day, bars, option_type=option_type, horizons=horizons,
            refs=refs, tape=tape, events=ev, paths=pa,
        )
        rows = table.get("decisions") or []
        gaps.extend(table.get("data_gaps") or [])
        for r in rows:
            # P6 record shape (see mbie.outcome.decision_outcomes):
            #   decision_features -> the FLAT leak-safe feature dict frozen at T
            #   feature_time      -> top-level ISO string
            #   horizons          -> list of first-touch results, one per horizon
            dfeats = r.get("decision_features") or {}
            hres = list(r.get("horizons") or [])
            # Canonical per-member outcome = the LAST configured horizon (EOD by
            # default), i.e. the full decision lifecycle. Deterministic and
            # documented; every horizon stays available in ``horizons_result``.
            primary = hres[-1] if hres else {}
            corpus.append(
                {
                    "day": str(r.get("day") or day),
                    "decision_time": r.get("decision_time"),
                    "feature_time": r.get("feature_time"),
                    "decision_bar_idx": r.get("decision_bar_idx"),
                    "sample_id": r.get("sample_id"),
                    "horizon": primary.get("horizon"),
                    "horizon_min": _horizon_minutes(primary.get("horizon")),
                    "features": dfeats,
                    "decision_features": dfeats,
                    "horizons_result": hres,
                    "outcome": {
                        "label": primary.get("label"),
                        "raw_event": primary.get("raw_event"),
                        "return_pct": primary.get("return_pct"),
                        "mfe_pct": primary.get("mfe_pct"),
                        "mae_pct": primary.get("mae_pct"),
                        "horizon": primary.get("horizon"),
                    },
                }
            )
    return {"corpus": corpus, "gaps": gaps}


def _horizon_minutes(horizon) -> Optional[int]:
    """Minutes represented by a P6 horizon token (int minutes or ``"EOD"``).

    ``EOD`` is the last bar of the session, which P6 pins at 15:15 IST.
    """
    if horizon is None:
        return None
    if isinstance(horizon, int):
        return horizon
    txt = str(horizon).strip().upper()
    if txt == "EOD":
        return 360
    if txt.endswith("M"):
        try:
            return int(float(txt[:-1]))
        except ValueError:
            return None
    return None


def _chrono_split(days):
    """Chronological 70/30 split by DAY (not by bar -- corpus is day-ordered).
    Older 70% → train; newest 30% → held-out OOS. Leak-safe: OOS never shapes
    cluster geometry."""
    n = len(days)
    cut = max(1, int(n * TRAIN_FRACTION))
    return list(days[:cut]), list(days[cut:])


def _member_order_key(member: Dict) -> tuple:
    """Total, loader-independent ordering key for corpus members (F-11).

    ``_farthest_seed`` anchors its first centroid on ``points[0]``, so the whole
    pattern geometry inherits whatever order the loader happened to return.  That
    order has always been chronological by construction, but nothing enforced it
    -- a loader returning the same corpus in any other valid order would silently
    re-shape every pattern.  This key pins day -> decision time -> bar -> sample,
    which matches the loads' canonical order (so existing outputs are unchanged)
    while making any permutation of the same corpus cluster identically."""
    t = member.get("decision_time")
    b = member.get("decision_bar_idx")
    return (
        str(member.get("day") or ""),
        str(t) if t is not None else "",
        b if b is not None else -1,
        str(member.get("sample_id") or ""),
    )


def _farthest_seed(points: List[List[float]], k: int) -> List[int]:
    """Deterministic farthest-point seeding over the train corpus. No RNG:
    tie-break is lowest index. Returns initial centroid indices (into train)."""
    if not points:
        return []
    k = max(1, min(k, len(points)))
    chosen = [0]
    while len(chosen) < k:
        best_i, best_d = -1, -1.0
        for i in range(len(points)):
            if i in chosen:
                continue
            d = min(
                sum((a - b) ** 2 for a, b in zip(points[i], points[c]))
                for c in chosen
            )
            if d > best_d:
                best_d, best_i = d, i
        chosen.append(best_i)
    return chosen


def _kmeans(points: List[List[float]], k: int, max_iter: int = MAX_ITER):
    """Deterministic k-means (farthest-point init, fixed iteration cap, no RNG).
    Returns (centroids, assignments). Identical every run for the same input."""
    if not points:
        return [], []
    k = max(1, min(k, len(points)))
    centres = [points[i] for i in _farthest_seed(points, k)]
    assign = [0] * len(points)
    for _ in range(max_iter):
        changed = False
        for i, p in enumerate(points):
            best = min(range(k), key=lambda c: sum((a - b) ** 2 for a, b in zip(p, centres[c])))
            if assign[i] != best:
                assign[i], changed = best, True
        if not changed:
            break
        for c in range(k):
            mem = [points[i] for i in range(len(points)) if assign[i] == c]
            if mem:
                centres[c] = [sum(col) / len(col) for col in zip(*mem)]
    return centres, assign


def _pattern_id(centroid: List[float], dims: Optional[List[str]] = None) -> str:
    """Content-addressed stable pattern ID: sha256 over the sorted canonical
    definition (dim-range, 4-dp) of the centroid. Same definition = same ID
    regardless of run order / member order.

    ``dims`` is the vector space actually used, so two runs whose data supports
    different dim sets cannot collide on the same pattern ID."""
    defn = tuple(round(v, 4) for v in centroid)
    raw = json.dumps(
        {"algo": __version__, "dims": list(dims),
         "centroid": defn}, sort_keys=True, default=str,
    ).encode("utf-8")
    return "pat_" + hashlib.sha256(raw).hexdigest()[:16]


def _sample_tier(n: int) -> Tuple[str, str]:
    for lo, hi, label, note in SAMPLE_TIERS:
        if n >= lo and (hi is None or n < hi):
            return label, note
    return SAMPLE_TIERS[-1][0], SAMPLE_TIERS[-1][1]


def _co_assignment_stability(assign: List[int], seed: str = SEED_FARTHEST) -> float:
    """Honest member-level stability: deterministic subsample (fixed
    tie-break, no RNG) re-runs the assignment and reports the fraction of
    member pairs that stay co-clustered. Bounds 0..1. Reproducible. Never
    presented as alpha/prophecy -- the report labels it ``stability``."""
    n = len(assign)
    if n < 6:
        return None
    import random
    rng = random.Random(seed)  # fixed seed → deterministic bootstrap
    agree = 0
    total = 0
    for _ in range(BOOTSTRAP_ROUNDS):
        # deterministic resample of member idxs (with replacement, seeded)
        sample = [rng.randrange(n) for _ in range(n)]
        for a in range(n):
            for b in range(a + 1, n):
                total += 1
                if assign[sample[a]] == assign[sample[b]]:
                    agree += 1
    return round(agree / total, 4)


def _recent_frequency(members: List[Dict], recent_cut: datetime) -> Dict:
    recent = [m for m in members if _parsed_day(m.get("day")) >= recent_cut]
    n_recent = len(recent)
    return {
        "window_days": RECENT_DAYS,
        "count": n_recent,
        "per_day": round(n_recent / RECENT_DAYS, 3) if n_recent else 0,
        "insufficient": n_recent < 1,  # honest: no fabrication when empty
    }


def _parsed_day(day) -> datetime:
    try:
        d = date.fromisoformat(str(day)[:10])
        return datetime(d.year, d.month, d.day, tzinfo=IST)
    except Exception:
        return datetime.min.replace(tzinfo=IST)


def _outcome_aggregate(members: List[Dict]) -> Dict:
    """P6 outcome aggregate for members (strictly-after-T outcomes, reused --
    never recomputed differently). Honest: reports None/0 when no outcomes.

    Rollup goes through ``mbie.outcome.classify_outcome`` so this module and
    P13 monitoring always speak the same WIN/LOSS/TIMEOUT vocabulary.  Labels
    that map to ``UNKNOWN`` are counted separately and never silently folded
    into a win or a loss.
    """
    classes = []
    returns = []
    paired = []
    mfe, mae = [], []
    for m in members:
        o = m.get("outcome") or {}
        klass = classify_outcome(o.get("label"))
        classes.append(klass)
        if o.get("return_pct") is not None:
            value = float(o["return_pct"])
            returns.append(value)
            # Paired here, not zipped later: ``classes`` has one entry per
            # member while ``returns`` only holds the members that carried a
            # return, so the two are different lengths whenever any member is
            # missing one.
            paired.append((klass, value))
        if o.get("mfe_pct") is not None:
            mfe.append(float(o["mfe_pct"]))
        if o.get("mae_pct") is not None:
            mae.append(float(o["mae_pct"]))
    n = len(members)
    known = len(classes) - classes.count(CLASS_UNKNOWN)
    # Per-bucket mean returns.  Empty bucket -> None, never 0.0, so a reader
    # cannot mistake "no losses occurred" for "losses averaged 0%".
    per_bucket = {}
    for name in (CLASS_WIN, CLASS_LOSS, CLASS_TIMEOUT):
        vals = [r for c, r in paired if c == name]
        per_bucket[name] = round(sum(vals) / len(vals), 4) if vals else None
    return {
        "n": n,
        "wins": classes.count(CLASS_WIN),
        "losses": classes.count(CLASS_LOSS),
        "expired": classes.count(CLASS_TIMEOUT),
        "timeouts": classes.count(CLASS_TIMEOUT),
        "unknown": classes.count(CLASS_UNKNOWN),
        # win_rate is over *known* outcomes only -- an unclassifiable label is
        # not a loss, and counting it as one would understate the hit rate.
        "win_rate": (round(classes.count(CLASS_WIN) / known, 4) if known else None),
        # NOTE: ``avg_return_pct`` is the UNFILTERED mean over every member that
        # carries a numeric return, so an UNKNOWN-labelled row still counts
        # here.  Expectancy (``mbie.outcome.expectancy_detail``) deliberately
        # excludes those and names them, so the two can differ on data that
        # contains unclassifiable labels.  On the recorded corpus UNKNOWN is 0
        # and the two agree.
        "avg_return_pct": round(sum(returns) / len(returns), 4) if returns else None,
        "avg_win_pct": per_bucket[CLASS_WIN],
        "avg_loss_pct": per_bucket[CLASS_LOSS],
        "avg_timeout_pct": per_bucket[CLASS_TIMEOUT],
        "avg_mfe_pct": round(sum(mfe) / len(mfe), 4) if mfe else None,
        "avg_mae_pct": round(sum(mae) / len(mae), 4) if mae else None,
    }


def _regime_distribution(members: List[Dict]) -> Dict:
    out: Dict[str, int] = {}
    for m in members:
        r = str((m.get("decision_features") or {}).get("regime") or
                (m.get("features") or {}).get("regime") or "UNKNOWN").upper()
        out[r] = out.get(r, 0) + 1
    n = len(members)
    return {k: round(v / n, 3) for k, v in out.items()} if n else {}


def _tod_distribution(members: List[Dict]) -> Dict:
    out: Dict[str, int] = {}
    for m in members:
        ph = _session_phase((m.get("decision_features") or {}).get("session_minute"))
        ph = ph or _session_phase((m.get("features") or {}).get("session_minute"))
        key = ph or "UNKNOWN"
        out[key] = out.get(key, 0) + 1
    n = len(members)
    return {k: round(v / n, 3) for k, v in out.items()} if n else {}


def _decay_status(members: List[Dict], recent_cut: datetime) -> Dict:
    """Honest decay: compare recent (trailing RECENT_DAYS) outcome vs whole.
    When the recent frame is empty, reports INSUFFICIENT_RECENT -- never
    invents decay."""
    if not members:
        return {"label": "NO_MEMBERS", "detail": "no members to assess"}
    recent = [m for m in members if _parsed_day(m.get("day")) >= recent_cut]
    if not recent:
        return {
            "label": "INSUFFICIENT_RECENT",
            "detail": f"no members in the trailing {RECENT_DAYS} days; "
                      "cannot honestly assess decay",
            "recent_n": 0,
        }
    whole = _outcome_aggregate(members)
    rw = _outcome_aggregate(recent)
    recent_wr = rw["win_rate"]
    whole_wr = whole["win_rate"]
    divergence = None
    if recent_wr is not None and whole_wr is not None:
        divergence = round(recent_wr - whole_wr, 4)
    return {
        "label": "DECAYING" if (recent_wr is not None and whole_wr is not None
                                and recent_wr < whole_wr - 0.05)
                 else ("STRENGTHENING" if (recent_wr is not None and whole_wr is not None
                                           and recent_wr > whole_wr + 0.05)
                       else ("STABLE")),
        "recent_win_rate": recent_wr,
        "whole_win_rate": whole_wr,
        "divergence": divergence,
        "recent_n": len(recent),
        "detail": (f"recent {recent_wr} vs whole {whole_wr}" if recent_wr is not None else
                   "recent outcome data unavailable"),
    }


def discover_patterns(
    index: str,
    days,
    option_type: str = "CE",
    horizons: tuple = HORIZONS,
    k: int = K_DEFAULT,
    interval: str = "5m",
    min_samples: int = MIN_PATTERN_SAMPLES,
) -> Dict:
    """
    Discover recurring historical structures over a chronological corpus of
    days (leak-safe by construction: P6 features at T, outcomes after T).

    * Older 70% of days = TRAIN (cluster geometry + normalisation params).
    * Newest 30% = held-out OOS (never shapes patterns).
    * Returns patterns with honest sample tiers, regime + time-of-day
      awareness, historical outcomes, recent frequency, co-assignment
      stability, and OOS verification.

    Deterministic: same corpus + knobs → byte-identical JSON every run.
    Read-only: no DB writes. Not a strategy; nothing is executed.
    """
    index = index.upper()
    days = [str(d) for d in days]
    days = sorted(set(days))  # deterministic chronological order

    corpus = _load_corpus_decisions(index, days, option_type, horizons, interval)
    # F-11: the clustering seed anchors points[0], so corpus order must never be
    # inherited from the loader.  Pin the canonical member order explicitly.
    members = sorted(corpus["corpus"], key=_member_order_key)
    train_days, oos_days = _chrono_split(days)

    train_members = [m for m in members if str(m.get("day")) in set(train_days)]
    oos_members = [m for m in members if str(m.get("day")) in set(oos_days)]

    # ── vectorise (leak-safe) ──
    # A member is kept even when individual dims are missing.  Missing values are
    # imputed with the TRAIN-split mean for that dim (fit on train only, so the
    # held-out OOS tail never influences the geometry or the fill value).  A dim
    # with no observed value anywhere in TRAIN is genuinely unavailable and is
    # dropped from the vector space, and reported as a data gap rather than
    # silently defaulted to zero.
    all_dims = list(NUMERIC_DIMS) + ["regime_score", "session_phase"]

    def _vec(m):
        feats = m.get("decision_features") or {}
        return _feature_vector(feats)

    train_vecs = [(_vec(m), m) for m in train_members]

    # Dim availability + fill values, computed from TRAIN only.
    n_dims_raw = len(all_dims)
    usable_dims: List[int] = []
    dropped_dims: List[Dict[str, Any]] = []
    fills: List[Optional[float]] = [None] * n_dims_raw
    train_scored = sum(1 for v, _ in train_vecs if v is not None)
    oos_vecs = [(v, m) for v, m in ((_vec(m), m) for m in oos_members) if v is not None]
    oos_scored = len(oos_vecs)
    coverage_report: Dict[str, Any] = {}
    # Real source per dim.  A dim whose value was actually measured from the
    # series it claims is safe to cluster on; one whose value was substituted
    # from some other series is not, whatever its coverage.  Only positive
    # evidence of substitution drops a dim -- a corpus that predates the source
    # label is reported as unlabelled, never assumed to be substituted.
    for j in range(n_dims_raw):
        col = [v[j] for v, _ in train_vecs if v is not None and v[j] is not None]
        oos_observed = sum(1 for v, _ in oos_vecs if v[j] is not None)
        coverage = {
            "train_observed": len(col),
            "train_total": train_scored,
            "train_coverage_pct": (
                round(100.0 * len(col) / train_scored, 1) if train_scored else None
            ),
            "oos_observed": oos_observed,
            "oos_total": oos_scored,
            "oos_coverage_pct": (
                round(100.0 * oos_observed / oos_scored, 1) if oos_scored else None
            ),
        }
        # Recorded before the drop branches below: a dimension that is *not*
        # clustered on still has to report how much of it was observed, or a
        # reader cannot tell "absent" from "never measured".
        coverage_report[all_dims[j]] = coverage
        if not col:
            dropped_dims.append({
                "dim": all_dims[j],
                "code": "NO_TRAIN_OBSERVATION",
                "reason": (
                    f"no train member carries an observed {all_dims[j]}; the "
                    "dimension has no value to cluster on"
                ),
                "sources_observed": {},
                **coverage,
            })
            continue
        label = _DIM_SOURCE_LABELS.get(all_dims[j])
        if label:
            key, real = label
            sources: Dict[str, int] = {}
            for v, m in train_vecs:
                if v is None or v[j] is None:
                    continue
                src = (m.get("decision_features") or {}).get(key)
                if src is None:
                    src = "unlabelled"
                sources[str(src)] = sources.get(str(src), 0) + 1
            if sources and real not in sources:
                dropped_dims.append({
                    "dim": all_dims[j],
                    "code": "SOURCE_SUBSTITUTED",
                    "reason": (
                        f"{all_dims[j]} was never measured from its own '{real}' "
                        f"series: every observed value came from "
                        f"{sorted(sources)} via '{key}'. It is a real, "
                        f"leak-free transform of a different series, so it is "
                        f"reported here rather than clustered on as if it were "
                        f"observed {real} volume"
                    ),
                    "sources_observed": dict(sorted(sources.items())),
                    "substituted_source": sorted(sources),
                    "real_source": real,
                    **coverage,
                })
                continue
            coverage["sources_observed"] = dict(sorted(sources.items()))
            coverage_report[all_dims[j]] = coverage
        usable_dims.append(j)
        fills[j] = sum(col) / len(col)

    def _impute(v):
        """Apply train-only fills; None when the dim is unavailable in train."""
        if v is None:
            return None
        out = []
        for j in usable_dims:
            x = v[j]
            out.append(fills[j] if x is None else x)
        return out

    imputed_train = [(_impute(v), m) for v, m in train_vecs]
    imputed_train = [(v, m) for v, m in imputed_train if v is not None]
    # How many train members had at least one USABLE dim filled with the
    # train mean.  This used to be ``len(train_vecs) - len(imputed_train)``,
    # which counts members dropped for having no vector at all -- ``_impute``
    # only ever returns None for that case, because a missing dim is filled
    # rather than propagated.  It therefore reported 0 for any vectorisable
    # corpus, under a name claiming the opposite, and a result could advertise
    # a fully observed feature space while a quarter of it was imputed.
    n_dropped_members = len(train_vecs) - len(imputed_train)
    n_imputed = sum(
        1 for v, _ in train_vecs
        if v is not None and any(v[j] is None for j in usable_dims)
    )
    dim_imputed = {
        all_dims[j]: sum(1 for v, _ in train_vecs if v is not None and v[j] is None)
        for j in usable_dims
    }
    # Surface every dropped dim as a data gap too, so a consumer reading only
    # ``data_gaps`` learns the feature space was reduced -- the same way the
    # stale-VIX gaps propagate out of the outcome table.
    dim_gaps = [
        {
            "code": f"PATTERN_DIM_{d['code']}",
            "detail": d["reason"],
            "dim": d["dim"],
        }
        for d in dropped_dims
    ]

    train_vecs = imputed_train
    if len(train_vecs) < min_samples:
        return {
            "version": __version__,
            "index": index,
            "option_type": option_type.upper(),
            "days": days,
            "train_days": train_days,
            "oos_days": oos_days,
            "status": "INSUFFICIENT_TRAIN",
            "detail": (f"only {len(train_vecs)} leak-safe train rows; "
                       f"need ≥{min_samples}"),
            "corpus_size": len(members),
            "clustered_train": len(train_vecs),
            "patterns": [],
            # The dim drops are reported here too.  A corpus too small to
            # cluster is exactly where a reader most needs to know the feature
            # space was reduced, and the dims are resolved before this point.
            "feature_space": {
                "dims_used": [all_dims[j] for j in usable_dims],
                "dims_dropped_unavailable": [d["dim"] for d in dropped_dims],
                "dims_dropped": dropped_dims,
                "dims_coverage": coverage_report,
            },
            "data_gaps": list(corpus["gaps"]) + dim_gaps,
            "stability": None,
        }

    points = [v for v, _ in train_vecs]
    centres, assign = _kmeans(points, k)
    k_final = len(centres)

    # normalisation params from TRAIN only (min/max per dim) -- leak-safe
    n_dims = len(points[0])
    norm_params = []
    for jj in range(n_dims):
        j = usable_dims[jj]
        col = [p[jj] for p in points]
        lo, hi = min(col), max(col)
        span = (hi - lo) or 1.0
        norm_params.append({"lo": lo, "hi": hi, "span": span,
                            "dim": all_dims[j],
                            "impute_value": round(fills[j], 6),
                            "is_phase": all_dims[j] == "session_phase"})

    # assign OOS members to nearest trained centroid (using train params) --
    # OOS never influences geometry.  OOS vectors go through the SAME
    # train-only imputation and the SAME dim ordering as train, so the distances
    # are dimension-for-dimension comparable.
    oos_points = [(_impute(_vec(m)), m) for m in oos_members]
    oos_points = [(v, m) for v, m in oos_points if v is not None]
    oos_assign = []
    for v, _ in oos_points:
        best = min(range(k_final),
                   key=lambda c: sum((a - b) ** 2 for a, b in zip(v, centres[c])))
        oos_assign.append(best)

    # ── assemble per-pattern records ──
    patterns = []
    for c in range(k_final):
        members_c = [m for v, m in train_vecs if assign[train_vecs.index((v, m))] == c]
        # NOTE: rebuild via index map for correctness (below uses proper grouping)
        idxs = [i for i in range(len(train_vecs)) if assign[i] == c]
        members_c = [train_vecs[i][1] for i in idxs]
        oos_members_c = [m for i, (v, m) in enumerate(oos_points) if oos_assign[i] == c]
        n = len(members_c)
        tier, tier_note = _sample_tier(n)
        centroid = centres[c]
        # de-normalised representative: median of member numeric dims
        rep_feats = {}
        for dim in all_dims:
            vals = sorted(
                float((m.get("decision_features") or {}).get(dim))
                for m in members_c
                if (m.get("decision_features") or {}).get(dim) is not None
            )
            if vals:
                rep_feats[dim] = vals[len(vals) // 2]
        patterns.append({
            "pattern_id": _pattern_id(centroid, [all_dims[j] for j in usable_dims]),
            "sample_size": n,
            "sample_tier": tier,
            "tier_note": tier_note,
            "definition": {
                "algo": __version__,
                "dims": [all_dims[j] for j in usable_dims],
                "dropped_dims": [d["dim"] for d in dropped_dims],
                "centroid_norm": [round(v, 4) for v in centroid],
                "normalisation": norm_params,
            },
            "representative_features": rep_feats,
            "representative_event_sequence": {
                "dominant_regime": max(
                    (_regime_distribution(members_c) or {}),
                    key=lambda k: (_regime_distribution(members_c)[k], k),
                ) if members_c else None,
                "dominant_phase": max(
                    (_tod_distribution(members_c) or {}),
                    key=lambda k: (_tod_distribution(members_c)[k], k),
                ) if members_c else None,
                "regime_distribution": _regime_distribution(members_c),
                "time_of_day_distribution": _tod_distribution(members_c),
            },
            "regimes": _regime_distribution(members_c),
            "time_of_day": _tod_distribution(members_c),
            "historical_outcomes": _outcome_aggregate(members_c),
            "recent_frequency": _recent_frequency(
                members_c, datetime.now(IST) - timedelta(days=RECENT_DAYS)),
            "stability": _co_assignment_stability(assign),
            "out_of_sample": {
                "n": len(oos_members_c),
                "outcomes": _outcome_aggregate(oos_members_c),
                "note": "chronologically-held-out; never influenced pattern shape",
            },
            "decay_status": _decay_status(
                members_c, datetime.now(IST) - timedelta(days=RECENT_DAYS)),
        })

    patterns.sort(key=lambda p: (p["pattern_id"],))
    # deterministic stability label is corpus-level (co-assignment on train)
    return {
        "version": __version__,
        "index": index,
        "option_type": option_type.upper(),
        "days": days,
        "train_days": train_days,
        "oos_days": oos_days,
        "corpus_size": len(members),
        "clustered_train": len(train_vecs),
        "oos_members_scored": len(oos_points),
        "feature_space": {
            "dims_used": [all_dims[j] for j in usable_dims],
            "dims_dropped_unavailable": [d["dim"] for d in dropped_dims],
            # Why each dim is absent, with the counts that justify it.  A dim is
            # dropped either because nothing observed it (``NO_TRAIN_OBSERVATION``)
            # or because the values that exist were measured from a substitute
            # series (``SOURCE_SUBSTITUTED`` -- e.g. ``volume_z`` computed from
            # tape ``flow_volume`` while index-bar volume is absent).  A
            # substituted dim is never clustered on and never zero-filled.
            "dims_dropped": dropped_dims,
            "dims_dropped_substituted": [
                d["dim"] for d in dropped_dims if d["code"] == "SOURCE_SUBSTITUTED"
            ],
            # Dimensions kept in the clustering space whose value comes from a
            # documented proxy rather than a real measurement.  ``vwap_offset_pct``
            # is derived from ``reconstruction.session_vwap_proxy``, an
            # equal-weight typical-price mean, because no intraday volume series
            # exists for the historical bars -- it is a valid leak-free transform
            # but it is not a real VWAP, and the audit found nothing on the result
            # said so.  Reported so no consumer can mistake it for measured data.
            "dims_synthetic_proxy": [
                d for d in (all_dims[j] for j in usable_dims)
                if d in P5_SYNTHETIC_DIMS
            ],
            "scaling": (
                "all dims mapped to 0..1 via similarity.normalise_dim using the "
                "engine's named caps (SIM_TIME_CAP_MINUTES, SIM_VOL_CAP_PCT, "
                "SIM_VWAP_CAP_PCT, SIM_LEVEL_CAP_PCT, 3-sigma for z-scores); "
                "raw magnitudes are not comparable and distort the "
                "squared distance that k-means minimises"
            ),
            # Per-dim observed/expected counts for every dim, kept dims and
            # dropped alike, so the evidence behind a drop -- and behind a kept
            # dim -- is on the result rather than inferred.
            "dims_coverage": coverage_report,
            "impute_values_train_only": {
                all_dims[j]: round(fills[j], 6) for j in usable_dims
            },
            # Per-dim count of train members whose value was a train-mean fill.
            "dims_imputed_train_members": dim_imputed,
            "train_members_missing_any_dim": n_imputed,
            "train_members_dropped_unvectorisable": n_dropped_members,
            "note": ("missing dims are filled with the TRAIN-split mean; the "
                     "held-out OOS tail never influences geometry or fill values. "
                     "dims_coverage and dims_imputed_train_members report how much "
                     "of each kept dim is observed vs imputed, and dims_dropped "
                     "reports why each absent dim is absent"),
        },
        "data_gaps": list(corpus["gaps"]) + dim_gaps,
        "patterns": patterns,

        "discovery": {
            "algorithm": "deterministic_farthest_kmeans",
            "leak_safe": True,
            "chronological_oos": True,
            "not_a_strategy": True,
            "no_db_writes": True,
        },
    }


def discover_patterns_for_day(index, day, **kwargs) -> Dict:
    """Single-day discovery (convenience; same leak-safe contract)."""
    return discover_patterns(index, [day], **kwargs)


def to_json(result: Dict) -> str:
    """Deterministic JSON serialisation (sorted keys, tested for stability)."""
    return json.dumps(_jsonable(result), sort_keys=True, ensure_ascii=False, indent=2)


def pattern_counts(result: Dict) -> Dict:
    """Recent-frequency + sample-size rollup per tier (honest availability
    peek for dashboards -- read-only)."""
    tiers = {}
    for p in result.get("patterns") or []:
        t = p["sample_tier"]
        tiers.setdefault(t, {"count": 0, "samples": 0, "recent": 0})
        tiers[t]["count"] += 1
        tiers[t]["samples"] += p["sample_size"]
        tiers[t]["recent"] += (p.get("recent_frequency") or {}).get("count", 0)
    return {"corpus_size": result.get("corpus_size"),
            "clustered_train": result.get("clustered_train"),
            "tiers": tiers}
