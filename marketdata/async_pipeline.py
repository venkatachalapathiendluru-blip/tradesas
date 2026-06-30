"""
Async data pipeline — replaces the synchronous daemon thread.
Runs asyncio event loop inside a daemon thread for concurrent
Angel One API fetches across multiple indices.

Architecture:
  asyncio event loop (in daemon thread)
    → fetch_all() concurrently fetches NIFTY/SENSEX
    → each index refresh uses aiohttp + redis.asyncio
    → results stored in same L1/L2 cache as sync pipeline
"""

from __future__ import annotations
import asyncio
import datetime
import logging
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

# ── State ───────────────────────────────────────────────────────────
_pipeline_started = False
_pipeline_lock = threading.Lock()
_loop: Optional[asyncio.AbstractEventLoop] = None
_health: dict = {
    "status": "stopped",
    "last_refresh": None,
    "errors": 0,
    "consecutive_errors": 0,
}


def get_health() -> dict:
    """Return async pipeline health status."""
    return {**_health}


# ── Async fetch function ────────────────────────────────────────────


async def fetch_index_async(
    index: str,
    session: Optional = None,
) -> dict:
    """
    Fetch option chain for a single index using asyncio.
    Returns the same payload dict as the synchronous _refresh_one().
    """
    from optionchain.data_cache import _refresh_one, _last_refresh

    # Execute the sync _refresh_one in a thread pool to avoid blocking
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, _refresh_one, index)
    return _last_refresh.get(index, 0)


async def refresh_all_async(indices: list[str]) -> list[float]:
    """
    Refresh all indices concurrently.
    Returns list of timestamps when each was last refreshed.
    """
    tasks = [fetch_index_async(idx) for idx in indices]
    return await asyncio.gather(*tasks, return_exceptions=True)


async def _pipeline_loop(refresh_interval: float = 3.0):
    """
    Main async pipeline loop.
    Refreshes all indices concurrently, then sleeps.
    """
    indices = ["NIFTY", "SENSEX"]
    while True:
        try:
            _health["status"] = "running"
            _health["last_refresh"] = time.time()
            results = await refresh_all_async(indices)
            errors = sum(1 for r in results if isinstance(r, Exception))
            if errors:
                _health["errors"] += errors
                _health["consecutive_errors"] += errors
                logger.warning(
                    "Async pipeline: %d/%d indices failed", errors, len(indices)
                )
            else:
                _health["consecutive_errors"] = 0
        except Exception as e:
            _health["errors"] += 1
            _health["consecutive_errors"] += 1
            logger.error("Async pipeline error: %s", e, exc_info=True)
        await asyncio.sleep(refresh_interval)


# ── Thread entry point ──────────────────────────────────────────────


def _run_async_loop(refresh_interval: float = 3.0):
    """
    Run the asyncio event loop in a daemon thread.
    This is the replacement for the synchronous _refresh_loop().
    """
    global _loop
    try:
        _loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_loop)
        _loop.run_until_complete(_pipeline_loop(refresh_interval))
    except Exception as e:
        logger.critical("Async pipeline crashed: %s", e, exc_info=True)
    finally:
        if _loop:
            _loop.close()
        _health["status"] = "crashed"


def start_async_pipeline(refresh_interval: float = 3.0):
    """
    Start the async pipeline in a daemon thread.
    Safe to call multiple times — idempotent.
    """
    global _pipeline_started
    with _pipeline_lock:
        if _pipeline_started:
            return
        _pipeline_started = True

    t = threading.Thread(
        target=_run_async_loop,
        args=(refresh_interval,),
        name="async-cache-feed",
        daemon=True,
    )
    t.start()
    logger.info("Async pipeline started (interval=%.1fs)", refresh_interval)
