"""
cai.episode — deterministic TradeEpisode construction and self-correction
diagnosis (Phase 2A).

Chain
-----
    TradeMemory → TradeSignal → HistoricalMarketState → TradeEpisode
               → expected/actual comparison → earliest divergence
               → deterministic root-cause candidates → CAI finding

Design contract (enforced in code, not by convention)
----------------------------------------------------
* **Read-only.** This module reads canonical rows and returns JSON-safe dicts.
  It imports no execution, broker, signal-generation, risk or TradeMemory write
  path, and it writes nothing.
* **Deterministic.** The same rows in produce byte-identical episodes out.
  ``now()`` is never called here — every timestamp comes from a source row or
  from the caller.
* **One authoritative classifier.** ``mbie.trade_memory.outcomes.
  classify_trade_outcome`` remains the single source of execution outcome; this
  module consumes its result and never re-implements or overrides it.
* **Unknown stays unknown.** Missing or insufficient evidence is represented as
  ``UNKNOWN``/``None``. Expectations are never inferred from execution records.
* **Linkage is not causality.** News/trap joins are timestamp-window links and
  are always emitted with ``causal_status="possible"``.
* **Tenant-safe.** No user identity, broker order/execution ids, source trade
  PKs, instrument tokens or credentials may enter this structure — episodes are
  serialised into ``AIFinding`` rows and sent to the AI providers.
* **No new model.** An episode is a pure derivation of existing rows, so it is
  materialised as a JSON-safe structure inside the CAI evidence bundle. A
  ``TradeEpisode`` table would be a second lifecycle for a derivable fact,
  invalidated independently of the rows it is derived from. See
  ``MIGRATION_DECISION`` below.

MIGRATION_DECISION
------------------
**No migration.** The existing ``AIFinding.evidence`` JSONField already
persists the whole audit bundle, and ``AIAuditRun``/``AIFinding``/``ActionItem``
already model the run → finding → research-action lifecycle. Adding a
``TradeEpisode`` model would introduce schema plus a second persistence path for
a fact that is fully derivable from rows already inside the bundle. The
derivation is therefore explicit and reusable (``build_trade_episode``) and is
invoked once per index/session by ``cai.analytics``.

State-injection seam (the Phase 2 optimisation)
----------------------------------------------
``MarketStateContext`` pre-loads the ``HistoricalMarketState`` window for an
index/session in one query, plus one boundary query for the newest state
strictly *before* that window, and then answers ``latest_before`` / ``series``
lookups from memory — so episode construction costs a constant number of queries
regardless of how many executions closed that session, and never N+1.

``MarketStateContext.latest_before`` returns the latest state strictly before
the target, and is exactly equivalent to the unbounded
``HistoricalMarketState.get_latest_before`` for every target in the span
``(boundary_row.timestamp, window_end]`` — including a target earlier than the
first in-window row, which the boundary row resolves.  Outside that span it
deliberately stays bounded rather than reading further back or forward: a target
earlier than the boundary row yields ``None``, and one beyond the window end
yields the newest state inside the window.  Neither limit is reachable for real
anchors, because :func:`_session_state_window` is computed from those anchors less
a 2-hour buffer and plus a 30-minute buffer.  It never returns a state at or
after the target, and it mirrors the authoritative classifier's synthetic-state
rejection.  The equivalence is pinned by tests.

The residual 2 state lookups per classified row performed *inside*
``classify_trade_outcome`` (Phase 1 hardening item 1,
``CANNOT_ELIMINATE_WITHOUT_CLASSIFIER_SEAM``) are unchanged here: removing them
requires giving the classifier a state-provider parameter, and the classifier is
protected. That is the documented follow-up seam.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import logging
from bisect import bisect_left, bisect_right

import pytz
from django.utils import timezone

from mbie.trade_memory.outcomes import option_type_direction

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")

UNKNOWN = "UNKNOWN"
MATCH = "MATCH"
DIVERGENCE = "DIVERGENCE"

# Comparison results, in the order the dimensions are emitted.
COMPARISON_ORDER = (
    "trade_direction",
    "underlying_direction",
    "option_premium_response",
    "entry_price_band",
    "sl_discipline",
    "exit_alignment",
)

# Divergence categories.  The tuple order is ALSO the deterministic tie-break:
# when two divergences are observed at the same instant the earlier entry wins,
# so a later discovery can never retroactively replace the first one.
DIVERGENCE_CATEGORIES = (
    "DATA_QUALITY",
    "EXECUTION",
    "SIGNAL_DIRECTION",
    "ENTRY_TIMING",
    "UNDERLYING_DIRECTION",
    "IV",
    "OPTION_PREMIUM_RESPONSE",
    "EXIT",
    "NEWS",
    "TRAP",
    "UNKNOWN",
)
_PRIORITY = {name: i for i, name in enumerate(DIVERGENCE_CATEGORIES)}

# Qualitative confidence only.  No numerical confidence formula is invented
# here; numbers exist solely on the pre-existing AIFinding.confidence field,
# which the existing CAI lifecycle already owns.
HIGH = "HIGH"
MEDIUM = "MEDIUM"
LOW = "LOW"

# Exit reasons that correspond to a bracket level the plan defined, versus exits
# taken off-plan.  Exact-token membership on the recorded code, never a substring
# match on free text.
_PLANNED_EXIT_REASONS = frozenset({"SL", "TARGET", "TRAIL_SL"})
# Data-quality codes that genuinely degrade an execution record.  SYNTHETIC is
# deliberately NOT here: it is the normal marker for paper trades, so flagging it
# would report every paper execution as a data-quality divergence.  It is still
# reported as a fact in ``actual.data_quality``.
_DEGRADED_DATA_QUALITY = frozenset({"STALE", "MISSING"})

# Bounded reads — an audit must never grow without limit.
MAX_STATES_PER_INDEX = 4000
MAX_NEWS_PER_SESSION = 200
MAX_TRAPS_PER_SESSION = 200
MAX_NEWS_PER_EPISODE = 4
MAX_TRAPS_PER_EPISODE = 4
# Episodes are the heaviest object in the bundle (identity + expectation +
# market state + comparison + divergence + root causes ≈ 7 KB serialised), and
# the same structure is both stored on AIFinding and sent to the AI providers.
# Six per index/session keeps the episode block comparable to the existing
# execution block; the session-level ``recurrence`` rollup is computed over ALL
# episodes, so capping the detail never hides the session picture, and
# ``episodes_truncated`` states the cap explicitly rather than silently.
MAX_EPISODES_PER_BUNDLE = 6


# ── small helpers ──────────────────────────────────────────────────────────

def _safe(fn, default=None):
    """Evidence must never crash an audit run."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 — evidence layer is fully defensive
        logger.debug("cai.episode: %s", exc)
        return default


def _ist(dt):
    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def _hhmm(dt):
    ist = _ist(dt)
    return ist.strftime("%H:%M") if ist else ""


def _hhmm_ss(dt):
    ist = _ist(dt)
    return ist.strftime("%H:%M:%S") if ist else ""


def _f(value):
    """DecimalField → float, or None.  Never coerces a missing value to 0."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clip(text, limit: int = 200) -> str:
    """Bound a human-readable string so one episode cannot dominate a payload.

    The evidence bundle is serialised into ``AIFinding`` rows (storage) AND sent
    to the AI providers (prompt budget), so narrative text is clipped to a fixed
    length.  Facts (numbers, timestamps, categories) are never clipped.
    """
    s = str(text)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _clipped(items, limit: int = 200, count: int = 3) -> list:
    return [_clip(i, limit) for i in list(items or [])[:count]]


def _state_dict(row):
    if not row:
        return {}
    raw = _safe(
        lambda: json.loads(row.state_json) if isinstance(row.state_json, str) else row.state_json,
        {},
    )
    return raw if isinstance(raw, dict) else {}


def _field(state: dict, domain: str, name: str):
    """Read one ``FieldMeta``-shaped value: ``(value, is_synthetic, freshness)``."""
    dom = state.get(domain)
    if not isinstance(dom, dict):
        return None, False, None
    cell = dom.get(name)
    if not isinstance(cell, dict):
        return None, False, None
    return cell.get("value"), bool(cell.get("is_synthetic")), cell.get("freshness")


def _genuine_value(state: dict, domain: str, name: str):
    """Return a value ONLY when it is genuine (not synthetic / not missing).

    Mirrors ``mbie.trade_memory.outcomes._spot_for_timestamp``'s rejection rule:
    a synthetic or absent price is never treated as an observed fact.
    """
    value, is_synthetic, freshness = _field(state, domain, name)
    if value is None or is_synthetic or freshness == "SYNTHETIC":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ── state injection seam ───────────────────────────────────────────────────

class MarketStateContext:
    """Bounded ``HistoricalMarketState`` reader — a constant 2 queries per session.

    Loads the state series for an index over a bounded window in **one** query,
    plus **one** boundary query for the single newest state *strictly before*
    that window.  Every lookup is then served from memory, so the cost is
    constant in the number of executions and never N+1.

    Why the boundary row exists
    --------------------------
    A window-only preload cannot answer ``latest_before`` for a target that
    falls before the first in-window row.  The canonical
    ``HistoricalMarketState.get_latest_before`` is unbounded and returns the
    genuine earlier state; a window-only reader returned ``None`` and the episode
    then reported "no market state before this instant" for a state that
    demonstrably existed.  Because the boundary row is the maximum state
    strictly before the window start, ``{boundary row} ∪ window`` contains the
    true maximum state strictly before any target in the span

        ``(boundary.timestamp, window_end]``

    so ``latest_before`` is exactly equivalent to the canonical lookup for every
    target in that span — including a target earlier than the first in-window
    row, which is precisely the case a window-only preload got wrong.

    The two documented limits, both outside that span and both safe:

    * A target **earlier than the boundary row** returns ``None``.  The reader
      does not walk back a second step, because that would mean an unbounded
      backwards read.  Unreachable for real anchors: :func:`_session_state_window`
      is built from those anchors less a 2-hour buffer, so every anchor is later
      than the boundary row.
    * A target **beyond the window end** returns the newest state inside the
      window rather than querying forward — an audit must not grow without
      limit, and querying forward would import future evidence.  Also unreachable,
      since the window is built from the anchors plus a 30-minute buffer.

    No look-ahead
    -------------
    ``latest_before`` only ever returns a row whose timestamp is strictly less
    than the target — the boundary row included, which is why it is guarded
    separately below.  A target earlier than the boundary row correctly yields
    ``None`` rather than reading a state from its own future.

    ``series()`` deliberately stays window-only: the boundary row sits outside
    the session window and must not become an in-episode state for the
    crossing scan.
    """

    __slots__ = ("index", "truncated", "_rows", "_ts", "_boundary")

    def __init__(self, index: str, rows, truncated: bool = False, boundary=None):
        self.index = index
        self.truncated = truncated
        self._rows = list(rows or ())
        self._ts = [r.timestamp for r in self._rows]
        self._boundary = boundary

    @classmethod
    def load(cls, index: str, start, end) -> "MarketStateContext":
        from mbie.models import HistoricalMarketState

        if not index or start is None or end is None or end < start:
            # No window to cover — return an empty context rather than issuing a
            # query with unbounded/None bounds.
            return cls(index, [], False)

        def _go():
            qs = HistoricalMarketState.objects.filter(
                index=index, timestamp__gte=start, timestamp__lte=end
            ).order_by("timestamp")
            rows = list(qs[: MAX_STATES_PER_INDEX])
            truncated = len(rows) >= MAX_STATES_PER_INDEX
            # One constant boundary query: the newest state strictly before the
            # window, so a target earlier than the first in-window row resolves
            # to the same row the canonical unbounded lookup returns.
            boundary = (
                HistoricalMarketState.objects.filter(index=index, timestamp__lt=start)
                .order_by("-timestamp")
                .first()
            )
            return cls(index, rows, truncated, boundary)

        return _safe(_go, cls(index, [], False))

    def latest_before(self, target):
        """Latest state strictly before *target* (None when there is none)."""
        if not target:
            return None
        if self._rows:
            i = bisect_left(self._ts, target)
            if i > 0:
                return self._rows[i - 1]
        boundary = self._boundary
        # Strictly-before is enforced for the boundary row too, so a target
        # earlier than the boundary can never read a state from its own future.
        if boundary is not None and boundary.timestamp < target:
            return boundary
        return None

    def series(self, start, end):
        """States observed in ``[start, end]`` (chronological)."""
        if not self._rows:
            return []
        if start is None:
            start = self._ts[0]
        if end is None:
            end = self._ts[-1]
        lo = bisect_left(self._ts, start)
        hi = bisect_right(self._ts, end)
        return self._rows[lo:hi]

    def __len__(self):
        return len(self._rows)


def _session_state_window(trade_memories, signals=None):
    """Time window that covers every anchor of one session.

    Anchors are the linked signal publication times *as well as* the execution
    stamps: a signal generated well before its execution is still an anchor the
    episode reads (``before_signal``), so leaving it out of the window would put
    the "state just before the signal" lookup outside the preload.
    """
    stamps = []
    for tm in trade_memories or ():
        for attr in ("timestamp_requested", "timestamp_executed", "timestamp_closed"):
            value = getattr(tm, attr, None)
            if value is not None:
                stamps.append(value)
    if isinstance(signals, dict):
        signals = signals.values()
    for signal in signals or ():
        value = getattr(signal, "generated_at", None)
        if value is not None:
            stamps.append(value)
    if not stamps:
        return None, None
    lo, hi = min(stamps), max(stamps)
    # A pre-signal buffer so the "state just before the signal" anchor exists,
    # and a post-close buffer so the exit anchor is not the last intraday tick.
    return lo - datetime.timedelta(hours=2), hi + datetime.timedelta(minutes=30)


# ── market-state snapshots ─────────────────────────────────────────────────

def _snapshot(row) -> dict:
    """Compact, provenance-aware snapshot of one HistoricalMarketState row."""
    if not row:
        return {"available": False, "reason": "no market state before this instant"}
    state = _state_dict(row)
    ltp, ltp_synth, ltp_fresh = _field(state, "price", "ltp")
    master, master_synth, _ = _field(state, "signal_context", "master_direction")
    pcr, pcr_synth, _ = _field(state, "options", "pcr")
    max_pain, _, _ = _field(state, "options", "max_pain")
    atm_iv, iv_synth, _ = _field(state, "options", "atm_iv")
    structure, _, _ = _field(state, "market_structure", "structure_type")
    cvd, _, _ = _field(state, "orderflow", "cvd_net")
    safety, _, _ = _field(state, "signal_context", "safety_score")
    completeness, _, _ = _field(state, "data_quality", "data_completeness")

    def _num(value, synth):
        # A synthetic number is reported as such and never as an observed fact.
        if value is None or synth:
            return None
        return _f(value)

    return {
        "available": True,
        "at": _hhmm_ss(row.timestamp),
        "_dt": row.timestamp,
        "ltp": _num(ltp, ltp_synth),
        "ltp_synthetic": bool(ltp_synth) or ltp_fresh == "SYNTHETIC",
        "pcr": _num(pcr, pcr_synth),
        "max_pain": _num(max_pain, False),
        "atm_iv": _num(atm_iv, iv_synth),
        "structure_type": structure if structure is not None else UNKNOWN,
        "cvd_net": _num(cvd, False),
        "master_direction": master if master is not None else UNKNOWN,
        "safety_score": _num(safety, False),
        "data_completeness": completeness if completeness is not None else UNKNOWN,
    }


def _genuine_ltp(row):
    """Genuine (non-synthetic) LTP of a state row, or None."""
    if not row:
        return None
    return _genuine_value(_state_dict(row), "price", "ltp")


# ── MFE / MAE (Phase 2B) ─────────────────────────────────────────────────────
#
# Maximum Favourable / Adverse Excursion over the canonical evidence that
# already exists.  Nothing here synthesises a price, calls a broker, prices an
# option, or reaches for a second data provider.  Evidence that does not exist
# is reported as missing, never approximated:
#
#   * Underlying path  — genuine ``price.ltp`` from ``HistoricalMarketState``
#     across ``MarketStateContext.series(t_executed, t_closed)``.
#   * Option premium   — the executed entry fill and the executed exit fill
#     from ``TradeMemory``.
#
# The single most important fact about this analysis: the evidence base carries
# NO per-contract premium series.  ``HistoricalMarketState.state_json`` holds
# ``price.ltp``, ``options.atm_iv``, ``options.pcr`` and ``options.max_pain`` —
# never a per-contract option LTP.  So the option side is bounded by two fills
# and is reported PARTIAL, never COMPLETE: between the fills nothing was
# observed, and an excursion measured from two points is a bound on the path,
# not the path.  A premium that rose mid-hold and closed flat is invisible here,
# and saying otherwise would be a fabricated fact.

# Observations required before an excursion is reported as a full path.  Two
# points bound the excursion between those two points; three is the first count
# at which something *between* entry and exit was actually observed.
MFE_MAE_FULL_PATH_MIN_OBS = 3

# Quality codes for the section as a whole.  Deliberately a small closed set.
MFE_MAE_COMPLETE = "COMPLETE"
MFE_MAE_PARTIAL = "PARTIAL"
MFE_MAE_INSUFFICIENT = "INSUFFICIENT"
MFE_MAE_UNKNOWN = "UNKNOWN"

# How the entry premium was established.  A partial fill is named as such so the
# entry price is never presented as a clean, fully-confirmed fill.
_ENTRY_SOURCE = {
    "ACTUAL": "ACTUAL_FILL",
    "PARTIAL": "ACTUAL_FILL_PARTIAL",
    "ABSENT": "ABSENT",
}


def _excursion(observations, entry_price, favorable_is_up):
    """Deterministic MFE/MAE over ``(timestamp, price)`` observations.

    ``observations`` may arrive in any order; it is sorted by timestamp here so
    the earliest-extreme tie-break below is a property of the *data*, never of
    the order the caller happened to assemble.  When two observations carry the
    same maximum (or minimum) value, the earliest timestamp wins.

    ``favorable_is_up`` selects which extreme counts as favourable.  It is a
    property of the *position*, not of the data.

    Excursions are measured in the direction of the position.  Displacement is
    ``+1 * (price - entry)`` for an up-betting position and
    ``-1 * (price - entry)`` for a down-betting one, so a favourable move is
    always positive and an adverse one always negative — whatever the thesis.
    Without that sign, a put whose underlying fell 300 points would report
    ``MFE -300`` and read as a loss, and every downstream comparison
    (``MFE <= 0`` meaning "no favourable excursion") would be inverted.
    ``max_favorable_price``/``max_adverse_price`` still report the underlying
    PRICE at each extreme, not the signed displacement.
    """
    if entry_price is None or not observations:
        return None

    ordered = sorted(observations, key=lambda o: (o[0], o[1]))
    sign = 1 if favorable_is_up else -1
    displaced = [(ts, sign * (p - entry_price)) for ts, p in ordered]

    best = max(d for _, d in displaced)
    worst = min(d for _, d in displaced)

    # Earliest timestamp at which the extreme was seen.  ``ordered`` is sorted,
    # so the first match is the earliest one; ``next`` never depends on set or
    # dict ordering.
    ts_fav = next(ts for ts, d in displaced if d == best)
    ts_adv = next(ts for ts, d in displaced if d == worst)
    fav_price = next(p for ts, p in ordered if ts == ts_fav and sign * (p - entry_price) == best)
    adv_price = next(p for ts, p in ordered if ts == ts_adv and sign * (p - entry_price) == worst)

    return {
        "entry_price": _f(entry_price),
        "max_favorable_price": _f(fav_price),
        "max_adverse_price": _f(adv_price),
        "mfe_absolute": _f(best),
        "mfe_percent": _f(best / entry_price * 100) if entry_price else None,
        "mae_absolute": _f(worst),
        "mae_percent": _f(worst / entry_price * 100) if entry_price else None,
        "timestamp_mfe": _hhmm_ss(ts_fav),
        "timestamp_mae": _hhmm_ss(ts_adv),
        "observation_count": len(ordered),
    }


def _status_for(observation_count):
    """Path status from a genuine observation count — a data property only.

    0 or 1  nothing was measured, so nothing can be reported;
    2       the excursion is bounded between two points, but nothing in
            between was observed — a bound, not a path;
    3+      something between entry and exit was actually observed.
    """
    if observation_count < 2:
        return MFE_MAE_INSUFFICIENT
    if observation_count < MFE_MAE_FULL_PATH_MIN_OBS:
        return MFE_MAE_PARTIAL
    return MFE_MAE_COMPLETE


def _option_mfe_mae(tm):
    """MFE/MAE of the option premium, from the executed fills only.

    Both CE and PE are long-premium positions, so favourable is always the
    higher premium — this is NOT directional CE/PE logic.  The direction
    question ("did the underlying go the way the thesis wanted?") belongs to
    the underlying section, not here.
    """
    entry_fill = _f(_safe(lambda: tm.entry_price_actual, None))
    exit_fill = _f(_safe(lambda: tm.exit_price_actual, None))
    partial = bool(_safe(lambda: tm.is_partial_fill, False))
    exit_verified = bool(_safe(lambda: tm.exit_fill_verified, False))

    # An entry price that is present but unverified is still the only recorded
    # entry price; it is reported, and its unverified state is carried in
    # provenance rather than being silently promoted to a confirmed fill.
    observations = []
    if entry_fill is not None:
        observations.append((_safe(lambda: tm.timestamp_executed, None), entry_fill))
    if exit_fill is not None and _safe(lambda: tm.timestamp_closed, None) is not None:
        observations.append((_safe(lambda: tm.timestamp_closed, None), exit_fill))

    if entry_fill is None:
        return {
            "status": MFE_MAE_UNKNOWN,
            "reason": "entry_fill_unavailable",
            "directional_interpretation": "NOT_APPLICABLE",
            "entry_price": None,
            "observation_count": 0,
            "provenance": {
                "entry_source": "ABSENT",
                "entry_verified": False,
                "entry_partial_fill": partial,
                "exit_source": "ACTUAL_FILL" if exit_verified else (
                    "RECORDED_FILL_UNVERIFIED" if exit_fill is not None else "ABSENT"
                ),
                "exit_verified": exit_verified,
                "path_source": "NONE",
                "note": (
                    "No intra-hold premium series exists in the evidence base: "
                    "HistoricalMarketState carries price.ltp / options.atm_iv / "
                    "options.pcr / options.max_pain and no per-contract option LTP. "
                    "The option excursion is therefore bounded by the two executed "
                    "fills, never a measured path."
                ),
            },
        }

    result = _excursion(observations, entry_fill, favorable_is_up=True)
    result["status"] = _status_for(result["observation_count"])
    result["reason"] = {
        MFE_MAE_COMPLETE: "full_premium_path",
        MFE_MAE_PARTIAL: "entry_and_exit_fills_only_no_intra_hold_premium",
        MFE_MAE_INSUFFICIENT: "single_fill_only_nothing_measured",
    }[result["status"]]
    result["directional_interpretation"] = "NOT_APPLICABLE"
    # The entry side has no dedicated "verified" flag on TradeMemory; what it
    # does have is the actual-vs-requested price pair and ``is_partial_fill``.
    # Both are reported so an unconfirmed entry can never read as a clean fill.
    result["provenance"] = {
        "entry_source": _ENTRY_SOURCE.get(
            "PARTIAL" if partial else "ACTUAL" if entry_fill is not None else "ABSENT"
        ),
        "entry_verified": entry_fill is not None and not partial,
        "entry_partial_fill": partial,
        "exit_source": "ACTUAL_FILL" if exit_verified else (
            "RECORDED_FILL_UNVERIFIED" if exit_fill is not None else "ABSENT"
        ),
        "exit_verified": exit_verified,
        "path_source": "NONE",
        "note": "Entry/exit premium are broker fills; they are never market-state prices.",
    }
    return result


def _stale_ltp(row):
    """LTP flagged STALE by the canonical freshness tag, else None.

    A stale price is a genuine price at a genuine instant, so it is not
    discarded — but it is counted and surfaced, because treating it as fresh
    evidence silently would overstate the path.
    """
    if not row:
        return False
    _, _, freshness = _field(_state_dict(row), "price", "ltp")
    return str(freshness or "").upper() == "STALE"


def _earliest_at_or_before_extreme(observations, favorable_is_up):
    """Timestamp of the earliest observation holding the favourable/adverse extreme."""
    if not observations:
        return None
    ordered = sorted(observations, key=lambda o: (o[0], o[1]))
    prices = [p for _, p in ordered]
    extreme = max(prices) if favorable_is_up else min(prices)
    return next(ts for ts, p in ordered if p == extreme)


# ── MFE / MAE: human-trader diagnostics (Phase 2B) ───────────────────────────
#
# A diagnostic is a deterministic READING of the excursion path, kept separate
# from the divergence categories.  Divergences answer "did reality contradict
# the expectation"; diagnostics answer "what does the path look like".  They are
# hypotheses about the trader or the setup, never verdicts, and each one is
# marked POSSIBLE unless the evidence is a plain observation.
#
# No numeric size threshold is introduced anywhere below.  Where a magnitude
# judgement would be needed, the condition is expressed as a sign (0 is the
# definition of "no favourable excursion", not a tuned constant) or as a strict
# ordering on timestamps, and the raw numbers are carried as the evidence.

# Deterministic diagnostic codes.  Reported in this order, so the payload does
# not depend on dict or set iteration order.
MFE_MAE_DIAGNOSTIC_CODES = (
    "DIRECTION_RIGHT_OPTION_WRONG",
    "FAVORABLE_MOVE_NOT_CAPTURED",
    "NO_FAVORABLE_EXCURSION",
    "HIGH_ADVERSE_EXCURSION",
    "EARLY_STOP_POSSIBLE",
    "ENTRY_AFTER_MOVE_POSSIBLE",
    "DATA_INSUFFICIENT",
    "UNKNOWN",
)


def _excursion_readable(mfe_mae) -> bool:
    """Whether either side has enough genuine evidence to read a diagnostic from."""
    opt = mfe_mae.get("option") or {}
    und = mfe_mae.get("underlying") or {}
    return (
        opt.get("status") in (MFE_MAE_PARTIAL, MFE_MAE_COMPLETE)
        or und.get("status") in (MFE_MAE_PARTIAL, MFE_MAE_COMPLETE)
    )


def _mfe_mae_diagnostics(mfe_mae, tm) -> list[dict]:
    """Deterministic diagnostic readings of the excursion path.

    Every entry carries the numbers it was derived from, so a reader can judge
    the reading rather than trust it.  A diagnostic never states a cause: it is
    a POSSIBLE contributor to research, and it is never a reason to change a
    target, a stop, a parameter, or a strategy.
    """
    opt = mfe_mae.get("option") or {}
    und = mfe_mae.get("underlying") or {}

    opt_mfe, opt_mae = opt.get("mfe_absolute"), opt.get("mae_absolute")
    und_mfe, und_mae = und.get("mfe_absolute"), und.get("mae_absolute")

    # The option side is bounded by two fills, so an option reading is a bound,
    # never a path.
    opt_usable = opt.get("status") in (MFE_MAE_PARTIAL, MFE_MAE_COMPLETE)
    und_applied = und.get("directional_interpretation") == "APPLIED"
    und_usable = und_applied and und.get("status") in (MFE_MAE_PARTIAL, MFE_MAE_COMPLETE)

    if not _excursion_readable(mfe_mae):
        reason = "no genuine excursion evidence: "
        if opt.get("status") == MFE_MAE_UNKNOWN:
            reason += "entry premium unavailable; "
        if not und_usable:
            reason += (
                "underlying direction undefined"
                if not und_applied
                else "no genuine underlying ltp in the holding window"
            )
        return [{
            "code": "DATA_INSUFFICIENT",
            "status": "UNKNOWN",
            "evidence": [reason.strip("; ")],
        }]

    out = []

    def _add(code, status, evidence):
        out.append({"code": code, "status": status, "evidence": _clipped(evidence, 200, 3)})

    # DIRECTION_RIGHT_OPTION_WRONG — the underlying went the thesis's way and the
    # premium still closed no better than it filled.  The spec's worked example.
    direction_right = und_usable and und_mfe is not None and und_mfe > 0
    if direction_right and opt_usable and opt_mfe is not None and opt_mfe <= 0:
        _add(
            "DIRECTION_RIGHT_OPTION_WRONG", "POSSIBLE",
            [f"Underlying went the thesis's way ({und.get('direction_thesis')}): "
             f"MFE {und_mfe} ({und.get('mfe_percent')}%) at {und.get('timestamp_mfe')}.",
             f"Option premium MFE {opt_mfe} ({opt.get('mfe_percent')}%) between the "
             f"executed fills {opt.get('entry_price')} → {opt.get('max_favorable_price')}.",
             "POSSIBLE contributor only. No per-contract premium series exists in the "
             "evidence base, so an intra-hold premium move cannot be excluded and no "
             "cause (IV, spread, timing) is asserted."],
        )
        # Same evidence, named from the outcome side.  Both readings are kept
        # because the pair is what the recurrence rollup counts.
        _add(
            "FAVORABLE_MOVE_NOT_CAPTURED", "POSSIBLE",
            [f"Favourable underlying excursion of {und_mfe} "
             f"({und.get('mfe_percent')}%) was not reflected in the premium: "
             f"option MFE {opt_mfe} ({opt.get('mfe_percent')}%).",
             f"Exit premium {opt.get('entry_price')} → {opt.get('max_adverse_price')} "
             f"is a bound between two fills, not a measured premium path.",
             "Research evidence only. This is never a reason to move a target, a "
             "stop, or any parameter."],
        )

    # NO_FAVORABLE_EXCURSION — the underlying never reached a favourable point.
    if und_usable and und_mfe is not None and und_mfe <= 0:
        _add(
            "NO_FAVORABLE_EXCURSION", "OBSERVED",
            [f"Underlying MFE {und_mfe} ({und.get('mfe_percent')}%) against the "
             f"market-state anchor {und.get('entry_price')} — no favourable point "
             f"across {und.get('observation_count')} genuine observation(s).",
             f"Underlying best point {und.get('max_favorable_price')} at "
             f"{und.get('timestamp_mfe')}; option MFE {opt_mfe} "
             f"({opt.get('mfe_percent')}%)."],
        )

    # HIGH_ADVERSE_EXCURSION — the adverse move dominated the holding period.
    # Threshold-free: |MAE| > MFE means the worst moment was worse than the best
    # moment was good.  Comparing the signed values instead would make the
    # condition true for every trade that had any favourable move at all, which
    # would say nothing.  No "large enough to matter" cut-off is invented.
    if und_usable and und_mae is not None and und_mfe is not None \
            and abs(und_mae) > und_mfe:
        _add(
            "HIGH_ADVERSE_EXCURSION", "POSSIBLE",
            [f"Underlying MAE {und_mae} ({und.get('mae_percent')}%) at "
             f"{und.get('timestamp_mae')} against MFE {und_mfe} "
             f"({und.get('mfe_percent')}%) — the adverse excursion dominated.",
             "Descriptive comparison with no invented size threshold. A stop is NOT "
             "called bad here; the comparison only records which side of the "
             "excursion was larger."],
        )

    # EARLY_STOP_POSSIBLE — the worst point came before the exit, so the adverse
    # excursion was already spent when the position closed.  Sequencing only: it
    # does not assert the stop was early, wrong, or avoidable.
    if und_usable and und_mae is not None and und_mae < 0 and und.get("mae_before_close"):
        _add(
            "EARLY_STOP_POSSIBLE", "POSSIBLE",
            [f"Underlying MAE {und_mae} ({und.get('mae_percent')}%) occurred at "
             f"{und.get('timestamp_mae')}, before the close.",
             "The adverse excursion preceded the exit. This records sequencing "
             "evidence only and asserts nothing about the stop being wrong."],
        )

    # ENTRY_AFTER_MOVE_POSSIBLE — the underlying's best point was already behind
    # us at entry.
    if und_usable and und_mfe is not None and und_mfe > 0 and und.get("mfe_before_execution"):
        _add(
            "ENTRY_AFTER_MOVE_POSSIBLE", "POSSIBLE",
            [f"Underlying best point {und_mfe} ({und.get('mfe_percent')}%) at "
             f"{und.get('timestamp_mfe')}, before execution.",
             "POSSIBLE entry-timing hypothesis. It does not assert the entry was "
             "late or that a different entry would have paid."],
        )

    return out


def _attach_excursion_evidence(out, mfe_mae, tm, t_exec, t_close):
    """Append excursion facts to the divergence candidates they belong to.

    This is the only integration point.  It enriches candidates that already
    exist — it never adds one, and never changes their category, ordering or
    timestamp, so ``first_divergence`` keeps exactly the meaning Phase 2A gave
    it.
    """
    und = mfe_mae.get("underlying") or {}
    opt = mfe_mae.get("option") or {}
    if not _excursion_readable(mfe_mae):
        return

    und_applied = und.get("directional_interpretation") == "APPLIED"
    und_usable = und_applied and und.get("status") in (MFE_MAE_PARTIAL, MFE_MAE_COMPLETE)
    opt_usable = opt.get("status") in (MFE_MAE_PARTIAL, MFE_MAE_COMPLETE)

    for cand in out:
        category = cand["category"]
        extra = []
        if category == "UNDERLYING_DIRECTION" and und_usable:
            extra.append(
                f"Excursion path (Phase 2B): underlying MFE {und.get('mfe_absolute')} "
                f"({und.get('mfe_percent')}%) at {und.get('timestamp_mfe')}, MAE "
                f"{und.get('mae_absolute')} ({und.get('mae_percent')}%) at "
                f"{und.get('timestamp_mae')}, from market-state anchor "
                f"{und.get('entry_price')} across {und.get('observation_count')} "
                f"genuine observation(s) with thesis {und.get('direction_thesis')}."
            )
        elif category == "OPTION_PREMIUM_RESPONSE" and opt_usable:
            extra.append(
                f"Excursion path (Phase 2B): premium MFE {opt.get('mfe_absolute')} "
                f"({opt.get('mfe_percent')}%), MAE {opt.get('mae_absolute')} "
                f"({opt.get('mae_percent')}) — bounded by the executed fills "
                f"{opt.get('entry_price')} → {opt.get('max_favorable_price')}, not a "
                f"measured premium path."
            )
            if und_usable:
                extra.append(
                    f"Underlying went favourably by {und.get('mfe_absolute')} while the "
                    f"premium did not ({opt.get('mfe_absolute')}) — a possible "
                    f"contributor, not a cause."
                )
        elif category == "ENTRY_TIMING" and und_usable and und.get("mfe_before_execution"):
            extra.append(
                f"Excursion path (Phase 2B): the underlying's best point "
                f"({und.get('mfe_absolute')} at {und.get('timestamp_mfe')}) was already "
                f"reached before execution — a possible entry-timing contributor, not "
                f"a claim that the entry was late."
            )
        if extra:
            cand["evidence"] = _clipped(list(cand.get("evidence") or []) + extra)


def _underlying_path(ctx, t_exec, t_close):
    """Genuine underlying observations across the holding window, plus a stale count.

    One collector, used by both the excursion and the coverage block, so the two
    can never disagree about what was observed.

    The entry anchor is the newest state *strictly before* execution and the path
    is ``MarketStateContext.series(t_exec, t_close)`` — inclusive on both ends and
    capped by the loaded window, so nothing after the close is ever read.  A
    synthetic or absent price is excluded from the factual excursion entirely;
    a stale one is kept (it is a real price at a real instant) and counted, so
    it can be reported rather than passed off as fresh.
    """
    anchor_row = ctx.latest_before(t_exec)
    observations, stale = [], 0
    if anchor_row is not None and _genuine_ltp(anchor_row) is not None:
        observations.append((anchor_row.timestamp, _genuine_ltp(anchor_row)))
        if _stale_ltp(anchor_row):
            stale += 1
    for row in ctx.series(t_exec, t_close):
        ltp = _genuine_ltp(row)
        if ltp is None:
            continue
        observations.append((row.timestamp, ltp))
        if _stale_ltp(row):
            stale += 1
    return observations, stale


def _underlying_mfe_mae(ctx, t_exec, t_close, trade_type):
    """MFE/MAE of the underlying across the holding window.

    Direction comes from the traded leg, through the single authoritative
    mapping (``mbie.trade_memory.outcomes.option_type_direction``) already used
    by the outcome classifier: ``CE`` bets UP, ``PE`` bets DOWN, anything else
    has undefined direction semantics and is reported UNKNOWN — never guessed.
    """
    thesis = _side_label(option_type_direction(trade_type))

    if ctx is None or t_exec is None or t_close is None:
        return {
            "status": MFE_MAE_UNKNOWN,
            "reason": "missing_market_state_context_or_holding_window",
            "direction_thesis": thesis,
            "directional_interpretation": "UNKNOWN",
            "entry_price": None,
            "observation_count": 0,
        }

    # Entry anchor: the newest genuine state STRICTLY BEFORE execution.  This is
    # observed market state, not a fill, and is labelled as such below.
    # The path is ``series(t_exec, t_close)``, inclusive on both ends and bounded
    # by the window the context was loaded for, so no observation after the close
    # can appear and the audit never imports future evidence.
    observations, stale = _underlying_path(ctx, t_exec, t_close)
    anchor_present = bool(ctx.latest_before(t_exec) is not None and _genuine_ltp(
        ctx.latest_before(t_exec)) is not None)

    if not observations:
        return {
            "status": MFE_MAE_INSUFFICIENT,
            "reason": "no_genuine_ltp_in_holding_window",
            "direction_thesis": thesis,
            "directional_interpretation": "APPLIED" if thesis in ("UP", "DOWN") else "UNKNOWN",
            "entry_price": None,
            "observation_count": 0,
            "stale_observation_count": stale,
        }

    # An undefined thesis still yields the raw excursion, deterministically
    # referenced UP, but it is explicitly marked so no consumer can read the
    # favourable/adverse labels as meaningful.
    favorable_is_up = thesis != "DOWN"

    result = _excursion(observations, observations[0][1], favorable_is_up=favorable_is_up)
    result["status"] = _status_for(result["observation_count"])
    result["reason"] = {
        MFE_MAE_COMPLETE: "genuine_ltp_path",
        MFE_MAE_PARTIAL: "entry_anchor_plus_single_observation",
        MFE_MAE_INSUFFICIENT: "single_genuine_observation_nothing_measured",
    }[result["status"]]
    result["direction_thesis"] = thesis
    result["directional_interpretation"] = (
        "APPLIED" if thesis in ("UP", "DOWN") else "UNKNOWN"
    )
    result["stale_observation_count"] = stale
    # Ordering facts, decided here where the real datetimes exist.  The payload
    # carries these booleans rather than re-deriving order from a formatted
    # string, so no consumer has to parse HH:MM:SS back into a datetime.
    mfe_dt = _earliest_at_or_before_extreme(observations, favorable_is_up=favorable_is_up)
    mae_dt = _earliest_at_or_before_extreme(observations, favorable_is_up=not favorable_is_up)
    result["mfe_before_execution"] = mfe_dt is not None and mfe_dt < t_exec
    result["mae_before_close"] = mae_dt is not None and mae_dt < t_close
    result["provenance"] = {
        "entry_source": "MARKET_STATE" if anchor_present else "ABSENT",
        "entry_verified": False,
        "exit_source": "MARKET_STATE",
        "exit_verified": False,
        "path_source": "HISTORICAL_MARKET_STATE",
        "note": (
            "Underlying reference is observed market state (price.ltp), never a "
            "broker fill. Entry anchor is the newest state strictly before "
            "execution; the path is MarketStateContext.series(t_executed, "
            "t_closed), inclusive, so nothing after the close is read."
        ),
    }
    return result


def _coverage(stamps):
    """Window actually spanned by genuine observations."""
    if not stamps:
        return {"start": None, "end": None, "seconds": 0, "sample_count": 0}
    ordered = sorted(stamps)
    start, end = ordered[0], ordered[-1]
    return {
        "start": _hhmm_ss(start),
        "end": _hhmm_ss(end),
        "seconds": int((end - start).total_seconds()),
        "sample_count": len(ordered),
    }


def _build_mfe_mae_section(tm, ctx):
    """The episode's deterministic MFE/MAE section.

    Everything is read from the TradeMemory row and the already-loaded
    ``MarketStateContext``, so the analysis issues no database query of its own
    and cannot diverge from the evidence the episode already resolved.
    """
    option = _option_mfe_mae(tm)
    underlying = _underlying_mfe_mae(
        ctx,
        _safe(lambda: tm.timestamp_executed, None),
        _safe(lambda: tm.timestamp_closed, None),
        _safe(lambda: tm.trade_type, None),
    )

    option_status = option.get("status")
    underlying_status = underlying.get("status")
    if option_status == MFE_MAE_COMPLETE or underlying_status == MFE_MAE_COMPLETE:
        status = MFE_MAE_COMPLETE
    elif MFE_MAE_PARTIAL in (option_status, underlying_status):
        status = MFE_MAE_PARTIAL
    elif MFE_MAE_INSUFFICIENT in (option_status, underlying_status):
        status = MFE_MAE_INSUFFICIENT
    else:
        status = MFE_MAE_UNKNOWN

    # Path coverage belongs to the underlying — the only side with a series.  It
    # is the window actually spanned by genuine observations, so a path that
    # moved nowhere still reports its true duration.
    if ctx is None:
        coverage = _coverage([])
    else:
        stamps, _stale = _underlying_path(
            ctx,
            _safe(lambda: tm.timestamp_executed, None),
            _safe(lambda: tm.timestamp_closed, None),
        )
        coverage = _coverage([ts for ts, _price in stamps])

    stale = int(underlying.get("stale_observation_count") or 0)
    section = {
        "status": status,
        "option": option,
        "underlying": underlying,
        "coverage": coverage,
        "quality": {
            # A path that leaned on a STALE observation is not a clean full
            # path, so it is never reported as complete — that is what keeps
            # stale data from being silently treated as fresh.
            "complete": status == MFE_MAE_COMPLETE and stale == 0,
            "option_premium_path_available": False,
            "stale_observation_count": stale,
            "reason": (
                "underlying_genuine_path_with_stale_observations"
                if stale
                else "underlying_genuine_path"
                if underlying_status in (MFE_MAE_COMPLETE, MFE_MAE_PARTIAL)
                else "insufficient_evidence"
            ),
        },
    }
    # Diagnostics are read off the finished section, so the numbers a reading
    # cites and the numbers the section reports cannot drift apart.
    section["diagnostics"] = _mfe_mae_diagnostics(section, tm)
    return section


# ── news / trap linkage (read-only, timestamp-window joins) ─────────────────

def _load_session_news(session_date):
    from marketdata.models import MarketNews

    def _go():
        day_start = IST.localize(datetime.datetime.combine(session_date, datetime.time.min))
        day_end = day_start + datetime.timedelta(days=1)
        rows = list(
            MarketNews.objects.filter(published_dt__gte=day_start, published_dt__lt=day_end)
            .order_by("published_dt")[:MAX_NEWS_PER_SESSION]
        )
        return [
            {
                "_dt": r.published_dt,
                "at": _hhmm(r.published_dt),
                "title": (r.title or "")[:160],
                "sentiment": r.sentiment or UNKNOWN,
                "impact": _f(r.impact_score),
                "sectors": (r.sectors or [])[:5],
            }
            for r in rows
        ]

    return _safe(_go, [])


def _load_session_traps(index: str, session_date):
    from traps.models import TrapSignal

    def _go():
        day_start = IST.localize(datetime.datetime.combine(session_date, datetime.time.min))
        day_end = day_start + datetime.timedelta(days=1)
        rows = list(
            TrapSignal.objects.filter(
                index=index, created_at__gte=day_start, created_at__lt=day_end
            ).order_by("created_at")[:MAX_TRAPS_PER_SESSION]
        )
        return [
            {
                "_dt": r.created_at,
                "at": _hhmm(r.created_at),
                "trap_type": r.trap_type or UNKNOWN,
                "action": getattr(r, "action", "") or UNKNOWN,
                "status": getattr(r, "status", "") or UNKNOWN,
                "confidence": _f(getattr(r, "confidence", None)),
                "spot": _f(getattr(r, "spot", None)),
            }
            for r in rows
        ]

    return _safe(_go, [])


def _window_links(rows, start, end, limit):
    """Rows whose timestamp falls inside the episode window, oldest first."""
    if not rows or start is None or end is None or end < start:
        return []
    return [r for r in rows if start <= r["_dt"] <= end][:limit]


def _public(row: dict) -> dict:
    """Strip private join/sort keys before a structure leaves this module."""
    return {k: v for k, v in row.items() if not k.startswith("_")}


# ── expected vs actual ─────────────────────────────────────────────────────

def _cmp(dimension, expected, actual, result, note=""):
    return {
        "dimension": dimension,
        "expected": expected,
        "actual": actual,
        "result": result,
        "note": _clip(note),
    }


def _expected_direction(signal) -> str:
    """What the linked signal expected the UNDERLYING to do.

    Read from the signal's own direction only.  An unlinked execution has no
    recorded expectation, so it stays UNKNOWN — the trade's own requested side
    is not evidence of what was expected.
    """
    if signal is None:
        return UNKNOWN
    if signal.direction == "CE":
        return "UP"
    if signal.direction == "PE":
        return "DOWN"
    return UNKNOWN


def _side_label(direction) -> str:
    """UP / DOWN → as-is; anything else (including the canonical ``None``) → UNKNOWN."""
    return direction if direction in ("UP", "DOWN") else UNKNOWN


def _traded_side_direction(tm) -> str:
    """Direction the trade itself bet on, from the recorded option type.

    Delegates to the authoritative classifier's mapping
    (``mbie.trade_memory.outcomes.option_type_direction``) so there is exactly one
    definition of CE/PE → UP/DOWN in the project.  A leg type outside CE/PE
    (missing, empty, FUT, or unrecognised) has UNDEFINED direction semantics and
    is reported as UNKNOWN — it is never treated as a put/down side.
    """
    return _side_label(option_type_direction(_safe(lambda: tm.trade_type, None)))


def _actual_direction(tm, entry_ltp, exit_ltp) -> str:
    """What the underlying actually did, from genuine state prices only."""
    if entry_ltp is None or exit_ltp is None:
        return UNKNOWN
    if exit_ltp > entry_ltp:
        return "UP"
    if exit_ltp < entry_ltp:
        return "DOWN"
    return "UNCHANGED"


def _expected_vs_actual(tm, signal, classification, actual_dir, entry_ltp, exit_ltp,
                        option_move_pct, snapshots) -> list:
    comparisons = []
    signal_dir = signal.direction if signal is not None else UNKNOWN

    # 1. Did the trade taken match the direction the signal asked for?
    trade_dir = tm.trade_type or UNKNOWN
    if signal is None:
        comparisons.append(
            _cmp("trade_direction", UNKNOWN, trade_dir, UNKNOWN,
                 "No linked signal — the expectation is unrecorded.")
        )
    else:
        ok = trade_dir == signal_dir
        comparisons.append(
            _cmp("trade_direction", signal_dir, trade_dir, MATCH if ok else DIVERGENCE,
                 "Executed side vs the linked signal's side.")
        )

    # 2. Did the underlying move the way the signal expected?
    exp_dir = _expected_direction(signal)
    if exp_dir == UNKNOWN or actual_dir == UNKNOWN:
        comparisons.append(
            _cmp("underlying_direction", exp_dir, actual_dir, UNKNOWN,
                 "Insufficient genuine market state to confirm the underlying move.")
        )
    else:
        ok = exp_dir == actual_dir
        comparisons.append(
            _cmp("underlying_direction", exp_dir, actual_dir, MATCH if ok else DIVERGENCE,
                 "Genuine spot at entry vs at close.")
        )

    # 3. Did the option premium respond to its own direction?  A premium that
    #    did not follow its direction is the textbook "bad luck vs bad decision"
    #    separator and is pure arithmetic — no model involved.
    #    The traded side comes from the canonical leg-type mapping, so an
    #    unsupported/empty leg type has no expected side at all and reports
    #    UNKNOWN instead of being scored against an assumed put.
    if option_move_pct is None or actual_dir == UNKNOWN:
        comparisons.append(
            _cmp("option_premium_response", "premium follows trade side", UNKNOWN, UNKNOWN,
                 "Entry and/or exit premium not both recorded.")
        )
    else:
        side = _traded_side_direction(tm)
        if side == UNKNOWN:
            comparisons.append(
                _cmp(
                    "option_premium_response",
                    UNKNOWN,
                    f"{option_move_pct:+.2f}%",
                    UNKNOWN,
                    f"Traded leg type {trade_dir!r} has no defined direction semantics, so "
                    "there is no expected side to judge the premium against.",
                )
            )
        else:
            responded = (option_move_pct > 0) if side == "UP" else (option_move_pct < 0)
            comparisons.append(
                _cmp(
                    "option_premium_response",
                    "premium follows trade side",
                    f"{option_move_pct:+.2f}%",
                    MATCH if responded else DIVERGENCE,
                    "Recorded entry vs exit premium.",
                )
            )

    # 4. Was the entry inside the band the signal published?
    entry_actual = _f(tm.entry_price_actual)
    lo = _f(signal.entry_lo) if signal is not None else None
    hi = _f(signal.entry_hi) if signal is not None else None
    if entry_actual is None:
        comparisons.append(
            _cmp("entry_price_band", _band(lo, hi), UNKNOWN, UNKNOWN,
                 "Actual entry price not recorded.")
        )
    elif lo is None or hi is None:
        comparisons.append(
            _cmp("entry_price_band", _band(lo, hi), entry_actual, UNKNOWN,
                 "Linked signal published no entry band.")
        )
    else:
        inside = lo <= entry_actual <= hi
        comparisons.append(
            _cmp("entry_price_band", _band(lo, hi), entry_actual,
                 MATCH if inside else DIVERGENCE,
                 "Inside the published entry band." if inside
                 else "Filled outside the published entry band.")
        )

    # 5. Did the executed stop match the signal's stop?
    sl_signal = _f(signal.stop_loss) if signal is not None else None
    sl_exec = _f(tm.sl_price_requested)
    if sl_signal is None or sl_exec is None:
        comparisons.append(
            _cmp("sl_discipline", sl_signal, sl_exec, UNKNOWN,
                 "Signal stop and/or executed stop not recorded.")
        )
    else:
        ok = abs(sl_signal - sl_exec) < 0.01
        comparisons.append(
            _cmp("sl_discipline", sl_signal, sl_exec, MATCH if ok else DIVERGENCE,
                 "Planned stop vs the stop actually requested on the leg.")
        )

    # 6. Did the exit happen where the plan defined it?
    reason = (tm.exit_reason or "").upper()
    if not reason:
        comparisons.append(
            _cmp("exit_alignment", "bracket exit (SL/TARGET)", UNKNOWN, UNKNOWN,
                 "No exit reason recorded.")
        )
    else:
        planned = reason in _PLANNED_EXIT_REASONS
        comparisons.append(
            _cmp(
                "exit_alignment",
                "bracket exit (SL/TARGET)",
                reason,
                MATCH if planned else DIVERGENCE,
                "Exit followed a defined bracket level." if planned
                else "Exit was taken off the bracket (time/forced/manual path) — stated as an "
                     "observed deviation, not a cause of the result.",
            )
        )

    return comparisons


def _band(lo, hi):
    if lo is None or hi is None:
        return UNKNOWN
    return f"{lo}-{hi}"


def _result_of(comparisons, dimension):
    for row in comparisons:
        if row["dimension"] == dimension:
            return row["result"]
    return UNKNOWN


# ── timeline ───────────────────────────────────────────────────────────────

def _timeline(tm, signal, snapshots) -> list:
    events = []
    if signal is not None and signal.generated_at:
        events.append(
            {
                "at": _hhmm(signal.generated_at),
                "_dt": signal.generated_at,
                "stage": "SIGNAL",
                "detail": f"Signal published ({signal.direction}, {signal.outcome or 'PENDING'}).",
            }
        )
    for stage, attr, label in (
        ("ENTRY_REQUESTED", "timestamp_requested", "Order requested"),
        ("ENTRY", "timestamp_executed", "Entry filled"),
        ("SL_TRIGGERED", "timestamp_sl_triggered", "Stop-loss triggered"),
        ("T1_TRIGGERED", "timestamp_target1_triggered", "First target triggered"),
        ("T2_TRIGGERED", "timestamp_target2_triggered", "Second target triggered"),
        ("EXIT", "timestamp_closed", "Position closed"),
    ):
        stamp = _safe(lambda a=attr: getattr(tm, a, None), None)
        if stamp:
            events.append({"at": _hhmm(stamp), "_dt": stamp, "stage": stage, "detail": label})
    for name in ("before_signal", "at_entry", "near_exit"):
        snap = snapshots.get(name) or {}
        if snap.get("available"):
            events.append(
                {
                    "at": snap["at"][:5],
                    "_dt": snap.get("_dt"),
                    "stage": f"STATE_{name.upper()}",
                    "detail": _clip(
                        f"Market state ltp={snap.get('ltp')} iv={snap.get('atm_iv')} "
                        f"structure={snap.get('structure_type')}", 160),
                }
            )
    # Chronological, with a stable secondary key so equal stamps never reorder.
    events.sort(key=lambda e: (e["_dt"] or datetime.datetime.min.replace(tzinfo=IST),
                               e["stage"], e["at"]))
    return [{k: v for k, v in e.items() if not k.startswith("_")} for e in events]


# ── divergence candidates ──────────────────────────────────────────────────

def _first_wrong_side(ctx, entry_ltp, trade_type, t_exec, t_close):
    """Earliest genuine state that moved against the traded side.

    This is the closest deterministic answer to "when did it start going wrong".
    Returns the timestamp, or None when no state contradicts the side.

    An undefined traded side (unsupported/empty leg type) returns None, which
    anchors the divergence at close with an explicit "no intermediate state
    available" note.  It must never fall back to a put side, or a rising
    underlying would be reported as having crossed against a side that was never
    recorded.
    """
    if ctx is None or entry_ltp is None or t_exec is None or t_close is None:
        return None
    side = _side_label(option_type_direction(trade_type))
    if side == UNKNOWN:
        return None
    want_up = side == "UP"

    def _wrong(price):
        return price < entry_ltp if want_up else price > entry_ltp

    for row in ctx.series(t_exec, t_close):
        price = _genuine_ltp(row)
        if price is not None and _wrong(price):
            return row.timestamp
    return None


def _candidates(tm, signal, classification, comparisons, snapshots, ctx,
                entry_ltp, exit_ltp, news, traps, mfe_mae):
    """Every observable divergence, each with the timestamp it was first seen."""
    out = []
    t_exec = _safe(lambda: tm.timestamp_executed, None)
    t_close = _safe(lambda: tm.timestamp_closed, None)

    def _add(at, category, stage, expected, actual, evidence, causal="observed",
             linkage_only=False, confidence=LOW):
        out.append(
            {
                "at": _hhmm(at),
                "_dt": at,
                "category": category,
                "stage": stage,
                "expected": expected,
                "actual": actual,
                "evidence": _clipped(evidence),
                "causal_status": causal,
                "linkage_only": linkage_only,
                "confidence": confidence,
            }
        )

    # DATA_QUALITY — degraded execution record.  Paper/synthetic trades are
    # reported as a fact but never flagged as a divergence (see module notes).
    quality = (tm.data_quality or "").upper()
    if quality in _DEGRADED_DATA_QUALITY:
        _add(
            t_exec or t_close, "DATA_QUALITY", "ENTRY",
            "GENUINE", quality,
            [f"TradeMemory.data_quality={quality}"],
            confidence=HIGH,
        )

    # EXECUTION — fill-level facts only, no inference.
    if tm.is_partial_fill:
        _add(
            t_exec, "EXECUTION", "ENTRY", "full fill", "partial fill",
            [f"entry_qty_actual={tm.entry_qty_actual} of {tm.entry_qty_requested}"],
            confidence=HIGH,
        )
    if not tm.exit_fill_verified and not tm.is_synthetic:
        _add(
            t_close, "EXECUTION", "EXIT", "verified exit fill", "unverified",
            ["exit_fill_verified=False on a live execution"],
            confidence=HIGH,
        )

    # SIGNAL_DIRECTION — the signal layer's own resolution of the direction the
    # trade actually took.  Stated at the signal's timestamp.
    if (
        signal is not None
        and signal.outcome == "LOSS"
        and signal.direction == tm.trade_type
    ):
        _add(
            signal.generated_at, "SIGNAL_DIRECTION", "SIGNAL",
            f"{signal.direction} came true", "signal resolved LOSS",
            [f"TradeSignal#{signal.id} outcome=LOSS direction={signal.direction}"],
            confidence=HIGH,
        )

    # ENTRY_TIMING — fill against the published band.
    if _result_of(comparisons, "entry_price_band") == DIVERGENCE:
        row = next(r for r in comparisons if r["dimension"] == "entry_price_band")
        _add(
            t_exec, "ENTRY_TIMING", "ENTRY", row["expected"], row["actual"],
            [row["note"]],
            confidence=HIGH,
        )

    # IV — observed implied-volatility change between entry and exit.
    at_entry = snapshots.get("at_entry") or {}
    near_exit = snapshots.get("near_exit") or {}
    iv_in, iv_out = at_entry.get("atm_iv"), near_exit.get("atm_iv")
    if iv_in is not None and iv_out is not None and iv_out < iv_in:
        _add(
            t_close, "IV", "EXIT", f"atm_iv {iv_in} at entry", f"atm_iv {iv_out} at exit",
            [f"atm_iv contracted {round(iv_out - iv_in, 2)} over the episode"],
            confidence=MEDIUM,
        )

    # OPTION_PREMIUM_RESPONSE — arithmetic only.
    if _result_of(comparisons, "option_premium_response") == DIVERGENCE:
        row = next(r for r in comparisons if r["dimension"] == "option_premium_response")
        _add(
            t_close, "OPTION_PREMIUM_RESPONSE", "EXIT", row["expected"], row["actual"],
            [row["note"]],
            confidence=HIGH,
        )

    # UNDERLYING_DIRECTION — anchored at the first state that went the wrong way.
    # The trigger is the AUTHORITATIVE execution layer's own verdict
    # (``direction_correct is False``), which is defined against the traded side,
    # so this stays observable even when no signal recorded an expectation.  The
    # "expected" side is then the trade's own side — a recorded fact — and is
    # labelled as such rather than presented as a signal expectation.
    if (
        _result_of(comparisons, "underlying_direction") == DIVERGENCE
        or classification.get("direction_correct") is False
    ):
        crossed = _first_wrong_side(ctx, entry_ltp, tm.trade_type, t_exec, t_close)
        actual = snapshots.get("at_entry") or {}
        exit_snap = snapshots.get("near_exit") or {}
        exp_dir = _expected_direction(signal)
        if exp_dir == UNKNOWN:
            exp_dir = _traded_side_direction(tm)
            expected_note = " (traded side — no signal expectation recorded)"
        else:
            expected_note = ""
        _add(
            crossed or t_close, "UNDERLYING_DIRECTION", "HOLD",
            f"{exp_dir}{expected_note}",
            f"{_actual_direction(tm, entry_ltp, exit_ltp)} (entry ltp {actual.get('ltp')}"
            f" → close ltp {exit_snap.get('ltp')})",
            [
                "Genuine spot moved against the traded side."
                + (" First observed at the timestamp above." if crossed
                   else " No intermediate state available — anchored at close.")
            ],
            confidence=HIGH,
        )

    # EXIT — off-bracket exit path, stated as an observed deviation only.
    if _result_of(comparisons, "exit_alignment") == DIVERGENCE:
        row = next(r for r in comparisons if r["dimension"] == "exit_alignment")
        _add(
            t_close, "EXIT", "EXIT", row["expected"], row["actual"], [row["note"]],
            confidence=MEDIUM,
        )

    # NEWS / TRAP — timestamp-window links only.  Never causal.
    for n in news:
        _add(
            n["_dt"], "NEWS", "SESSION",
            "no linked news in the episode window",
            f"{n['title']} ({n['sentiment']}, impact {n['impact']})",
            [f"MarketNews published {n['at']} — inside the episode window; "
             "timestamp link only, causality not established."],
            causal="possible", linkage_only=True, confidence=LOW,
        )
    for t in traps:
        _add(
            t["_dt"], "TRAP", "SESSION",
            "no linked trap signal in the episode window",
            f"{t['trap_type']} ({t['action']}, status {t['status']})",
            [f"TrapSignal created {t['at']} — inside the episode window; "
             "timestamp link only, causality not established."],
            causal="possible", linkage_only=True, confidence=LOW,
        )

    # ── Phase 2B: excursion evidence attached to the EXISTING divergences ───
    #
    # MFE/MAE does not open a second divergence engine and does not compete for
    # ``first_divergence``.  The path is evidence for the categories the episode
    # already reports: it says *how far* the underlying went and *when*, which is
    # what turns "the underlying diverged" into a measurable excursion.  Adding
    # parallel excursion categories would have reordered the first divergence that
    # Phase 2A already defines, so the metrics are attached as evidence instead.
    _attach_excursion_evidence(
        out, mfe_mae, tm, _safe(lambda: tm.timestamp_executed, None), t_close,
    )

    out.sort(key=lambda c: (c["_dt"] or datetime.datetime.min.replace(tzinfo=IST),
                            _PRIORITY.get(c["category"], 99)))
    return out


def _first_divergence(candidates) -> dict:
    """Earliest observable divergence.  A later one never replaces it."""
    if not candidates:
        return {
            "category": UNKNOWN,
            "at": "",
            "stage": "",
            "expected": UNKNOWN,
            "actual": UNKNOWN,
            "evidence": ["No observable divergence could be established from the "
                         "available canonical evidence."],
            "causal_status": "unknown",
            "linkage_only": False,
            "confidence": UNKNOWN,
            "alternatives_considered": 0,
            "candidates_total": 0,
        }
    first = candidates[0]
    return {
        "category": first["category"],
        "at": first["at"],
        "stage": first["stage"],
        "expected": first["expected"],
        "actual": first["actual"],
        "evidence": first["evidence"],
        "causal_status": first["causal_status"],
        "linkage_only": first["linkage_only"],
        "confidence": first["confidence"],
        "alternatives_considered": len(candidates) - 1,
        "candidates_total": len(candidates),
    }


# ── decision quality ───────────────────────────────────────────────────────

def _decision_quality(tm, signal, classification, comparisons, first_divergence) -> dict:
    """BAD_DECISION / POSSIBLE_BAD_DECISION / POSSIBLE_BAD_LUCK / UNKNOWN.

    The only route to BAD_DECISION requires TWO independent authoritative layers
    to agree that the direction failed (execution layer: direction did not come
    true; signal layer: the linked signal resolved LOSS for the traded side).
    Anything weaker is reported as *possible* or UNKNOWN — an episode never
    asserts intent.
    """
    outcome = classification.get("outcome")
    aligned = classification.get("direction_correct")
    signal_lost = (
        signal is not None
        and signal.outcome == "LOSS"
        and signal.direction == tm.trade_type
    )
    basis = []

    if outcome == "LOSS" and aligned is False and signal_lost:
        basis = [
            "Execution layer: the underlying did not move in the traded direction.",
            "Signal layer: the linked signal resolved LOSS for the same side.",
            "Both authoritative layers agree the direction failed — a bad-direction "
            "decision is the best-supported reading (causality is not claimed).",
        ]
        return {"classification": "BAD_DECISION", "basis": _clipped(basis, 240, 5)}

    if outcome == "LOSS" and aligned is False:
        basis = [
            "Execution layer: the underlying did not move in the traded direction.",
            "Signal layer did not independently resolve LOSS for this side "
            "(unlinked, undecided or resolved differently).",
            "The direction failed but the evidence does not separate a bad decision "
            "from an adverse regime — reported as possible.",
        ]
        return {"classification": "POSSIBLE_BAD_DECISION", "basis": _clipped(basis, 240, 5)}

    if outcome == "DIRECTION_WIN_LOSS":
        basis = [
            "The underlying moved in the traded direction, yet the option leg closed "
            "at a loss after costs.",
            "Premium response, entry timing, volatility change or spread may explain "
            "it; the episode does not choose between them.",
            "This pattern is consistent with bad luck / adverse option mechanics, "
            "not with a wrong direction.",
        ]
        return {"classification": "POSSIBLE_BAD_LUCK", "basis": _clipped(basis, 240, 5)}

    basis = [
        f"Execution outcome is {outcome}; insufficient evidence to separate a bad "
        "decision from bad luck."
    ]
    if first_divergence.get("category") in ("DATA_QUALITY", "EXECUTION"):
        basis.append(
            f"First divergence is {first_divergence['category']} — the record itself is "
            "degraded, so no decision-quality claim is made."
        )
    return {"classification": UNKNOWN, "basis": _clipped(basis, 240, 5)}


# ── root-cause candidates ──────────────────────────────────────────────────

def _root_causes(comparisons, first_divergence, snapshots, decision) -> list:
    """Deterministic candidate list, most directly evidenced first.

    Every entry separates WHAT was observed from how strongly it is believed to
    have contributed.  Nothing here is a causal conclusion.
    """
    out = []
    seen = set()

    def _add(ctype, evidence, confidence, causal):
        if ctype in seen:
            return
        seen.add(ctype)
        out.append(
            {
                "type": ctype,
                "evidence": _clipped(evidence),
                "confidence": confidence,
                "causal_status": causal,
            }
        )

    entry_snap = snapshots.get("at_entry") or {}
    exit_snap = snapshots.get("near_exit") or {}
    if entry_snap.get("master_direction") not in (None, UNKNOWN) or exit_snap.get(
        "master_direction"
    ) not in (None, UNKNOWN):
        _add(
            "MARKET_STRUCTURE",
            [
                f"structure_type at entry={entry_snap.get('structure_type')}, "
                f"at exit={exit_snap.get('structure_type')}",
                f"master_direction at entry={entry_snap.get('master_direction')}, "
                f"at exit={exit_snap.get('master_direction')}",
            ],
            MEDIUM,
            "possible",
        )
    if entry_snap.get("pcr") is not None and exit_snap.get("pcr") is not None:
        _add(
            "OPTION_ACTIVITY",
            [f"pcr at entry={entry_snap.get('pcr')}, at exit={exit_snap.get('pcr')}; "
             f"max_pain at exit={exit_snap.get('max_pain')}"],
            MEDIUM,
            "possible",
        )
    iv_in, iv_out = entry_snap.get("atm_iv"), exit_snap.get("atm_iv")
    if iv_in is not None and iv_out is not None:
        _add(
            "IMPLIED_VOLATILITY",
            [f"atm_iv {iv_in} at entry → {iv_out} at exit"],
            MEDIUM if iv_out < iv_in else LOW,
            "possible",
        )
    if entry_snap.get("cvd_net") is not None or exit_snap.get("cvd_net") is not None:
        _add(
            "ORDER_FLOW",
            [f"cvd_net at entry={entry_snap.get('cvd_net')}, "
             f"at exit={exit_snap.get('cvd_net')}"],
            MEDIUM,
            "possible",
        )

    for row in comparisons:
        if row["result"] != DIVERGENCE:
            continue
        if row["dimension"] == "entry_price_band":
            _add(
                "ENTRY_TIMING",
                [f"filled at {row['actual']} against the published band {row['expected']}"],
                HIGH,
                "observed",
            )
        elif row["dimension"] == "option_premium_response":
            _add(
                "PREMIUM_DECAY",
                [f"premium moved {row['actual']} against the traded side"],
                HIGH,
                "observed",
            )
        elif row["dimension"] == "underlying_direction":
            _add(
                "DIRECTION_SELECTION",
                [f"underlying moved {row['actual']} against the {row['expected']} expectation"],
                HIGH,
                "observed",
            )
        elif row["dimension"] == "exit_alignment":
            _add(
                "EXIT_DISCIPLINE",
                [f"exit recorded as {row['actual']} instead of a bracket level"],
                MEDIUM,
                "observed",
            )
        elif row["dimension"] == "sl_discipline":
            _add(
                "RISK_PLAN_DEVIATION",
                [f"executed stop {row['actual']} vs planned stop {row['expected']}"],
                HIGH,
                "observed",
            )

    fd = first_divergence
    if fd.get("category") in ("DATA_QUALITY", "EXECUTION"):
        _add(
            "RECORD_INTEGRITY",
            list(fd.get("evidence") or []),
            HIGH,
            "observed",
        )
    if fd.get("linkage_only"):
        _add(
            "SESSION_CONTEXT",
            [f"{fd.get('category')} linked by timestamp window only: "
             f"{'; '.join(fd.get('evidence') or [])}"],
            LOW,
            "possible",
        )
    if decision["classification"] == "POSSIBLE_BAD_LUCK":
        _add(
            "OPTION_MECHANICS",
            ["Underlying direction came true but the option leg lost money after costs"],
            MEDIUM,
            "possible",
        )
    if not out:
        _add(
            "INSUFFICIENT_EVIDENCE",
            ["No divergence could be established from the canonical evidence available."],
            UNKNOWN,
            "unknown",
        )
    return out


# ── episode construction ───────────────────────────────────────────────────

def _episode_id(tm) -> str:
    digest = hashlib.sha256(
        "|".join(
            [
                str(tm.trade_id or ""),
                str(tm.index or ""),
                str(_safe(lambda: tm.timestamp_executed, None) or ""),
                str(_safe(lambda: tm.timestamp_closed, None) or ""),
            ]
        ).encode("utf-8")
    ).hexdigest()[:12]
    return f"EP-{digest}"


def build_trade_episode(tm, classification: dict, signal, state_ctx: "MarketStateContext",
                        news=(), traps=()) -> dict:
    """Build one immutable, JSON-safe TradeEpisode from canonical rows only."""
    t_signal = _safe(lambda: signal.generated_at, None) if signal is not None else None
    t_requested = _safe(lambda: tm.timestamp_requested, None)
    t_executed = _safe(lambda: tm.timestamp_executed, None)
    t_closed = _safe(lambda: tm.timestamp_closed, None)

    before_anchor = t_signal or t_requested
    before_row = state_ctx.latest_before(before_anchor) if state_ctx else None
    entry_row = state_ctx.latest_before(t_executed) if state_ctx else None
    exit_row = state_ctx.latest_before(t_closed) if state_ctx else None
    snapshots = {
        "before_signal": _snapshot(before_row),
        "at_entry": _snapshot(entry_row),
        "near_exit": _snapshot(exit_row),
    }

    entry_ltp = _genuine_ltp(entry_row)
    exit_ltp = _genuine_ltp(exit_row)
    actual_dir = _actual_direction(tm, entry_ltp, exit_ltp)

    entry_px = _f(tm.entry_price_actual)
    exit_px = _f(tm.exit_price_actual)
    option_move_pct = (
        round((exit_px - entry_px) / entry_px * 100, 2)
        if entry_px and exit_px is not None and entry_px > 0
        else None
    )
    underlying_move_pct = (
        round((exit_ltp - entry_ltp) / entry_ltp * 100, 2)
        if entry_ltp and exit_ltp is not None and entry_ltp > 0
        else None
    )

    comparisons = _expected_vs_actual(
        tm, signal, classification, actual_dir, entry_ltp, exit_ltp,
        option_move_pct, snapshots,
    )

    window_start = before_anchor or t_requested or t_executed
    window_end = t_closed or t_executed or window_start
    linked_news = _window_links(news, window_start, window_end, MAX_NEWS_PER_EPISODE)
    linked_traps = _window_links(traps, window_start, window_end, MAX_TRAPS_PER_EPISODE)

    # Phase 2B: deterministic excursion analysis, computed ONCE and then reused
    # by both the divergence candidates and the episode payload.  Two calls would
    # double the work and risk the two halves describing different evidence.
    mfe_mae = _build_mfe_mae_section(tm, state_ctx)

    candidates = _candidates(
        tm, signal, classification, comparisons, snapshots, state_ctx,
        entry_ltp, exit_ltp, linked_news, linked_traps, mfe_mae,
    )
    first = _first_divergence(candidates)
    decision = _decision_quality(tm, signal, classification, comparisons, first)

    unknowns = []
    if signal is None:
        unknowns.append("No linked TradeSignal — signal expectations are unrecorded.")
    if _traded_side_direction(tm) == UNKNOWN:
        unknowns.append(
            f"Traded leg type {tm.trade_type!r} is not CE/PE — option direction semantics "
            "undefined, so premium-response and traded-side checks report UNKNOWN."
        )
    if entry_ltp is None or exit_ltp is None:
        unknowns.append("Genuine market state missing at entry or exit — underlying move unknown.")
    if entry_px is None or exit_px is None:
        unknowns.append("Entry and/or exit premium not recorded — premium response unknown.")
    if not tm.exit_fill_verified and not tm.is_synthetic:
        unknowns.append("Live exit fill is unverified.")
    if first["category"] == UNKNOWN:
        unknowns.append("No observable divergence could be established.")

    signal_family = UNKNOWN
    if signal is not None:
        signal_family = (
            getattr(signal, "signal_type", "")
            or getattr(signal, "strategy_source", "")
            or UNKNOWN
        )

    return {
        "episode_id": _episode_id(tm),
        "identity": {
            "tm_id": tm.trade_id,
            "index": tm.index,
            "trade_direction": tm.trade_type or UNKNOWN,
            "channel": tm.source_system or UNKNOWN,
            "is_paper": bool(tm.is_synthetic),
            "t_signal": _hhmm(t_signal),
            "t_requested": _hhmm(t_requested),
            "t_executed": _hhmm(t_executed),
            "t_sl_triggered": _hhmm(_safe(lambda: tm.timestamp_sl_triggered, None)),
            "t_t1_triggered": _hhmm(_safe(lambda: tm.timestamp_target1_triggered, None)),
            "t_t2_triggered": _hhmm(_safe(lambda: tm.timestamp_target2_triggered, None)),
            "t_closed": _hhmm(t_closed),
            "signal_linkage": "LINKED" if signal is not None else "UNLINKED",
            "signal_id": signal.id if signal is not None else None,
        },
        "expectation": {
            "expected_underlying_direction": _expected_direction(signal),
            "expected_trade_direction": signal.direction if signal is not None else UNKNOWN,
            "expected_entry_band": _band(_f(signal.entry_lo) if signal is not None else None,
                                         _f(signal.entry_hi) if signal is not None else None),
            "expected_sl": _f(signal.stop_loss) if signal is not None else None,
            "expected_target1": _f(signal.target1) if signal is not None else None,
            "expected_target2": _f(signal.target2) if signal is not None else None,
            "expected_vix": _f(signal.vix) if signal is not None else None,
            "expected_pcr": _f(signal.pcr) if signal is not None else None,
            "signal_confidence": signal.confidence if signal is not None else None,
            "signal_confidence_score": _f(signal.confidence_score) if signal is not None else None,
            "signal_family": signal_family,
            "signal_outcome": signal.outcome if signal is not None else None,
            "trap_type": (getattr(signal, "trap_type", "") or "") if signal is not None else "",
            "failure_reason": (getattr(signal, "failure_reason", "") or "") if signal is not None else "",
            "event_risk": (getattr(signal, "event_risk", "") or "") if signal is not None else "",
            "requested_sl_on_leg": _f(tm.sl_price_requested),
            "requested_target1_on_leg": _f(tm.target1_price_requested),
            "requested_target2_on_leg": _f(tm.target2_price_requested),
        },
        "market_state": {name: _public(snap) for name, snap in snapshots.items()},
        "actual": {
            "actual_underlying_direction": actual_dir,
            "underlying_move_pct": underlying_move_pct,
            "entry_price_actual": entry_px,
            "exit_price_actual": exit_px,
            "option_move_pct": option_move_pct,
            "net_pnl": _f(tm.net_pnl),
            "pnl_pct": _f(tm.pnl_pct),
            "outcome": classification.get("outcome", UNKNOWN),
            "direction_aligned": classification.get("direction_correct"),
            "classification_basis": classification.get("basis") or [],
            "exit_reason": (tm.exit_reason or "").upper() or UNKNOWN,
            "exit_fill_verified": bool(tm.exit_fill_verified),
            "is_partial_fill": bool(tm.is_partial_fill),
            "data_quality": tm.data_quality or UNKNOWN,
            "is_synthetic": bool(tm.is_synthetic),
            "provenance": tm.provenance or "",
        },
        "mfe_mae": mfe_mae,
        "expected_vs_actual": comparisons,
        "timeline": _timeline(tm, signal, snapshots),
        "first_divergence": first,
        # Compact: the first divergence carries full expected/actual/evidence
        # above; here every candidate is listed with just enough to judge order
        # and certainty, so N candidates cannot multiply the payload.
        "divergence_candidates": [
            {
                "category": c["category"],
                "at": c["at"],
                "stage": c["stage"],
                "causal_status": c["causal_status"],
                "linkage_only": c["linkage_only"],
                "confidence": c["confidence"],
                "note": (c["evidence"] or [""])[0],
            }
            for c in candidates
        ],
        "decision_quality": decision["classification"],
        "decision_quality_basis": decision["basis"],
        "root_cause_candidates": _root_causes(comparisons, first, snapshots, decision),
        "news_trap": {
            "news": [_public(n) for n in linked_news],
            "traps": [_public(t) for t in linked_traps],
            "trap_episode_count": len(tm.trap_episode_ids or []) if isinstance(
                tm.trap_episode_ids, list) else 0,
            "linkage_rule": "timestamp window (signal/entry request → close) only",
            "causality": "not_established",
        },
        "recurrence_dimensions": {
            "index": tm.index,
            "trade_direction": tm.trade_type or UNKNOWN,
            "outcome": classification.get("outcome", UNKNOWN),
            "first_divergence": first["category"],
            "trap_type": (getattr(signal, "trap_type", "") or "NO_TRAP")
            if signal is not None else "NO_TRAP",
            "exit_reason": (tm.exit_reason or "").upper() or UNKNOWN,
            "signal_family": signal_family,
        },
        "episode_complete": not unknowns,
        "unknowns": unknowns,
    }


# ── session bundle ─────────────────────────────────────────────────────────

def _extract_patterns(episodes, index, default_session):
    """Lazily delegate Phase 2C pattern extraction to ``cai.patterns``.

    The import is local so ``cai.patterns`` stays a leaf module with no Django
    model, broker or signal-engine dependency, and so the two modules cannot
    form an import cycle at load time.
    """
    from cai.patterns import extract_failure_patterns

    return extract_failure_patterns(
        episodes, index=index, default_session=default_session
    )


def _empty_recurrence() -> dict:
    """Every recurrence dimension, present and empty.

    An empty session must have the SAME shape as a populated one.  A consumer
    that reads ``by_mfe_mae_diagnostic`` on a quiet day would otherwise take a
    KeyError and conclude something is broken, when in truth the honest answer
    is "no episodes, so no recurrence".
    """
    return {
        "by_first_divergence": {},
        "by_decision_quality": {},
        "by_exit_reason": {},
        "by_mfe_mae_diagnostic": {},
    }


def _recurrence(episodes) -> dict:
    """Session recurrence rollup over the COMPLETE episode population.

    There is exactly ONE recurrence engine.  Phase 2B adds a dimension to it —
    ``by_mfe_mae_diagnostic`` — rather than a second engine with its own
    thresholds and its own counting rules.  Each code is counted once per
    episode, so one episode carrying three diagnostics still contributes one to
    each of those three dimensions and cannot inflate a count.
    """
    by_divergence, by_decision, by_exit = {}, {}, {}
    by_diagnostic = {}
    for ep in episodes:
        dims = ep["recurrence_dimensions"]
        for table, key in (
            (by_divergence, dims["first_divergence"]),
            (by_decision, ep["decision_quality"]),
            (by_exit, dims["exit_reason"]),
        ):
            table[key] = table.get(key, 0) + 1
        # Phase 2B: excursion diagnostics, counted once per episode per code.
        seen = set()
        for diagnostic in (ep.get("mfe_mae") or {}).get("diagnostics") or ():
            code = diagnostic.get("code")
            if code and code not in seen:
                seen.add(code)
                by_diagnostic[code] = by_diagnostic.get(code, 0) + 1
    return {
        "by_first_divergence": dict(sorted(by_divergence.items())),
        "by_decision_quality": dict(sorted(by_decision.items())),
        "by_exit_reason": dict(sorted(by_exit.items())),
        "by_mfe_mae_diagnostic": dict(sorted(by_diagnostic.items())),
    }


def build_episode_bundle(session_date, index: str, trade_memories=None,
                         classifications=None) -> dict:
    """Deterministic TradeEpisode set for one index/session.

    ``trade_memories`` / ``classifications`` may be injected by the caller so the
    Phase-1 execution bundle and the episode set share ONE ledger read and ONE
    classification pass.  When omitted they are loaded here.

    Query cost is constant in the number of executions: 1 ledger read, 1 signal
    join, 2 state reads (the session window plus its pre-window boundary row),
    1 news read, 1 trap read.  The authoritative classifier's own per-row state
    lookups are excluded when classifications are injected and remain the
    documented Phase-1 residual otherwise.
    """

    def _go():
        from cai.evidence import classify_execution, load_session_trade_memories
        from cai.evidence import _linked_signals, _signal_ref_to_pk

        # NB: never rebind the injected parameters — ``_go`` reads them, and
        # assigning them would make them locals of this function.
        rows = (
            list(trade_memories)
            if trade_memories is not None
            else load_session_trade_memories(session_date, index)
        )
        if not rows:
            return {
                "index": index,
                "session_date": str(session_date),
                "counts": {"total": 0, "linked": 0, "unlinked": 0},
                "episodes": [],
                "episodes_truncated": False,
                # Every recurrence dimension is present even when empty, so a
                # consumer can read a key without a presence check and an empty
                # session can never look like a differently-shaped one.
                "recurrence": _empty_recurrence(),
                "failure_patterns": _extract_patterns([], index=index,
                                                      default_session=str(session_date)),
                "full_episode_population": [],
            }

        classes = (
            classifications
            if classifications is not None
            else {tm.trade_id: classify_execution(tm) for tm in rows}
        )
        # ``full=True`` — the episode reads the signal's entry band, stop,
        # targets, VIX/PCR and family, all of which the Phase-1 execution row
        # does not project.  One query either way; a narrower projection would
        # cost one extra query per deferred field per row.
        signals = _linked_signals(rows, index, full=True)

        window_start, window_end = _session_state_window(rows, signals)
        ctx = MarketStateContext.load(index, window_start, window_end)

        news = _load_session_news(session_date)
        traps = _load_session_traps(index, session_date)

        episodes = []
        for tm in rows:
            classification = classes.get(tm.trade_id) or classify_execution(tm)
            signal = signals.get(_signal_ref_to_pk(tm.signal_id))
            episodes.append(
                build_trade_episode(tm, classification, signal, ctx, news=news, traps=traps)
            )

        episodes.sort(key=lambda e: (e["identity"]["t_closed"], e["episode_id"]))
        truncated = len(episodes) > MAX_EPISODES_PER_BUNDLE
        linked = sum(1 for e in episodes if e["identity"]["signal_linkage"] == "LINKED")

        # ── Phase 2C: deterministic failure patterns ──────────────────────
        # Computed over the FULL population BEFORE the display cap, and with
        # the already-built episode dicts handed in, so it costs ZERO queries
        # and cannot undercount a pattern because detail was capped.  The
        # engine itself is pure; see cai.patterns.
        failure_patterns = _safe(
            lambda: _extract_patterns(episodes, index=index, default_session=str(session_date)),
            None,
        ) or {"patterns": [], "counts": {}, "recurring_pattern_types": []}

        return {
            "index": index,
            "session_date": str(session_date),
            "counts": {
                "total": len(episodes),
                "linked": linked,
                "unlinked": len(episodes) - linked,
                "state_rows_loaded": len(ctx),
                "state_window_truncated": ctx.truncated,
            },
            "episodes": episodes[:MAX_EPISODES_PER_BUNDLE],
            "episodes_truncated": truncated,
            "recurrence": _recurrence(episodes),
            "failure_patterns": failure_patterns,
            # The complete population is exposed for callers that must reason
            # over every episode (Phase 2C pattern aggregation).  It is NOT
            # copied into the structured CAI payload: ``cai.analytics`` picks
            # ``episodes`` (the capped display sample) key by key and never
            # spreads this bundle, so the two are never conflated or both
            # serialised.  Callers must likewise pick keys rather than
            # ``json.dumps`` the whole bundle.
            "full_episode_population": episodes,
        }

    return _safe(
        _go,
        {
            "index": index,
            "session_date": str(session_date),
            "counts": {"total": 0, "linked": 0, "unlinked": 0},
            "episodes": [],
            "episodes_truncated": False,
            "recurrence": _empty_recurrence(),
            "failure_patterns": {},
            "full_episode_population": [],
        },
    )


def load_historical_episodes(index: str, end_date, days: int) -> dict:
    """Closed episodes for a bounded multi-session window, each built per session.

    One windowed ledger read, then the unchanged per-session
    :func:`build_episode_bundle` for each session with closed rows.  Each
    episode is built from its own session's rows alone, so later sessions
    cannot alter it.  ``end_date`` comes from the caller; nothing here reads
    the clock.  The returned population is for in-process consumers (pattern
    extraction, replay); it carries raw identity fields and must not be
    serialised or shown as-is.
    """
    from cai.evidence import load_window_trade_memories

    if not isinstance(end_date, datetime.date) or isinstance(end_date, datetime.datetime):
        raise TypeError("end_date must be a datetime.date")
    days = int(days)
    if days < 1:
        raise ValueError("days must be >= 1")
    start_date = end_date - datetime.timedelta(days=days - 1)

    by_session = load_window_trade_memories(start_date, end_date, index)
    sessions = sorted(by_session)
    population, session_dates, empty_sessions = [], {}, []
    for day in sessions:
        built = build_episode_bundle(day, index, trade_memories=by_session[day])
        episodes = built.get("full_episode_population") or []
        if not episodes:
            empty_sessions.append(str(day))
        for ep in episodes:
            session_dates[ep["episode_id"]] = str(day)
            population.append(ep)

    population.sort(key=lambda ep: (
        session_dates[ep["episode_id"]], str(ep["identity"]["t_closed"] or ""), ep["episode_id"],
    ))
    return {
        "index": index,
        "start": start_date,
        "end": end_date,
        "days": days,
        "sessions": sessions,
        "empty_sessions": empty_sessions,
        "population": population,
        "session_dates": session_dates,
    }


def historical_pattern_bundle_from(loaded: dict) -> dict:
    """Phase 2C patterns over an already-loaded window (zero queries)."""
    from cai.patterns import (
        HISTORICAL_SCOPE, HISTORICAL_TEMPORAL_BOUNDARY, HISTORICAL_WINDOW_CONVENTION,
        extract_failure_patterns,
    )

    result = extract_failure_patterns(
        loaded["population"], index=loaded["index"],
        session_dates=loaded["session_dates"], default_session="",
    )
    result["scope"] = HISTORICAL_SCOPE
    result["session_date"] = ""
    result["episode_source"] = "per_session_rebuild"
    result["historical_temporal_boundary"] = HISTORICAL_TEMPORAL_BOUNDARY
    result["window"] = {
        "start": str(loaded["start"]),
        "end": str(loaded["end"]),
        "days": loaded["days"],
        "convention": HISTORICAL_WINDOW_CONVENTION,
        "sessions": [str(d) for d in loaded["sessions"]],
        "session_count": len(loaded["sessions"]),
        # Sessions whose closed rows yielded no episode are listed, never dropped silently.
        "sessions_without_episodes": loaded["empty_sessions"],
    }
    return result


def build_historical_pattern_bundle(index: str, end_date, days: int) -> dict:
    """Phase 2C patterns over a multi-session window of closed episodes.

    :func:`load_historical_episodes` then :func:`historical_pattern_bundle_from`.
    Episodes themselves are not emitted — only the aggregate patterns.
    """
    return historical_pattern_bundle_from(load_historical_episodes(index, end_date, days))


def compare_expected_actual(episode: dict) -> list:
    """Public accessor for an episode's expected-vs-actual comparison rows."""
    return list(episode.get("expected_vs_actual") or [])
