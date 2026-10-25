"""
cai.audit_engine — deterministic analyzers over canonical evidence.

The CAI rule is: the AI proposes, determinism proves.  These analyzers produce
facts (not opinions):

1. ``analyze_signals``     — per-signal outcome audit + day quality.
2. ``detect_missed_reversals`` — algorithmic missed-opportunity scan over the
   intraday bar path vs live signals; writes ``MissedOpportunity`` rows.
3. ``discover_patterns``   — recurring outcome patterns (trap/reason/strategy/
   hour groupings) over a trailing window; returns candidate findings.

Nothing here calls an LLM.  The outputs are handed to the AI reasoning layer,
which may only reason *on top of* these facts.
"""
from __future__ import annotations

import datetime
import logging

import pytz
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from cai import evidence

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")

MARKET_OPEN_MIN = 9 * 60 + 15
MARKET_CLOSE_MIN = 15 * 60 + 30
MIN_SWING_MINUTES = 15


# ── helpers ────────────────────────────────────────────────────────────────

def _hm_to_min(t) -> int:
    if t is None:
        return 0
    if isinstance(t, str):
        hh, mm = t.split(":")[:2]
        return int(hh) * 60 + int(mm)
    return t.hour * 60 + t.minute


def _dt_to_min(dt) -> int:
    if dt is None:
        return 0
    return dt.astimezone(IST).hour * 60 + dt.astimezone(IST).minute


# ── 1. Signal audit ─────────────────────────────────────────────────────────

def analyze_signals(bundle: dict) -> dict:
    """Deterministic per-signal audit of a day's signal bundle.

    Each decided signal gets: direction accuracy vs the day's index move,
    outcome vs configured R:R, and a snapshot of post-mortem fields.  The
    function also returns a one-line deterministic take on day quality.
    """
    signals, counts = bundle.get("signals", []), bundle.get("counts", {})
    day_chg = bundle.get("day_chg_pct")
    audit_rows = []
    observations = []

    for s in signals:
        row = {
            "signal_id": s.get("signal_id"),
            "time": s.get("generated_at"),
            "direction": s.get("direction"),
            "strike": s.get("strike"),
            "outcome": s.get("outcome"),
            "pnl_pct": s.get("pnl_pct"),
            "trap_type": s.get("trap_type"),
            "failure_reason": s.get("failure_reason"),
        }
        # Direction accuracy against the day (if day move known)
        if day_chg is not None and s.get("direction") in ("CE", "PE"):
            day_dir = "CE" if day_chg > 0.05 else "PE" if day_chg < -0.05 else "FLAT"
            row["day_move_pct"] = day_chg
            row["day_dir_aligned"] = s["direction"] == day_dir
            row["day_dir"] = day_dir
        audit_rows.append(row)

        if s.get("outcome") in ("LOSS", "EXPIRED") and s.get("trap_type"):
            observations.append(
                {
                    "kind": "SIGNAL_TRAP",
                    "signal_id": s.get("signal_id"),
                    "time": s.get("generated_at"),
                    "direction": s.get("direction"),
                    "strike": s.get("strike"),
                    "outcome": s.get("outcome"),
                    "trap_type": s.get("trap_type"),
                    "failure_reason": s.get("failure_reason"),
                    "pnl_pct": s.get("pnl_pct"),
                }
            )

    win_rate = counts.get("win_rate_pct")
    return {
        "index": bundle.get("index"),
        "session_date": bundle.get("session_date"),
        "counts": counts,
        "day_chg_pct": day_chg,
        "signals": audit_rows,
        "observations": observations,
        "day_quality": _grade_day(win_rate, counts, day_chg),
    }


def _grade_day(win_rate, counts, day_chg):
    decided = max(counts.get("decided", 0), counts.get("wins", 0) + counts.get("losses", 0))
    if decided == 0:
        return "NO_DECIDED_SIGNALS"
    if win_rate is None:
        return "NO_DATA"
    if win_rate >= 66:
        quality = "STRONG"
    elif win_rate >= 50:
        quality = "MIXED"
    else:
        quality = "WEAK"
    return f"{quality}_EOD"


# ── 1b. execution-level deterministic analysis (TradeMemory bridge) ─────────

def analyze_trade_executions(bundle: dict) -> dict:
    """Deterministic per-execution analysis of a trade-memory audit bundle.

    Pure transform over the canonical execution records: promotes only facts
    already present in the bundle into structured observations.  No LLM, no
    mutation, no new thresholds.  UNKNOWN stays UNKNOWN, synthetic provenance
    stays visible, and no causal chain beyond the linkage is ever asserted.
    """
    executions = bundle.get("executions", [])
    observations = []

    for ex in executions:
        outcome = ex.get("exec_outcome")
        tm_id = ex.get("tm_id", "")
        direction = ex.get("direction", "")
        signal_id = ex.get("signal_id")

        if outcome == "DIRECTION_WIN_LOSS":
            observations.append(
                {
                    "kind": "EXECUTION_DIRECTION_ALIGNED_LOSS",
                    "tm_id": tm_id,
                    "signal_id": signal_id,
                    "direction": direction,
                    "note": "direction was aligned but execution lost",
                    "net_pnl": ex.get("net_pnl"),
                    "trap_type": ex.get("trap_type") or "",
                }
            )
        elif outcome == "LOSS":
            observations.append(
                {
                    "kind": "EXECUTION_LOSS",
                    "tm_id": tm_id,
                    "signal_id": signal_id,
                    "direction": direction,
                    "note": "execution closed in loss",
                    "net_pnl": ex.get("net_pnl"),
                    "trap_type": ex.get("trap_type") or "",
                }
            )

        # Cross-level reconciliation (both facts exist): the linked signal
        # resolved as a WIN on the traded side while the executed trade closed
        # in loss — the two authoritative layers disagree on the outcome.
        if (
            outcome == "LOSS"
            and ex.get("signal_linked")
            and ex.get("signal_outcome") in ("WIN_T1", "WIN_T2")
        ):
            observations.append(
                {
                    "kind": "EXECUTION_DIRECTION_MISMATCH",
                    "tm_id": tm_id,
                    "signal_id": signal_id,
                    "direction": direction,
                    "note": "linked signal resolved in the traded direction but the executed trade closed in loss",
                }
            )

        # Linkage fact only — never a causality claim.  STOP_HUNT lives on the
        # linked TradeSignal; we report the association, not the cause.
        if (
            (ex.get("trap_type") or "").upper() == "STOP_HUNT"
            and outcome in ("LOSS", "DIRECTION_WIN_LOSS")
        ):
            observations.append(
                {
                    "kind": "EXECUTION_STOP_HUNT",
                    "tm_id": tm_id,
                    "signal_id": signal_id,
                    "direction": direction,
                    "note": "trade was linked to a signal classified with STOP_HUNT",
                }
            )

        if ex.get("signal_unavailable"):
            observations.append(
                {
                    "kind": "EXECUTION_SIGNAL_UNAVAILABLE",
                    "tm_id": tm_id,
                    "direction": direction,
                    "note": "closed execution has no resolvable linked signal",
                }
            )

        if not ex.get("is_paper") and not ex.get("exit_fill_verified"):
            observations.append(
                {
                    "kind": "EXECUTION_EXIT_UNVERIFIED",
                    "tm_id": tm_id,
                    "signal_id": signal_id,
                    "direction": direction,
                    "note": "live execution closed without a broker-confirmed exit fill",
                }
            )

        if str(ex.get("data_quality", "")).upper() in ("STALE", "MISSING"):
            observations.append(
                {
                    "kind": "EXECUTION_DATA_QUALITY",
                    "tm_id": tm_id,
                    "signal_id": signal_id,
                    "direction": direction,
                    "data_quality": ex.get("data_quality"),
                    "note": "execution record data_quality is degraded",
                }
            )

    return {
        "index": bundle.get("index"),
        "session_date": bundle.get("session_date"),
        "counts": bundle.get("counts", {}),
        "aggregates": bundle.get("aggregates", {}),
        "executions": executions,
        "observations": observations,
    }


# ── 2. Missed-reversal / missed-opportunity detection ───────────────────────

def _zigzag_windows(bars, min_move_pct: float):
    """Detect significant price swings from an intraday bar path.

    Returns a list of dicts: {direction, start_min, end_min, move_pct, peak_pct,
    start_close, peak}.  ``direction`` is the market move actually made.
    """
    if len(bars) < 3:
        return []

    def close_at(i):
        try:
            return float(bars[i]["c"])
        except (KeyError, TypeError):
            return None

    swings = []
    # state: up-swing until close breaks below its running low
    state = {"dir": "up", "start": 0, "high": 0.0, "high_idx": 0, "low": 0.0, "low_idx": 0}
    open_price = close_at(0) or 0.0
    state = _init_state(bars, open_price)

    for i in range(1, len(bars)):
        c = close_at(i)
        h = float(bars[i]["h"])
        l = float(bars[i]["l"])
        if c is None:
            continue
        if state["dir"] == "up":
            if h > state["high"]:
                state["high"] = h
                state["high_idx"] = i
            if c < state["low"] or l < state["low"]:
                # up-swing broke → record it, start down-swing at the extreme high
                _record(swings, bars, state, "up", min_move_pct, i)
                state = {
                    "dir": "down", "start": state["high_idx"], "high": h, "high_idx": i,
                    "low": min(l, state["low"]), "low_idx": i if l <= state["low"] else state["low_idx"],
                }
        else:
            if l < state["low"]:
                state["low"] = l
                state["low_idx"] = i
            if c > state["high"]:
                _record(swings, bars, state, "down", min_move_pct, i)
                state = {
                    "dir": "up", "start": state["low_idx"], "low": l, "low_idx": i,
                    "high": max(h, state["high"]), "high_idx": i if h >= state["high"] else state["high_idx"],
                }
    _record(swings, bars, state, state["dir"], min_move_pct, len(bars) - 1)
    return swings


def _init_state(bars, open_price):
    b0 = bars[0]
    return {
        "dir": "up", "start": 0, "high": float(b0["h"]), "high_idx": 0,
        "low": float(b0["l"]), "low_idx": 0,
    }


def _record(swings, bars, state, direction, min_move_pct, end_idx):
    start_close = _bar_close(bars, state["start"])
    if start_close is None or start_close <= 0:
        return
    if direction == "up":
        peak = state["high"]
        peak_idx = state["high_idx"]
    else:
        peak = state["low"]
        peak_idx = state["low_idx"]
    raw = (peak - start_close) / start_close * 100.0
    if abs(raw) < min_move_pct:
        return
    start_min = _bar_min(bars, state["start"])
    peak_min = _bar_min(bars, peak_idx)
    if start_min is None or peak_min is None:
        return
    # Meaningful intraday swing only: the move from swing start to its extreme
    # must take at least MIN_SWING_MINUTES. There is no 9:30 opening gate and
    # no upper time cut — a full-day monotonic move is a genuine (and arguably
    # the most expensive) missed-opportunity signal, while a 3-minute tick is
    # execution noise.
    if start_min < MARKET_OPEN_MIN:
        return
    if peak_min - start_min < MIN_SWING_MINUTES:
        return
    end_min = _bar_min(bars, end_idx) if end_idx is not None else peak_min
    swings.append(
        {
            "direction": direction,
            "start_min": start_min,
            "peak_min": peak_min,
            "end_min": end_min if end_min is not None else peak_min,
            "start_time": _min_to_hm(start_min),
            "peak_time": _min_to_hm(peak_min),
            "end_time": _min_to_hm(end_min if end_min is not None else peak_min),
            "move_pct": round(abs(raw), 2),
            "peak_pct": round(raw, 2),
            "start_close": round(start_close, 2),
            "peak": round(peak, 2),
        }
    )


def _bar_close(bars, idx):
    try:
        return float(bars[idx]["c"])
    except (KeyError, TypeError, IndexError):
        return None


def _bar_min(bars, idx):
    try:
        t = bars[idx].get("t")
        if not t:
            return None
        return _hm_to_min(t)
    except (IndexError, TypeError):
        return None


def _min_to_hm(m):
    return f"{m // 60:02d}:{(m % 60):02d}"


def _active_signals_at(index, session_date, minute):
    """Signals generated before *minute* on *session_date* that are still live."""
    from accounts.models import TradeSignal

    sigs = TradeSignal.objects.filter(index=index, generated_at__date=session_date)
    active = []
    for s in sigs:
        gen_min = _dt_to_min(s.generated_at) if s.generated_at else 0
        if 0 < gen_min <= minute and s.direction in ("CE", "PE"):
            active.append({"generated_at": gen_min, "direction": s.direction, "strike": s.strike})
    return active


def detect_missed_reversals(index: str, session_date, min_move_pct: float = 0.45) -> list[dict]:
    """Scan the day's intraday path for significant moves the system did not act on.

    Writes (idempotently) a ``MissedOpportunity`` row per miss.  Returns the
    list of detected windows.  Deterministic — no AI.
    """
    from cai.models import MissedOpportunity

    bundle = evidence.build_missed_reversal_bundle(index, session_date)
    bars = bundle.get("bar_path", [])
    if len(bars) < 10:
        logger.info("cai: insufficient intraday bars for %s %s (%d)", index, session_date, len(bars))
        return []

    windows = _zigzag_windows(bars, min_move_pct)
    created = []
    for w in windows:
        direction = w["direction"]  # market move actually made: "up" / "down"
        # Active signals carry the option side (CE/PE). Comparing them with
        # "up"/"down" never matched, so every move counted as missed and every
        # active signal as "opposed" — even a correct-side one.
        side = "CE" if direction == "up" else "PE"
        active = _active_signals_at(index, session_date, w["start_min"])
        same = [a for a in active if a["direction"] == side]
        opposed = [a for a in active if a["direction"] != side]
        if same:
            continue  # system already had a position direction for this move → not missed

        severity = round(min(w["move_pct"] * 55 + (38 if opposed else 22), 99.0), 1)
        context = evidence.build_pre_signal_context(
            index,
            _aware(session_date, w["start_min"]),
        )
        ev_key = {
            "evidence_compact": {
                "vix": _state_vix(context),
                "pcr": _state_pcr(context),
                "structure": _state_structure(context),
                "snapshot_time": context.get("timestamp", ""),
            },
            "active_signals": active[:8],
        }

        try:
            with transaction.atomic():
                mo, _ = MissedOpportunity.objects.get_or_create(
                    index=index,
                    session_date=session_date,
                    direction=side,  # model choices are CE/PE (max_length=2)
                    window_start=_min_to_time(w["start_min"]),
                    defaults={
                        "window_end": _min_to_time(w["end_min"]),
                        "move_pct": w["move_pct"],
                        "move_points": round((w["peak"] - w["start_close"]) * (1 if direction == "up" else -1), 2),
                        "peak_move_pct": w["move_pct"],
                        "peak_points": abs(round(w["peak"] - w["start_close"], 2)),
                        "signals_in_window": active[:8],
                        "evidence": ev_key,
                        "severity_score": severity,
                    },
                )
            created.append(
                {
                    "id": mo.id,
                    "direction": direction,
                    "window": f"{w['start_time']}-{w['end_time']}",
                    "move_pct": w["move_pct"],
                    "severity_score": severity,
                    "opposed_by_signal": bool(opposed),
                }
            )
        except Exception as exc:  # noqa: BLE001 — a single window must not fail the run
            logger.warning("cai: missed-reversal write failed %s %s %s: %s", index, session_date, direction, exc)
    return created


def _aware(session_date, minute):
    return timezone.make_aware(
        datetime.datetime.combine(session_date, datetime.time(minute // 60, minute % 60)), IST
    )


def _min_to_time(minute):
    return datetime.time(minute // 60, minute % 60)


def _state_vix(context):
    st = context.get("state", {}) or {}
    opt = st.get("options") or {}
    for k in ("vix", "vix_value"):
        if opt.get(k):
            return opt[k]
    return None


def _state_pcr(context):
    st = context.get("state", {}) or {}
    opt = st.get("options") or {}
    for k in ("pcr", "pcr_overall"):
        if opt.get(k):
            return opt[k]
    return None


def _state_structure(context):
    st = context.get("state", {}) or {}
    ms = st.get("market_structure") or {}
    return ms.get("trend", "") or ms.get("structure", "") or ""


# ── 3. Recurring-pattern discovery ─────────────────────────────────────────

def discover_patterns(index: str, days: int = 90, min_occurrences: int = 3) -> list[dict]:
    """Find recurring outcome patterns that deserve AI / hypothesis attention.

    Each returned candidate: a deterministic statistic over a cohort
    (trap_type / failure_reason / strategy_source / hour bucket).  Only cohorts
    with >= *min_occurrences* and a win-rate far from 50% are surfaced so the
    AI focuses on *behavioural repeats*, not noise.
    """
    bundle = evidence.build_signal_history_bundle(index, days)
    candidates = []
    cohorts = {
        "trap_type": bundle.get("by_trap_type", {}),
        "failure_reason": bundle.get("by_failure_reason", {}),
        "strategy_source": bundle.get("by_strategy_source", {}),
        "hour": bundle.get("by_hour", {}),
    }
    for dim, table in cohorts.items():
        for key, stats in table.items():
            n = stats.get("n", 0)
            wr = stats.get("win_rate")
            if n < min_occurrences or wr is None:
                continue
            if wr <= 40 or wr >= 66:
                candidates.append(
                    {
                        "dimension": dim,
                        "key": key,
                        "n": n,
                        "wins": stats.get("wins", 0),
                        "losses": stats.get("losses", 0),
                        "expired": stats.get("expired", 0),
                        "win_rate": wr,
                        "flag": "UNDERPERFORMING" if wr <= 40 else "OVERPERFORMING",
                    }
                )
    candidates.sort(key=lambda c: (c["n"], -abs(c["win_rate"] - 50)), reverse=True)
    return candidates[:20]


def build_pattern_bundle(index: str, days: int = 90, min_occurrences: int | None = None) -> dict:
    """Wrapper used by the AI reasoning prompt for pattern discovery.

    Cohorts need ``CAI_PATTERN_MIN_N`` signals (default 20). At 3 the AI wrote
    findings from 4-9 signal cohorts ("11h bucket 0% win, n=4") — 276
    findings, none validated by 20 Oct 2026; a 4-signal win rate is noise.
    """
    if min_occurrences is None:
        min_occurrences = int(getattr(settings, "CAI_PATTERN_MIN_N", 20))
    return {
        "index": index,
        "window_days": days,
        "patterns": discover_patterns(index, days, min_occurrences),
    }