"""
Shared FastAPI dependencies.
Reads from the Django cache (Redis db=2) — the same keys Django writes to.
Keys: optchain:{INDEX} / optchain:{INDEX}:ts (written by
optionchain.data_cache._store via django.core.cache; Django's RedisCache
adds the "ta:" prefix + version, e.g. "ta:1:optchain:NIFTY"). Reads go
through the Django cache API so the pickled payload (SafeFloat dict) is
deserialized correctly — a raw Redis get + json.loads cannot decode it.
"""

import json
import os
import time

import redis

_REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/2")
_pool = redis.ConnectionPool.from_url(
    _REDIS_URL,
    decode_responses=True,
    socket_connect_timeout=0.4,
    socket_timeout=0.4,
    retry_on_timeout=False,
)


def _redis() -> redis.Redis:
    return redis.Redis(connection_pool=_pool)


def get_cache(index: str) -> dict | None:
    """Return cached option chain payload for *index*, or None if cold."""
    try:
        from django.core.cache import cache as _djc

        return _djc.get(f"optchain:{index.upper()}")
    except Exception:
        return None


def get_age(index: str) -> float:
    """Seconds since the cache key was last written (Redis-stamped ts)."""
    try:
        from django.core.cache import cache as _djc

        ts = _djc.get(f"optchain:{index.upper()}:ts")
        if ts:
            return max(0.0, time.time() - float(ts))
        return 999.0
    except Exception:
        return 999.0
