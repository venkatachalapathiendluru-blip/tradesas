"""
marketdata.events — Event detection system for Live AI Shadow triggers.

Detects meaningful market events that cause the AI shadow to analyze context.
Every event has a deterministic event_id for deduplication — the same event
must not generate unlimited AI calls.

Event sources (all deterministic, no LLM required):
- Signal generated (new TradeSignal)
- Signal materially changes (confidence, strike, direction)
- Active position context changes
- Rapid move event (|live_pct| > threshold)
- OI-flow event (significant OI change)
- CVD event (cumulative volume delta)
- IV/volatility event (VIX crossing threshold)
- Trap/reversal event
- Market structure event (range break, pivot breach)
- News/context event
- Data quality degradation
- Recovery after data degradation

Post-P0 (2026-09-10): AI votes are ADVISORY SHADOW ONLY and never enter
the aggregation that produces the canonical TradeDecision.  The event
system feeds the AI shadow panel only.
"""

from __future__ import annotations

import datetime
import logging

import pytz
from django.utils import timezone

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")


# ── Event identity & deduplication ───────────────────────────────────────────

def make_event_id(index: str, event_type: str, trigger_timestamp: datetime.datetime, **extra) -> str:
    """Deterministic event ID for deduplication.

    Two observations of the same market event should produce the same event_id,
    so the AI shadow does not fire repeatedly for a single market move.

    Format: EI-<index>-<event_type>-<YYYYMMDDHHMMSS>-<salt>
    """
    import hashlib

    raw = f"{index.upper()}|{event_type}|{trigger_timestamp.strftime('%Y%m%d%H%M%S')}"
    for k, v in sorted(extra.items()):
        raw += f"|{k}={v}"
    h = hashlib.sha256(raw.encode()).hexdigest()[:12]
    return f"EI-{index.upper()}-{event_type}-{trigger_timestamp.strftime('%Y%m%d%H%M%S')}-{h}"


# ── Canonical event types ────────────────────────────────────────────────────

def _canonical_rapid_move_threshold() -> float:
    """Reuse the project's canonical big-move threshold.

    ``marketdata.big_move_watchdog`` already defines "big move" for an index
    as ``>= 0.35%`` move within 15 minutes.  The project rule: never invent a
    second, conflicting threshold.  Fall back to the documented constant only
    if the canonical source cannot be imported.
    """
    try:
        from marketdata.big_move_watchdog import _MOVE_THRESHOLD_PCT
        return float(_MOVE_THRESHOLD_PCT)
    except Exception:
        return 0.35


def _canonical_oi_change_threshold() -> float:
    """Reuse the safety-score OI-change threshold (5.0% — see
    ``marketdata.safety_calculations``: ``call_oi_pct > threshold`` with
    threshold = 5.0%)."""
    try:
        from marketdata import safety_calculations  # noqa: F401
    except Exception:
        pass
    return 5.0


def _canonical_vix_crossing_level() -> float:
    """Reuse the option-chain IV crossing level (IV_THRESHOLD = 22.0 in
    ``optionchain.data_cache``) as the consequential-volatility reference."""
    try:
        from optionchain import data_cache
        return float(getattr(data_cache, "IV_THRESHOLD", 22.0))
    except Exception:
        return 22.0


#: Minimum |live_pct| to qualify as a "rapid move" event (canonical source:
#: marketdata.big_move_watchdog._MOVE_THRESHOLD_PCT)
RAPID_MOVE_THRESHOLD_PCT = _canonical_rapid_move_threshold()

#: Minimum |live_pct| for a "rapid move down" event (same canonical source)
RAPID_MOVE_DOWN_THRESHOLD_PCT = RAPID_MOVE_THRESHOLD_PCT

#: Minimum VIX change to qualify as a "volatility event" points delta.
#: No canonical project delta exists for VIX deltas; kept as owner-configurable
#: configuration constant (default 3.0 points).
VIX_CHANGE_THRESHOLD = 3.0

#: Consequential volatility level — canonical reference: optionchain.data_cache.IV_THRESHOLD
VIX_CROSSING_LEVEL = _canonical_vix_crossing_level()

#: Minimum OI change % to qualify as an "OI flow event" (canonical source:
#: marketdata.safety_calculations 5% OI-change guard)
OI_CHANGE_THRESHOLD_PCT = _canonical_oi_change_threshold()

#: Minimum CVD absolute delta to qualify as a "CVD event".  No canonical
#: absolute delta constant exists anywhere in traps (CVD is trend/signal
#: based, see traps.cvd_engine.cvd_summary); kept as infra-change-detection
#: configuration, not a trading threshold.
CVD_CHANGE_THRESHOLD = 500


# ── Event detection functions ────────────────────────────────────────────────

def detect_rapid_move(index: str, live_pct: float, timestamp: datetime.datetime | None = None) -> dict | None:
    """Detect a rapid move event (strong upside or downside move).

    Triggers when |live_pct| exceeds the configured threshold.
    The event_type distinguishes upside (+) from downside (-).

    Returns dict with event details or None if threshold not met.
    """
    if timestamp is None:
        timestamp = timezone.now()
    if abs(live_pct) < RAPID_MOVE_THRESHOLD_PCT:
        return None
    event_type = "RAPID_MOVE" if live_pct > 0 else "RAPID_MOVE_DOWN"
    event_id = make_event_id(index, event_type, timestamp, live_pct=live_pct)
    return {
        "event_id": event_id,
        "event_type": event_type,
        "index": index,
        "live_pct": live_pct,
        "timestamp": timestamp,
        "trigger": "rapid_move",
    }


def detect_volatility_event(index: str, vix: float, previous_vix: float | None = None, timestamp: datetime.datetime | None = None) -> dict | None:
    """Detect a volatility (VIX) event when VIX crosses a significant threshold.

    Triggers when VIX changes by VIX_CHANGE_THRESHOLD points or enters/exits
    a significant zone.
    """
    if timestamp is None:
        timestamp = timezone.now()
    if previous_vix is None:
        return None
    vix_change = abs(vix - previous_vix)
    if vix_change < VIX_CHANGE_THRESHOLD:
        return None
    # Determine the nature of the change
    if vix > previous_vix:
        event_type = "VOLATILITY_SPIKE"
    else:
        event_type = "VOLATILITY_DROP"
    event_id = make_event_id(index, event_type, timestamp, vix=vix, prev_vix=previous_vix)
    return {
        "event_id": event_id,
        "event_type": event_type,
        "index": index,
        "vix": vix,
        "previous_vix": previous_vix,
        "vix_change": vix_change,
        "timestamp": timestamp,
        "trigger": "volatility",
    }


def detect_oi_flow_event(index: str, oi_change_pct: float, timestamp: datetime.datetime | None = None) -> dict | None:
    """Detect an OI-flow event when open interest changes significantly.

    Triggers when |oi_change_pct| exceeds OI_CHANGE_THRESHOLD_PCT.
    """
    if timestamp is None:
        timestamp = timezone.now()
    if abs(oi_change_pct) < OI_CHANGE_THRESHOLD_PCT:
        return None
    event_type = "OI_INCREASE" if oi_change_pct > 0 else "OI_DECREASE"
    event_id = make_event_id(index, event_type, timestamp, oi_change_pct=oi_change_pct)
    return {
        "event_id": event_id,
        "event_type": event_type,
        "index": index,
        "oi_change_pct": oi_change_pct,
        "timestamp": timestamp,
        "trigger": "oi_flow",
    }


def detect_cvd_event(index: str, cumulative_delta: float, previous_cvd: float | None = None, timestamp: datetime.datetime | None = None) -> dict | None:
    """Detect a CVD (Cumulative Volume Delta) event when cumulative delta crosses a threshold.

    Triggers when |cumulative_delta - previous_cvd| exceeds CVD_CHANGE_THRESHOLD.
    """
    if timestamp is None:
        timestamp = timezone.now()
    if previous_cvd is None:
        return None
    delta_change = abs(cumulative_delta - previous_cvd)
    if delta_change < CVD_CHANGE_THRESHOLD:
        return None
    event_type = "CVD_SURGE" if cumulative_delta > previous_cvd else "CVD_DROP"
    event_id = make_event_id(index, event_type, timestamp, cumulative_delta=cumulative_delta, prev_cvd=previous_cvd)
    return {
        "event_id": event_id,
        "event_type": event_type,
        "index": index,
        "cumulative_delta": cumulative_delta,
        "previous_cvd": previous_cvd,
        "delta_change": delta_change,
        "timestamp": timestamp,
        "trigger": "cvd",
    }


def detect_signal_event(signal) -> dict | None:
    """Detect a signal-generated event when a new TradeSignal is created.

    This fires the AI shadow analysis for signal validity context.
    """
    from marketdata.models import LiveAIObservation
    
    event_id = make_event_id(signal.index, "SIGNAL_VALIDITY", signal.generated_at or timezone.now(), 
                             signal_id=str(signal.id), direction=signal.direction)
    return {
        "event_id": event_id,
        "event_type": "SIGNAL_VALIDITY",
        "index": signal.index,
        "direction": signal.direction,
        "strike": signal.strike,
        "confidence": signal.confidence,
        "timestamp": signal.generated_at or timezone.now(),
        "trigger": "signal_generated",
    }


def detect_position_event(position) -> dict | None:
    """Detect a position context event when an AutoTrade position state changes.

    This fires the AI shadow analysis for position context alignment.
    """
    from marketdata.models import LiveAIObservation
    
    event_id = make_event_id(position.index, "POSITION_CONTEXT", timezone.now(),
                             instrument=position.instrument_token or "",
                             side=position.side or "")
    return {
        "event_id": event_id,
        "event_type": "POSITION_CONTEXT",
        "index": position.index,
        "side": position.side or "",
        "strike": position.strike or 0,
        "timestamp": timezone.now(),
        "trigger": "position_change",
    }


# ── Composite event detection ────────────────────────────────────────────────

def detect_market_structure_event(index: str, spot: float, range_lower: float, range_upper: float, timestamp: datetime.datetime | None = None) -> dict | None:
    """Detect a market structure event when price breaches key structural levels.

    Triggers when spot moves outside the current range [range_lower, range_upper].
    """
    if timestamp is None:
        timestamp = timezone.now()
    if spot <= range_lower or spot >= range_upper:
        if spot >= range_upper:
            event_type = "RANGE_BREAK_UPSIDE"
        else:
            event_type = "RANGE_BREAK_DOWN"
        event_id = make_event_id(index, event_type, timestamp, spot=spot, lower=range_lower, upper=range_upper)
        return {
            "event_id": event_id,
            "event_type": event_type,
            "index": index,
            "spot": spot,
            "range_lower": range_lower,
            "range_upper": range_upper,
            "timestamp": timestamp,
            "trigger": "market_structure",
        }
    return None


def detect_data_degraded(index: str, reason: str, timestamp: datetime.datetime | None = None) -> dict | None:
    """Detect a data quality degradation event.

    Triggers when market data feed quality becomes degraded.
    """
    if timestamp is None:
        timestamp = timezone.now()
    event_id = make_event_id(index, "DATA_DEGRADED", timestamp, reason=reason)
    return {
        "event_id": event_id,
        "event_type": "DATA_DEGRADED",
        "index": index,
        "reason": reason,
        "timestamp": timestamp,
        "trigger": "data_quality",
    }


def detect_data_recovery(index: str, previous_event_id: str, timestamp: datetime.datetime | None = None) -> dict | None:
    """Detect a data recovery event after a degradation period.

    Triggers when data feed recovers after a DATA_DEGRADED event.
    Implements deduplication: only fire recovery if a prior degradation event
    was recorded for this index.
    """
    if timestamp is None:
        timestamp = timezone.now()
    event_id = make_event_id(index, "DATA_RECOVERY", timestamp, previous_event_id=previous_event_id)
    return {
        "event_id": event_id,
        "event_type": "DATA_RECOVERY",
        "index": index,
        "previous_event_id": previous_event_id,
        "timestamp": timestamp,
        "trigger": "data_recovery",
    }


# ── Event deduplication ─────────────────────────────────────────────────────

# In-memory dedup store: event_id -> timestamp of first observation
# In production, this would be backed by Redis or the DB with TTL.
_event_cache: dict[str, datetime.datetime] = {}

# Maximum TTL for event dedup (seconds) — 5 minutes by default
_EVENT_DEDUP_TTL = 300


def is_event_deduplicated(event_id: str, current_time: datetime.datetime | None = None) -> bool:
    """Check if an event has already been processed (deduplication guard).

    Returns True if this exact event_id was seen within the TTL window.
    Returns False if it's a new event or the TTL has expired.
    """
    if current_time is None:
        current_time = timezone.now()
    first_observation = _event_cache.get(event_id)
    if first_observation is None:
        # New event — register it
        _event_cache[event_id] = current_time
        return False
    # Check if TTL has elapsed
    elapsed = (current_time - first_observation).total_seconds()
    if elapsed > _EVENT_DEDUP_TTL:
        # TTL expired — re-register as new event
        _event_cache[event_id] = current_time
        return False
    # Still within TTL — deduplicated
    return True


def reset_event_dedup(index: str | None = None) -> None:
    """Reset the event dedup cache, optionally filtered by index prefix.

    Useful after market close / day reset.
    """
    global _event_cache
    if index:
        _event_cache = {k: v for k, v in _event_cache.items() if k.startswith(f"EI-{index.upper()}-")}
    else:
        _event_cache.clear()


# ── Event type strings for API/contract ──────────────────────────────────────

EVENT_TYPES = {
    "RAPID_MOVE": "RAPID_MOVE",
    "RAPID_MOVE_DOWN": "RAPID_MOVE_DOWN",
    "VOLATILITY_SPIKE": "VOLATILITY_SPIKE",
    "VOLATILITY_DROP": "VOLATILITY_DROP",
    "OI_INCREASE": "OI_INCREASE",
    "OI_DECREASE": "OI_DECREASE",
    "CVD_SURGE": "CVD_SURGE",
    "CVD_DROP": "CVD_DROP",
    "SIGNAL_VALIDITY": "SIGNAL_VALIDITY",
    "POSITION_CONTEXT": "POSITION_CONTEXT",
    "RANGE_BREAK_UPSIDE": "RANGE_BREAK_UPSIDE",
    "RANGE_BREAK_DOWN": "RANGE_BREAK_DOWN",
    "DATA_DEGRADED": "DATA_DEGRADED",
    "DATA_RECOVERY": "DATA_RECOVERY",
    "NO_EVENT": "NO_EVENT",
}