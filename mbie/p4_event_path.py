"""
mbie.p4_event_path -- P4 supplemental event + path detection.

Builds on the P3 deterministic day reconstruction (mbie.reconstruction) by
adding the *confirmed missing* event classes and narrative *paths*:

New event classes (each carries timestamp + evidence, leak-safe):
  FALSE_BREAKOUT / FALSE_BREAKDOWN      -- a confirmed break whose close snaps
                                           back through the level inside the
                                           existing follow window.
  MOMENTUM_FAILURE                      -- a displacement impulse retraces
                                           >= 50% of its body inside the window.
  BREAKOUT_FAILURE / BREAKDOWN_FAILURE  -- tape days only: a confirmed break is
                                           NOT corroborated by tape flow
                                           (running CVD against the break).
  NO_FOLLOW_THROUGH                     -- an initiating move (UP_MOVE/DOWN_MOVE/
                                           BREAKOUT/BREAKDOWN/REVERSAL) makes no
                                           new extreme and closes back through
                                           the initiating bar before any swing
                                           confirms follow-through.
  TREND_CONTINUATION                    -- established trend resumes with a new
                                           HL (uptrend) / LH (downtrend),
                                           reusing detect_choch's min_trend_swings.
  REVERSAL                              -- explicit BULLISH<->BEARISH flip of
                                           the structure regime + optional CHOCH.

Move events:
  UP_MOVE / DOWN_MOVE                   -- a measurable displacement impulse
                                           (reuses detect_displacement).

Paths:
  build_paths(events) reduces the chronological narrative stream into paths
  (initiator -> ... -> terminal), e.g. the canonical
      UP_MOVE -> NO_FOLLOW_THROUGH -> REJECTION -> REVERSAL        (BEAR_TRAP_PATH)
      DOWN_MOVE -> NO_FOLLOW_THROUGH -> RECLAIM -> REVERSAL        (BULL_TRAP_PATH)

Reuse (never re-implemented here):
  * marketdata.services.swing_detector   -- swings, structure, CHOCH,
                                            displacement, market structure.
  * marketdata.pattern_detector          -- candlestick reversal patterns used
                                            as corroborating evidence.
  * marketdata.signal_engine._classify_regime -- regime label (VIX unavailable
                                            historically -> change/pcr inputs,
                                            documented).
  * traps.cvd_engine._approx_gamma       -- identical BS gamma for historical
                                            GEX reference from OISnapshot OI/IV.
  * mbie.reconstruction helpers          -- vwap proxy, state snapshots, level
                                            windows (LEVEL_FOLLOW_WINDOW),
                                            volume multipliers.

Threshold policy: no new magic numbers. Windows/ratios reuse existing project
rules (LEVEL_FOLLOW_WINDOW=3, VOLUME_EXPAND_MULT=3.0, detect_choch
min_trend_swings=2, detect_displacement body_mult=2.0/body_ratio=0.55,
get_gex GEX=OI*gamma*spot^2*0.0001 & near-zero flip at |cum|<0.5). The only new
rule that has no existing home is the 50% displacement-body retrace used for
MOMENTUM_FAILURE (standard impulse-retrace confirmation) -- explicitly
documented as DISPLACEMENT_RETRACE_PCT.

Deterministic, JSON-serializable, no DB writes, no broker execution.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Tuple, Any
from types import SimpleNamespace

from marketdata.services.swing_detector import (
    detect_swings,
    classify_structure_events,
    detect_choch,
    detect_displacement,
    compute_market_structure_score,
    compute_institutional_bias_score,
    determine_output,
)
from marketdata.signal_engine import _classify_regime

from .reconstruction import (
    ist_datetime,
    ist_from_iso,
    _iso,
    session_vwap_proxy,
    _state_snapshot,
    SWING_LOOKBACK,
    LEVEL_FOLLOW_WINDOW,
    VOLUME_EXPAND_MULT,
)

P4_VERSION = "mbie.p4_event_path.v1"

# ── New event taxonomy (only confirmed-missing classes) ──────────────────────

P4_MOVE_EVENT_TYPES = frozenset({"UP_MOVE", "DOWN_MOVE"})
P4_FAILURE_EVENT_TYPES = frozenset(
    {
        "FALSE_BREAKOUT",
        "FALSE_BREAKDOWN",
        "MOMENTUM_FAILURE",
        "BREAKOUT_FAILURE",
        "BREAKDOWN_FAILURE",
        "NO_FOLLOW_THROUGH",
    }
)
P4_EVENT_TYPES = P4_FAILURE_EVENT_TYPES | P4_MOVE_EVENT_TYPES | frozenset(
    {"TREND_CONTINUATION", "REVERSAL"}
)

P4_EVENT_PHASE = {
    "UP_MOVE": "INITIAL_MOVE",
    "DOWN_MOVE": "INITIAL_MOVE",
    "FALSE_BREAKOUT": "TRAP_FAILURE",
    "FALSE_BREAKDOWN": "TRAP_FAILURE",
    "MOMENTUM_FAILURE": "TRAP_FAILURE",
    "BREAKOUT_FAILURE": "TRAP_FAILURE",
    "BREAKDOWN_FAILURE": "TRAP_FAILURE",
    "NO_FOLLOW_THROUGH": "TRAP_FAILURE",
    "TREND_CONTINUATION": "CONTINUATION",
    "REVERSAL": "REVERSAL",
}

# Narrative types used by path building -- these carry the day's story.
NARRATIVE_EVENT_TYPES = frozenset(
    P4_EVENT_TYPES
    | {
        "GAP_UP",
        "GAP_DOWN",
        "BREAKOUT",
        "BREAKDOWN",
        "RECLAIM",
        "REJECTION",
        "LIQUIDITY_SWEEP",
        "POSSIBLE_BULL_TRAP",
        "POSSIBLE_BEAR_TRAP",
    }
)

# Events that start a narrative path.
PATH_INITIATORS = frozenset(
    {"UP_MOVE", "DOWN_MOVE", "BREAKOUT", "BREAKDOWN", "GAP_UP", "GAP_DOWN"}
)
# Events that always terminate the current narrative path.
PATH_TERMINALS = frozenset({"REVERSAL"})

# Documented new threshold (only rule without an existing project home):
# momentum failure = close retraces >= 50% of the displacement body.
DISPLACEMENT_RETRACE_PCT = 0.5

# GEX math constants -- mirror traps.cvd_engine.get_gex:
#   net_gex = put_gex_dealer - call_gex_dealer, scaled by 0.0001
#   flip level = first strike where |cumulative net_gex| < 0.5
GEX_DEALER_SCALE = 0.0001
GEX_FLIP_NEAR_ZERO = 0.5


# ── Loaders (DB / lazy, leak-safe) ───────────────────────────────────────────


def load_smart_levels(index: str, day):
    """
    Smart-money levels known pre-open (computed daily at 8:45 AM, stored with
    date). Only rows with date <= trading-day are valid (never same-day live
    levels, never future). Empty list on days without them.
    """
    from traps.models import SmartMoneyLevel

    rows = SmartMoneyLevel.objects.filter(
        index=index.upper(), date__lte=day, is_active=True
    ).order_by("-date", "price")
    out = []
    for r in rows:
        out.append(
            {
                "label": r.level_type,
                "price": round(float(r.price), 2),
                "price_low": round(float(r.price_low), 2) if r.price_low else None,
                "price_high": round(float(r.price_high), 2) if r.price_high else None,
                "strength": r.strength,
                "date": r.date.isoformat(),
            }
        )
    return out


def load_oi_snapshots(index: str, day) -> List[Dict]:
    """
    OISnapshot rows (REAL_LIVE tape) for the day, chronological. Used only for
    the GEX reference and per-timestamp GEX flip level; empty on non-tape days.
    """
    from traps.models import OISnapshot

    rows = (
        OISnapshot.objects.filter(index=index.upper(), timestamp__date=day)
        .order_by("timestamp", "strike")
        .values(
            "timestamp", "strike", "spot", "call_oi", "put_oi",
            "call_iv", "put_iv", "pcr_overall", "max_pain",
        )
    )
    return [
        {
            "timestamp": r["timestamp"],
            "strike": int(r["strike"]),
            "spot": float(r["spot"] or 0),
            "call_oi": float(r["call_oi"] or 0),
            "put_oi": float(r["put_oi"] or 0),
            "call_iv": float(r["call_iv"] or 0),
            "put_iv": float(r["put_iv"] or 0),
            "pcr_overall": float(r["pcr_overall"] or 1.0),
            "max_pain": float(r["max_pain"] or 0),
        }
        for r in rows
    ]


# ── Historical GEX reference (reuses traps.cvd_engine math) ──────────────────


def gex_flip_from_oi(snap_rows: List[Dict], index: str, up_to_ts=None) -> Optional[Dict]:
    """
    GEX flip level computed from OISnapshot OI + IV, mirroring
    traps.cvd_engine.get_gex but from persisted rows (get_gex reads the live
    option-chain cache). Gamma is approximated with the SAME
    traps.cvd_engine._approx_gamma so numbers are comparable.

    Leak-safe: only rows with timestamp <= up_to_ts contribute.
    """
    from traps.cvd_engine import _approx_gamma, INDEX_STEP

    idx = index.upper()
    step = INDEX_STEP.get(idx, 50)
    snaps = [
        r for r in snap_rows
        if up_to_ts is None or r["timestamp"] <= up_to_ts
    ]
    if not snaps:
        return None

    latest_ts = max(s["timestamp"] for s in snaps)
    use = [s for s in snaps if s["timestamp"] == latest_ts]
    atm_cache: Dict[float, float] = {}

    def _gamma(spot: float, strike: int, iv: float):
        vix = iv or 15.0
        key = spot * 100000 + strike
        if key not in atm_cache:
            atm_cache[key] = _approx_gamma(spot, strike, vix)
        return atm_cache[key]

    gex_by_strike: List[Dict] = []
    total_ce = total_pe = 0.0
    for s in use:
        spot = s["spot"] or s.get("_spot") or 0
        if not spot:
            spot = s["spot"]
        if not spot:
            continue
        if abs(s["strike"] - round(spot / step) * step) > step * 12:
            continue
        ce_gamma = _gamma(spot, s["strike"], s["call_iv"])
        pe_gamma = _gamma(spot, s["strike"], s["put_iv"])
        ce_gex = s["call_oi"] * ce_gamma * spot * spot * GEX_DEALER_SCALE
        pe_gex = s["put_oi"] * pe_gamma * spot * spot * GEX_DEALER_SCALE
        net = pe_gex - ce_gex
        total_ce += ce_gex
        total_pe += pe_gex
        gex_by_strike.append(
            {"strike": s["strike"], "net_gex": round(net / 1e6, 2)}
        )

    if not gex_by_strike:
        return None

    cumulative = 0.0
    flip_level: Optional[float] = None
    for g in sorted(gex_by_strike, key=lambda x: x["strike"]):
        cumulative += g["net_gex"]
        if abs(cumulative) < GEX_FLIP_NEAR_ZERO:
            flip_level = float(g["strike"])
            break
    if flip_level is None and gex_by_strike:
        flip_level = float(sorted(gex_by_strike, key=lambda x: x["strike"])[-1]["strike"])

    return {
        "flip_level": round(flip_level, 2) if flip_level else None,
        "total_gex": round((total_pe - total_ce) / 1e6, 2),
        "is_positive": (total_pe - total_ce) > 0,
        "computed_at": _iso(latest_ts),
        "strikes_used": len(gex_by_strike),
        "source": "OISnapshot:REAL_LIVE + traps.cvd_engine math",
    }


# ── Pattern corroboration (reuses marketdata.pattern_detector) ────────────────


def _candlestick_patterns(bars: List[Dict]) -> List[Dict]:
    """
    Re-run the existing PatternDetector over a window of bars. Returns
    [{type, confidence}] for corroborating evidence (never a primary trigger).
    """
    from marketdata.pattern_detector import PatternDetector

    if len(bars) < 3:
        return []
    records = [
        SimpleNamespace(
            open=float(b["open"]),
            high=float(b["high"]),
            low=float(b["low"]),
            close=float(b["close"]),
            interval="5m",
        )
        for b in bars
    ]
    detected = PatternDetector(records).detect_all_patterns()
    return [
        {"type": d["type"], "confidence": d["confidence"]}
        for d in detected
    ]


# ── Supplemental event detection (pure pass over bars, leak-safe) ──────────────


def _confirmed_swings(highs, lows, i, lookback=SWING_LOOKBACK):
    """Confirmed swing pivots exactly lagged by the lookback window."""
    sh: List[Tuple[int, float]] = []
    sl: List[Tuple[int, float]] = []
    if i >= lookback:
        swings = detect_swings(highs[: i + 1], lows[: i + 1], lookback)
        for j, p in swings[0]:
            if j == i - lookback:
                sh.append((j, p))
        for j, p in swings[1]:
            if j == i - lookback:
                sl.append((j, p))
    return sh, sl


def detect_supplemental_events(
    index: str,
    day,
    bars: List[Dict],
    refs: Dict,
    events: List[Dict],
    tape: Dict,
    smart_levels: Optional[List[Dict]] = None,
    oi_rows: Optional[List[Dict]] = None,
) -> List[Dict]:
    """
    Detect the confirmed-missing event classes for one day. ``events`` are the
    P3 reconstruction events (chronological). Returns P4 event dicts in the
    same schema as P3 events.
    """
    smart_levels = smart_levels or []
    oi_rows = oi_rows or []
    n = len(bars)
    if n == 0:
        return []

    ts_to_idx: Dict[str, int] = {}
    for i, b in enumerate(bars):
        ts_to_idx[_iso(ist_datetime(b["date"], b["hour"]))] = i

    # Pre-index P3 anchors that a follow-through decision depends on.
    breakout_anchors: List[Dict] = []
    breakdown_anchors: List[Dict] = []
    for ev in events:
        idx = ts_to_idx.get(ev["timestamp"])
        if idx is None:
            continue
        if ev["type"] == "BREAKOUT":
            breakout_anchors.append(
                {
                    "idx": idx,
                    "level": float(ev["evidence"].get("level", 0) or 0),
                    "label": ev["evidence"].get("label", ""),
                }
            )
        elif ev["type"] == "BREAKDOWN":
            breakdown_anchors.append(
                {
                    "idx": idx,
                    "level": float(ev["evidence"].get("level", 0) or 0),
                    "label": ev["evidence"].get("label", ""),
                }
            )

    # Anchors for NO_FOLLOW_THROUGH from live initiator events (UP/DOWN_MOVE,
    # BREAKOUT/BREAKDOWN, REVERSAL). Filled as we walk (leak-safe).
    move_anchors: List[Dict] = []  # {idx, direction('UP'/'DOWN'), open, oi?}

    cvd_by_bar: List[float] = []
    cvd_running = 0.0
    for i, b in enumerate(bars):
        bar_ts = ist_datetime(b["date"], b["hour"])
        delta = tape.get(
            bar_ts.astimezone(timezone.utc).replace(second=0, microsecond=0).isoformat()
        )
        if delta is not None:
            cvd_running += int(delta)
        cvd_by_bar.append(cvd_running)

    out: List[Dict] = []
    emitted: set = set()
    history_bars: List[Dict] = []
    confirmed_sh: List[Tuple[int, float]] = []
    confirmed_sl: List[Tuple[int, float]] = []
    prev_structure = None
    pending_move = None  # {direction, idx}
    trend_kind_state: List[str] = []  # recent meaningful kinds (HH..)
    vwap = 0.0
    structure_type = "RANGE"

    def emit(ev_type, ts, evidence, synthetic=False, phase_ts=None, state=None):
        sig = (ev_type, evidence.get("signature_key", ""))
        if sig in emitted:
            return
        emitted.add(sig)
        ev = {
            "timestamp": _iso(ts),
            "type": ev_type,
            "phase": P4_EVENT_PHASE.get(ev_type, "TRAP_FAILURE"),
            "source_feature": evidence.get("source_feature", "mbie.p4_event_path"),
            "evidence": {
                k: v for k, v in evidence.items() if k not in ("signature_key", "source_feature")
            },
            "state_before": state.get("before") if state else None,
            "state_after": state.get("after") if state else None,
            "synthetic": bool(synthetic),
        }
        out.append(ev)

    def snap(i):
        return _state_snapshot(history_bars, i, refs, vwap, structure_type, cvd_by_bar[i])

    oi_ts_key = lambda bar_ts: bar_ts.astimezone(timezone.utc).replace(
        second=0, microsecond=0
    )

    for i in range(n):
        b = bars[i]
        bar_ts = ist_datetime(b["date"], b["hour"])
        history_bars.append(b)
        closes = [x["close"] for x in history_bars]
        highs = [x["high"] for x in history_bars]
        lows = [x["low"] for x in history_bars]
        opens = [x["open"] for x in history_bars]

        vwap = session_vwap_proxy(history_bars)

        # structure / swings (confirmed only)
        sw = _confirmed_swings(highs, lows, i)
        confirmed_sh.extend(sw[0])
        confirmed_sl.extend(sw[1])
        confirmed_sh.sort()
        confirmed_sl.sort()
        classified = classify_structure_events(confirmed_sh, confirmed_sl)
        choch = detect_choch(classified)
        displacement = None
        if i >= 9:
            try:
                displacement = detect_displacement(opens, highs, lows, closes)
            except Exception:
                displacement = None
        mss = compute_market_structure_score(
            classified, None, choch, displacement, False, False
        )
        ibs = compute_institutional_bias_score(
            classified, None, choch, None, displacement, closes[-1], {}, None, None
        )
        structure_type, _ = determine_output(classified, None, choch, mss, ibs)

        # trend state (reuses detect_choch's min_trend_swings=2 rule)
        meaningful = [e for e in classified if e["kind"] not in ("SH", "SL")]
        recent = meaningful[-3:]
        kinds = [e["kind"] for e in recent]
        uptrend = len(recent) >= 2 and all(k in ("HH", "HL") for k in kinds[-2:])
        downtrend = len(recent) >= 2 and all(k in ("LH", "LL") for k in kinds[-2:])

        # ── UP_MOVE / DOWN_MOVE (displacement impulse) ───────────────
        if displacement is not None:
            move_dir = "UP" if displacement["direction"] == "BULLISH" else "DOWN"
            if pending_move is None or pending_move["direction"] != move_dir:
                ev_type = "UP_MOVE" if move_dir == "UP" else "DOWN_MOVE"
                evidence = {
                    "direction": move_dir,
                    "magnitude": displacement["magnitude"],
                    "body": displacement["body"],
                    "avg_body": displacement["avg_body"],
                    "body_ratio": displacement["body_ratio_val"],
                    "source_feature": "marketdata.services.swing_detector.detect_displacement",
                    "signature_key": f"MOVE:{ev_type}:{i}",
                }
                emit(
                    ev_type,
                    bar_ts,
                    evidence,
                    synthetic=False,
                    phase_ts=bar_ts,
                    state={"before": None, "after": snap(i)},
                )
                pending_move = {"direction": move_dir, "idx": i}
                move_anchors.append({"idx": i, "direction": move_dir})

        # ── trend continuation (new HL in uptrend / LH in downtrend) ─
        for ev in classified:
            if ev["idx"] != i - SWING_LOOKBACK:
                continue
            if ev["kind"] == "HL" and uptrend:
                evidence = {
                    "trend": "BULLISH",
                    "swing_kind": "HL",
                    "swing_price": round(float(ev["price"]), 2),
                    "swing_idx": ev["idx"],
                    "source_feature": "marketdata.services.swing_detector.classify_structure_events",
                    "signature_key": f"TC:HL:{ev['idx']}",
                }
                emit(
                    "TREND_CONTINUATION",
                    bar_ts,
                    evidence,
                    phase_ts=bar_ts,
                    state={"before": None, "after": snap(i)},
                )
            elif ev["kind"] == "LH" and downtrend:
                evidence = {
                    "trend": "BEARISH",
                    "swing_kind": "LH",
                    "swing_price": round(float(ev["price"]), 2),
                    "swing_idx": ev["idx"],
                    "source_feature": "marketdata.services.swing_detector.classify_structure_events",
                    "signature_key": f"TC:LH:{ev['idx']}",
                }
                emit(
                    "TREND_CONTINUATION",
                    bar_ts,
                    evidence,
                    phase_ts=bar_ts,
                    state={"before": None, "after": snap(i)},
                )

        # ── REVERSAL (structure flip OR fresh CHOCH, reuses
        #    determine_output which returns "REVERSAL" on fresh CHOCH) ──
        _flip_pairs = {structure_type, prev_structure} <= {"BULLISH", "BEARISH"}
        if prev_structure is not None and structure_type != prev_structure and (
            _flip_pairs or structure_type == "REVERSAL"
        ):
            evidence = {
                "from_structure": prev_structure,
                "to_structure": structure_type,
                "structure_after": structure_type,
                "choch_direction": choch["direction"] if choch else None,
                "source_feature": "marketdata.services.swing_detector",
                "signature_key": f"REV:{bar_ts.isoformat()}",
            }
            # corroborating pattern, if any, on this bar (optional evidence)
            pat = _candlestick_patterns(history_bars[-3:]) if i >= 2 else []
            if pat:
                evidence["candlestick_confirm"] = [p["type"] for p in pat]
            # historical GEX flip (tape days only) -- leak-safe reference
            gex = gex_flip_from_oi(oi_rows, index, up_to_ts=bar_ts) if oi_rows else None
            if gex:
                evidence["gex_flip_level"] = gex["flip_level"]
            evidence["source_feature"] = evidence.get("source_feature", "mbie.p4_event_path")
            emit(
                "REVERSAL",
                bar_ts,
                evidence,
                phase_ts=bar_ts,
                state={
                    "before": None,
                    "after": snap(i),
                },
            )
            move_anchors.append({"idx": i, "direction": "UP" if structure_type == "BULLISH" else "DOWN"})
        prev_structure = structure_type

        # ── MOMENTUM_FAILURE (displacement retrace >= 50% of body) ───
        if pending_move is not None:
            pm = pending_move
            anchor_bar = history_bars[pm["idx"]]
            body = abs(anchor_bar["close"] - anchor_bar["open"])
            if body > 0 and i - pm["idx"] <= LEVEL_FOLLOW_WINDOW and i > pm["idx"]:
                if pm["direction"] == "UP":
                    high_water = max(x["high"] for x in history_bars[pm["idx"] : i + 1])
                    retrace = high_water - closes[-1]
                    if retrace >= body * DISPLACEMENT_RETRACE_PCT:
                        evidence = {
                            "direction": "UP",
                            "displacement_body": round(body, 2),
                            "retrace": round(retrace, 2),
                            "retrace_pct": round(retrace / body, 2) if body else None,
                            "anchor_idx": pm["idx"],
                            "threshold": DISPLACEMENT_RETRACE_PCT,
                            "source_feature": "marketdata.services.swing_detector.detect_displacement",
                            "signature_key": f"MF:UP:{pm['idx']}",
                        }
                        emit(
                            "MOMENTUM_FAILURE",
                            bar_ts,
                            evidence,
                            phase_ts=bar_ts,
                            state={"before": None, "after": snap(i)},
                        )
                else:
                    low_water = min(x["low"] for x in history_bars[pm["idx"] : i + 1])
                    retrace = closes[-1] - low_water
                    if retrace >= body * DISPLACEMENT_RETRACE_PCT:
                        evidence = {
                            "direction": "DOWN",
                            "displacement_body": round(body, 2),
                            "retrace": round(retrace, 2),
                            "retrace_pct": round(retrace / body, 2) if body else None,
                            "anchor_idx": pm["idx"],
                            "threshold": DISPLACEMENT_RETRACE_PCT,
                            "source_feature": "marketdata.services.swing_detector.detect_displacement",
                            "signature_key": f"MF:DOWN:{pm['idx']}",
                        }
                        emit(
                            "MOMENTUM_FAILURE",
                            bar_ts,
                            evidence,
                            phase_ts=bar_ts,
                            state={"before": None, "after": snap(i)},
                        )

        # ── NO_FOLLOW_THROUGH (initiator closes back through its bar) ─
        for anchor in list(move_anchors):
            if i <= anchor["idx"] and anchor.get("consumed"):
                continue
            if i - anchor["idx"] > LEVEL_FOLLOW_WINDOW:
                anchor["consumed"] = True
                continue
            if i <= anchor["idx"]:
                continue
            anchor_bar = history_bars[anchor["idx"]]
            followed = False
            if anchor["direction"] == "UP":
                sh_prices = [p for _j, p in confirmed_sh if _j > anchor["idx"]]
                if sh_prices and max(sh_prices) >= max(anchor_bar["high"], closes[anchor["idx"]]):
                    followed = True
                if not followed and closes[-1] < anchor_bar["low"]:
                    evidence = {
                        "anchor": "UP",
                        "anchor_idx": anchor["idx"],
                        "anchor_low": round(anchor_bar["low"], 2),
                        "close": round(closes[-1], 2),
                        "window_bars": LEVEL_FOLLOW_WINDOW,
                        "source_feature": "mbie.p4_event_path.detect_supplemental_events",
                        "signature_key": f"NFT:UP:{anchor['idx']}",
                    }
                    emit(
                        "NO_FOLLOW_THROUGH",
                        bar_ts,
                        evidence,
                        phase_ts=bar_ts,
                        state={"before": None, "after": snap(i)},
                    )
                    anchor["consumed"] = True
            else:
                sl_prices = [p for _j, p in confirmed_sl if _j > anchor["idx"]]
                if sl_prices and min(sl_prices) <= min(anchor_bar["low"], closes[anchor["idx"]]):
                    followed = True
                if not followed and closes[-1] > anchor_bar["high"]:
                    evidence = {
                        "anchor": "DOWN",
                        "anchor_idx": anchor["idx"],
                        "anchor_high": round(anchor_bar["high"], 2),
                        "close": round(closes[-1], 2),
                        "window_bars": LEVEL_FOLLOW_WINDOW,
                        "source_feature": "mbie.p4_event_path.detect_supplemental_events",
                        "signature_key": f"NFT:DOWN:{anchor['idx']}",
                    }
                    emit(
                        "NO_FOLLOW_THROUGH",
                        bar_ts,
                        evidence,
                        phase_ts=bar_ts,
                        state={"before": None, "after": snap(i)},
                    )
                    anchor["consumed"] = True

        # ── FALSE_BREAKOUT / FALSE_BREAKDOWN (after a P3 BREAKOUT) ──
        for anchor in list(breakout_anchors):
            if anchor.get("consumed"):
                continue
            if i - anchor["idx"] > LEVEL_FOLLOW_WINDOW:
                anchor["consumed"] = True
                continue
            if i > anchor["idx"] and closes[-1] < anchor["level"]:
                evidence = {
                    "level": anchor["level"],
                    "label": anchor["label"],
                    "close_after_break": round(closes[-1], 2),
                    "bars_after_break": i - anchor["idx"],
                    "window_bars": LEVEL_FOLLOW_WINDOW,
                    "source_feature": "mbie.p4_event_path.detect_supplemental_events",
                    "signature_key": f"FB:{anchor['label']}:{round(anchor['level'],2)}",
                }
                emit(
                    "FALSE_BREAKOUT",
                    bar_ts,
                    evidence,
                    phase_ts=bar_ts,
                    state={"before": None, "after": snap(i)},
                )
                anchor["consumed"] = True
        for anchor in list(breakdown_anchors):
            if anchor.get("consumed"):
                continue
            if i - anchor["idx"] > LEVEL_FOLLOW_WINDOW:
                anchor["consumed"] = True
                continue
            if i > anchor["idx"] and closes[-1] > anchor["level"]:
                evidence = {
                    "level": anchor["level"],
                    "label": anchor["label"],
                    "close_after_break": round(closes[-1], 2),
                    "bars_after_break": i - anchor["idx"],
                    "window_bars": LEVEL_FOLLOW_WINDOW,
                    "source_feature": "mbie.p4_event_path.detect_supplemental_events",
                    "signature_key": f"FB:{anchor['label']}:{round(anchor['level'],2)}",
                }
                emit(
                    "FALSE_BREAKDOWN",
                    bar_ts,
                    evidence,
                    phase_ts=bar_ts,
                    state={"before": None, "after": snap(i)},
                )
                anchor["consumed"] = True

        # ── BREAKOUT_FAILURE / BREAKDOWN_FAILURE (tape days only) ────
        for anchor in list(breakout_anchors):
            if not tape:
                continue  # no tape -> price-side FALSE_BREAKOUT alone decides
            if i - anchor["idx"] > LEVEL_FOLLOW_WINDOW:
                anchor["consumed"] = True
                continue
            if i <= anchor["idx"]:
                continue
            cvd_rise = cvd_by_bar[i] - cvd_by_bar[anchor["idx"]]
            if cvd_rise <= 0:
                evidence = {
                    "level": anchor["level"],
                    "label": anchor["label"],
                    "cvd_rise": round(float(cvd_rise), 1),
                    "window_bars": LEVEL_FOLLOW_WINDOW,
                    "source_feature": "mbie.p4_event_path.detect_supplemental_events (tape CVD)",
                    "signature_key": f"BF:{anchor['label']}:{round(anchor['level'],2)}",
                }
                emit(
                    "BREAKOUT_FAILURE",
                    bar_ts,
                    evidence,
                    phase_ts=bar_ts,
                    state={"before": None, "after": snap(i)},
                )
                anchor["consumed"] = True
        for anchor in list(breakdown_anchors):
            if not tape:
                continue  # no tape -> price-side FALSE_BREAKDOWN alone decides
            if i - anchor["idx"] > LEVEL_FOLLOW_WINDOW:
                anchor["consumed"] = True
                continue
            if i <= anchor["idx"]:
                continue
            cvd_rise = cvd_by_bar[i] - cvd_by_bar[anchor["idx"]]
            if cvd_rise >= 0:
                evidence = {
                    "level": anchor["level"],
                    "label": anchor["label"],
                    "cvd_rise": round(float(cvd_rise), 1),
                    "window_bars": LEVEL_FOLLOW_WINDOW,
                    "source_feature": "mbie.p4_event_path.detect_supplemental_events (tape CVD)",
                    "signature_key": f"BF:{anchor['label']}:{round(anchor['level'],2)}",
                }
                emit(
                    "BREAKDOWN_FAILURE",
                    bar_ts,
                    evidence,
                    phase_ts=bar_ts,
                    state={"before": None, "after": snap(i)},
                )
                anchor["consumed"] = True

    out.sort(key=lambda e: e["timestamp"])
    return out


# ── Path building (chronological narrative reduction) ─────────────────────────


def build_paths(events: List[Dict]) -> List[Dict]:
    """
    Reduce the fully-merged chronological event stream into narrative paths.

    A path starts at an initiator (UP_MOVE/DOWN_MOVE/BREAKOUT/BREAKDOWN/GAP)
    and keeps every subsequent narrative event until a REVERSAL (which ends
    and is included) or the next initiator. Chains shorter than 2 links are
    dropped. Canonical trap paths are recognized by exact sequence match.
    """
    narratives = [e for e in events if e["type"] in NARRATIVE_EVENT_TYPES]
    narratives.sort(key=lambda e: e["timestamp"])

    paths: List[Dict] = []
    chain: List[Dict] = []

    def flush():
        nonlocal chain
        if chain and len(chain) >= 2:
            seq = [e["type"] for e in chain]
            paths.append(
                {
                    "started_at": chain[0]["timestamp"],
                    "ended_at": chain[-1]["timestamp"],
                    "sequence": seq,
                    "events": [
                        {
                            "type": e["type"],
                            "timestamp": e["timestamp"],
                            "phase": e["phase"],
                        }
                        for e in chain
                    ],
                    "label": _classify_path(seq),
                }
            )
        chain = []

    for ev in narratives:
        if ev["type"] in PATH_INITIATORS:
            # a new impulse ends the previous episode (each move is its own path)
            flush()
            chain = [ev]
        elif chain:
            chain.append(ev)
            if ev["type"] in PATH_TERMINALS:
                flush()
                chain = []
        # else: orphan non-initiator before any initiator is ignored

    # any trailing chain (without a REVERSAL) is still a valid path
    flush()

    paths.sort(key=lambda p: p["started_at"])
    return paths


def _classify_path(seq: List[str]) -> str:
    if seq == ["UP_MOVE", "NO_FOLLOW_THROUGH", "REJECTION", "REVERSAL"]:
        return "BEAR_TRAP_PATH"
    if seq == ["DOWN_MOVE", "NO_FOLLOW_THROUGH", "RECLAIM", "REVERSAL"]:
        return "BULL_TRAP_PATH"
    return f"{seq[0]}→{seq[-1]}"


# ── P4 assemblers ────────────────────────────────────────────────────────────


def reconstruct_day_p4_from_data(
    index,
    day,
    bars,
    refs,
    events,
    tape,
    smart_levels=None,
    oi_rows=None,
    interval: str = "5m",
) -> Dict:
    """
    Pure P4 assembly on top of a P3 reconstruction result. Deterministic and
    JSON-serializable. ``events`` are the P3 events (in reconstruct day form).
    """
    index_upper = index.upper()
    day = date.fromisoformat(str(day)) if isinstance(day, str) else day
    smart_levels = smart_levels or []
    oi_rows = oi_rows or []

    p4_events = detect_supplemental_events(
        index_upper, day, bars, refs, events, tape,
        smart_levels=smart_levels, oi_rows=oi_rows,
    )

    all_events = sorted(events + p4_events, key=lambda e: e["timestamp"])
    paths = build_paths(all_events)

    # GEX reference (first OI snapshot of the day, leak-safe)
    gex_ref = None
    if oi_rows:
        gex_ref = gex_flip_from_oi(oi_rows, index_upper, up_to_ts=oi_rows[0]["timestamp"])

    # Regime reference (reuses _classify_regime; VIX unavailable historically)
    regime_ref = None
    if oi_rows:
        s0 = oi_rows[0]
        ts0 = s0["timestamp"]
        close_at = None
        for b in bars:
            bt = ist_datetime(b["date"], b["hour"])
            if bt.astimezone(timezone.utc).replace(second=0, microsecond=0) <= ts0:
                close_at = b["close"]
        change_pct = (
            round((close_at - refs.get("prev_close")) / refs["prev_close"] * 100, 2)
            if close_at and refs.get("prev_close")
            else 0.0
        )
        regime_ref = {
            "regime": _classify_regime(0, s0["pcr_overall"], change_pct),
            "computed_at": _iso(ts0),
            "inputs": {
                "vix": None,
                "pcr_overall": s0["pcr_overall"],
                "change_pct": change_pct,
            },
            "note": (
                "No historical VIX (VIXIndicator empty); regime uses change% and "
                "pcr_overall via marketdata.signal_engine._classify_regime."
            ),
        }

    # merge event counts (P3 + P4)
    event_counts: Dict[str, int] = {}
    for ev in all_events:
        event_counts[ev["type"]] = event_counts.get(ev["type"], 0) + 1

    p4_gaps: List[Dict] = []
    if not smart_levels:
        p4_gaps.append(
            {
                "code": "NO_SMART_LEVELS",
                "detail": "No active SmartMoneyLevel rows for date<=day; smart-money "
                          "reference levels unavailable (0 historical days).",
            }
        )
    if not oi_rows:
        p4_gaps.append(
            {
                "code": "NO_HISTORICAL_GEX",
                "detail": "No OISnapshot rows for the day; GEX flip level / CVD "
                          "break confirmation unavailable (BREAKOUT_FAILURE and "
                          "BREAKDOWN_FAILURE omitted - never fabricated).",
            }
        )
    else:
        if not any(d != 0 for d in tape.values()):
            p4_gaps.append(
                {
                    "code": "NO_TAPE_CVD",
                    "detail": "OISnapshot present but OrderFlowBar tape empty; "
                              "tape-CVD failure confirmation unavailable.",
                }
            )

    return {
        "version": P4_VERSION,
        "meta": {
            "index": index_upper,
            "trading_date": day.isoformat(),
            "interval": interval,
        },
        "base_events": events,
        "p4_events": p4_events,
        "events": all_events,
        "paths": paths,
        "smart_levels": smart_levels,
        "gex_reference": gex_ref,
        "regime_reference": regime_ref,
        "summary": {
            "event_count": len(all_events),
            "event_counts": event_counts,
            "path_count": len(paths),
            "p4_event_count": len(p4_events),
        },
        "data_gaps": p4_gaps,
    }


def reconstruct_day_p4(index, day, interval: str = "5m") -> Dict:
    """DB-backed P4 reconstruction (P3 base + P4 supplemental events + paths)."""
    import warnings
    from .reconstruction import reconstruct_day, load_day_bars, load_reference_context, load_tape_minute_deltas

    index_upper = index.upper()
    day = date.fromisoformat(str(day)) if isinstance(day, str) else day

    base = reconstruct_day(index_upper, day, interval="5m")
    bars = load_day_bars(index_upper, day, interval)
    refs = load_reference_context(index_upper, day)
    tape = load_tape_minute_deltas(index_upper, day)
    smart_levels = load_smart_levels(index_upper, day)
    oi_rows = load_oi_snapshots(index_upper, day)

    out = reconstruct_day_p4_from_data(
        index_upper, day, bars, refs, base["events"], tape,
        smart_levels=smart_levels, oi_rows=oi_rows, interval=interval,
    )
    out["base"] = base
    return out