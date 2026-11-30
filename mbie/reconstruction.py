"""
mbie.reconstruction — P3 deterministic historical day reconstruction.

Reconstructs the measurable sequence of a single trading day driven by the
canonical architecture (OPEN -> INITIAL MOVE -> STRUCTURE -> LEVEL INTERACTION
-> LIQUIDITY EVENT -> VOLUME/VWAP EVENT -> TRAP/FAILURE -> CONTINUATION/
REVERSAL -> CLOSE) from historical data that existed at each timestamp.

Design rules (P1/P2/P3 constraints):
  * Pure + deterministic — no DB writes, no broker execution, no network.
    Identical inputs produce identical JSON output.
  * Leak-safe — every event and its before/after state uses only data whose
    timestamp is <= the event timestamp. Lookahead is structurally impossible:
    swing pivots become *known* only when their confirmation window closes.
  * No invented data — values come from stored tables. Synthetic computations
    (e.g. the equal-weight VWAP proxy) are explicitly provenance-labelled
    ``is_synthetic``; missing volume stays missing.
  * No duplicate engines — reuses marketdata.services.swing_detector (swings,
    BOS, CHOCH, liquidity sweep, bull/bear trap, opening range) and the
    project's session concepts instead of re-implementing detection.
  * JSON-serializable output.

Public API:
    reconstruct_day(index, day, interval="5m")  -> dict (JSON-serializable)

All Django model access is lazy and isolated inside loaders so the pure
helpers remain importable/testable without a database.
"""

from __future__ import annotations

from datetime import datetime, date, time as dtime, timedelta, timezone
from typing import Dict, List, Optional, Tuple, Any

from marketdata.services.swing_detector import (
    detect_swings,
    classify_structure_events,
    detect_bos,
    detect_choch,
    detect_liquidity_sweep,
    detect_bull_trap,
    detect_bear_trap,
    detect_displacement,
    compute_opening_range,
    compute_market_structure_score,
    compute_institutional_bias_score,
    determine_output,
)

from django.utils import timezone as _django_timezone

# ── Taxonomy ────────────────────────────────────────────────────────────────

EVENT_TYPES = frozenset(
    {
        "GAP_UP",
        "GAP_DOWN",
        "HIGHER_HIGH",
        "HIGHER_LOW",
        "LOWER_HIGH",
        "LOWER_LOW",
        "SUPPORT_TEST",
        "RESISTANCE_TEST",
        "BREAKOUT",
        "BREAKDOWN",
        "RECLAIM",
        "REJECTION",
        "VWAP_RECLAIM",
        "VWAP_REJECTION",
        "VOLUME_EXPANSION",
        "VOLUME_CONTRACTION",
        "POSSIBLE_BULL_TRAP",
        "POSSIBLE_BEAR_TRAP",
        "LIQUIDITY_SWEEP",
    }
)

# Behavioural labels are ONLY emitted when the underlying detector has
# measurable evidence (wick beyond level + close back inside, etc.).
BEHAVIORAL_EVENT_TYPES = frozenset(
    {"POSSIBLE_BULL_TRAP", "POSSIBLE_BEAR_TRAP", "LIQUIDITY_SWEEP"}
)

STRUCTURAL_EVENT_TYPES = frozenset(
    {"HIGHER_HIGH", "HIGHER_LOW", "LOWER_HIGH", "LOWER_LOW"}
)

PHASE_SEQUENCE = (
    "OPEN",
    "INITIAL_MOVE",
    "STRUCTURE",
    "LEVEL_INTERACTION",
    "LIQUIDITY_EVENT",
    "VOLUME_VWAP_EVENT",
    "TRAP_FAILURE",
    "CONTINUATION",
    "REVERSAL",
    "CLOSE",
)

# IST minute-of-day bounds for canonical session phases (09:15 - 15:30 IST).
PHASE_TIME_BOUNDS = (
    (9 * 60 + 15, "OPEN"),
    (9 * 60 + 30, "INITIAL_MOVE"),
    (10 * 60 + 15, "STRUCTURE"),
    (11 * 60 + 30, "LEVEL_INTERACTION"),
    (13 * 60, "CONTINUATION"),
    (14 * 60 + 30, "CLOSE"),
)

# Phase asserted per event type; time-based CONTINUATION / REVERSAL override
# applied afterwards.
_EVENT_PHASE = {
    "GAP_UP": "OPEN",
    "GAP_DOWN": "OPEN",
    "HIGHER_HIGH": "STRUCTURE",
    "HIGHER_LOW": "STRUCTURE",
    "LOWER_HIGH": "STRUCTURE",
    "LOWER_LOW": "STRUCTURE",
    "SUPPORT_TEST": "LEVEL_INTERACTION",
    "RESISTANCE_TEST": "LEVEL_INTERACTION",
    "BREAKOUT": "LEVEL_INTERACTION",
    "BREAKDOWN": "LEVEL_INTERACTION",
    "RECLAIM": "LEVEL_INTERACTION",
    "REJECTION": "LEVEL_INTERACTION",
    "VWAP_RECLAIM": "VOLUME_VWAP_EVENT",
    "VWAP_REJECTION": "VOLUME_VWAP_EVENT",
    "VOLUME_EXPANSION": "VOLUME_VWAP_EVENT",
    "VOLUME_CONTRACTION": "VOLUME_VWAP_EVENT",
    "LIQUIDITY_SWEEP": "LIQUIDITY_EVENT",
    "POSSIBLE_BULL_TRAP": "TRAP_FAILURE",
    "POSSIBLE_BEAR_TRAP": "TRAP_FAILURE",
}

SWING_LOOKBACK = 3            # swing confirmation window (5m bars)
CONFIRM_SCALE = 2             # bars after a level test to resolve outcome
LEVEL_FOLLOW_WINDOW = 3       # max bars to keep a pending test open
VOLUME_EXPAND_MULT = 3.0      # reuse block-trade arithmetic (3x rolling avg)
VOLUME_CONTRACT_MULT = 0.5    # contraction threshold vs rolling avg
VOLUME_ROLLING = 10           # rolling baseline minutes

IST = timezone(timedelta(hours=5, minutes=30))

RECONSTRUCT_VERSION = "mbie.reconstruction.v1"


# ── Pure helpers ────────────────────────────────────────────────────────────


def ist_datetime(day, hour_str: str) -> datetime:
    """Build an IST-aware datetime from a MarketRecord (date, hour)."""
    t = datetime.fromisoformat(str(day) + "T" + (hour_str or "00:00:00"))
    return t.replace(tzinfo=IST)


def session_vwap_proxy(bars: List[Dict]) -> float:
    """
    Cumulative equal-weight typical-price session VWAP proxy.

    SYNTHETIC: no volume series exists for historical intraday bars, so this
    is a plain mean of typical prices — explicitly not a real VWAP. Callers
    must label events derived from it ``is_synthetic=True``.
    """
    num = 0.0
    den = 0
    for b in bars:
        num += (b["high"] + b["low"] + b["close"]) / 3
        den += 1
    return round(num / den, 2) if den else 0.0


def phase_for_ist(day, hour_str: str) -> str:
    """Time-based canonical phase label for an IST bar time."""
    h, m = 9, 15
    if hour_str:
        try:
            hh, mm = hour_str.split(":")[:2]
            h, m = int(hh), int(mm)
        except (ValueError, IndexError):
            pass
    minute = h * 60 + m
    phase = "CLOSE"
    for bound, name in PHASE_TIME_BOUNDS:
        if minute >= bound:
            phase = name
    return phase


def assign_phase(event_type: str, phase_ts: datetime, reversal_ts) -> str:
    """
    Assign a phase to an event: type-based preference, then time-based
    CONTINUATION and structure-flip REVERSAL overrides.
    """
    phase = _EVENT_PHASE.get(event_type, "STRUCTURE")
    if phase in ("STRUCTURE", "LEVEL_INTERACTION"):
        minute = phase_ts.hour * 60 + phase_ts.minute
        if 780 <= minute < 870:  # 13:00 - 14:29 IST
            phase = "CONTINUATION"
    if reversal_ts is not None and phase_ts >= reversal_ts:
        if event_type in STRUCTURAL_EVENT_TYPES or event_type == "LIQUIDITY_SWEEP":
            phase = "REVERSAL"
    return phase


def _iso(ts: datetime) -> str:
    return ts.isoformat()


# ── Data loaders (lazy Django, leak-safe) ───────────────────────────────────


def load_day_bars(index: str, day, interval: str = "5m",
                  with_flow_volume: bool = True) -> List[Dict]:
    """Chronological intraday OHLCV bars for a trading day (IST hour field).

    When ``with_flow_volume`` is true each bar also carries ``flow_volume``: the
    option-chain traded volume that occurred *within that bar's own time window*
    (sum of the order-flow tape over the bar's minutes).  ``flow_volume`` is
    ``None`` when the tape has no coverage for the day.

    Leak contract: ``flow_volume`` for bar *k* aggregates only tape minutes inside
    bar *k*'s own window, which is entirely at-or-before bar *k*'s timestamp.  It
    is therefore safe to read at decision time T on bar *k* -- reading bar *k*'s
    own past activity cannot reveal bar *k+1*.
    """
    from marketdata.models import MarketRecord

    rows = (
        MarketRecord.objects.filter(index=index.upper(), interval=interval, date=day)
        .order_by("hour")
        .values("date", "hour", "open", "high", "low", "close", "volume", "vix", "pcr")
    )
    bars = []
    for r in rows:
        bars.append(
            {
                "date": r["date"].isoformat(),
                "hour": r["hour"].strftime("%H:%M:%S") if r["hour"] else "",
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["volume"] or 0),
                # Raw intraday vix/pcr.  P5 uses these to classify the regime;
                # omitted here they would collapse to 0.0 and make every
                # decision look like the same regime.  None when unrecorded.
                "vix": float(r["vix"]) if r["vix"] is not None else None,
                "pcr": float(r["pcr"]) if r["pcr"] else 0.0,
            }
        )
    if with_flow_volume and bars:
        _attach_flow_volume(index, day, bars, interval)
    return bars


def _attach_flow_volume(index: str, day, bars: List[Dict], interval: str) -> None:
    """Populate ``bar["flow_volume"]`` in place from the order-flow tape."""
    from datetime import timezone as _tz

    tape = load_tape_minute_volume(index, day)
    if not tape:
        for b in bars:
            b["flow_volume"] = None
        return

    # Bucket width of the bar series, in minutes.
    width = 5
    token = str(interval).strip().lower()
    digits = "".join(ch for ch in token if ch.isdigit())
    if digits:
        try:
            width = int(digits)
        except ValueError:
            width = 5
    width = max(1, width)

    span = timedelta(minutes=width)
    for b in bars:
        b["flow_volume"] = None
        try:
            ts = ist_datetime(b["date"], b["hour"])
        except Exception:
            continue
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=IST)
        start = ts.astimezone(_tz.utc)
        end = start + span
        total = 0
        seen = False
        minute = start
        # At most `width` iterations (one per minute in the bar's own window).
        while minute < end:
            d = tape.get(minute.isoformat())
            if d is not None:
                total += int(d)
                seen = True
            minute += timedelta(minutes=1)
        if seen:
            b["flow_volume"] = float(total)


def load_reference_context(index: str, day) -> Dict:
    """
    Levels known BEFORE the session opens (never same-day data):
    previous trading day H/L/C, weekly extremes, previous day volume.
    """
    from marketdata.models import MarketRecord

    rows = list(
        MarketRecord.objects.filter(
            index=index.upper(), interval="1d", date__lt=day
        ).order_by("-date")[:5]
    )
    empty = {
        "prev_close": None,
        "prev_high": None,
        "prev_low": None,
        "prev_change_pct": None,
        "prev_volume": None,
        "week_high": None,
        "week_low": None,
        "prev_vix": None,
    }
    if not rows:
        return empty
    prev = rows[0]
    second = rows[1] if len(rows) > 1 else None
    prev_change = None
    if second and float(second.close):
        prev_change = round(
            (float(prev.close) - float(second.close)) / float(second.close) * 100, 2
        )
    return {
        "prev_close": float(prev.close),
        "prev_high": float(prev.high),
        "prev_low": float(prev.low),
        "prev_change_pct": prev_change,
        "prev_volume": float(prev.volume or 0),
        "week_high": max(float(r.high) for r in rows),
        "week_low": min(float(r.low) for r in rows),
        # Prior session's closing VIX.  Used as the volatility context when the
        # bar itself carries no intraday VIX -- it is published before the
        # session opens, so it is leak-safe, unlike the same-day close.
        "prev_vix": float(prev.vix) if prev.vix is not None else None,
    }


def _day_range(day) -> Tuple[datetime, datetime]:
    """Half-open ``[start, end)`` UTC bounds for one IST calendar day.

    Why this exists instead of ``timestamp__date=day``: on SQLite that lookup
    becomes ``strftime('%Y-%m-%d', timestamp)``, a per-row string function that
    forces a full-table scan and a datetime cast — measured at 0.45-0.52 s per
    day against 207k ``OrderFlowBar`` rows, versus 0.02 s for a bounded range
    that can use the ``timestamp`` index.  It also silently groups rows by
    their UTC date, not their IST trading day, which is the day boundary used
    everywhere else in this module.  The aware-bounds form is the portable
    Django idiom and is what the Postgres backend would compare anyway.
    """
    tz = _django_timezone.get_current_timezone()
    if isinstance(day, str):
        day = date.fromisoformat(day)
    start = _django_timezone.make_aware(datetime.combine(day, dtime.min), tz)
    return start, start + timedelta(days=1)


def _tape_minute_totals(index: str, day) -> Dict[str, int]:
    """Per-minute summed ``volume_delta`` across all strikes/sides for one day.

    Keys are the UTC-aligned minute datetime strings of each bar.  This is the
    single implementation behind both public tape loaders — the two used to be
    byte-identical bodies.
    """
    from django.db.models import Sum
    from traps.models import OrderFlowBar

    start, end = _day_range(day)
    qs = (
        OrderFlowBar.objects.filter(
            index=index.upper(), timestamp__gte=start, timestamp__lt=end
        )
        .values("timestamp")
        .annotate(total=Sum("volume_delta"))
        .order_by("timestamp")
    )
    out: Dict[str, int] = {}
    for r in qs:
        minute = r["timestamp"].replace(second=0, microsecond=0)
        out[minute.isoformat()] = int(r["total"] or 0)
    return out


def load_tape_minute_deltas(index: str, day) -> Dict:
    """
    Aggregated per-minute orderflow delta (sum of volume_delta across strikes)
    for the day's live tape. Empty when the tape never captured the day.
    Keys are the UTC-aligned minute datetime of each bar.
    """
    return _tape_minute_totals(index, day)


def load_tape_minute_volume(index: str, day) -> Dict[str, int]:
    """Aggregated per-minute *traded* volume (sum of ``volume_delta`` across all
    strikes/sides) for the day's live tape, keyed by the same UTC-aligned minute
    string as :func:`load_tape_minute_deltas`.

    Why this exists: the ``MarketRecord`` 5m ``volume`` column is zero across the
    stored history, so any feature derived from index-bar volume (``volume_z``)
    is permanently unavailable.  The order-flow tape *does* carry real traded
    volume (182k/207k rows have a positive delta), so per-bar activity can be
    measured honestly from here instead.

    Scope note: this is **option-chain** volume, not index volume.  It is used as
    an activity/liquidity measure only, and is never presented as index volume.
    Empty when the tape never captured the day.
    """
    return _tape_minute_totals(index, day)



# ── Core reconstruction (pure walk over bars) ───────────────────────────────


def build_opening_range(bars: List[Dict]) -> Tuple[Optional[float], Optional[float]]:
    """Opening range from bars with time < 09:30 IST (leak-safe by definition)."""
    return compute_opening_range(
        [b["high"] for b in bars],
        [b["low"] for b in bars],
        [ist_datetime(b["date"], b["hour"]) for b in bars],
        or_minutes=15,
    )


def _state_snapshot(
    bars: List[Dict],
    i: int,
    refs: Dict,
    vwap: float,
    structure_type: str,
    cvd_running: Optional[float],
) -> Dict:
    """Compact leak-safe state at bar i (only bars <= i contribute)."""
    if not bars:
        return {}
    b = bars[i]
    close = b["close"]
    prev_close = refs.get("prev_close")
    change_pct = (
        round((close - prev_close) / prev_close * 100, 2) if prev_close else None
    )
    day_high = max(x["high"] for x in bars[: i + 1])
    day_low = min(x["low"] for x in bars[: i + 1])
    vwap_side = "ABOVE" if (vwap and close > vwap) else ("BELOW" if vwap else "N/A")
    return {
        "ltp": round(close, 2),
        "change_pct": change_pct,
        "day_high": round(day_high, 2),
        "day_low": round(day_low, 2),
        "vwap": vwap,
        "vwap_side": vwap_side,
        "structure": structure_type,
        "cvd_net": cvd_running,
        "timestamp": _iso(ist_datetime(b["date"], b["hour"])),
    }


def _reconstruct_events(index: str, day, bars: List[Dict], refs: Dict, tape: Dict) -> List[Dict]:
    events: List[Dict] = []
    emitted_signatures: set = set()
    n = len(bars)
    if n == 0:
        return events

    prev_close = refs.get("prev_close")
    pdh, pdl = refs.get("prev_high"), refs.get("prev_low")
    wh, wl = refs.get("week_high"), refs.get("week_low")

    # reference levels that are valid pre-open
    resistances = [(pdh, "PREV_DAY_HIGH"), (wh, "WEEK_HIGH")]
    supports = [(pdl, "PREV_DAY_LOW"), (wl, "WEEK_LOW")]
    resistances = [(lvl, lbl) for lvl, lbl in resistances if lvl]
    supports = [(lvl, lbl) for lvl, lbl in supports if lvl]

    orh = orl = None
    or_known = False

    confirmed_sh: List[Tuple[int, float]] = []
    confirmed_sl: List[Tuple[int, float]] = []
    swing_state = {}  # charts per (type, idx) signature

    level_state: Dict[str, Dict] = {}  # key (level,label,kind) -> pending info
    prev_bull = prev_bear = False

    history_bars: List[Dict] = []
    cvd_running: Optional[float] = 0.0
    volume_minutes: List[Tuple[str, int]] = []  # (utc minute iso, delta) chronological

    last_state = None
    reversal_ts = None  # first bullish<->bearish structure flip, once known
    prev_structure = None

    def emit(event_type, ts, evidence, synthetic, phase_ts=None, state=None):
        sig = (event_type, evidence.get("signature_key", ""))
        if sig in emitted_signatures:
            return
        emitted_signatures.add(sig)
        ev = {
            "timestamp": _iso(ts),
            "type": event_type,
            "phase": assign_phase(event_type, phase_ts or ts, reversal_ts),
            "source_feature": evidence.get("source_feature", "mbie.reconstruction"),
            "evidence": {k: v for k, v in evidence.items() if k not in ("signature_key", "source_feature")},
            "state_before": state.get("before") if state else None,
            "state_after": state.get("after") if state else None,
            "synthetic": bool(synthetic),
        }
        events.append(ev)

    for i in range(n):
        b = bars[i]
        bar_ts = ist_datetime(b["date"], b["hour"])
        history_bars.append(b)
        closes = [x["close"] for x in history_bars]
        opens = [x["open"] for x in history_bars]
        highs = [x["high"] for x in history_bars]
        lows = [x["low"] for x in history_bars]

        # opening range becomes known once we pass 09:30 IST
        if not or_known and bar_ts.hour * 60 + bar_ts.minute >= 9 * 60 + 30:
            orh, orl = build_opening_range(history_bars)
            or_known = True
            if orh and orl:
                resistances = resistances + [(orh, "OPENING_RANGE_HIGH")]
                supports = supports + [(orl, "OPENING_RANGE_LOW")]

        # vwap cross (synthetic proxy, only bars <= i)
        vwap = session_vwap_proxy(history_bars)

        # structure (confirmed swings only => leak-safe)
        swings = detect_swings(highs, lows, SWING_LOOKBACK)
        for j, p in swings[0]:
            if j == i - SWING_LOOKBACK:
                confirmed_sh.append((j, p))
        for j, p in swings[1]:
            if j == i - SWING_LOOKBACK:
                confirmed_sl.append((j, p))
        confirmed_sh.sort()
        confirmed_sl.sort()
        classified = classify_structure_events(confirmed_sh, confirmed_sl)
        bos = detect_bos(closes[-1], confirmed_sh, confirmed_sl)
        choch = detect_choch(classified)
        displacement = detect_displacement(opens, highs, lows, closes)
        sweep = detect_liquidity_sweep(highs, lows, closes, confirmed_sh, confirmed_sl)
        bull = detect_bull_trap(
            closes, highs, confirmed_sh, pdh=pdh or orh, orh=orh, lookback=5
        )
        bear = detect_bear_trap(
            closes, lows, confirmed_sl, pdl=pdl or orl, orl=orl, lookback=5
        )

        # structure label for state
        mss = compute_market_structure_score(
            classified, bos, choch, displacement, bull, bear
        )
        ibs = compute_institutional_bias_score(
            classified, bos, choch, sweep, displacement, closes[-1], {}, pdh, pdl
        )
        structure_type, _ = determine_output(classified, bos, choch, mss, ibs)
        if (
            reversal_ts is None
            and prev_structure is not None
            and structure_type != prev_structure
            and {structure_type, prev_structure} <= {"BULLISH", "BEARISH"}
        ):
            reversal_ts = bar_ts
        prev_structure = structure_type

        # tape volume context (leak-safe rolling baseline)
        tape_delta = None
        utc_minute = bar_ts.astimezone(timezone.utc).replace(second=0, microsecond=0).isoformat()
        tape_delta = tape.get(utc_minute)

        # ── event: gap (bar 0 only) ─────────────────────────────────────
        if i == 0 and prev_close:
            gap_pcent = round((opens[0] - prev_close) / prev_close * 100, 2)
            if abs(gap_pcent) > 0.001:
                gap_type = "GAP_UP" if opens[0] > prev_close else "GAP_DOWN"
                evidence = {
                    "level": round(prev_close, 2),
                    "gap_open": round(opens[0], 2),
                    "gap_pct": gap_pcent,
                    "source_feature": "mbie.reconstruction.load_reference_context",
                    "signature_key": "0",
                }
                emit(
                    gap_type,
                    bar_ts,
                    evidence,
                    synthetic=False,
                    phase_ts=bar_ts,
                    state={
                        "before": {"ltp": round(prev_close, 2), "ltp_source": "prev_day_close"},
                        "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                    },
                )

        # ── events: swing structure (HH/HL/LH/LL) ──────────────────────
        _KIND_MAP = {
            "HH": "HIGHER_HIGH",
            "HL": "HIGHER_LOW",
            "LH": "LOWER_HIGH",
            "LL": "LOWER_LOW",
        }
        for ev in classified:
            if ev["kind"] in _KIND_MAP and ev["idx"] == i - SWING_LOOKBACK:
                kind = _KIND_MAP[ev["kind"]]
                sig = f"{kind}:{ev['idx']}:{round(ev['price'],2)}"
                if sig in swing_state:
                    continue
                swing_state[sig] = True
                evidence = {
                    "level": round(ev["price"], 2),
                    "swing_idx": ev["idx"],
                    "confirmed_after_bars": SWING_LOOKBACK,
                    "source_feature": "marketdata.services.swing_detector.classify_structure_events",
                    "signature_key": sig,
                }
                emit(
                    kind,
                    bar_ts,
                    evidence,
                    synthetic=False,
                    phase_ts=bar_ts,
                    state={
                        "before": last_state,
                        "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                    },
                )

        # ── events: liquidity sweep ─────────────────────────────────────
        if sweep:
            sig = f"SWEEP:{sweep['direction']}:{round(sweep.get('swept_level',0),2)}"
            evidence = {
                "direction": sweep["direction"],
                "swept_level": round(sweep["swept_level"], 2),
                "interpretation": sweep["interpretation"],
                "source_feature": "marketdata.services.swing_detector.detect_liquidity_sweep",
                "signature_key": sig,
            }
            emit(
                "LIQUIDITY_SWEEP",
                bar_ts,
                evidence,
                synthetic=False,
                phase_ts=bar_ts,
                state={
                    "before": last_state,
                    "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                },
            )

        # ── events: bull / bear trap (rising edge only) ─────────────────
        if bull and not prev_bull:
            evidence = {
                "pdh": pdh,
                "orh": orh,
                "lookback_bars": 5,
                "source_feature": "marketdata.services.swing_detector.detect_bull_trap",
                "signature_key": "BULL",
            }
            emit(
                "POSSIBLE_BULL_TRAP",
                bar_ts,
                evidence,
                synthetic=False,
                phase_ts=bar_ts,
                state={
                    "before": last_state,
                    "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                },
            )
        if bear and not prev_bear:
            evidence = {
                "pdl": pdl,
                "orl": orl,
                "lookback_bars": 5,
                "source_feature": "marketdata.services.swing_detector.detect_bear_trap",
                "signature_key": "BEAR",
            }
            emit(
                "POSSIBLE_BEAR_TRAP",
                bar_ts,
                evidence,
                synthetic=False,
                phase_ts=bar_ts,
                state={
                    "before": last_state,
                    "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                },
            )
        prev_bull, prev_bear = bull, bear

        # ── events: vwap reclaim / rejection (synthetic proxy) ──────────
        if i > 0 and vwap:
            prev_close_v = history_bars[i - 1]["close"]
            prev_side = prev_close_v > vwap
            curr_side = closes[-1] > vwap
            if prev_side != curr_side:
                ev_type = "VWAP_RECLAIM" if curr_side else "VWAP_REJECTION"
                sig = f"{ev_type}:{round(vwap,2)}"
                evidence = {
                    "vwap": vwap,
                    "cross_from": "ABOVE" if prev_side else "BELOW",
                    "cross_to": "ABOVE" if curr_side else "BELOW",
                    "vwap_proxy": True,
                    "source_feature": "mbie.reconstruction.session_vwap_proxy",
                    "signature_key": sig,
                }
                emit(
                    ev_type,
                    bar_ts,
                    evidence,
                    synthetic=True,
                    phase_ts=bar_ts,
                    state={
                        "before": last_state,
                        "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                    },
                )

        # ── events: level interaction state machine ─────────────────────
        for lvl, lbl in resistances:
            key = f"R:{round(lvl,2)}:{lbl}"
            st = level_state.get(key)
            if st is None:
                before = history_bars[i - 1]["close"] if i > 0 else opens[0]
                if before < lvl and lows[i] <= lvl <= highs[i]:
                    level_state[key] = {"status": "pending", "touch_idx": i, "above_run": 0}
                    evidence = {
                        "level": round(lvl, 2),
                        "label": lbl,
                        "touch_low": round(lows[i], 2),
                        "source_feature": "mbie.reconstruction._reconstruct_events",
                        "signature_key": f"TEST:{key}",
                    }
                    emit(
                        "RESISTANCE_TEST",
                        bar_ts,
                        evidence,
                        synthetic=False,
                        phase_ts=bar_ts,
                        state={
                            "before": last_state,
                            "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                        },
                    )
            else:
                st["above_run"] = st["above_run"] + 1 if closes[-1] > lvl else 0
                if i - st["touch_idx"] >= LEVEL_FOLLOW_WINDOW:
                    level_state.pop(key)
                    continue
                if st["above_run"] >= CONFIRM_SCALE:
                    level_state.pop(key)
                    evidence = {
                        "level": round(lvl, 2),
                        "label": lbl,
                        "direction": "BULLISH",
                        "consecutive_closes_above": st["above_run"],
                        "source_feature": "mbie.reconstruction._reconstruct_events",
                        "signature_key": f"BO:{key}",
                    }
                    emit(
                        "BREAKOUT",
                        bar_ts,
                        evidence,
                        synthetic=False,
                        phase_ts=bar_ts,
                        state={
                            "before": last_state,
                            "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                        },
                    )
                elif closes[-1] < lvl and st["touch_idx"] < i:
                    level_state.pop(key)
                    evidence = {
                        "level": round(lvl, 2),
                        "label": lbl,
                        "direction": "BEARISH",
                        "source_feature": "mbie.reconstruction._reconstruct_events",
                        "signature_key": f"REJ:{key}",
                    }
                    emit(
                        "REJECTION",
                        bar_ts,
                        evidence,
                        synthetic=False,
                        phase_ts=bar_ts,
                        state={
                            "before": last_state,
                            "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                        },
                    )

        for lvl, lbl in supports:
            key = f"S:{round(lvl,2)}:{lbl}"
            st = level_state.get(key)
            if st is None:
                before = history_bars[i - 1]["close"] if i > 0 else opens[0]
                if before > lvl and lows[i] <= lvl <= highs[i]:
                    level_state[key] = {"status": "pending", "touch_idx": i, "below_run": 0}
                    evidence = {
                        "level": round(lvl, 2),
                        "label": lbl,
                        "touch_low": round(lows[i], 2),
                        "source_feature": "mbie.reconstruction._reconstruct_events",
                        "signature_key": f"TEST:{key}",
                    }
                    emit(
                        "SUPPORT_TEST",
                        bar_ts,
                        evidence,
                        synthetic=False,
                        phase_ts=bar_ts,
                        state={
                            "before": last_state,
                            "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                        },
                    )
            else:
                st["below_run"] = st["below_run"] + 1 if closes[-1] < lvl else 0
                if i - st["touch_idx"] >= LEVEL_FOLLOW_WINDOW:
                    level_state.pop(key)
                    continue
                if closes[-1] > lvl and st["touch_idx"] < i:
                    level_state.pop(key)
                    evidence = {
                        "level": round(lvl, 2),
                        "label": lbl,
                        "direction": "BULLISH",
                        "source_feature": "mbie.reconstruction._reconstruct_events",
                        "signature_key": f"RC:{key}",
                    }
                    emit(
                        "RECLAIM",
                        bar_ts,
                        evidence,
                        synthetic=False,
                        phase_ts=bar_ts,
                        state={
                            "before": last_state,
                            "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                        },
                    )
                elif st["below_run"] >= CONFIRM_SCALE:
                    level_state.pop(key)
                    evidence = {
                        "level": round(lvl, 2),
                        "label": lbl,
                        "direction": "BEARISH",
                        "consecutive_closes_below": st["below_run"],
                        "source_feature": "mbie.reconstruction._reconstruct_events",
                        "signature_key": f"BD:{key}",
                    }
                    emit(
                        "BREAKDOWN",
                        bar_ts,
                        evidence,
                        synthetic=False,
                        phase_ts=bar_ts,
                        state={
                            "before": last_state,
                            "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                        },
                    )

        # ── events: volume (tape days only, never fabricated) ───────────
        if tape_delta is not None:
            volume_minutes.append((utc_minute, tape_delta))
            if tape_delta != 0:
                cvd_running = (cvd_running or 0) + int(tape_delta)
            baseline_deltas = [d for _, d in volume_minutes[:-1][-VOLUME_ROLLING:]]
            baseline = sum(baseline_deltas) / len(baseline_deltas) if baseline_deltas else 0
            if baseline > 0:
                ratio = tape_delta / baseline
                if tape_delta >= VOLUME_EXPAND_MULT * baseline:
                    last_expand = None
                    for ev in reversed(events):
                        if ev["type"] == "VOLUME_EXPANSION":
                            last_expand = ev["timestamp"]
                            break
                    if last_expand is None or bar_ts > ist_from_iso(last_expand) + timedelta(minutes=10):
                        evidence = {
                            "minute_delta": tape_delta,
                            "baseline": round(baseline, 1),
                            "ratio": round(ratio, 2),
                            "minutes_rolling": VOLUME_ROLLING,
                            "source_feature": "mbie.reconstruction.load_tape_minute_deltas",
                            "signature_key": f"EXP:{bar_ts.isoformat()[:16]}",
                        }
                        emit(
                            "VOLUME_EXPANSION",
                            bar_ts,
                            evidence,
                            synthetic=False,
                            phase_ts=bar_ts,
                            state={
                                "before": last_state,
                                "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                            },
                        )
                elif tape_delta <= VOLUME_CONTRACT_MULT * baseline and tape_delta > 0:
                    last_contract = None
                    for ev in reversed(events):
                        if ev["type"] == "VOLUME_CONTRACTION":
                            last_contract = ev["timestamp"]
                            break
                    if last_contract is None or bar_ts > ist_from_iso(last_contract) + timedelta(minutes=15):
                        evidence = {
                            "minute_delta": tape_delta,
                            "baseline": round(baseline, 1),
                            "ratio": round(ratio, 2),
                            "minutes_rolling": VOLUME_ROLLING,
                            "source_feature": "mbie.reconstruction.load_tape_minute_deltas",
                            "signature_key": f"CON:{bar_ts.isoformat()[:16]}",
                        }
                        emit(
                            "VOLUME_CONTRACTION",
                            bar_ts,
                            evidence,
                            synthetic=False,
                            phase_ts=bar_ts,
                            state={
                                "before": last_state,
                                "after": _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_running),
                            },
                        )

        last_state = _state_snapshot(
            history_bars, i, refs, vwap, structure_type, cvd_running
        )

    return events


def ist_from_iso(iso_str: str) -> datetime:
    return datetime.fromisoformat(iso_str)


def _build_phases(events: List[Dict], bars: List[Dict], first_ts) -> List[Dict]:
    """
    Ordered canonical phase timeline derived from event order + bar coverage.
    Consecutive same-phase events merge; OPEN and CLOSE bookends always present.
    """
    if not bars:
        return []
    phases: List[Dict] = []

    def _append(label, start_iso, end_iso, first_ltp, last_ltp, count):
        if phases and phases[-1]["phase"] == label:
            if end_iso:
                phases[-1]["end"] = end_iso
            phases[-1]["last_ltp"] = last_ltp
            phases[-1]["event_count"] += count
        else:
            phases.append(
                {
                    "phase": label,
                    "start": start_iso,
                    "end": end_iso,
                    "first_ltp": first_ltp,
                    "last_ltp": last_ltp,
                    "event_count": count,
                }
            )

    open_bar = bars[0]
    open_ts = _iso(ist_datetime(open_bar["date"], open_bar["hour"]))
    _append("OPEN", open_ts, None, round(open_bar["open"], 2), round(open_bar["close"], 2), 0)

    for ev in events:
        _append(
            ev["phase"],
            ev["timestamp"],
            ev["timestamp"],
            ev["state_after"]["ltp"] if ev.get("state_after") else None,
            ev["state_after"]["ltp"] if ev.get("state_after") else None,
            1,
        )

    close_bar = bars[-1]
    close_ts = _iso(ist_datetime(close_bar["date"], close_bar["hour"]))
    last_phase = phases[-1]["phase"] if phases else "OPEN"
    if last_phase != "CLOSE":
        _append(
            "CLOSE",
            close_ts,
            close_ts,
            round(close_bar["close"], 2),
            round(close_bar["close"], 2),
            0,
        )
    return phases


def _data_gaps(index: str, interval: str, bars: List[Dict], tape: Dict) -> List[Dict]:
    gaps: List[Dict] = []
    if not bars:
        gaps.append(
            {
                "code": "NO_BARS",
                "detail": f"No {interval} MarketRecord rows for {index} on this day.",
            }
        )
    else:
        first_ts = ist_datetime(bars[0]["date"], bars[0]["hour"])
        last_ts = ist_datetime(bars[-1]["date"], bars[-1]["hour"])
        span_min = (last_ts - first_ts).total_seconds() / 60
        if span_min < 300:
            gaps.append(
                {
                    "code": "PARTIAL_DAY",
                    "detail": f"Only {len(bars)} bars spanning ~{int(span_min)} min (<305 min session).",
                }
            )
    if not tape:
        gaps.append(
            {
                "code": "NO_INTRADAY_VOLUME",
                "detail": (
                    "No OrderFlowBar tape for this day — VOLUME_EXPANSION / "
                    "VOLUME_CONTRACTION events are omitted (never fabricated)."
                ),
            }
        )
    gaps.append(
        {
            "code": "VWAP_SYNTHETIC",
            "detail": (
                "Historical intraday bars carry no volume; VWAP events use an "
                "equal-weight typical-price proxy labelled is_synthetic=True."
            ),
        }
    )
    gaps.append(
        {
            "code": "NO_VOLUME_PROFILE",
            "detail": (
                "Prev-day POC/VAH/VAL volume profile is not computable (no "
                "intraday volume) - price_action_engine signals not applicable."
            ),
        }
    )
    return gaps


def _assemble(index_upper: str, day, interval: str, bars: List[Dict], refs: Dict, tape: Dict) -> Dict:
    """Core assembly: pure given already-loaded data. JSON-serializable."""
    events = _reconstruct_events(index_upper, day, bars, refs, tape)

    orh, orl = build_opening_range(bars)

    phases = _build_phases(events, bars, None)

    # summary
    event_counts: Dict[str, int] = {}
    for ev in events:
        event_counts[ev["type"]] = event_counts.get(ev["type"], 0) + 1
    summary = {}
    if bars:
        first_ts = ist_datetime(bars[0]["date"], bars[0]["hour"])
        last_ts = ist_datetime(bars[-1]["date"], bars[-1]["hour"])
        summary = {
            "first_bar_ts": _iso(first_ts),
            "last_bar_ts": _iso(last_ts),
            "bars": len(bars),
            "open": round(bars[0]["open"], 2),
            "close": round(bars[-1]["close"], 2),
            "day_high": round(max(b["high"] for b in bars), 2),
            "day_low": round(min(b["low"] for b in bars), 2),
            "day_range_pct": round(
                (max(b["high"] for b in bars) - min(b["low"] for b in bars))
                / (refs.get("prev_close") or bars[0]["open"])
                * 100,
                2,
            ),
            "change_pct": round(
                (bars[-1]["close"] - bars[0]["open"]) / bars[0]["open"] * 100, 2
            ),
            "event_count": len(events),
            "event_counts": event_counts,
        }
        if refs.get("prev_close"):
            summary["change_vs_prev_close_pct"] = round(
                (bars[-1]["close"] - refs["prev_close"]) / refs["prev_close"] * 100, 2
            )
    else:
        summary = {"bars": 0, "event_count": 0, "event_counts": event_counts}

    return {
        "version": RECONSTRUCT_VERSION,
        "meta": {
            "index": index_upper,
            "trading_date": day.isoformat(),
            "interval": interval,
        },
        "reference_levels": refs,
        "opening_range": {
            "high": round(orh, 2) if orh else None,
            "low": round(orl, 2) if orl else None,
            "known_after": "09:30 IST" if (orh or orl) else None,
        },
        "phases": phases,
        "events": events,
        "summary": summary,
        "data_gaps": _data_gaps(index_upper, interval, bars, tape),
    }


def reconstruct_day_from_data(index, day, bars, refs, tape, interval: str = "5m") -> Dict:
    """
    Pure reconstruction from explicitly provided data (no DB access).

    Deterministic and leak-safe; identical inputs produce identical JSON.
    """
    index_upper = index.upper()
    day = date.fromisoformat(str(day)) if isinstance(day, str) else day
    return _assemble(index_upper, day, interval, bars, refs, tape)


def reconstruct_day(index: str, day, interval: str = "5m") -> Dict:
    """
    Reconstruct one trading day from the database. Deterministic,
    JSON-serializable, leak-safe.

    Returns:
        dict with: meta, reference_levels, opening_range, events, phases,
        summary, data_gaps
    """
    index_upper = index.upper()
    day = date.fromisoformat(str(day)) if isinstance(day, str) else day

    bars = load_day_bars(index_upper, day, interval)
    refs = load_reference_context(index_upper, day)
    tape = load_tape_minute_deltas(index_upper, day)

    return _assemble(index_upper, day, interval, bars, refs, tape)