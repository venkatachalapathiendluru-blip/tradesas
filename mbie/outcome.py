"""
MBIE P6 — Historical Outcome Engine.

For every historical *decision timestamp* T, compute what happened AFTER T.

Measure window
--------------
    horizons: 5m / 15m / 30m / 60m / EOD
    events (first to trip within the window):
        TARGET_FIRST   premium >= target
        STOP_FIRST     premium <= stop
        TIMEOUT        neither within the window (exit = window-end premium)
    metrics: return_pct, mfe_pct (max favorable excursion), mae_pct (max
    adverse excursion), time_to_target, time_to_stop (minutes), plus per-horizon
    probabilities (target / stop / timeout) over a population of decisions.

CRITICAL DATA RULE
------------------
    * Features BEFORE T contain nothing after T.
    * Future data is used ONLY to determine the outcome AFTER T.
    The three timestamps are kept explicitly separate on every record:
        FEATURE_TIME   -> state frozen through this instant (== T, leak-safe)
        DECISION_TIME  -> T, the decision timestamp
        OUTCOME_WINDOW -> {start=DECISION_TIME, end <= T+horizon} (EOD = last
                          session bar). Outcome fields are computed strictly
                          from bars in (T, end].

REUSE (never duplicated here)
-----------------------------
    * Option premium path: optionchain.services._bs_price with the exact
      project volatility model (_vix_term_scale * INDEX_IV_MULT, RISK_FREE_RATE,
      T = max(dte,0.5)/365) — identical to the option-chain pricing path and to
      TradeSignal/backtest_engine premium semantics.
    * Expiry / DTE: optionchain.services._next_expiry(index, 0, from_date=day).
    * Decision features: mbie.similarity.extract_features (P5), itself P3/P4
      reuse — frozen at T, leak-safe by construction.
    * Default stop/target levels: the live TradeSignal residential rule
      (SL = entry × (1-25%), T1 = entry × (1+35%)).

Populations are computed per request (no DB writes, no new model).
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .reconstruction import ist_datetime, _iso

# ── Constants (documented; reuse of TradeSignal semantics where named) ──────

OUTCOME_VERSION = "mbie.outcome.v1"

HORIZONS_MIN = (5, 15, 30, 60)          # time horizons in minutes
HORIZON_EOD = "EOD"
HORIZONS = HORIZONS_MIN + (HORIZON_EOD,)

STOP_PCT_DEFAULT = -25.0                # live TradeSignal SL, 25% below entry
TARGET_PCT_DEFAULT = 35.0               # live TradeSignal T1, 35% above entry

MIN_DECISION_HISTORY_BARS = 5           # features at T need >= 5 bars of context

EVENT_TARGET = "TARGET_FIRST"
EVENT_STOP = "STOP_FIRST"
EVENT_TIMEOUT = "TIMEOUT"

# ── Canonical outcome vocabulary (single source of truth) ─────────────────────
# P6 emits *physical first-touch events* (TARGET_FIRST / STOP_FIRST / TIMEOUT).
# Consumers that need a win/loss-style rollup must go through
# ``classify_outcome`` so every consumer speaks the same vocabulary.  Nothing
# here invents an outcome: an unrecognised label classifies as ``UNKNOWN`` and is
# simply not counted, rather than being folded into a bucket it never reached.
CLASS_WIN = "WIN"
CLASS_LOSS = "LOSS"
CLASS_TIMEOUT = "TIMEOUT"
CLASS_UNKNOWN = "UNKNOWN"

# VIX sourcing modes (see ``outcome_table_for_day``).
VIX_MODE_PRIOR_CLOSE = "prior_close"        # leak-free default
VIX_MODE_SAME_DAY_CLOSE = "same_day_close"  # legacy / after-the-fact only

OUTCOME_CLASS = {
    EVENT_TARGET: CLASS_WIN,
    EVENT_STOP: CLASS_LOSS,
    EVENT_TIMEOUT: CLASS_TIMEOUT,
    # Legacy labels produced by the live ``TradeSignal`` resolver.  Accepted so
    # stored/historical rows keep classifying correctly, but they are never
    # *emitted* by P6.
    "WIN_T1": CLASS_WIN,
    "WIN_T2": CLASS_WIN,
    "WIN": CLASS_WIN,
    "LOSS": CLASS_LOSS,
    "EXPIRED": CLASS_TIMEOUT,
}


def classify_outcome(label) -> str:
    """Map a raw P6 (or legacy TradeSignal) label onto the canonical
    WIN/LOSS/TIMEOUT vocabulary.  Returns ``UNKNOWN`` for anything else.

    This is the only sanctioned way to roll a first-touch event up into a
    win/loss statistic.
    """
    if label is None:
        return CLASS_UNKNOWN
    return OUTCOME_CLASS.get(str(label).strip().upper(), CLASS_UNKNOWN)


# ── Expectancy (single definition, shared by every consumer) ─────────────────
#
# Expectancy is the mean return per trade:
#
#     E[R] = mean(usable return_pct) = Σ_b P(b) · avg(b)
#
# over the outcome buckets b ∈ {WIN, LOSS, TIMEOUT}.  The two forms are the same
# number, and ``expectancy_detail`` reports both so the identity is checkable
# rather than asserted (``reconciles``).
#
# Why the buckets cannot simply be "win" and "loss": on a barrier-based book a
# large share of trades end TIMEOUT, and a timeout has a real, non-zero return.
# Collapsing timeouts to zero (or dropping them) does not describe the strategy
# being measured -- it describes a different one.  They are therefore bucketed
# and weighted like any other outcome.  A two-term
# ``P(win)·avg_win + P(loss)·avg_loss`` is arithmetically equal to E[R] only
# when P(win) + P(loss) = 1, which is false whenever a TIMEOUT exists.
#
# What this function refuses to do:
#   * fold an UNKNOWN-label row into a win or a loss.  A row whose outcome
#     cannot be classified is excluded and named, never guessed at;
#   * re-pair a missing return with a neighbour's;
#   * report a number without its unit and the n it was computed from.

EXPECTANCY_FORMULA = "E[R] = mean(usable return_pct) = sum_b P(b) * avg(b)"
EXPECTANCY_UNIT = "percent_of_entry_premium_gross"

#: Order is fixed so a serialized artifact is byte-stable.
EXPECTANCY_BUCKETS = (CLASS_WIN, CLASS_LOSS, CLASS_TIMEOUT)

EXPECTANCY_EXCLUDED_UNKNOWN = "UNKNOWN_OUTCOME_CLASS"
EXPECTANCY_EXCLUDED_MISSING_RETURN = "MISSING_RETURN_PCT"
EXPECTANCY_EXCLUDED_NON_NUMERIC = "NON_NUMERIC_RETURN_PCT"
EXPECTANCY_EXCLUDED_UNKNOWN_BUCKET = "UNCLASSIFIED_BUCKET"


def expectancy_detail(
    rows,
    *,
    unit: str = EXPECTANCY_UNIT,
    cost_note: Optional[str] = None,
    min_sample: int = 0,
) -> Dict:
    """Decompose expectancy over outcome buckets. Read-only, no DB, no I/O.

    ``rows`` is an iterable of ``(class, return_pct)`` pairs, where ``class`` is
    one of :data:`CLASS_WIN` / :data:`CLASS_LOSS` / :data:`CLASS_TIMEOUT` (the
    output of :func:`classify_outcome`) and ``return_pct`` is in percent of
    entry premium.  Callers that need a gross/net split call this twice and
    label the two results.

    Every row is processed exactly once and none is silently re-paired. A row is
    usable only when its class is one of the three canonical buckets *and* it
    carries its own numeric return.

    Returns a dict with:

    ``expectancy_pct``     mean of usable returns -- ``None`` when there are none
    ``buckets``            per-bucket ``n`` / ``probability`` / ``avg_pct`` /
                           ``contribution_pct``
    ``reconciles``         ``sum(contribution) == expectancy_pct``
    ``n_usable``           rows that contributed
    ``n_excluded``         rows dropped, with ``excluded_counts`` by reason
    ``unit`` / ``formula`` / ``cost_note``  provenance that travels with the number
    ``min_sample`` / ``below_min_sample``    the guard a caller asked to enforce
    """
    buckets: Dict[str, List[float]] = {b: [] for b in EXPECTANCY_BUCKETS}
    excluded: List[Dict] = []
    excluded_counts: Dict[str, int] = {}

    def _exclude(reason: str, position: int, value) -> None:
        excluded.append({"position": position, "reason": reason, "value": value})
        excluded_counts[reason] = excluded_counts.get(reason, 0) + 1

    for position, row in enumerate(rows or []):
        try:
            klass, raw = row
        except (TypeError, ValueError):
            _exclude(EXPECTANCY_EXCLUDED_NON_NUMERIC, position, repr(row))
            continue
        if klass == CLASS_UNKNOWN:
            _exclude(EXPECTANCY_EXCLUDED_UNKNOWN, position, klass)
            continue
        if klass not in buckets:
            _exclude(EXPECTANCY_EXCLUDED_UNKNOWN_BUCKET, position, klass)
            continue
        if raw is None:
            _exclude(EXPECTANCY_EXCLUDED_MISSING_RETURN, position, klass)
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            _exclude(EXPECTANCY_EXCLUDED_NON_NUMERIC, position, raw)
            continue
        buckets[klass].append(value)

    n_usable = sum(len(v) for v in buckets.values())
    total = 0.0
    out_buckets: Dict[str, Dict] = {}
    for name in EXPECTANCY_BUCKETS:
        values = buckets[name]
        n = len(values)
        avg = round(sum(values) / n, 4) if n else None
        probability = (n / n_usable) if n_usable else 0.0
        contribution = (probability * avg) if (avg is not None) else 0.0
        total += contribution
        out_buckets[name] = {
            "n": n,
            "probability": round(probability, 6),
            "avg_pct": avg,
            "contribution_pct": round(contribution, 4),
        }

    expectancy = round(sum(
        v for values in buckets.values() for v in values
    ) / n_usable, 4) if n_usable else None

    below_min = bool(min_sample) and n_usable < int(min_sample)
    # Below the requested sample size the number is withheld rather than
    # published with a caveat: a 1-trade expectancy looks exactly like a real
    # one, and a reader has no way to tell from the figure alone.
    if below_min:
        expectancy = None

    # Each bucket average is itself rounded to 4dp, and the weights sum to 1,
    # so the sum of the contributions can differ from the mean in the last
    # digit.  The tolerance is set to absorb exactly that rounding, no more.
    return {
        "expectancy_pct": expectancy,
        "buckets": out_buckets,
        "reconciles": (
            None if expectancy is None
            else abs(round(total, 4) - expectancy) <= 1e-9 + 1e-4
        ),
        "n_usable": n_usable,
        "n_excluded": len(excluded),
        "excluded": excluded,
        "excluded_counts": excluded_counts,
        "min_sample": int(min_sample or 0),
        "below_min_sample": below_min,
        "unit": unit,
        "formula": EXPECTANCY_FORMULA,
        "cost_note": cost_note,
    }


# ── Data access (lazy Django, read-only) ─────────────────────────────────────


def recorded_session_dates(index: str, interval: str = "5m",
                           before=None, limit: int = 400) -> List:
    """Trading-session dates actually present in the recorded bar data.

    The session calendar is *read from the data* rather than derived from a
    weekday rule.  A weekday guess is wrong in both directions: it invents
    sessions on recorded holidays and misses recorded sessions that a
    holiday list does not know about, either of which makes "the immediately
    prior session" the wrong date.

    Returned ascending.  ``before`` restricts to sessions strictly earlier than
    that date.
    """
    from marketdata.models import MarketRecord

    qs = (
        MarketRecord.objects
        .filter(index=str(index).upper(), interval=interval)
        .order_by("date")
        .values_list("date", flat=True)
        .distinct()
    )
    if before is not None:
        qs = qs.filter(date__lt=before)
    return list(qs[: max(1, int(limit))])


def prior_recorded_session(index: str, day, interval: str = "5m"):
    """The immediately prior *recorded* trading session before ``day``.

    ``None`` when the recorded data has no earlier session, which the caller
    must treat as an explicit gap rather than substituting any other date.
    """
    from datetime import date as _d

    target = _d.fromisoformat(str(day)[:10]) if not isinstance(day, _d) else day
    earlier = [d for d in recorded_session_dates(index, interval, before=target)]
    return earlier[-1] if earlier else None


def vix_provenance(index: str, day, vix: Optional[float] = None,
                   vix_mode: str = VIX_MODE_PRIOR_CLOSE,
                   interval: str = "5m") -> Dict:
    """Lineage for whichever VIX priced a day's decisions.

    The audit finding this exists for: ``resolve_prior_day_vix`` returns the most
    recent 1d row with a non-null VIX, which on this dataset is **2026-09-11**
    while the recorded sessions run to 2026-09-25.  Every decision on the
    23rd-25th was therefore priced off a value 12-14 calendar days old, with
    nothing on the result saying so.

    A stale value is not fabricated away here -- inventing a VIX for the missing
    session is not permitted.  Instead the value that *was* used is reported
    together with the immediately prior recorded session, and the gap between
    them, so a consumer can see the price it was given and how old it is.
    """
    from marketdata.models import MarketRecord

    if vix is None:
        if vix_mode == VIX_MODE_SAME_DAY_CLOSE:
            vix = resolve_day_vix(index, day)
        else:
            vix = resolve_prior_day_vix(index, day)

    source_date = None
    if vix is not None:
        # The source row must be located with the *same* predicate that
        # produced the value.  A prior-close lookup that also matched ``date=day``
        # reported the same-day row as the source of a prior-close value, which
        # both mislabelled the lineage and hid the staleness.
        if vix_mode == VIX_MODE_SAME_DAY_CLOSE:
            row = (
                MarketRecord.objects
                .filter(
                    index=str(index).upper(), interval="1d",
                    date=day, vix__isnull=False,
                )
                .order_by("-date")
                .first()
            )
        else:
            row = (
                MarketRecord.objects
                .filter(
                    index=str(index).upper(), interval="1d",
                    date__lt=day, vix__isnull=False,
                )
                .order_by("-date")
                .first()
            )
        source_date = row.date if row is not None else None

    immediate = prior_recorded_session(index, day, interval)
    sessions_stale: Optional[int] = None
    calendar_days_stale: Optional[int] = None
    gap_code = None

    if vix is None:
        gap_code = "NO_VIX_RECORDED"
    elif immediate is None:
        gap_code = "NO_PRIOR_SESSION_CALENDAR"
    elif source_date is not None and source_date != immediate:
        # The immediately prior session exists as a session but has no VIX, so
        # the value in use came from an earlier session.  Stated explicitly.
        between = [
            d for d in recorded_session_dates(index, interval)
            if source_date < d <= immediate
        ]
        sessions_stale = len(between)
        gap_code = "NO_PRIOR_SESSION_VIX"
    if vix is not None and source_date is not None:
        try:
            from datetime import date as _d
            target_d = _d.fromisoformat(str(day)[:10])
            calendar_days_stale = (target_d - source_date).days
        except Exception:
            calendar_days_stale = None

    return {
        "vix_used": None if vix is None else round(float(vix), 4),
        "vix_mode": vix_mode,
        "vix_source_date": str(source_date) if source_date is not None else None,
        "vix_source_interval": "1d" if vix is not None else None,
        "vix_immediate_prior_session": str(immediate) if immediate is not None else None,
        "vix_sessions_stale": sessions_stale,
        "vix_calendar_days_stale": calendar_days_stale,
        "vix_provider": "marketdata_marketrecord.vix",
        "vix_fetch_status": "ok" if vix is not None else "missing",
        "vix_gap_code": gap_code,
        "vix_is_prior_session": (
            None if (vix is None or source_date is None or immediate is None)
            else source_date == immediate
        ),
    }


def resolve_prior_day_vix(index: str, day) -> Optional[float]:
    """Most recent India-VIX close STRICTLY BEFORE ``day`` (the prior trading
    session's close).

    This is the leak-free choice for pricing intraday decisions: at decision time
    T on ``day``, the prior session's close is published, but ``day``'s own
    closing VIX is not.  Returns None when no prior value exists (honest gap --
    the caller records ``NO_VIX`` rather than substituting today's value).
    """
    from marketdata.models import MarketRecord

    row = (
        MarketRecord.objects.filter(
            index=index.upper(), interval="1d", date__lt=day, vix__isnull=False
        )
        .order_by("-date")
        .first()
    )
    if not row:
        return None
    return float(row.vix)


def resolve_day_vix(index: str, day) -> Optional[float]:
    """Same-day India-VIX close for a historical date from the existing 1d
    MarketRecord column.

    RETAINED FOR BACKWARD COMPATIBILITY ONLY.  This value is **not knowable at
    intraday decision time T** -- using it to price a decision's own outcome path
    leaks the future into the result.  ``outcome_table_for_day`` therefore
    defaults to :func:`resolve_prior_day_vix`; call this function directly only
    for after-the-fact analysis that is explicitly allowed to see the close.
    """
    from marketdata.models import MarketRecord

    row = (
        MarketRecord.objects.filter(
            index=index.upper(), interval="1d", date=day, vix__isnull=False
        )
        .order_by("-date")
        .first()
    )
    if not row:
        return None
    return float(row.vix)


def resolve_dte(index: str, day) -> int:
    """Days to the nearest upcoming expiry as of ``day`` (holiday-adjusted)."""
    from optionchain.services import _next_expiry

    exp = _next_expiry(index, 0, from_date=_date(day))
    return max((exp - _date(day)).days, 0)


def _date(day) -> object:
    from datetime import date as _d, datetime as _dt

    if isinstance(day, (_d, _dt)):
        return day.date() if isinstance(day, _dt) else day
    return _d.fromisoformat(str(day))


# ── Premium path (exact reuse of the option-chain pricing model) ─────────────


def _sigma(index: str, vix: float, dte: int) -> float:
    from optionchain.services import INDEX_IV_MULT, _vix_term_scale

    iv_mult = INDEX_IV_MULT.get(index.upper(), 1.0)
    return (vix / 100.0) * _vix_term_scale(dte) * iv_mult


def _premium_meta(index: str, bars: List[Dict], idx: int, option_type: str,
                  vix: float, dte: int, strike: Optional[float] = None) -> Dict:
    """Decision-time anchor: strike (ATM if not given), sigma, T (years)."""
    from optionchain.services import _bs_price, RISK_FREE_RATE
    from marketdata.models import get_index_config

    spot = float(bars[idx]["close"])
    step = float(get_index_config(index).get("strike_step", 50))
    K = round(spot / step) * step if strike is None else float(strike)
    sigma = _sigma(index, vix, dte)
    T = max(dte, 0.5) / 365.0
    ce, pe, _ = _bs_price(spot, K, T, RISK_FREE_RATE, sigma)
    entry = ce if str(option_type).upper() == "CE" else pe
    return {
        "strike": K, "spot_at_decision": spot, "sigma": round(sigma, 6),
        "dte": dte, "T_years": round(T, 6),
        "entry_premium": float(entry), "iv_used": round(sigma * 100, 2),
    }


def premiums_tail(bars: List[Dict], idx: int, end_idx: int, index: str,
                  option_type: str, vix: float, dte: int,
                  strike: Optional[float] = None) -> Tuple[List[float], List]:
    """Black-Scholes premium for bars (idx, end_idx] with the decision-time
    anchor (fixed strike / vol / T). Returns (premiums, bar_slice)."""
    from optionchain.services import _bs_price, RISK_FREE_RATE

    meta = _premium_meta(index, bars, idx, option_type, vix, dte, strike)
    sigma = meta["sigma"]
    T = meta["T_years"]
    K = meta["strike"]
    premiums = []
    for b in bars[idx + 1: end_idx + 1]:
        spot = float(b["close"])
        ce, pe, _ = _bs_price(spot, K, T, RISK_FREE_RATE, sigma)
        premiums.append(ce if str(option_type).upper() == "CE" else pe)
    return premiums, bars[idx + 1: end_idx + 1]


def _minutes_between(decision_time, ts) -> int:
    return int((ts - decision_time).total_seconds() // 60)


# ── Outcome computation (pure) ───────────────────────────────────────────────


def _event_schedule(tail: List[Dict], premiums: List[float],
                    target_abs: float, stop_abs: float, decision_time):
    """First target / first stop occurrence over the full tail (ordered by time).
    One pass over the whole session tail keeps every horizon consistent by
    construction (overlapping-horizon rule)."""
    first_target = None   # (minute, premium)
    first_stop = None     # (minute, premium)
    for k, b in enumerate(tail):
        p = premiums[k]
        minute = _minutes_between(decision_time, ist_datetime(b["date"], b["hour"]))
        if first_target is None and p >= target_abs:
            first_target = (minute, float(p))
        elif first_stop is None and p <= stop_abs:
            first_stop = (minute, float(p))
    return first_target, first_stop


def outcome_for_horizon(
    entry_premium: float,
    target_abs: float,
    stop_abs: float,
    tail: List[Dict],
    premiums: List[float],
    decision_time,
    first_target: Optional[Tuple[int, float]],
    first_stop: Optional[Tuple[int, float]],
    end_minute: Optional[int],
    horizon: str,
) -> Dict:
    """Compute the outcome record for one horizon window (T, end].

    ``end_minute`` = horizon duration in minutes (None for EOD); a candidate
    event counts only if it occurred at minute <= end_minute. The window end
    is the last bar actually inside (T, end]."""
    # candidate events inside the window
    cand = []
    if first_target is not None and (end_minute is None or first_target[0] <= end_minute):
        cand.append((first_target[0], EVENT_TARGET, first_target[1]))
    if first_stop is not None and (end_minute is None or first_stop[0] <= end_minute):
        cand.append((first_stop[0], EVENT_STOP, first_stop[1]))
    cand.sort(key=lambda x: x[0])

    if cand:
        minute, label, exit_premium = cand[0]
    elif end_minute is not None and end_minute > 0 and premiums:
        # time horizon: exit at window-end bar (last bar with ts <= end)
        label = EVENT_TIMEOUT
        minute = _minutes_between(decision_time, ist_datetime(tail[-1]["date"], tail[-1]["hour"]))
        minute = min(minute, end_minute)
        exit_premium = premiums[-1]
    elif not premiums:
        # no bars inside the window at all (decision too late / empty tail)
        label = EVENT_TIMEOUT
        minute = 0
        exit_premium = entry_premium
    else:  # EOD: exit at last session bar
        label = EVENT_TIMEOUT
        minute = _minutes_between(decision_time, ist_datetime(tail[-1]["date"], tail[-1]["hour"]))
        exit_premium = premiums[-1]

    window_end_ts = (
        ist_datetime(tail[-1]["date"], tail[-1]["hour"]) if tail else decision_time
    )

    mfe = max(premiums) if premiums else entry_premium
    mae = min(premiums) if premiums else entry_premium
    ret = (exit_premium - entry_premium) / entry_premium * 100 if entry_premium else 0.0

    time_to_target = None
    time_to_stop = None
    if label == EVENT_TARGET:
        time_to_target = cand[0][0]
    elif label == EVENT_STOP:
        time_to_stop = cand[0][0]

    return {
        "horizon": horizon,
        "label": label,
        "window": {
            "start": _iso(decision_time),
            "end": _iso(window_end_ts),
            "end_minute": end_minute,
            "horizon": horizon,
        },
        "return_pct": round(ret, 4),
        "mfe_pct": round((mfe - entry_premium) / entry_premium * 100, 4) if entry_premium else 0.0,
        "mae_pct": round((mae - entry_premium) / entry_premium * 100, 4) if entry_premium else 0.0,
        "exit_premium": round(float(exit_premium), 2),
        "mfe_premium": round(float(mfe), 2),
        "mae_premium": round(float(mae), 2),
        "time_to_target": time_to_target,
        "time_to_stop": time_to_stop,
        "window_bars": len(premiums),
    }


# ── Feature / decision separation (leak-safe) ────────────────────────────────


def decision_features(bars: List[Dict], idx: int, refs: Optional[Dict] = None,
                      tape: Optional[Dict] = None, events: Optional[List] = None,
                      paths: Optional[List] = None) -> Dict:
    """Leak-safe feature vector frozen at ``idx`` (bars[:idx+1] only). Reuses
    P5 ``extract_features``. Future bars must never change the output."""
    from .similarity import extract_features as p5_extract_features

    feats = p5_extract_features(
        bars, idx, refs or {}, tape or {}, events or [], paths or [],
        day_bars_full=bars,
    )
    feats["index"] = None  # caller supplies the index in P6 records
    ts = ist_datetime(bars[idx]["date"], bars[idx]["hour"])
    return {
        "feature_time": _iso(ts),
        "feature_bar_idx": idx,
        "features": {k: v for k, v in feats.items() if v is not None},
    }


# ── Per-decision / per-day population ────────────────────────────────────────


def decision_outcomes(
    bars: List[Dict],
    idx: int,
    index: str,
    option_type: str = "CE",
    day=None,
    vix: Optional[float] = None,
    dte: Optional[int] = None,
    levels: Optional[Dict] = None,
    horizons: tuple = HORIZONS,
    refs: Optional[Dict] = None,
    tape: Optional[Dict] = None,
    events: Optional[List[Dict]] = None,
    paths: Optional[List[Dict]] = None,
    vix_mode: str = VIX_MODE_PRIOR_CLOSE,
) -> Dict:
    """Outcome for every horizon for a single decision at bar ``idx``.

    Decision features freeze at T (leak-safe); the outcome window consumes
    ONLY bars strictly after T. Returns the P6 decision record.

    ``refs`` / ``tape`` / ``events`` / ``paths`` are the P3/P4 context inputs.
    They MUST be supplied for the decision features to be complete: without
    them P5 cannot compute prev_close (so ``regime`` degrades), CVD, event tails
    or active paths, and every such dimension is silently absent from the
    record.  Callers building a corpus for P8 should pass all four.
    """
    if day is None:
        day = bars[idx]["date"]
    dt = _date(day)
    if vix is None:
        vix = (resolve_day_vix(index, dt) if vix_mode == VIX_MODE_SAME_DAY_CLOSE
               else resolve_prior_day_vix(index, dt))
    if dte is None:
        dte = resolve_dte(index, dt)

    no_vix = vix is None
    ts_T = ist_datetime(day, bars[idx]["hour"])
    levels = levels or {}
    meta = (
        None
        if no_vix
        else _premium_meta(index, bars, idx, option_type, vix, dte,
                           levels.get("strike"))
    )
    entry = float(levels.get("entry") or meta["entry_premium"]) if meta else 0.0
    target_abs = float(levels.get("target") or entry * (1 + TARGET_PCT_DEFAULT / 100.0))
    stop_abs = float(levels.get("stop") or entry * (1 + STOP_PCT_DEFAULT / 100.0))
    if not meta:
        target_abs = stop_abs = entry = 0.0

    feats = decision_features(bars, idx, refs, tape, events, paths)
    result = {
        "index": index.upper(),
        "option_type": option_type.upper(),
        "decision_time": _iso(ts_T),
        "feature_time": feats["feature_time"],  # == T: features frozen, no future
        "decision_bar_idx": idx,
        "sample_id": bars[idx].get("sample_id"),
        "decision_features": feats["features"],
        "levels": {"entry": round(entry, 2), "stop": round(stop_abs, 2),
                    "target": round(target_abs, 2)} if meta else None,
        "premium_anchor": meta,
        "data_gaps": ([{"code": "NO_VIX", "detail": "No daily VIX recorded for "
                        f"{index} {dt}; option premium path unavailable."}] if no_vix else []),
        "horizons": [],
    }

    if no_vix:
        return result

    # one-pass event schedule over the full session tail (overlap consistency)
    tail = bars[idx + 1:]
    premiums, _ = premiums_tail(bars, idx, len(bars) - 1, index, option_type, vix, dte, levels.get("strike"))
    first_target, first_stop = _event_schedule(tail, premiums, target_abs, stop_abs, ts_T)

    for h in horizons:
        if h == HORIZON_EOD:
            end_minute = None
            end_idx = len(bars) - 1
        else:
            end_minute = int(h)
            end_idx = idx
            for k in range(idx + 1, len(bars)):
                if _minutes_between(ts_T, ist_datetime(bars[k]["date"], bars[k]["hour"])) <= end_minute:
                    end_idx = k
                else:
                    break
        window_tail = bars[idx + 1: end_idx + 1]
        window_premiums = premiums[: len(window_tail)]
        res = outcome_for_horizon(
            entry, target_abs, stop_abs, window_tail, window_premiums, ts_T,
            first_target, first_stop, end_minute, h,
        )
        res.update(_barrier_capability(
            entry, target_abs, stop_abs, premiums, window_premiums, res["label"],
        ))
        result["horizons"].append(res)
    return result


def _barrier_capability(entry: float, target_abs: float, stop_abs: float,
                        session_premiums: List[float], window_premiums: List[float],
                        label: str) -> Dict:
    """Whether this horizon's barriers were reachable at all.

    The audit found that at 5m and 15m the fixed +35% / -25% barriers produced
    **0 first-touch events across 332 decisions** -- every single one was a
    ``TIMEOUT``.  That is not a performance result, it is a property of the
    configuration: option premium does not move 35% in five minutes, so those
    horizons cannot ever emit a target or a stop, no matter what the market did.

    The barriers are left exactly as they are -- the thresholds are a deliberate
    input and were not retuned to manufacture events.  What changes is that the
    degeneracy is stated on every horizon record instead of being hidden behind
    a ``TIMEOUT`` label that reads like "ran out of time".  ``label`` keeps its
    existing vocabulary, so downstream consumers are unaffected.

    Reachability is judged against the *whole remaining session*, not the
    horizon window: if neither barrier is reachable even with the entire day
    ahead, no horizon on this decision could have produced a first touch, and
    that is a structural gap rather than a market outcome.
    """
    out = {
        "barrier_status": "UNKNOWN",
        "barrier_target_pct": None,
        "barrier_stop_pct": None,
        "session_mfe_pct": None,
        "session_mae_pct": None,
        "barriers_reachable_in_session": None,
    }
    if not entry or entry <= 0:
        return out
    if target_abs:
        out["barrier_target_pct"] = round((target_abs / entry - 1.0) * 100.0, 3)
    if stop_abs:
        out["barrier_stop_pct"] = round((stop_abs / entry - 1.0) * 100.0, 3)

    if not session_premiums:
        out["barrier_status"] = "NO_PREMIUM_PATH"
        return out

    mfe_pct = (max(session_premiums) / entry - 1.0) * 100.0
    mae_pct = (min(session_premiums) / entry - 1.0) * 100.0
    out["session_mfe_pct"] = round(mfe_pct, 3)
    out["session_mae_pct"] = round(mae_pct, 3)

    target_pct = out["barrier_target_pct"]
    stop_pct = out["barrier_stop_pct"]
    target_ok = target_pct is None or mfe_pct >= target_pct
    stop_ok = stop_pct is None or mae_pct <= stop_pct
    reachable = bool(target_ok or stop_ok)
    out["barriers_reachable_in_session"] = reachable

    if not reachable:
        out["barrier_status"] = "UNREACHABLE_IN_SESSION"
    elif label in (EVENT_TARGET, EVENT_STOP):
        out["barrier_status"] = "FIRST_TOUCH"
    elif end_minute_window_too_short(window_premiums, session_premiums):
        # A barrier is reachable with more time, but not inside this window:
        # an honest short-horizon timeout, not a degenerate one.
        out["barrier_status"] = "OUTSIDE_HORIZON_WINDOW"
    else:
        out["barrier_status"] = "REACHABLE"
    return out


def end_minute_window_too_short(window_premiums, session_premiums) -> bool:
    """True when this window is a strict prefix of the remaining session.

    A barrier can be reachable with the rest of the day ahead and still be out
    of reach inside a 5- or 15-minute window.  That is an honest short-horizon
    timeout rather than a degenerate one, and the two are reported distinctly.
    For the EOD horizon the window *is* the session tail, so this is False.
    """
    return bool(window_premiums) and len(window_premiums) < len(session_premiums)


def horizon_capability(decisions: List[Dict]) -> Dict:
    """Per-horizon first-touch counts and how many horizons are degenerate."""
    agg: Dict[str, Dict[str, int]] = {}
    for d in decisions or []:
        for h in d.get("horizons") or []:
            key = str(h.get("horizon"))
            slot = agg.setdefault(key, {
                "decisions": 0, "first_touch": 0, "timeout": 0,
                "unreachable_in_session": 0,
            })
            slot["decisions"] += 1
            label = h.get("label")
            if label in (EVENT_TARGET, EVENT_STOP):
                slot["first_touch"] += 1
            elif label == EVENT_TIMEOUT:
                slot["timeout"] += 1
            if h.get("barrier_status") == "UNREACHABLE_IN_SESSION":
                slot["unreachable_in_session"] += 1
    for key, slot in agg.items():
        # Exact statements only -- no thresholds.  ``no_first_touch`` is the
        # audit's finding verbatim (a horizon that never produced a barrier
        # event); ``unreachable_fraction`` is a plain ratio so a reader can see
        # that on this data 65 of 70 decisions could not have reached either
        # barrier even with the whole session ahead.  Deciding what counts as
        # "too degenerate to use" is the consumer's call, not a constant chosen
        # here.
        slot["no_first_touch"] = bool(
            slot["decisions"] and slot["first_touch"] == 0
        )
        slot["unreachable_fraction"] = (
            round(slot["unreachable_in_session"] / slot["decisions"], 4)
            if slot["decisions"] else None
        )
    return agg


def outcome_table_for_day(
    index: str,
    day,
    bars: List[Dict],
    option_type: str = "CE",
    vix: Optional[float] = None,
    dte: Optional[int] = None,
    horizons: tuple = HORIZONS,
    min_history: int = MIN_DECISION_HISTORY_BARS,
    vix_mode: str = VIX_MODE_PRIOR_CLOSE,
    refs: Optional[Dict] = None,
    tape: Optional[Dict] = None,
    events: Optional[List[Dict]] = None,
    paths: Optional[List[Dict]] = None,
) -> Dict:
    """Population of decisions -- every in-session timestamp T with enough
    feature history. Each decision sees exactly its own (T, end] window.

    ``vix_mode`` controls which VIX prices the decision's own outcome path:

    * ``VIX_MODE_PRIOR_CLOSE`` (default, leak-free) -- the prior trading
      session's close, which is published before T.
    * ``VIX_MODE_SAME_DAY_CLOSE`` (legacy, opt-in) -- ``day``'s own close.  This
      is **future information** relative to an intraday decision; only use it for
      after-the-fact analysis that is explicitly allowed to see the close.

    The resolved value and the mode are echoed back on the table result so the
    caller always has lineage on how premiums were priced.
    """
    dt = _date(day)
    if vix is None:
        if vix_mode == VIX_MODE_SAME_DAY_CLOSE:
            vix = resolve_day_vix(index, dt)
        else:
            vix = resolve_prior_day_vix(index, dt)
    if dte is None:
        dte = resolve_dte(index, dt)

    if not bars:
        return _table_result(index, day, [], horizons,
                             [{"code": "EMPTY_DAY", "detail": "No bars for the day."}],
                             vix=vix, vix_mode=vix_mode)
    if vix is None:
        return _table_result(index, day, [], horizons,
                             [{"code": "NO_VIX", "detail": f"No prior-day VIX for {index} before {dt} (mode={vix_mode})."}],
                             vix=vix, vix_mode=vix_mode)

    decisions = []
    for idx in range(min_history, len(bars)):
        decisions.append(decision_outcomes(
            bars, idx, index, option_type, dt, vix, dte, horizons=horizons,
            refs=refs, tape=tape, events=events, paths=paths,
        ))

    return _table_result(index, day, decisions, horizons, [],
                         vix=vix, vix_mode=vix_mode)


def _horizon_key(h) -> str:
    if h == HORIZON_EOD:
        return HORIZON_EOD
    if isinstance(h, str):  # already normalised ("5m", "15m", ...)
        return h
    return f"{int(h)}m"


def outcome_summary(decisions: List[Dict], horizons: tuple = HORIZONS) -> Dict:
    """Aggregate probabilities + averages per horizon over a list of decision
    records (e.g. replayed stored TradeSignals or the day table)."""
    summary = {}
    for h in horizons:
        key = _horizon_key(h)
        rows = [r for d in decisions for r in d["horizons"] if r["horizon"] == h]
        n = len(rows)
        base = {"n": n, "target_count": 0, "stop_count": 0, "timeout_count": 0,
                "target_probability": None, "stop_probability": None,
                "timeout_probability": None,
                "avg_return_pct": None, "avg_mfe_pct": None, "avg_mae_pct": None,
                "avg_time_to_target": None, "avg_time_to_stop": None}
        if n:
            tc = sum(1 for r in rows if r["label"] == EVENT_TARGET)
            sc = sum(1 for r in rows if r["label"] == EVENT_STOP)
            oc = n - tc - sc
            tt = [r["time_to_target"] for r in rows if r["time_to_target"] is not None]
            ts = [r["time_to_stop"] for r in rows if r["time_to_stop"] is not None]
            base.update({
                "target_count": tc, "stop_count": sc, "timeout_count": oc,
                "target_probability": round(tc / n, 4),
                "stop_probability": round(sc / n, 4),
                "timeout_probability": round(oc / n, 4),
                "avg_return_pct": round(sum(r["return_pct"] for r in rows) / n, 4),
                "avg_mfe_pct": round(sum(r["mfe_pct"] for r in rows) / n, 4),
                "avg_mae_pct": round(sum(r["mae_pct"] for r in rows) / n, 4),
                "avg_time_to_target": (round(sum(tt) / len(tt), 2) if tt else None),
                "avg_time_to_stop": (round(sum(ts) / len(ts), 2) if ts else None),
            })
        summary[key] = base
    return summary


def _table_result(index, day, decisions, horizons, gaps,
                  vix: Optional[float] = None, vix_mode: Optional[str] = None) -> Dict:
    prov = vix_provenance(index, day, vix=vix,
                          vix_mode=vix_mode or VIX_MODE_PRIOR_CLOSE)
    # A VIX gap is always reported, not only when no value could be found at
    # all: a value carried over from an earlier session is still a gap, and the
    # audit finding was that nothing on the result admitted it.
    if prov.get("vix_gap_code") and prov["vix_gap_code"] != "NO_VIX_RECORDED":
        gaps = list(gaps) + [{
            "code": prov["vix_gap_code"],
            "detail": (
                f"VIX for {index} before {day} sourced from "
                f"{prov['vix_source_date']}; the immediately prior recorded "
                f"session is {prov['vix_immediate_prior_session']} "
                f"({prov['vix_sessions_stale']} session(s), "
                f"{prov['vix_calendar_days_stale']} calendar day(s) stale)."
            ),
        }]
    result = {
        "version": OUTCOME_VERSION,
        "index": index.upper(),
        "day": str(day),
        "decision_count": len(decisions),
        "decisions": decisions,
        "summary": outcome_summary(decisions, horizons),
        "data_gaps": gaps,
        # Premium-pricing lineage: which VIX priced these paths, how old it is,
        # and which session it should have come from.
        "vix_used": prov["vix_used"],
        "vix_mode": vix_mode,
        "vix_provenance": prov,
        # Which horizons could ever have produced a first touch on this day.
        "horizon_capability": horizon_capability(decisions),
    }
    return result
