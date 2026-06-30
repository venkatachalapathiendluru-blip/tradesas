"""
Shared FastAPI dependencies.
Reads from Redis db=2 — the same database Django writes to.
Key format: raw:{INDEX}  (plain JSON, 65 s TTL, written by optionchain.data_cache._store)
"""

import json
import os
import time

import redis

_REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/2")
_pool = redis.ConnectionPool.from_url(_REDIS_URL, decode_responses=True)


def _redis() -> redis.Redis:
    return redis.Redis(connection_pool=_pool)


def get_cache(index: str) -> dict | None:
    """Return cached option chain payload for *index*, or None if cold."""
    try:
        raw = _redis().get(f"raw:{index.upper()}")
        return json.loads(raw) if raw else None
    except Exception:
        return None


def get_age(index: str) -> float:
    """Seconds since the raw key was last written (via Redis TTL arithmetic)."""
    try:
        ttl = _redis().ttl(f"raw:{index.upper()}")
        if ttl < 0:
            return 999.0
        return max(0.0, 65.0 - ttl)
    except Exception:
        return 999.0
