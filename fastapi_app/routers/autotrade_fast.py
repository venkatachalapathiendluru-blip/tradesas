"""
POST /api/v2/autotrade/execute
Direct async order execution endpoint — bypasses Celery entirely.
Signal engine can POST here instead of queueing a Celery task.
Typical latency: 80-150ms for live trades (network to Upstox only).
"""

import logging
import time

from fastapi import APIRouter, HTTPException, Depends, Header
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from typing import Optional

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v2/autotrade", tags=["autotrade"])


class ExecuteRequest(BaseModel):
    index: str = Field(..., description="NIFTY | SENSEX | BANKNIFTY")
    strike: int
    option_type: str = Field(..., description="CE | PE")
    entry_lo: float = Field(..., description="Entry zone low (limit buy price)")
    entry_hi: float = Field(..., description="Entry zone high")
    sl_price: float
    target_price: float
    confidence: str = "HIGH"
    signal_ref: str = ""
    idempotency_key: str = ""


class UserResult(BaseModel):
    user: str
    success: bool
    paper: bool
    latency_ms: float
    skip_reason: str = ""
    buy_order_id: str = ""
    sl_order_id: str = ""


class ExecuteResponse(BaseModel):
    total_ms: float
    executed: int
    skipped: int
    results: list[UserResult]


def _api_key_guard(x_api_key: str = Header(None)):
    """API key auth — must match platform API key in env or Django settings.

    Fail-closed: if no key is configured the endpoint is disabled (503),
    never left open. An unauthenticated POST here would otherwise let any
    network caller fan out LIVE orders to every enabled AutoTrade user.
    """
    import os
    from django.conf import settings

    valid = os.environ.get("AUTOTRADE_API_KEY") or getattr(
        settings, "AUTOTRADE_API_KEY", None
    )
    if not valid:
        raise HTTPException(
            status_code=503,
            detail="Autotrade execute endpoint not configured (set AUTOTRADE_API_KEY)",
        )
    if x_api_key != valid:
        raise HTTPException(status_code=403, detail="Invalid API key")


@router.post("/execute", response_model=ExecuteResponse)
async def execute_fast(req: ExecuteRequest, _=Depends(_api_key_guard)):
    """
    Async order execution — fan-out to all enabled AutoTradeProfiles.
    Uses aiohttp (not requests) for minimal HTTP overhead.
    Places limit BUY at entry_lo + SL + target legs simultaneously.
    """
    t0 = time.perf_counter()

    try:
        from autotrade.services.fast_orders import FastExecEngine
        from autotrade.services.instrument_lookup import get_instrument_key

        # get_instrument_key executes a synchronous ORM query. Running it on the
        # event loop raises SynchronousOnlyOperation (HTTP 500), so the lookup —
        # and the cache-refresh fallback — run on a worker thread.
        instrument_key, lot_size = await run_in_threadpool(
            get_instrument_key, req.index, req.strike, req.option_type
        )
        if not instrument_key:
            logger.warning(
                "No instrument key for %s %s %s", req.index, req.strike, req.option_type
            )
            from autotrade.services.instrument_lookup import refresh_instruments

            await run_in_threadpool(refresh_instruments)
            instrument_key, lot_size = await run_in_threadpool(
                get_instrument_key, req.index, req.strike, req.option_type
            )

        engine = FastExecEngine()
        results = await engine.execute_all_users(
            instrument_key=instrument_key,
            lot_size=lot_size,
            index=req.index,
            strike=req.strike,
            option_type=req.option_type,
            entry_lo=req.entry_lo,
            sl_price=req.sl_price,
            target_price=req.target_price,
            confidence=req.confidence,
            signal_ref=req.signal_ref,
            idempotency_key=req.idempotency_key,
        )

        # Arm WebSocket trigger for zone-touch entry
        try:
            from autotrade.services.ws_trigger import arm_trigger

            arm_trigger(
                index=req.index,
                strike=req.strike,
                option_type=req.option_type,
                instrument_key=instrument_key or "",
                entry_lo=req.entry_lo,
                entry_hi=req.entry_hi,
                sl_price=req.sl_price,
                target_price=req.target_price,
                confidence=req.confidence,
                signal_ref=req.signal_ref,
            )
        except Exception as e:
            logger.warning("WS trigger arm failed: %s", e)

    except Exception as e:
        logger.error("Fast execute endpoint error: %s", e)
        raise HTTPException(status_code=500, detail=str(e))

    total_ms = (time.perf_counter() - t0) * 1000

    user_results = [
        UserResult(
            user=r.user,
            success=r.success,
            paper=r.paper,
            latency_ms=r.buy.latency_ms if r.buy else 0,
            skip_reason=r.skip_reason,
            buy_order_id=r.buy.order_id if r.buy else "",
            sl_order_id=r.sl.order_id if r.sl else "",
        )
        for r in results
    ]

    return ExecuteResponse(
        total_ms=round(total_ms, 2),
        executed=sum(1 for r in results if r.success),
        skipped=sum(1 for r in results if r.skip_reason),
        results=user_results,
    )


@router.get("/status")
async def autotrade_status():
    """Quick check: how many users are enabled, paper vs live."""

    def _query() -> list:
        from autotrade.models import AutoTradeProfile

        return list(
            AutoTradeProfile.objects.filter(enabled=True).select_related("user")
        )

    profiles = await run_in_threadpool(_query)
    return {
        "enabled_users": len(profiles),
        "paper_users": sum(1 for p in profiles if p.paper_mode),
        "live_users": sum(1 for p in profiles if not p.paper_mode),
        "users": [
            {
                "username": p.user.username,
                "paper": p.paper_mode,
                "indices": p.index_list(),
                "lots": p.lots_per_trade,
            }
            for p in profiles
        ],
    }


@router.delete("/trigger/disarm")
async def disarm_trigger():
    """Cancel any pending WebSocket entry trigger."""
    try:
        from autotrade.services.ws_trigger import get_trigger

        t = get_trigger()
        if t:
            t.disarm()
            return {"status": "disarmed"}
        return {"status": "no active trigger"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
