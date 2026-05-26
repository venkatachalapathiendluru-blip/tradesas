"""
WebSocket endpoint — Phase 3.
Subscribes to Redis pub/sub channel ta:stream:{INDEX} and pushes JSON to browser.
Published by optionchain.data_cache._store() on every cache refresh.
"""
import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter(tags=["stream"])


@router.websocket("/ws/stream/{index}")
async def stream(websocket: WebSocket, index: str = "NIFTY"):
    index = index.upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        await websocket.close(code=1008)
        return

    await websocket.accept()

    try:
        import redis.asyncio as aioredis
        import os
        url = os.getenv("REDIS_URL", "redis://localhost:6379/2")
        r = aioredis.from_url(url, decode_responses=True)
        pubsub = r.pubsub()
        await pubsub.subscribe(f"ta:stream:{index}")

        async for msg in pubsub.listen():
            if msg["type"] == "message":
                await websocket.send_text(msg["data"])

    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        try:
            await pubsub.unsubscribe()
            await r.aclose()
        except Exception:
            pass
