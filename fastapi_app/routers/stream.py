"""Redis-backed broker tick WebSocket for the React client."""

from __future__ import annotations

import asyncio
import json
import os
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from optionchain.live_ticks import CHANNEL_PREFIX, STATE_PREFIX

router = APIRouter(tags=["stream"])

_active_connections = 0
_redis_failures = 0
_dropped_messages = 0


def stream_diagnostics() -> dict:
    """Read-only process-local accounting for the Redis fan-out stream."""
    return {
        "active_connections": _active_connections,
        "redis_pubsub_failures": _redis_failures,
        "dropped_messages": _dropped_messages,
        "queue_depth": None,
        "queue_depth_status": "UNMEASURABLE",
        "status": "HEALTHY" if _redis_failures == 0 else "DEGRADED",
    }


@router.websocket("/ws/stream/{index}")
async def stream(websocket: WebSocket, index: str = "NIFTY"):
    global _active_connections, _redis_failures
    index = index.upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    _active_connections += 1
    redis = None
    pubsub = None
    try:
        import redis.asyncio as aioredis

        redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://localhost:6379/2"),
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        pubsub = redis.pubsub()
        await pubsub.subscribe(f"{CHANNEL_PREFIX}{index}")

        # Recover current genuine ticks before waiting for new deltas.
        async for key in redis.scan_iter(match=f"{STATE_PREFIX}*"):
            raw = await redis.get(key)
            if not raw:
                continue
            try:
                tick = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if tick.get("index") == index and tick.get("source") != "synthetic":
                await websocket.send_text(json.dumps(tick, separators=(",", ":")))

        # Timed reads keep the event loop responsive and avoid an unbounded
        # per-client queue when a browser becomes slow.
        _now_ns = time.monotonic_ns
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=1.0,
            )
            if message and message.get("type") == "message":
                await websocket.send_text(message["data"])
                try:
                    _tick = json.loads(message["data"])
                    _pub_ns = _tick.get("published_monotonic_ns") or 0
                    if _pub_ns:
                        from optionchain.live_ticks import mark_delivery_ms

                        mark_delivery_ms((_now_ns() - float(_pub_ns)) / 1e6)
                except (TypeError, ValueError, KeyError):
                    pass
            await asyncio.sleep(0)
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception:
        _redis_failures += 1
    finally:
        _active_connections = max(0, _active_connections - 1)
        if pubsub is not None:
            try:
                await pubsub.unsubscribe(f"{CHANNEL_PREFIX}{index}")
                await pubsub.close()
            except Exception:
                pass
        if redis is not None:
            try:
                await redis.aclose()
            except Exception:
                pass
