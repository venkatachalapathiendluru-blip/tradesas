"""Bound how many HTTP requests the ASGI app serves at once.

Under ASGI every in-flight sync view runs in its own thread with its own
database connection, and Daphne accepts any number of requests. A burst of
slow requests therefore opens one PostgreSQL connection each until the server
refuses new clients: production hit "sorry, too many clients already" 1,197
times on 24 Oct 2026 18:01–18:07 IST (max_connections=100) and /health/
answered 503. A local burst of 80 concurrent requests reproduced it (peak 100
connections, 145 × 503); lowering CONN_MAX_AGE did not (peak 69).

Requests beyond the limit wait their turn; one that waits longer than
WEB_QUEUE_TIMEOUT_S gets a plain 503 with Retry-After instead of holding a
socket forever. WebSockets and lifespan events are not limited.

    WEB_MAX_CONCURRENT_REQUESTS   default 40 (0 disables the limit)
    WEB_QUEUE_TIMEOUT_S           default 25
"""

import asyncio
import logging
import os
import time

logger = logging.getLogger(__name__)
_LOG_EVERY_S = 10   # an overload must not also flood the log: one line per window


def _env_int(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


class HttpConcurrencyLimit:
    def __init__(self, app, limit=None, queue_timeout=None):
        self.app = app
        self.limit = _env_int("WEB_MAX_CONCURRENT_REQUESTS", 40) if limit is None else limit
        self.queue_timeout = (_env_int("WEB_QUEUE_TIMEOUT_S", 25) if queue_timeout is None
                              else queue_timeout)
        self._sem = None
        self._busy = 0          # 503s since the last log line
        self._busy_logged = 0.0

    def _log_busy(self, path):
        self._busy += 1
        now = time.monotonic()
        if now - self._busy_logged >= _LOG_EVERY_S:
            logger.warning("HTTP queue full: %s request(s) got 503 after waiting %ss for one of %s slots "
                           "(latest %s)", self._busy, self.queue_timeout, self.limit, path)
            self._busy, self._busy_logged = 0, now

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or self.limit <= 0:
            return await self.app(scope, receive, send)
        if self._sem is None:
            # Created on first use so it binds to the server's running loop.
            self._sem = asyncio.Semaphore(self.limit)
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=self.queue_timeout)
        except asyncio.TimeoutError:
            self._log_busy(scope.get("path", "?"))
            await send({"type": "http.response.start", "status": 503,
                        "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                    (b"retry-after", b"5")]})
            await send({"type": "http.response.body", "body": b"Server busy - please retry in a few seconds."})
            return
        try:
            return await self.app(scope, receive, send)
        finally:
            self._sem.release()
