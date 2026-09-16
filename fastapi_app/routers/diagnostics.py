"""
GET /api/v2/diagnostics/realtime
Read-only realtime health/latency diagnostics, authenticated with the same
X-Api-Key guard as POST /api/v2/autotrade/execute.

Exposes the per-process instrumentation that already exists:
  - optionchain.live_ticks.diagnostics()     — feed counters (genuine/stale/…)
  - optionchain.live_ticks.latency_report()  — per-stage p50/p95/p99 ms
  - optionchain.upstox_ws.ws_diagnostics()   — WS producer loop health
  - startup_context policy                    — whether THIS process may run feeds
  - Redis cache age per index                 — freshness of the L2 store

Read-only guarantees:
  - never publishes, never writes Redis/DB, never touches a broker,
  - never starts threads, never calls AI/Telegram,
  - every upstream call is wrapped so a cold/absent feed degrades to a
    per-section "error" instead of a 500.
"""

import os
import time

from fastapi import APIRouter, Depends

from fastapi_app.routers.autotrade_fast import _api_key_guard

router = APIRouter(prefix="/api/v2/diagnostics", tags=["diagnostics"])

_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")


def _safe(section_name: str, fn):
    """Run a read-only diagnostic probe; never raise."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 — diagnostics must never 500
        return {"error": f"{section_name} unavailable: {type(e).__name__}: {e}"}


@router.get("/realtime")
def realtime_diagnostics(_=Depends(_api_key_guard)):
    t0 = time.perf_counter()

    def _latency():
        from optionchain.live_ticks import latency_report

        return latency_report()

    def _ticks():
        from optionchain.live_ticks import diagnostics

        return diagnostics()

    def _ws():
        from optionchain.upstox_ws import ws_diagnostics
        from fastapi_app.routers.stream import stream_diagnostics

        return {"feed": ws_diagnostics(), "stream": stream_diagnostics()}

    def _policy():
        from startup_context import realtime_services_allowed

        return {
            "realtime_services_allowed": realtime_services_allowed(),
            "pid": os.getpid(),
        }

    def _cache_age():
        from fastapi_app.deps import get_age

        return {idx: get_age(idx) for idx in _INDICES}

    payload = {
        "ok": True,
        "mode": "read",
        "generated": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        "startup_context": _safe("startup_context", _policy),
        "latency_report": _safe("latency", _latency),
        "feed_diagnostics": _safe("feed", _ticks),
        "ws_diagnostics": _safe("ws", _ws),
        "cache_age_seconds": _safe("cache_age", _cache_age),
        "performance_budget": "NOT_YET_APPROVED",
        "browser_receive": {
            "status": "UNMEASURABLE",
            "unit": "ms",
            "reason": "No browser telemetry is currently collected",
        },
        "react_state_update": {
            "status": "UNMEASURABLE",
            "unit": "ms",
            "reason": "No browser telemetry is currently collected",
        },
    }
    return payload
