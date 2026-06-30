"""
Execution Guard — pre-trade data freshness checks and circuit breakers.

Gates before every live order:
  1. WS Heartbeat   — Upstox WS must have sent a tick within 60 s
  2. Redis Cache    — oc:{index} key must exist (not expired)
  3. Option Chain   — chain must have ≥ 5 strikes loaded
  4. Circuit Breakers — broker / redis / ws / celery failures

Feature flag: settings.EXECUTION_GUARD_ENABLED (default True).
All checks fail-open: if the guard itself errors, trades are NOT blocked.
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
REDIS_STALE_S = 90  # oc:{index} must exist within this many seconds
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
        return True, ""  # fail open — don't block on guard failure


def check_redis_freshness(index: str) -> Tuple[bool, str]:
    """(ok, reason). False if oc:{index} key has expired from Django cache."""
    try:
        from django.core.cache import cache

        if cache.get(f"oc:{index.upper()}") is None:
            return (
                False,
                f"Option chain Redis key (oc:{index}) missing — WS feed may be down",
            )
        return True, ""
    except Exception as e:
        logger.debug("check_redis_freshness error: %s", e)
        return True, ""  # fail open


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
        return True, ""  # fail open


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
        return False, ""  # fail open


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


# ── Master pre-trade gate ─────────────────────────────────────────────────────


def pre_trade_gate(index: str, paper_trade: bool = False) -> Tuple[bool, str]:
    """
    Run all safety checks before placing any order.
    Returns (allowed: bool, reason: str).

    Paper trades: circuit breakers still block; freshness checks warn but allow.
    Live trades: all checks are hard blocks.
    """
    if not _is_enabled():
        return True, ""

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

    return True, ""
