"""Canonical broker tick state and Redis Pub/Sub transport."""

from __future__ import annotations

import datetime as _datetime
import json
import math
import threading
import time
from typing import Any, Optional

CHANNEL_PREFIX = "live-ticks:"
STATE_PREFIX = "liveprice:"
STATE_TTL_SECONDS = 120

_sequence = 0
_sequence_lock = threading.Lock()


def normalize_tick(*, instrument: str, index: str, ltp: float, source: str,
                   broker_timestamp: Any = None, strike: int | None = None,
                   side: str | None = None, broker_sequence: Any = None) -> dict:
    """Create a validated envelope; synthetic data remains explicitly marked."""
    if not isinstance(instrument, str) or "|" not in instrument:
        raise ValueError("malformed instrument")
    try:
        price = float(ltp)
    except (TypeError, ValueError):
        raise ValueError("invalid ltp") from None
    if not math.isfinite(price) or price <= 0:
        raise ValueError("invalid ltp")
    if index.upper() not in {"NIFTY", "SENSEX", "BANKNIFTY"}:
        raise ValueError("invalid index")
    if source.lower() not in {"upstox", "angelone", "broker", "synthetic"}:
        raise ValueError("live tick source must identify a broker")
    global _sequence
    with _sequence_lock:
        _sequence += 1
        sequence = _sequence
    return {
        "type": "ltp", "instrument": instrument, "index": index.upper(),
        "ltp": price, "strike": strike, "side": side,
        "broker_timestamp": broker_timestamp,
        "received_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
        "received_monotonic_ns": time.monotonic_ns(), "source": source,
        "data_source": source, "backend_sequence": sequence,
        "sequence": sequence, "broker_sequence": broker_sequence,
    }


def publish_tick(tick: dict) -> bool:
    """Persist/publish only a newer tick for the instrument.

    Fail-safe: any Redis READ/WRITE error counts a diagnostic and returns
    False (the tick is dropped, never half-persisted as genuine). Dedup only
    accepts a strictly newer tick (broker_sequence > broker_sequence, else
    broker_timestamp > broker_timestamp, else received monotonic > previous).
    """
    from django_redis import get_redis_connection

    published = dict(tick)
    published["published_monotonic_ns"] = time.monotonic_ns()
    raw = json.dumps(published, separators=(",", ":"), allow_nan=False)
    try:
        redis = get_redis_connection("default")
    except Exception:
        _count("redis_failures", 1)
        return False
    try:
        previous = redis.get(f"{STATE_PREFIX}{tick['instrument']}")
    except Exception:
        _count("redis_failures", 1)
        return False
    if previous:
        if isinstance(previous, bytes):
            previous = previous.decode("utf-8")
        try:
            old = json.loads(previous)
            if old.get("broker_sequence") is not None and tick.get("broker_sequence") is not None:
                if int(tick["broker_sequence"]) <= int(old["broker_sequence"]):
                    _count("out_of_order_rejected", 1)
                    return False
            elif tick.get("broker_timestamp") is not None and old.get("broker_timestamp") is not None:
                if float(tick["broker_timestamp"]) <= float(old["broker_timestamp"]):
                    _count("stale_rejected", 1)
                    return False
            elif int(tick["received_monotonic_ns"]) <= int(old.get("received_monotonic_ns", 0)):
                _count("stale_rejected", 1)
                return False
        except (TypeError, ValueError, KeyError, json.JSONDecodeError):
            pass
    try:
        redis.set(f"{STATE_PREFIX}{tick['instrument']}", raw, ex=STATE_TTL_SECONDS)
    except Exception:
        _count("redis_failures", 1)
        return False
    try:
        redis.publish(f"{CHANNEL_PREFIX}{tick['index']}", raw)
    except Exception:
        _count("redis_publish_failures", 1)
        return False
    _count("ticks_published", 1)
    _count("redis_publish_count", 1)
    _source = str(tick.get("source") or "").lower()
    if _source == "synthetic":
        _count("synthetic_ticks", 1)
    else:
        _count("genuine_ticks", 1)
        with _latency_lock:
            _last_genuine[tick["index"]] = time.time()
            _last_genuine_instrument[tick["instrument"]] = time.time()
            _last_genuine_at[tick["index"]] = tick.get("received_at")
    _mark_latency("publish", (published["published_monotonic_ns"] - tick["received_monotonic_ns"]) / 1e6)
    return True


# ── Latency instrumentation (T3 = publish, T5 = stream deliver) ───────────────
# Kept deliberately tiny: a per-process ring of recent stage timings feeding
# p50/p95/p99. Publish side runs in the Daphne producer thread; the stream
# side marks delivery from the FastAPI consumer process via mark_delivery_ms.

_KEEP = 1000
_stage_latency: dict = {}
_latency_lock = threading.Lock()


def _mark_latency(stage: str, ms: float) -> None:
    try:
        with _latency_lock:
            ring = _stage_latency.setdefault(stage, [])
            ring.append(float(ms))
            if len(ring) > _KEEP:
                del ring[: len(ring) - _KEEP]
    except Exception:
        pass


def mark_delivery_ms(ms: float) -> None:
    """Record broker-tick → WebSocket-deliver latency for a stream consumer."""
    _mark_latency("stream_deliver", ms)


# ── Live-data diagnostics (Step 15) ──────────────────────────────────────────
# Lightweight counters so operators can see feed health without per-tick logs.

_diag_counters: dict = {}
_last_genuine: dict = {}              # index       → epoch seconds of last genuine tick
_last_genuine_instrument: dict = {}   # instrument  → epoch seconds of last genuine tick
_last_genuine_at: dict = {}            # index       → envelope receive timestamp


def _count(name: str, delta: int = 1) -> None:
    with _latency_lock:
        _diag_counters[name] = _diag_counters.get(name, 0) + delta


def reset_diag_for_tests() -> None:
    """Test-only: clear process-lifetime feed counters between assertions."""
    global _diag_counters
    with _latency_lock:
        _diag_counters.clear()


def diagnostics() -> dict:
    """Per-process feed health snapshot (counters + last-genuine stamps)."""
    with _latency_lock:
        counters = dict(_diag_counters)
        last_index = dict(_last_genuine)
        last_instr = dict(_last_genuine_instrument)
        last_at = dict(_last_genuine_at)
    now = time.time()
    ages = {k: round(now - v, 1) for k, v in sorted(last_index.items())}
    return {
        "counters": counters,
        "last_genuine_index": ages,
        "latest_tick_at": last_at,
        "state_by_index": {k: ("HEALTHY" if v <= STATE_TTL_SECONDS else "STALE") for k, v in ages.items()},
        "last_genuine_instrument": {
            k: round(now - v, 1) for k, v in sorted(last_instr.items()) if now - v < STATE_TTL_SECONDS * 3
        },
        "stale_seconds_ago": round(now - min(last_index.values()), 1) if last_index else None,
    }


def tick_latency_seconds(index: str) -> Optional[float]:
    """Seconds since the last GENUINE (non-synthetic) tick for an index.

    Process-local by design: the producer (Daphne) tracks freshness here;
    consumers (FastAPI/Celery) may pass this through from the producer or
    fall back on ``None`` (unknown). Returns ``None`` when never seen, which
    callers must treat as "no signal", never as stale.
    """
    try:
        with _latency_lock:
            last = _last_genuine_at.get(index.upper())
        if last is None:
            return None
        age = time.time() - last
        return max(0.0, age)
    except Exception:
        return None


def _pct(sorted_vals: list, pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, int(round(pct * len(sorted_vals))) - 1))
    return round(float(sorted_vals[idx]), 2)


def latency_report() -> dict:
    """Per-stage {count, p50, p95, p99, last_ms} snapshots, cross-process per app."""
    with _latency_lock:
        snap = {k: list(v) for k, v in _stage_latency.items()}
    out = {}
    for stage in ("publish", "stream_deliver"):
        samples = snap.get(stage, [])
        if not samples:
            out[stage] = {
                "status": "UNMEASURABLE", "unit": "ms", "count": 0,
                "p50": None, "p95": None, "p99": None, "last_ms": None,
            }
            continue
        s = sorted(samples)
        out[stage] = {
            "status": "MEASURED", "unit": "ms",
            "count": len(samples),
            "p50": _pct(s, 0.50),
            "p95": _pct(s, 0.95),
            "p99": _pct(s, 0.99),
            "last_ms": round(float(samples[-1]), 2),
        }
    for stage, samples in snap.items():
        if stage in out or not samples:
            continue
        s = sorted(samples)
        out[stage] = {
            "status": "MEASURED", "unit": "ms", "count": len(samples),
            "p50": _pct(s, 0.50), "p95": _pct(s, 0.95),
            "p99": _pct(s, 0.99), "last_ms": round(float(samples[-1]), 2),
        }
    return out
