"""
sniper/intraday/state_machine.py

Explicit signal-state machine for the Intraday Sniper.

Purpose: prevent repeated/duplicate signals and keep every evaluation on a
single well-defined path, instead of re-deriving a signal from scratch on each
HTTP request.

States:
    WAITING_FOR_FIRST_CANDLE
    FIRST_CANDLE_READY
    LEVELS_CALCULATED
    WATCHING_CE / WATCHING_PE
    CE_TRIGGERED / PE_TRIGGERED        (provisional — only reachable when the
                                        provisional trigger config is enabled)
    INVALIDATED
    EXPIRED
    DATA_UNAVAILABLE

Persistence: pluggable ``backend`` (dict-like). Default backend is the Django
cache (Redis), so there is no database churn per tick.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Dict, Optional

from django.core.cache import cache as django_cache

logger = logging.getLogger(__name__)

# States
WAITING_FOR_FIRST_CANDLE = "WAITING_FOR_FIRST_CANDLE"
FIRST_CANDLE_READY = "FIRST_CANDLE_READY"
LEVELS_CALCULATED = "LEVELS_CALCULATED"
WATCHING_CE = "WATCHING_CE"
WATCHING_PE = "WATCHING_PE"
CE_TRIGGERED = "CE_TRIGGERED"
PE_TRIGGERED = "PE_TRIGGERED"
INVALIDATED = "INVALIDATED"
EXPIRED = "EXPIRED"
DATA_UNAVAILABLE = "DATA_UNAVAILABLE"

ALL_STATES = (
    WAITING_FOR_FIRST_CANDLE,
    FIRST_CANDLE_READY,
    LEVELS_CALCULATED,
    WATCHING_CE,
    WATCHING_PE,
    CE_TRIGGERED,
    PE_TRIGGERED,
    INVALIDATED,
    EXPIRED,
    DATA_UNAVAILABLE,
)

# Terminal states (no further transitions)
#
# DATA_UNAVAILABLE is deliberately NOT terminal. A missing candle (before the
# 09:20 finalisation), an empty/stale option-chain cache, or a momentarily
# absent LTP are all transient feed conditions, not a decision about the day.
# Treating them as terminal latched the machine on the first pre-market poll
# and every later poll returned the stale record, so the card stayed broken for
# the whole session even with a valid candle, levels and live LTPs available.
# It is a recoverable hold state — see the recovery branch in advance().
TERMINAL_STATES = (CE_TRIGGERED, PE_TRIGGERED, INVALIDATED, EXPIRED)

# States the machine can hold in but always leaves again on the next evaluation
# once the underlying feed recovers.
RECOVERABLE_STATES = (DATA_UNAVAILABLE,)

DEFAULT_TTL_SECONDS = 24 * 60 * 60  # one trading day is enough for intraday state


class DictBackend:
    """In-memory backend used by tests and replay (no Redis/DB)."""

    def __init__(self):
        self._data: Dict[str, object] = {}

    def get(self, key: str):
        return self._data.get(key)

    def set(self, key: str, value, ttl: Optional[int] = None) -> None:
        self._data[key] = value


class DjangoCacheBackend:
    """Redis-backed (Django cache) backend for live use."""

    def get(self, key: str):
        return django_cache.get(key)

    def set(self, key: str, value, ttl: Optional[int] = None) -> None:
        django_cache.set(key, value, timeout=ttl or DEFAULT_TTL_SECONDS)


def _state_key(index: str, trade_date: date) -> str:
    return f"sniper:intraday:{index.upper()}:{trade_date.isoformat()}:state"


class SniperStateMachine:
    """One-shot, idempotent state machine per (index, trading-date)."""

    def __init__(
        self,
        index: str,
        trade_date: date,
        backend=None,
        ttl: Optional[int] = None,
    ):
        self.index = index.upper()
        self.trade_date = trade_date
        self._backend = backend or DjangoCacheBackend()
        self._key = _state_key(self.index, self.trade_date)
        self._ttl = ttl or DEFAULT_TTL_SECONDS

    def load(self) -> Dict:
        """Load persisted state record (never raises)."""
        rec = self._backend.get(self._key)
        if not isinstance(rec, dict):
            return {
                "state": WAITING_FOR_FIRST_CANDLE,
                "index": self.index,
                "trade_date": self.trade_date.isoformat(),
                "updated_at": None,
                "signal": None,
                "fired": False,
            }
        rec.setdefault("state", WAITING_FOR_FIRST_CANDLE)
        return rec

    def _persist(self, record: Dict) -> Dict:
        self._backend.set(self._key, record, ttl=self._ttl)
        return record

    def advance(self, inputs: Dict, now=None) -> Dict:
        """
        Advance the machine one step using a single evaluation payload.

        ``inputs`` mirrors engine output:
            candle_status, candle, levels, iv_gates,
            focus_ce, focus_pe, provisional_enabled,
            data_unavailable, data_unavailable_reason
        """
        record = self.load()
        state = record.get("state")
        if state in TERMINAL_STATES:
            return record

        # ── Recovery from a transient data gap ────────────────────────────────
        # Reached only when the previous evaluation latched DATA_UNAVAILABLE and
        # this one has usable data again. Rewind to the start so the candle and
        # the reference premiums are re-derived on a clean path. `signal` and
        # `fired` are carried through untouched, so a day that already produced a
        # signal can never be resurrected or duplicated by a feed blip.
        #
        # The rewind falls through (instead of returning) so the same evaluation
        # that observes the recovery also re-derives the candle — a recovering
        # feed should not cost an extra polling interval.
        if state in RECOVERABLE_STATES:
            if inputs.get("past_cutoff"):
                return self._persist(
                    {**record, "state": EXPIRED,
                     "reason": "no confirmed focus before the cutoff",
                     "updated_at": _iso(now)}
                )
            record = {**record, "state": WAITING_FOR_FIRST_CANDLE, "reason": None}
            state = WAITING_FOR_FIRST_CANDLE

        # ── DATA_UNAVAILABLE dominates ───────────────────────────────────────
        if inputs.get("data_unavailable"):
            return self._persist(
                {
                    **record,
                    "state": DATA_UNAVAILABLE,
                    "reason": inputs.get("data_unavailable_reason"),
                    "updated_at": _iso(now),
                }
            )

        # ── No fresh signal after the cutoff (spec TRIGGER_NEITHER default) ──
        if inputs.get("past_cutoff") and state in (LEVELS_CALCULATED, WATCHING_CE, WATCHING_PE):
            return self._persist(
                {**record, "state": EXPIRED,
                 "reason": "no confirmed focus before the cutoff",
                 "updated_at": _iso(now)}
            )

        candle_status = inputs.get("candle_status")
        if state == WAITING_FOR_FIRST_CANDLE:
            if candle_status not in ("ok", "duplicates_dropped"):
                # stay waiting until finalised (no ops); DATA_UNAVAILABLE handled above
                return self._persist(
                    {**record, "updated_at": _iso(now),
                     "candle_status": candle_status}
                )
            return self._persist(
                {**record, "state": FIRST_CANDLE_READY, "updated_at": _iso(now),
                 "candle_status": candle_status}
            )

        if state == FIRST_CANDLE_READY:
            if not inputs.get("levels"):
                return self._persist(
                    {**record, "state": DATA_UNAVAILABLE,
                     "reason": "levels could not be computed",
                     "updated_at": _iso(now)}
                )
            return self._persist(
                {**record, "state": LEVELS_CALCULATED, "levels": inputs["levels"],
                 "iv_gates": inputs.get("iv_gates"),
                 "reference_candle": inputs.get("reference_candle"),
                 "updated_at": _iso(now)}
            )

        if state == LEVELS_CALCULATED:
            if not inputs.get("provisional_enabled"):
                # Signal semantics unresolved → stay armed, do not fabricate.
                record["signal_status"] = "RULE_UNRESOLVED"
                record["updated_at"] = _iso(now)
                return self._persist(record)

            # Focus assignment; the engine already maps "both" to neither (WAIT)
            focus_ce = bool(inputs.get("focus_ce"))
            focus_pe = bool(inputs.get("focus_pe"))
            if focus_ce and focus_pe:
                focus_ce = focus_pe = False
            if focus_ce:
                return self._persist(
                    {**record, "state": WATCHING_CE, "updated_at": _iso(now)}
                )
            if focus_pe:
                return self._persist(
                    {**record, "state": WATCHING_PE, "updated_at": _iso(now)}
                )
            record["updated_at"] = _iso(now)
            return self._persist(record)

        if state in (WATCHING_CE, WATCHING_PE):
            side = "CE" if state == WATCHING_CE else "PE"
            same_side = bool(inputs.get("focus_ce" if side == "CE" else "focus_pe"))
            if inputs.get("provisional_enabled") and inputs.get("trigger_hit") and same_side:
                new_state = CE_TRIGGERED if side == "CE" else PE_TRIGGERED
                if record.get("fired"):
                    return record  # duplicate-signal guard
                return self._persist(
                    {
                        **record,
                        "state": new_state,
                        "signal": side,
                        "fired": True,
                        "trigger_reason": inputs.get("trigger_reason"),
                        "entry_ltp": inputs.get("trigger_ltp"),
                        "triggered_at": _iso(now),
                        "signal_status": "PROVISIONAL_UNRESOLVED_CONFIRM",
                        "updated_at": _iso(now),
                    }
                )
            # Focus lost or flipped before confirmation -> re-arm the watch
            return self._persist(
                {**record, "state": LEVELS_CALCULATED, "updated_at": _iso(now)}
            )

        return record

    @staticmethod
    def reset(index: str, trade_date: date, backend=None) -> None:
        """Delete persisted state for a date (manual re-run support)."""
        backend = backend or DjangoCacheBackend()
        try:
            backend.delete(_state_key(index.upper(), trade_date))
        except AttributeError:
            pass


def _iso(now) -> Optional[str]:
    if now is None:
        return None
    try:
        return now.isoformat()
    except Exception:
        return None