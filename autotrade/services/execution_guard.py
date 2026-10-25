"""
Execution Guard — pre-trade data freshness checks and circuit breakers.

Gates before every live order:
  1. WS Heartbeat   — Upstox WS must have sent a tick within 60 s
  2. Redis Cache    — optchain:{INDEX} key must exist (not expired)
  3. Option Chain   — chain must have ≥ 5 strikes loaded
  4. Circuit Breakers — broker / redis / ws / celery failures

Feature flag: settings.EXECUTION_GUARD_ENABLED (default True).
Unexpected guard errors FAIL CLOSED (block trade) — the only bypass is
an explicit disabled feature flag.

FAIL-CLOSED GUARANTEE:
  Every function that returns (bool, str) returns (False, reason) on
  ANY exception.  The master pre_trade_gate wraps ALL checks in a
  top-level try/except that blocks on unexpected errors.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Tuple

logger = logging.getLogger(__name__)

# ── Redis key templates ───────────────────────────────────────────────────────
_K_HB = "exguard:hb:{}"  # WS heartbeat per index — float unix timestamp
_K_CB = "exguard:cb:{}"  # Circuit breaker state — JSON

# ── Thresholds ────────────────────────────────────────────────────────────────
WS_STALE_S = 60  # seconds since last tick before "stale"
REDIS_STALE_S = 90  # optchain:{INDEX} must exist within this many seconds
CHAIN_MIN_ROWS = 5  # option chain must have at least this many strikes
CB_RESET_S = 300  # circuit breaker auto-resets after 5 minutes

# ── Named circuit breakers ────────────────────────────────────────────────────
CB_BROKER = "broker"
CB_REDIS = "redis"
CB_WS = "ws"
CB_CELERY = "celery"
ALL_BREAKERS = [CB_BROKER, CB_REDIS, CB_WS, CB_CELERY]

# Registry dedup guard — prevents double-registration on Daphne auto-reload
_HB_REGISTERED = False


def _redis():
    from django_redis import get_redis_connection

    return get_redis_connection("default")


def _is_enabled() -> bool:
    try:
        from django.conf import settings

        return getattr(settings, "EXECUTION_GUARD_ENABLED", True)
    except Exception:
        return True


# ── WS heartbeat listener ─────────────────────────────────────────────────────


def _heartbeat_tick(index: str, ltp: float, timestamp_s: float) -> None:
    """Write WS heartbeat. Called on every index spot LTP tick from Upstox WS."""
    try:
        _redis().set(_K_HB.format(index.upper()), timestamp_s, ex=WS_STALE_S * 3)
    except Exception:
        pass


def register_heartbeat_on_ws() -> bool:
    """
    Register _heartbeat_tick on the Upstox WS tick listener registry.
    Uses the same additive registry as VPIE — zero impact on existing code.
    Safe to call multiple times (dedup guard prevents double-registration).
    """
    global _HB_REGISTERED
    if _HB_REGISTERED:
        return True
    try:
        from optionchain.upstox_ws import register_vpie_tick_listener

        register_vpie_tick_listener(_heartbeat_tick)
        _HB_REGISTERED = True
        logger.info("ExecutionGuard: WS heartbeat listener registered")
        return True
    except Exception as e:
        logger.warning("ExecutionGuard: heartbeat listener registration failed: %s", e)
        return False


# ── Freshness checks ──────────────────────────────────────────────────────────


def check_ws_freshness(index: str) -> Tuple[bool, str]:
    """(ok, reason). False if no WS tick received within WS_STALE_S seconds."""
    try:
        raw = _redis().get(_K_HB.format(index.upper()))
        if not raw:
            return (
                False,
                f"WS heartbeat missing for {index} — no tick yet or WS disconnected",
            )
        age = time.time() - float(raw)
        if age > WS_STALE_S:
            return (
                False,
                f"WS data stale for {index}: last tick {age:.0f}s ago (limit {WS_STALE_S}s)",
            )
        return True, ""
    except Exception as e:
        logger.debug("check_ws_freshness error: %s", e)
        return False, "execution heartbeat check unavailable"


def check_redis_freshness(index: str) -> Tuple[bool, str]:
    """(ok, reason). False if the canonical chain snapshot is missing, stale,
    or estimated — optionchain.data_cache._store writes the single canonical
    key ``optchain:{INDEX}`` (Django cache, 60 s TTL) plus a ``:ts`` stamp.
    Only a genuine (non-synthetic) chain within REDIS_STALE_S counts as
    fresh; an estimated Black-Scholes chain must NEVER gate a real order."""
    try:
        from django.core.cache import cache

        _index = index.upper()
        payload = cache.get(f"optchain:{_index}")
        if payload is None:
            return (
                False,
                f"Option chain Redis key (optchain:{_index}) missing — WS feed may be down",
            )
        if str(payload.get("source") or "").lower() == "synthetic":
            return (
                False,
                f"Option chain for {_index} is synthetic (estimated quote) — block real order",
            )
        try:
            _ts = float(cache.get(f"optchain:{_index}:ts") or 0)
        except (TypeError, ValueError):
            _ts = 0
        if _ts and time.time() - _ts > REDIS_STALE_S:
            return (
                False,
                f"Option chain stale for {_index}: last write {time.time() - _ts:.0f}s ago (limit {REDIS_STALE_S}s)",
            )
        return True, ""
    except Exception as e:
        logger.debug("check_redis_freshness error: %s", e)
        return False, "execution cache check unavailable"


def check_option_chain_freshness(index: str) -> Tuple[bool, str]:
    """(ok, reason). False if option chain has fewer than CHAIN_MIN_ROWS strikes."""
    try:
        from optionchain.data_cache import get as dc_get

        cached = dc_get(index.upper())
        if not cached:
            return False, f"Option chain data_cache empty for {index}"
        chain = cached.get("chain") or {}
        count = len(chain) if isinstance(chain, dict) else len(chain or [])
        if count < CHAIN_MIN_ROWS:
            return (
                False,
                f"Option chain for {index} has only {count} strikes (need ≥{CHAIN_MIN_ROWS})",
            )
        return True, ""
    except Exception as e:
        logger.debug("check_option_chain_freshness error: %s", e)
        return False, "execution option-chain check unavailable"


# ── Circuit breakers ──────────────────────────────────────────────────────────


def trip_circuit_breaker(name: str, reason: str) -> None:
    """Open a named circuit breaker. Blocks trades until CB_RESET_S seconds pass."""
    if name not in ALL_BREAKERS:
        return
    try:
        r = _redis()
        prev_trips = _get_trip_count(r, name)
        state = {
            "state": "OPEN",
            "tripped_at": time.time(),
            "reason": reason[:200],
            "trips": prev_trips + 1,
        }
        r.set(_K_CB.format(name), json.dumps(state), ex=CB_RESET_S)
        logger.warning(
            "CircuitBreaker[%s] TRIPPED (trip #%d): %s", name, state["trips"], reason
        )
    except Exception as e:
        logger.error("Failed to trip circuit breaker %s: %s", name, e)


def reset_circuit_breaker(name: str) -> None:
    """Manually close a circuit breaker."""
    try:
        _redis().delete(_K_CB.format(name))
        logger.info("CircuitBreaker[%s] RESET (manually or auto)", name)
    except Exception:
        pass


def is_circuit_open(name: str) -> Tuple[bool, str]:
    """(is_open, reason). True if named breaker is currently tripped."""
    try:
        raw = _redis().get(_K_CB.format(name))
        if not raw:
            return False, ""
        state = json.loads(raw)
        if state.get("state") == "OPEN":
            age = time.time() - float(state.get("tripped_at", 0))
            return (
                True,
                f"Circuit breaker [{name}] OPEN ({age:.0f}s): {state.get('reason', '')}",
            )
        return False, ""
    except Exception:
        return True, "execution circuit-breaker status unavailable"


def any_circuit_open() -> Tuple[bool, str]:
    """Check all breakers. Return (any_open, first_open_reason)."""
    for name in ALL_BREAKERS:
        open_, reason = is_circuit_open(name)
        if open_:
            return True, reason
    return False, ""


def get_circuit_breaker_status() -> dict:
    """Return status dict for all breakers — used by dashboard/admin views."""
    result = {}
    for name in ALL_BREAKERS:
        try:
            raw = _redis().get(_K_CB.format(name))
            result[name] = json.loads(raw) if raw else {"state": "CLOSED", "reason": ""}
        except Exception:
            result[name] = {"state": "UNKNOWN", "reason": "Redis error"}
    return result


def _get_trip_count(r, name: str) -> int:
    try:
        raw = r.get(_K_CB.format(name))
        return int(json.loads(raw).get("trips", 0)) if raw else 0
    except Exception:
        return 0


# ── Exit monitor liveness ─────────────────────────────────────────────────────
# autotrade.fast_exit_check (every 1 s) is what enforces SL/target. 14 Oct: the
# War Room page opened a paper trade while Celery was down; nothing watched its
# stop for 82 min and a ₹21/unit stop became a ₹125/unit loss (−₹8,117).
EXIT_MONITOR_HB_KEY = "hb:fast_exit_check"
EXIT_MONITOR_STALE_S = 180  # same limit as algo_health / watchdog_tasks


def check_exit_monitor() -> Tuple[bool, str]:
    """(ok, reason). False when the SL/target checker has not run recently."""
    if not _is_enabled():
        return True, ""
    try:
        from django.core.cache import cache

        raw = cache.get(EXIT_MONITOR_HB_KEY)
        if raw is None:
            return False, "SL/target monitor is not running — no new entries until it is"
        age = time.time() - float(raw)
        if age > EXIT_MONITOR_STALE_S:
            return False, (f"SL/target monitor last ran {age:.0f}s ago "
                           f"(limit {EXIT_MONITOR_STALE_S}s) — no new entries until it is back")
        return True, ""
    except Exception as e:
        logger.debug("check_exit_monitor error: %s", e)
        return False, "SL/target monitor check unavailable"


# ── Master pre-trade gate ─────────────────────────────────────────────────────


def pre_trade_gate(index: str, paper_trade: bool = False) -> Tuple[bool, str]:
    """
    Run all safety checks before placing any order.
    Returns (allowed: bool, reason: str).

    Paper trades: circuit breakers still block; freshness checks warn but allow.
    Live trades: all checks are hard blocks.

    FAIL-CLOSED: Any unexpected error in ANY check results in a hard block.
    """
    if not _is_enabled():
        return True, ""

    try:
        # Circuit breakers block all trades — paper and live
        cb_open, cb_reason = any_circuit_open()
        if cb_open:
            return False, cb_reason

        # Redis freshness
        ok, reason = check_redis_freshness(index)
        if not ok:
            trip_circuit_breaker(CB_WS, reason)
            return False, reason

        # WS heartbeat
        ok, reason = check_ws_freshness(index)
        if not ok:
            trip_circuit_breaker(CB_WS, reason)
            return False, reason

        # Option chain row count
        ok, reason = check_option_chain_freshness(index)
        if not ok:
            if paper_trade:
                logger.debug(
                    "pre_trade_gate: chain thin for %s (paper trade — proceeding)", index
                )
            else:
                return False, reason
    except Exception as exc:
        # FAIL CLOSED on any unexpected error in the gate itself.
        logger.critical(
            "ExecutionGuard: pre_trade_gate errored (FAIL-CLOSED block) for %s: %s",
            index, exc,
        )
        trip_circuit_breaker(CB_REDIS, f"pre_trade_gate internal error: {str(exc)[:200]}")
        return False, f"execution guard unavailable: {str(exc)[:120]}"

    return True, ""
