"""
mbie.similarity -- P5 historical similarity.

Given the current state T (an intraday bar of a live session), find historical
intraday states similar to it. Similarity is computed against a corpus of
leak-safe per-bar feature snapshots reconstructed from the EXISTING historical
intraday store (`marketdata.MarketRecord` 5m) using the EXISTING P3/P4
reconstruction machinery. No new historical database is created: the corpus is
rebuilt on demand from existing tables and cached in process memory.

Design rules (P1-P5 constraints):
  * Reuse only -- no duplicate detection logic. Structure/regime/events/paths
    come from `marketdata.services.swing_detector`,
    `marketdata.signal_engine._classify_regime`, `mbie.reconstruction` (P3) and
    `mbie.p4_event_path` (P4). This module only *vectorizes* those outputs.
  * Leak-safe -- a sample at bar i uses ONLY data whose timestamp <= bar i
    (same invariant the P3/P4 walks enforce). The current state is vectorized
    with the identical function used for historical bars, sliced at `now`.
  * No future outcome features as similarity inputs -- the feature vector has
    no pnl/outcome/flag fields. Similarity is EVIDENCE ONLY; nothing here
    emits a BUY/SELL directive.
  * Deterministic + JSON-serializable.
  * No DB writes, no broker execution.

Public API:
    similar_states_to(index, now, *, corpus_days=None, top_k=20,
                      exclude_current_day=True, interval="5m") -> dict
    similar_states_from_features(target_features, samples, *, top_k=20) -> dict
    extract_features(bars, i, refs, tape, events, paths) -> dict
    build_day_snapshots(index, day, bars, refs, tape) -> List[Dict]
    clear_cache()

Return contract (see similar_states_from_features):
    sample_id, day, timestamp, score, matching_dimensions, dimension_scores,
    sample_count, excluded_counts, excluded_samples (+ reason), data_gaps,
    evidence_only=True.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple, Any, Iterable

from marketdata.services.swing_detector import (
    classify_structure_events,
    detect_choch,
    detect_displacement,
    compute_opening_range,
    compute_market_structure_score,
    compute_institutional_bias_score,
    determine_output,
)
from marketdata.signal_engine import _classify_regime

from .reconstruction import (
    ist_datetime,
    _iso,
    session_vwap_proxy,
    reconstruct_day_from_data,
    load_reference_context,
    load_tape_minute_deltas,
)
from .p4_event_path import (
    _confirmed_swings,
    reconstruct_day_p4_from_data,
)

SIM_VERSION = "mbie.similarity.v1"

# ── Similarity dimensions (each maps to an existing feature source) ──────────

# Canonical mapping used everywhere and documented in the P5 report:
#   index          -> corpus is built per index (multi-index handled via
#                     INDEX_MISMATCH exclusion)
#   time of day    -> session_minute  (IST minutes since 09:15)
#   regime         -> _classify_regime(vix, pcr, change_pct)
#   volatility     -> rolling mean true-range % (recent bars)
#   market struct. -> determine_output(...) structure label
#   VWAP           -> session_vwap_proxy offset + side
#   volume         -> rolling volume z-score (only when volume data exists)
#   CVD            -> tape net delta so far (only when tape exists)
#   liquidity      -> distance to nearest pre-open reference level +
#                     liquidity-sweep seen
#   profile        -> intraday range position + opening-range break state
#   trap events    -> set of trap/failure event types seen
#   event sequence -> tail of recent event types
#   recent path    -> active P4 narrative path label

SIM_DIMENSION_WEIGHTS: Dict[str, float] = {
    "time": 1.0,
    "regime": 1.0,
    "structure": 1.0,
    "vwap_side": 0.6,
    "vwap_offset_pct": 1.0,
    "volatility_pct": 1.0,
    "intraday_position": 0.7,
    "or_break": 0.5,
    "level_distance_pct": 0.8,
    "liquidity_sweep_seen": 0.5,
    "trap_set": 0.8,
    "event_tail": 1.0,
    "active_path": 1.0,
    "volume_z": 0.7,
    "cvd_net": 0.8,
    "cvd_net_z": 0.8,
}

# Modeled "liquidity / trap / failure" event vocabulary from P3+P4.
TRAP_EVENT_TYPES = frozenset(
    {
        "POSSIBLE_BULL_TRAP",
        "POSSIBLE_BEAR_TRAP",
        "LIQUIDITY_SWEEP",
        "FALSE_BREAKOUT",
        "FALSE_BREAKDOWN",
        "MOMENTUM_FAILURE",
        "BREAKOUT_FAILURE",
        "BREAKDOWN_FAILURE",
        "NO_FOLLOW_THROUGH",
    }
)

# ── Similarity parameters (documented in MBIE_P5_HISTORICAL_SIMILARITY_REPORT) ─

# Rolling window used for the volatility proxy (mean true-range %).
ROLLING_VOL_WINDOW = 5
# Integration/rollover cap for the time-of-day dimension (minutes apart).
SIM_TIME_CAP_MINUTES = 90.0
# Distance caps (logged in the report; percent-of-price based, never absolute).
SIM_VWAP_CAP_PCT = 2.0      # |ltp-vwap| / vwap * 100 is "1.0" when equal
SIM_VOL_CAP_PCT = 3.0       # rolling true-range % cap
SIM_LEVEL_CAP_PCT = 1.5     # distance to nearest pre-open reference level %
SIM_POS_CAP = 1.0           # intraday position is already 0..1
# A sample needs this many prior bars for stable structure/volatility features.
SIM_MIN_HISTORY_BARS = 5
# The CURRENT state needs at least this many bars to be searchable.
SIM_CURRENT_MIN_BARS = 3
# A dimension is reported as "matching" when its score reaches this bar.
MATCH_DIM_THRESHOLD = 0.8
# Cap on returned ranked samples / excluded list per reason.
SIM_TOP_K = 20
SIM_EXCLUDED_LIST_CAP = 5

# Feature keys that are NEVER allowed as similarity inputs (leak guard).
FORBIDDEN_FEATURE_KEYS = frozenset(
    {"outcome", "pnl", "pnl_pct", "result", "exit_price", "resolved_at", "future"}
)
ALLOWED_FEATURE_KEYS = frozenset(
    {
        "index",
        "session_minute",
        "regime",
        "regime_vix",
        "regime_vix_source",
        "regime_pcr",
        "structure",
        "vwap_side",
        "vwap_offset_pct",
        "volatility_pct",
    "volume_z",
    "volume_source",
    "cvd_net",
    "cvd_net_z",
    "intraday_position",

        "or_break",
        "level_distance_pct",
        "liquidity_sweep_seen",
        "trap_set",
        "event_tail",
        "active_path",
    }
)

# ── Corpus cache (in-process only; NOT a new historical database) ────────────

_CORPUS_CACHE: Dict[Tuple[str, date], List[Dict]] = {}


def clear_cache() -> None:
    _CORPUS_CACHE.clear()


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _bar_ts(b: Dict) -> datetime:
    return ist_datetime(b["date"], b["hour"])


# ── Data loader (existing store, extra identity/context columns) ─────────────


def load_corpus_bars(index: str, day, interval: str = "5m",
                     with_flow_volume: bool = True) -> List[Dict]:
    """
    Chronological 5m bars for one day from the existing MarketRecord table,
    augmented with the row PK (used as ``sample_id``) and the raw vix/pcr/volume
    columns that exist on that table (None/0 when unrecorded -- never invented).

    Also attaches ``flow_volume`` (option-chain traded volume inside each bar's
    own window) so ``volume_z`` has a real source: the stored 5m index ``volume``
    column is zero across the entire history.  See
    ``mbie.reconstruction._attach_flow_volume`` for the leak contract.
    """
    from marketdata.models import MarketRecord

    rows = (
        MarketRecord.objects.filter(index=index.upper(), interval=interval, date=day)
        .order_by("hour")
        .values(
            "id", "date", "hour", "open", "high", "low", "close", "volume",
            "vix", "pcr",
        )
    )
    bars = []
    for r in rows:
        bars.append(
            {
                "sample_id": r["id"],
                "date": r["date"].isoformat(),
                "hour": r["hour"].strftime("%H:%M:%S") if r["hour"] else "",
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["volume"] or 0),
                "vix": float(r["vix"]) if r["vix"] is not None else None,
                "pcr": float(r["pcr"]) if r["pcr"] else 0.0,
            }
        )
    if with_flow_volume and bars:
        from .reconstruction import _attach_flow_volume
        _attach_flow_volume(index, day, bars, interval)
    return bars


def _bar_timestamps(bars: List[Dict]) -> List[datetime]:
    """UTC minute-truncated timestamps for every bar, computed once.

    ``_cvd_at`` used to re-parse each bar's date+hour on every call, making a
    full decision sweep O(n^2) datetime parses.  Callers that loop over many
    indices pass the cached list via ``barset``.
    """
    out = []
    for b in bars:
        try:
            ts = _bar_ts(b)
        except Exception:
            ts = None
        if ts is None:
            out.append(None)
        else:
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            out.append(ts.astimezone(timezone.utc).replace(second=0, microsecond=0))
    return out


def _cvd_at(bars: List[Dict], i: int, tape: Dict,
            barset: Optional[List[Optional[datetime]]] = None) -> Optional[float]:
    """Cumulative tape net delta at bar i (leak-safe: only minutes <= bar)."""
    if not tape:
        return None
    if barset is None:
        barset = _bar_timestamps(bars)
    total = 0.0
    seen = False
    for k in range(i + 1):
        minute = barset[k] if k < len(barset) else None
        if minute is None:
            continue
        d = tape.get(minute.isoformat())
        if d is not None:
            total += int(d)
            seen = True
    return total if seen else None


def _cvd_net_z(bars: List[Dict], i: int, tape: Dict,
               barset: Optional[List[Optional[datetime]]] = None) -> Optional[float]:
    """z-score of the *change* in cumulative CVD per bar, over the trailing
    ``ROLLING_VOL_WINDOW`` bars (leak-safe: uses only bars <= i).

    ``cvd_net`` itself is a cumulative series whose magnitude grows with the
    session, so it cannot be z-scored directly.  This scores the per-bar delta
    instead, which is stationary -- the meaningful "unusual flow pressure"
    reading.  Requires a full window of bars that actually have tape coverage.
    """
    if not tape or i < ROLLING_VOL_WINDOW - 1:
        return None
    if barset is None:
        barset = _bar_timestamps(bars)
    cum = [_cvd_at(bars, k, tape, barset) for k in range(i + 1)]
    deltas: List[Optional[float]] = [None]
    for k in range(1, i + 1):
        a, bprev = cum[k], cum[k - 1]
        if a is None or bprev is None:
            deltas.append(None)
        else:
            deltas.append(a - bprev)
    window = deltas[-(ROLLING_VOL_WINDOW + 1):]
    if len(window) < ROLLING_VOL_WINDOW + 1 or any(v is None for v in window):
        return None
    mean = sum(window) / len(window)
    var = sum((v - mean) ** 2 for v in window) / len(window)
    std = var ** 0.5
    if std <= 0:
        return 0.0
    return round((window[-1] - mean) / std, 4)


def _structure_label(bars: List[Dict], i: int) -> str:
    """
    Market structure label at bar i, reusing the exact P4 confirmed-swing walk
    (swings -> classify -> choch -> mss/ibs -> determine_output).

    Kept as the single-bar reference implementation.  ``_StructureWalk`` in
    :class:`_structure_labels_for_day` produces byte-identical results far
    cheaper; this function is what a caller gets when it asks for one bar
    without a day sweep.
    """
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    closes = [b["close"] for b in bars]
    opens = [b["open"] for b in bars]

    confirmed_sh: List[Tuple[int, float]] = []
    confirmed_sl: List[Tuple[int, float]] = []
    for j in range(i + 1):
        sh, sl = _confirmed_swings(highs, lows, j)
        confirmed_sh.extend(sh)
        confirmed_sl.extend(sl)
    return _label_from_confirmed(
        confirmed_sh, confirmed_sl, opens, highs, lows, closes, i
    )


def _label_from_confirmed(
    confirmed_sh: List[Tuple[int, float]],
    confirmed_sl: List[Tuple[int, float]],
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    i: int,
) -> str:
    """The classify -> choch -> mss/ibs -> output tail of the P4 walk."""
    label = "RANGE"
    classified = classify_structure_events(confirmed_sh, confirmed_sl)
    choch = detect_choch(classified)
    displacement = None
    if i >= 9:
        try:
            displacement = detect_displacement(
                opens[: i + 1], highs[: i + 1], lows[: i + 1], closes[: i + 1]
            )
        except Exception:
            displacement = None
    mss = compute_market_structure_score(classified, None, choch, displacement, False, False)
    ibs = compute_institutional_bias_score(
        classified, None, choch, None, displacement, closes[i], {}, None, None
    )
    label, _ = determine_output(classified, None, choch, mss, ibs)
    return label


def _structure_labels_for_day(bars: List[Dict]) -> List[str]:
    """
    Every bar's structure label for one day, in one pass.

    Why: :func:`_structure_label` walks ``_confirmed_swings`` for j = 0..i on
    every bar, and ``extract_features`` calls it once per bar.  That is
    O(bars^2) swing detections per day and O(bars^3) per corpus -- measured at
    147k ``detect_swings`` calls and ~10 s of a 17 s corpus build over 54 days.

    ``_confirmed_swings`` is a pure prefix walk, so the confirmed-swing list at
    bar i is the *same* running accumulation over j = 0..i.  Walking j once and
    labelling at each step issues exactly the same calls in the same order, so
    the labels are identical to :func:`_structure_label` bar for bar.
    """
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    closes = [b["close"] for b in bars]
    opens = [b["open"] for b in bars]

    confirmed_sh: List[Tuple[int, float]] = []
    confirmed_sl: List[Tuple[int, float]] = []
    labels: List[str] = []
    for i in range(len(bars)):
        sh, sl = _confirmed_swings(highs, lows, i)
        confirmed_sh.extend(sh)
        confirmed_sl.extend(sl)
        labels.append(_label_from_confirmed(
            confirmed_sh, confirmed_sl, opens, highs, lows, closes, i
        ))
    return labels


def extract_features(
    bars: List[Dict],
    i: int,
    refs: Dict,
    tape: Dict,
    events: List[Dict],
    paths: List[Dict],
    day_bars_full: Optional[List[Dict]] = None,
    _barset: Optional[List[Optional[datetime]]] = None,
    _structure: Optional[str] = None,
) -> Dict:
    """
    Leak-safe feature vector for bar ``i``. Only data with timestamp <= bar i
    contributes (bars[:i+1], events/deltas <= bar ts). Returns a flat dict with
    None for dimensions that are genuinely unavailable (no volume, no tape, no
    pre-open context) -- those drop out of scoring with weight 0.

    ``day_bars_full`` is RETAINED FOR CALL COMPATIBILITY ONLY and is deliberately
    **not read**.  It used to gate ``volume_z`` on whether the day as a whole had
    any non-zero volume, which inspects bars after ``i`` -- future data relative
    to T.  Availability is now judged from the observed window ``bars[:i+1]``.

    ``_structure`` is an optional precomputed structure label for this bar.  It
    exists so a whole-day sweep can pass the labels from
    :func:`_structure_labels_for_day` (one swing walk per day) instead of
    recomputing them per bar.  When omitted the label is computed exactly as
    before, so a single-bar caller sees no change.
    """
    n = i + 1
    hist = bars[:n]
    b = bars[i]
    ts = _bar_ts(b)
    ts_str = _iso(ts)

    feats: Dict[str, Any] = {}

    feats["index"] = None  # filled by the caller; corpus is per index

    minute = ts.hour * 60 + ts.minute
    feats["session_minute"] = minute - (9 * 60 + 15)

    prev_close = refs.get("prev_close")
    change_pct = (b["close"] - prev_close) / prev_close * 100 if prev_close else 0.0

    # Regime inputs must never be fabricated.  A missing intraday VIX is filled
    # with the PRIOR session's close (published pre-open, therefore knowable at
    # T); a missing PCR is given a neutral sentinel so it contributes no
    # directional claim, because 0.0 would read as "extremely call dominated".
    vix_raw = b.get("vix")
    vix_src = "intraday"
    if vix_raw is None:
        vix_raw = refs.get("prev_vix")
        vix_src = "prev_close" if vix_raw is not None else "missing"
    pcr_raw = b.get("pcr")
    # 1.0 sits between _classify_regime's 1.2 / 0.8 gates, so an unknown PCR
    # asserts neither put-support nor call-domination.
    pcr_eff = float(pcr_raw) if pcr_raw else 1.0
    feats["regime_vix"] = None if vix_raw is None else round(float(vix_raw), 4)
    feats["regime_vix_source"] = vix_src
    feats["regime_pcr"] = None if not pcr_raw else round(float(pcr_raw), 4)
    feats["regime"] = _classify_regime(
        float(vix_raw or 0.0), pcr_eff, change_pct
    )

    feats["structure"] = _structure if _structure is not None else _structure_label(bars, i)

    vwap = session_vwap_proxy(hist)
    feats["vwap_side"] = (
        "ABOVE" if (vwap and b["close"] > vwap) else ("BELOW" if vwap else "N/A")
    )
    feats["vwap_offset_pct"] = (
        round((b["close"] - vwap) / vwap * 100, 4) if vwap else None
    )
    # ``session_vwap_proxy`` is an equal-weight typical-price mean, explicitly not
    # a real VWAP (no intraday volume exists for the historical bars).  The proxy
    # is still a valid, leak-free, deterministic transform, so the dimension is
    # kept -- but it is *labelled*, per that function's own contract that callers
    # "must label events derived from it is_synthetic=True".  Nothing on the
    # feature dict carried that label before, so a consumer could not tell the
    # dimension was a proxy.  The label lives in ``P5_SYNTHETIC_DIMS``, which
    # ``patterns`` reports per result; it is deliberately not an extra key on
    # ``feats`` because the feature dict is validated against a fixed allowlist.

    vol: Optional[float] = None
    if i >= ROLLING_VOL_WINDOW - 1:
        window = hist[-(ROLLING_VOL_WINDOW):]
        _vol = sum((x["high"] - x["low"]) / (x["close"] or 1.0) for x in window)
        vol = round(_vol / ROLLING_VOL_WINDOW * 100, 4)
    feats["volatility_pct"] = vol

    # ── Volume z-score ────────────────────────────────────────────────────
    # Prefers the index bar's own ``volume``; when the stored 5m index volume is
    # absent (it is zero across the whole stored history) it falls back to the
    # order-flow tape's per-bar traded volume attached as ``flow_volume``.
    #
    # Availability is judged from the OBSERVED window only (bars[:i+1]).  The
    # earlier gate inspected the entire day, which is future data relative to T.
    def _vol_series(upto: int):
        """Per-bar volume for bars[0..upto], preferring index volume."""
        series, source = [], None
        for x in bars[:upto + 1]:
            v = x.get("volume") or 0
            if v:
                source = source or "index"
                series.append(float(v))
            else:
                fv = x.get("flow_volume")
                if fv:
                    source = source or "tape"
                    series.append(float(fv))
                else:
                    series.append(None)
        return series, source

    vol_series, vol_source = _vol_series(i)
    feats["volume_source"] = vol_source
    observed = [v for v in vol_series if v is not None]
    if len(observed) >= ROLLING_VOL_WINDOW and i >= ROLLING_VOL_WINDOW - 1:
        window = [v for v in vol_series[-(ROLLING_VOL_WINDOW):] if v is not None]
        if len(window) >= 2:
            mean = sum(window) / len(window)
            var = sum((v - mean) ** 2 for v in window) / len(window)
            std = var ** 0.5
            # std == 0 means the source volume never varies (the stored 5m
            # index volume is flat or absent), so the z-score is undefined.
            # It used to be reported as 0.0 -- a fabricated "exactly average"
            # reading -- which kept ``volume_z`` in the clustering space on a
            # dataset with no volume at all.  ``None`` is the honest answer and
            # lets the existing availability machinery drop the dimension and
            # report it as a data gap.
            feats["volume_z"] = (
                round((window[-1] - mean) / std, 4) if std > 0 else None
            )
        else:
            feats["volume_z"] = None
    else:
        feats["volume_z"] = None

    feats["cvd_net"] = _cvd_at(bars, i, tape, _barset)
    feats["cvd_net_z"] = _cvd_net_z(bars, i, tape, _barset)

    day_high = max(x["high"] for x in hist)
    day_low = min(x["low"] for x in hist)
    feats["intraday_position"] = round(
        clamp((b["close"] - day_low) / (day_high - day_low) if day_high > day_low else 0.5), 4
    )

    orh = orl = None
    if n >= 1:
        orh, orl = compute_opening_range(
            [x["high"] for x in hist],
            [x["low"] for x in hist],
            [_bar_ts(x) for x in hist],
        )
    if orh is not None and orl is not None:
        if b["close"] > orh:
            feats["or_break"] = "ABOVE_ORH"
        elif b["close"] < orl:
            feats["or_break"] = "BELOW_ORL"
        else:
            feats["or_break"] = "IN_RANGE"
    else:
        feats["or_break"] = None

    # liquidity: distance to nearest pre-open/structure reference level
    levels: List[float] = [
        refs.get(k) for k in ("prev_high", "prev_low", "week_high", "week_low")
    ]
    levels = [lv for lv in levels if lv]
    if orh is not None:
        levels += [orh, orl]
    if levels:
        feats["level_distance_pct"] = round(
            min(abs(b["close"] - lv) / b["close"] * 100 for lv in levels), 4
        )
    else:
        feats["level_distance_pct"] = None

    # events / path up to this bar (leak-safe filter)
    ev_before = [e for e in events if e["timestamp"] <= ts_str]
    feats["liquidity_sweep_seen"] = any(e["type"] == "LIQUIDITY_SWEEP" for e in ev_before)
    feats["trap_set"] = sorted({e["type"] for e in ev_before if e["type"] in TRAP_EVENT_TYPES})
    tail = [e["type"] for e in ev_before]
    feats["event_tail"] = tail[-3:]

    feats["active_path"] = None
    tp = ts_str
    for p in paths:
        if p.get("started_at") <= tp and (not p.get("ended_at") or p.get("ended_at") > tp):
            feats["active_path"] = p.get("label")
            break

    # leak guard: never allow outcome fields to crawl in
    for k, v in list(feats.items()):
        if k in FORBIDDEN_FEATURE_KEYS or k not in ALLOWED_FEATURE_KEYS:
            raise ValueError(f"feature key not allowed: {k!r}")
    return feats


# ── Scoring ──────────────────────────────────────────────────────────────────


def _feature_key(dim: str) -> str:
    """Map weight/dimension name to the stored feature key (time is stored as
    ``session_minute`` minutes-from-session-open)."""
    return "session_minute" if dim == "time" else dim


def normalise_dim(dim: str, value) -> Optional[float]:
    """Map a raw feature value onto 0..1 using the caps ``_score_dim`` already uses.

    The audit's Blocker 7 was that ``patterns._kmeans`` clustered on **raw**
    values while every dimension was scored through a cap: ``session_minute``
    runs 0-375 and ``volatility_pct`` / ``regime_score`` run 0-1, so a squared
    Euclidean distance was dominated by time-of-day alone and the other
    dimensions could not influence a cluster boundary.

    This reuses the engine's existing, named cap constants rather than inventing
    a new scale, so clustering and per-dimension scoring agree on what a
    "large" difference is:

        1 - value/cap          for quantities where 0 is neutral (minutes, vols)
        1 - |value|/cap        for signed, distance-like quantities
        value                 for values already bounded 0..1 (intraday_position)

    ``None`` in, ``None`` out -- an unavailable dimension stays unavailable so the
    caller can drop it rather than impute a fabricated position.
    """
    if value is None:
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None

    if dim == "time" or dim == "session_minute":
        return round(clamp(1.0 - x / SIM_TIME_CAP_MINUTES), 6)
    if dim in ("vwap_offset_pct", "volatility_pct", "level_distance_pct"):
        cap = {
            "vwap_offset_pct": SIM_VWAP_CAP_PCT,
            "volatility_pct": SIM_VOL_CAP_PCT,
            "level_distance_pct": SIM_LEVEL_CAP_PCT,
        }[dim]
        return round(clamp(1.0 - abs(x) / cap), 6)
    if dim == "intraday_position":
        return round(clamp(x), 6)
    if dim in ("volume_z", "cvd_net_z"):
        # already z-scores; the engine treats ~3 sigma as the cap
        return round(clamp(1.0 - abs(x) / 3.0), 6)
    if dim == "cvd_net":
        m = abs(x)
        cap = m if m > 0 else 1.0
        return round(clamp(1.0 - abs(x) / cap), 6)
    if dim in ("regime_score", "intraday_position", "liquidity_sweep_seen"):
        # Already on a bounded 0..1 scale, so pass the value through unchanged.
        # It used to be ``x if x > 0 else x + 1``, which silently mapped 0 -> 1
        # and in general reversed the order of non-negative values, so the
        # neutral end of a bounded dimension became its extreme.
        return round(clamp(x), 6)
    if dim in ("or_break", "sweep_direction"):
        # Signed flag.  Map onto 0..1 about zero without reordering.
        return round(clamp(0.5 + x / 2.0), 6)
    # Unknown dimension: it cannot be normalised honestly without a known cap, so
    # it is reported unavailable rather than squashed by an invented constant.
    # (``phase_code`` is deliberately absent -- it is an ordinal 0..N, not a
    # 0..1 quantity, and is normalised by its own caller against the real
    # number of phases.)
    return None


#: ``patterns.NUMERIC_DIMS`` -> the engine dimension each one normalises under.
P5_DIM_TO_SIM_DIM = {
    "session_minute": "time",
    "vwap_offset_pct": "vwap_offset_pct",
    "volatility_pct": "volatility_pct",
    "volume_z": "volume_z",
    "cvd_net_z": "cvd_net_z",
    "level_distance_pct": "level_distance_pct",
    "regime_score": "regime_score",
}

#: Dimensions whose value comes from a documented proxy rather than a real
#: source.  Reported, never silently mixed in with measured dimensions.
P5_SYNTHETIC_DIMS = ("vwap_offset_pct",)


def _score_dim(dim: str, t: Dict, h: Dict) -> Tuple[float, bool]:
    """Per-dimension similarity score and whether the dim is active (weights>0)."""
    key = _feature_key(dim)
    tv, hv = t.get(key), h.get(key)
    if tv is None or hv is None:
        return 0.0, False

    if dim == "time":
        d = abs(float(tv) - float(hv))
        return clamp(1.0 - d / SIM_TIME_CAP_MINUTES), True
    if dim in ("regime", "structure", "vwap_side", "or_break"):
        return (1.0 if tv == hv else 0.0), True
    if dim in ("vwap_offset_pct", "volatility_pct", "level_distance_pct"):
        cap = {
            "vwap_offset_pct": SIM_VWAP_CAP_PCT,
            "volatility_pct": SIM_VOL_CAP_PCT,
            "level_distance_pct": SIM_LEVEL_CAP_PCT,
        }[dim]
        return clamp(1.0 - abs(float(tv) - float(hv)) / cap), True
    if dim == "intraday_position":
        return clamp(1.0 - abs(float(tv) - float(hv)) / SIM_POS_CAP), True
    if dim in ("volume_z", "cvd_net", "cvd_net_z"):
        # scaled-distance: use a cap that reflects typical intraday drift
        if dim == "cvd_net":
            # cumulative magnitude: scale by whichever is larger
            m = max(abs(float(tv)), abs(float(hv)))
            cap = m if m > 0 else 1.0
        else:
            # volume_z and cvd_net_z are already z-scores: ~3 sigma is the cap
            cap = 3.0
        return clamp(1.0 - abs(float(tv) - float(hv)) / cap), True
    if dim == "liquidity_sweep_seen":
        return (1.0 if bool(tv) == bool(hv) else 0.0), True
    if dim == "trap_set":
        a, b = set(tv), set(hv)
        if len(a) + len(b) == 0:
            return 1.0, True
        return len(a & b) / len(a | b), True
    if dim == "event_tail":
        a, b = list(tv), list(hv)
        if len(a) + len(b) == 0:
            return 1.0, True
        if a == b:
            return 1.0, True
        if set(a) == set(b) and a and b:
            return 0.6, True
        return len(set(a) & set(b)) / len(set(a) | set(b)), True
    if dim == "active_path":
        if tv is None:
            return 0.0, False  # nothing to match on when target has no path
        return (1.0 if tv == hv else 0.0), True
    return 0.0, False


def _feature_summary(feats: Dict) -> Dict:
    out = {}
    for k in ("regime", "structure", "vwap_side", "vwap_offset_pct", "volatility_pct",
              "intraday_position", "or_break", "active_path", "trap_set", "event_tail"):
        if feats.get(k) is not None:
            out[k] = feats[k]
    return out


def score_target_vs_sample(target: Dict, sample_feats: Dict) -> Dict:
    """
    Weighted similarity between the target feature dict and one historical
    feature dict. Inactive dimensions (missing on either side) are excluded
    from the denominator. Returns per-dim scores + the overall 0..1 score.
    """
    total_w = 0.0
    total_s = 0.0
    per_dim = {}
    for dim, w in SIM_DIMENSION_WEIGHTS.items():
        s, active = _score_dim(dim, target, sample_feats)
        per_dim[dim] = {"score": round(float(s), 4), "active": bool(active)}
        if active and w > 0:
            total_s += w * s
            total_w += w
    overall = round(total_s / total_w, 4) if total_w else 0.0
    return {"score": overall, "per_dim": per_dim, "active_weight": round(total_w, 2)}


def matching_dimensions(per_dim: Dict, dims: Optional[Iterable[str]] = None) -> List[str]:
    # ``dims`` was accepted and ignored, so a caller narrowing the report to a
    # subset silently got every matching dimension back.  No caller passed it
    # while it was dead, so honouring it changes no existing result.
    allowed = None if dims is None else set(dims)
    return sorted(
        d for d, info in per_dim.items()
        if (allowed is None or d in allowed)
        and info["active"] and info["score"] >= MATCH_DIM_THRESHOLD
    )


# ── Corpus / snapshot builders (pure + DB loaders) ───────────────────────────


def build_day_snapshots(
    index: str,
    day,
    bars: List[Dict],
    refs: Dict,
    tape: Dict,
    interval: str = "5m",
) -> List[Dict]:
    """
    Pure per-bar feature snapshots for one day. Runs the existing P3 pure
    reconstruction, the existing P4 event/path detection, then vectorizes each
    bar with ``extract_features``. No DB access.
    """
    base = reconstruct_day_from_data(index, day, bars, refs, tape, interval)
    p4 = reconstruct_day_p4_from_data(
        index, day, bars, refs, base["events"], tape,
        smart_levels=[], oi_rows=[], interval=interval,
    )
    events = p4["events"]
    paths = p4["paths"]

    snaps = []
    # Bar timestamps parsed once for the whole sweep (see ``_bar_timestamps``);
    # re-parsing per bar made this loop O(n^2) in datetime construction.
    barset = _bar_timestamps(bars)
    # Structure labels for the whole day in one swing walk; identical to
    # ``_structure_label(bars, i)`` per bar, without the O(n^2) re-walk.
    structure_labels = _structure_labels_for_day(bars)
    for i in range(len(bars)):
        feats = extract_features(
            bars, i, refs, tape, events, paths,
            day_bars_full=bars, _barset=barset,
            _structure=structure_labels[i],
        )
        feats["index"] = index
        ts = _iso(_bar_ts(bars[i]))
        snaps.append(
            {
                "sample_id": bars[i].get("sample_id") or f"{index}:{day}:{i}",
                "day": str(day),
                "bar_idx": i,
                "timestamp": ts,
                "features": feats,
            }
        )
    return snaps


def build_snapshots_for_day(index: str, day, interval: str = "5m") -> List[Dict]:
    """DB-backed snapshot builder (loads from existing MarketRecord + tape)."""
    bars = load_corpus_bars(index, day, interval)
    if not bars:
        return []
    refs = load_reference_context(index, day)
    tape = load_tape_minute_deltas(index, day)
    return build_day_snapshots(index, day, bars, refs, tape, interval)


def get_corpus_snapshots(index: str, days, interval: str = "5m") -> List[Dict]:
    """
    Ordered corpus of feature snapshots for a list of historical days. Cached in
    process memory per (index, day) -- NOT persisted to a new database.
    """
    out: List[Dict] = []
    for d in days:
        key = (index.upper(), date.fromisoformat(str(d)))
        if key not in _CORPUS_CACHE:
            _CORPUS_CACHE[key] = build_snapshots_for_day(index, key[1], interval)
        out.extend(_CORPUS_CACHE[key])
    return out


# ── Similarity runner ────────────────────────────────────────────────────────


def _current_features_from_db(index: str, now, interval: str = "5m") -> Dict:
    """
    Build the leak-safe current-state feature vector from today's bars up to
    ``now`` (IST). Uses only bars with hour <= now.
    """
    now = now.astimezone(timezone(timedelta(hours=5, minutes=30))) if now.tzinfo else now
    from marketdata.models import MarketRecord

    today = now.date()
    rows = (
        MarketRecord.objects.filter(
            index=index.upper(), interval=interval, date=today, hour__lte=now.time()
        )
        .order_by("hour")
        .values(
            "id", "date", "hour", "open", "high", "low", "close", "volume",
            "vix", "pcr",
        )
    )
    bars = []
    for r in rows:
        bars.append(
            {
                "sample_id": r["id"],
                "date": r["date"].isoformat(),
                "hour": r["hour"].strftime("%H:%M:%S") if r["hour"] else "",
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["volume"] or 0),
                "vix": float(r["vix"]) if r["vix"] is not None else None,
                "pcr": float(r["pcr"]) if r["pcr"] else 0.0,
            }
        )
    return bars


def similar_states_from_features(
    target_features: Dict,
    samples: List[Dict],
    *,
    top_k: int = SIM_TOP_K,
    index: Optional[str] = None,
    target_sample_id: Any = None,
    include_current_day: bool = False,
    current_day: Optional[str] = None,
) -> Dict:
    """
    Score a target feature vector against an ordered corpus of historical
    samples and return the P5 result contract. Samples can carry an ``index``
    field (for cross-index corpora) and an optional ``exclusion_hint``.
    """
    # ── exclusions (Leak-safe: nothing about outcomes is ever considered) ─
    included: List[Dict] = []
    excluded: List[Dict] = []
    for s in samples:
        reason = None
        if index is not None and s.get("features", {}).get("index") not in (None, index):
            reason = "INDEX_MISMATCH"
        if current_day and s.get("day") == current_day and not include_current_day:
            reason = "CURRENT_DAY"
        bar_idx = s.get("bar_idx", 0)
        if bar_idx < SIM_MIN_HISTORY_BARS - 1:
            reason = "INSUFFICIENT_HISTORY"
        # Never let the target state be matched against itself.  Without this,
        # a corpus that contains the target's own bar scores a guaranteed 1.0
        # "perfect match" against itself and tops the result list.
        if target_sample_id is not None and s.get("sample_id") == target_sample_id:
            reason = "SELF"
        if reason:
            excluded.append(
                {
                    "sample_id": s.get("sample_id"),
                    "day": s.get("day"),
                    "timestamp": s.get("timestamp"),
                    "reason": reason,
                }
            )
        else:
            included.append(s)

    inc_excl_order = {s.get("sample_id"): s for s in included}

    scored = []
    for s in included:
        r = score_target_vs_sample(target_features, s["features"])
        scored.append(
            {
                "sample_id": s.get("sample_id"),
                "day": s.get("day"),
                "timestamp": s.get("timestamp"),
                "score": r["score"],
                "per_dim": r["per_dim"],
            }
        )

    scored.sort(key=lambda x: (-x["score"], x["timestamp"]))
    top = scored[:top_k]

    for rank, item in enumerate(top, start=1):
        item["rank"] = rank
        item["matching_dimensions"] = matching_dimensions(item["per_dim"])
        item["feature_summary"] = _feature_summary(
            inc_excl_order[item["sample_id"]]["features"]
        )
        item.pop("per_dim")

    excluded_counts = Counter(e["reason"] for e in excluded)
    capped = []
    for reason in sorted(excluded_counts):
        capped.extend([e for e in excluded if e["reason"] == reason][:SIM_EXCLUDED_LIST_CAP])

    data_gaps: List[Dict] = []
    if target_features.get("volume_z") is None:
        data_gaps.append(
            {"code": "NO_VOLUME_DATA",
             "detail": "No intraday volume recorded on the reconstructable corpus / "
                       "current day; the volume dimension was dropped (weight 0)."}
        )
    if target_features.get("cvd_net") is None:
        data_gaps.append(
            {"code": "NO_TAPE_CVD",
             "detail": "No OrderFlowBar tape on this day; the CVD dimension was "
                       "dropped (weight 0)."}
        )
    if target_features.get("active_path") is None:
        data_gaps.append(
            {"code": "NO_ACTIVE_PATH",
             "detail": "Target state has no active narrative path; the recent-path "
                       "dimension was dropped (weight 0)."}
        )

    missing_dims = sorted(
        d for d in SIM_DIMENSION_WEIGHTS
        if target_features.get(_feature_key(d)) is None
    )
    active_dims = sorted(
        d for d in SIM_DIMENSION_WEIGHTS
        if target_features.get(_feature_key(d)) is not None
    )

    return {
        "version": SIM_VERSION,
        "index": index,
        "state_sample_id": target_sample_id,
        "evidence_only": True,
        "note": "Similarity is evidence only; this result is never a BUY/SELL directive.",
        "sample_count": len(scored),
        "top_samples": top,
        "dimension_weights": dict(SIM_DIMENSION_WEIGHTS),
        "active_dimensions": active_dims,
        "missing_dimensions": missing_dims,
        "excluded_counts": dict(excluded_counts),
        "excluded_total": len(excluded),
        "excluded_samples": capped,
        "data_gaps": data_gaps,
    }


def similar_states_to(
    index: str,
    now,
    *,
    corpus_days: Optional[List] = None,
    top_k: int = SIM_TOP_K,
    exclude_current_day: bool = True,
    interval: str = "5m",
) -> Dict:
    """
    Primary entry point. Builds today-so-far as the target state (leak-safe,
    bars with hour <= now) and scores it against historical samples from the
    existing MarketRecord corpus for the same index.

    ``corpus_days`` optionally limits the historical days searched (useful for
    tests / quick runs). Defaults to every available 5m day before today.
    """
    index = index.upper()
    now = now.astimezone(timezone(timedelta(hours=5, minutes=30))) if now.tzinfo else now
    today = now.date()

    bars = _current_features_from_db(index, now, interval)
    if len(bars) < SIM_CURRENT_MIN_BARS:
        return {
            "version": SIM_VERSION,
            "index": index,
            "state_timestamp": now.isoformat(),
            "evidence_only": True,
            "note": "Similarity is evidence only; never a BUY/SELL directive.",
            "sample_count": 0,
            "top_samples": [],
            "excluded_counts": {},
            "excluded_total": 0,
            "excluded_samples": [],
            "data_gaps": [
                {
                    "code": "INSUFFICIENT_CURRENT_HISTORY",
                    "detail": f"Only {len(bars)} bars <= now; need >= "
                              f"{SIM_CURRENT_MIN_BARS} to search.",
                }
            ],
        }

    refs = load_reference_context(index, today)
    tape = load_tape_minute_deltas(index, today)
    base = reconstruct_day_from_data(index, today, bars, refs, tape, interval)
    p4 = reconstruct_day_p4_from_data(
        index, today, bars, refs, base["events"], tape,
        smart_levels=[], oi_rows=[], interval=interval,
    )
    i_now = len(bars) - 1
    target_features = extract_features(
        bars, i_now, refs, tape, p4["events"], p4["paths"], day_bars_full=bars
    )
    target_features["index"] = index

    if corpus_days is None:
        from marketdata.models import MarketRecord
        corpus_days = (
            MarketRecord.objects.filter(index=index, interval=interval)
            .order_by("date")
            .values_list("date", flat=True)
            .distinct()
        )
    corpus_days = [
        d for d in corpus_days if (not exclude_current_day or str(d) != str(today))
    ]

    samples = get_corpus_snapshots(index, corpus_days, interval)

    return similar_states_from_features(
        target_features,
        samples,
        top_k=top_k,
        index=index,
        target_sample_id=bars[i_now].get("sample_id"),
        include_current_day=(not exclude_current_day),
        current_day=str(today),
    )