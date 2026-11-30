"""
TradeAssist FastAPI v2
Runs on port 8003 alongside Django (port 8002).
Reads from the same Redis cache Django writes — zero duplication.

Endpoints:
  GET  /api/v2/realtime/{index}      — live price + signal (< 5ms)
  GET  /api/v2/safety                — safety scores all 3 indices
  GET  /api/v2/safety/{index}        — safety score for one index
  GET  /api/v2/optionchain/{index}   — ATM±10 chain with meta
  WS   /ws/stream/{index}            — push updates via Redis pub/sub
  POST /api/v2/autotrade/execute     — fast async order execution (~150ms)
  GET  /api/v2/autotrade/status      — enabled users summary
  DEL  /api/v2/autotrade/trigger/disarm — cancel pending WS trigger

Docs: http://localhost:8003/docs
"""

import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "trading_assistant.settings")
os.environ.setdefault("FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS", "1")

import django

django.setup()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from fastapi_app.routers import realtime, safety, optionchain, stream, war_room
from fastapi_app.routers import autotrade_fast, insight
from fastapi_app.routers import trade_intelligence
from fastapi_app.routers import diagnostics
from fastapi_app.routers import sniper

app = FastAPI(
    title="TradeAssist API v2",
    description="High-performance F&O trading API for Indian markets (NIFTY/SENSEX)",
    version="2.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# Allow React dev server (localhost:3000) and Django (localhost:8002)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8002",
        "http://127.0.0.1:8002",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(realtime.router)
app.include_router(safety.router)
app.include_router(optionchain.router)
app.include_router(war_room.router)
app.include_router(stream.router)
app.include_router(autotrade_fast.router)
app.include_router(insight.router)
app.include_router(trade_intelligence.router)
app.include_router(diagnostics.router)
app.include_router(sniper.router)


@app.get("/health", tags=["health"])
async def health():
    """Quick liveness check."""
    from fastapi_app.deps import _redis

    try:
        _redis().ping()
        redis_ok = True
    except Exception:
        redis_ok = False
    return {"ok": True, "redis": redis_ok, "version": "2.0.0"}


@app.get("/api/v2/indices", tags=["meta"])
async def list_indices():
    """List supported indices."""
    return {"indices": ["NIFTY", "SENSEX", "BANKNIFTY"]}
