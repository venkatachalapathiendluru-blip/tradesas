"""
mbie.realtime_ai.storage — insight cache / locks (Phase 7).

Insights are stored as versioned JSON in the Django cache (Redis in
deployment, shared with the fast market-data plane's ``optchain:*`` keyspace
but never written on the tick hot path). Generation concurrency is handled by
per-index locks; staleness/regression protection is handled by the monitor
layer above.

Safety:
  - Read/writes here never touch the fast plane's ``liveprice:*`` /
    ``live-ticks:*`` keys, ticks, WebSockets, or the DB.
  - Locks are best-effort coalescing (infra hygiene), never trading gates.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from django.core.cache import cache as _django_cache

# Keyspace shared with optionchain.data_cache for honesty and simple TTL budget.
_INSIGHT_KEY = "optchain:{idx}:insight"
_LOCK_KEY = "optchain:{idx}:insight:lock"
_LAST_TRIGGER_KEY = "optchain:{idx}:insight:lasttrigger"

INSIGHT_TTL_SECONDS = 600
LOCK_TTL_SECONDS = 60
_LAST_TRIGGER_TTL_SECONDS = 3600


def _backend():
    """Indirection so tests can swap in a dict-backed cache."""
    return _django_cache


def key_for(index: str, key: str) -> str:
    return key.format(idx=index.strip().upper())


# ── Insight payload ──────────────────────────────────────────────────────────

def read_insight(index: str) -> Optional[Dict[str, Any]]:
    try:
        raw = _backend().get(key_for(index, _INSIGHT_KEY))
    except Exception:
        return None
    if isinstance(raw, dict):
        return raw
    return None


def write_insight(index: str, payload: Dict[str, Any], ttl: int = INSIGHT_TTL_SECONDS) -> bool:
    try:
        _backend().set(key_for(index, _INSIGHT_KEY), payload, timeout=ttl)
        return True
    except Exception:
        return False


def read_last_trigger(index: str) -> Optional[Dict[str, Any]]:
    try:
        raw = _backend().get(key_for(index, _LAST_TRIGGER_KEY))
    except Exception:
        return None
    if isinstance(raw, dict):
        return raw
    return None


def write_last_trigger(index: str, data: Dict[str, Any]) -> bool:
    try:
        _backend().set(
            key_for(index, _LAST_TRIGGER_KEY), data, timeout=_LAST_TRIGGER_TTL_SECONDS
        )
        return True
    except Exception:
        return False


# ── Per-index generation lock (coalescing) ───────────────────────────────────

def acquire_lock(index: str, token: str) -> bool:
    """SET-if-not-exists; True only if THIS token won the lock."""
    try:
        return _backend().add(key_for(index, _LOCK_KEY), token, timeout=LOCK_TTL_SECONDS)
    except Exception:
        return True  # lock infra down → proceed (single-writer assumption)


def release_lock(index: str, token: str) -> None:
    try:
        current = _backend().get(key_for(index, _LOCK_KEY))
        if current == token:
            _backend().delete(key_for(index, _LOCK_KEY))
    except Exception:
        pass