"""
GET /api/v2/realtime/{index}/insight — Humanized Realtime AI insight (Phase 7).

Serves the latest groundings-laden HumanizedInsight payload that the
intelligence plane cached, WITHOUT invoking the AI plane on the hot path —
it is a pure cache read (same Redis the fast plane uses, different keyspace
namespace under ``optchain:*``).
"""

import time

from fastapi import APIRouter

from mbie.realtime_ai.storage import read_insight

router = APIRouter(prefix="/api/v2", tags=["insight"])

_SUPPORTED = ("NIFTY", "SENSEX", "BANKNIFTY")


def _stale_seconds(payload: dict) -> int:
    meta = payload.get("metadata") or {}
    generated = meta.get("generated_at") or ""
    try:
        from datetime import datetime

        gen = datetime.fromisoformat(generated)
        return max(0, int(time.time() - gen.timestamp()))
    except Exception:
        return -1


@router.get("/realtime/{index}/insight")
async def realtime_insight(index: str):
    """Return the latest humanized insight for an index (cache read only)."""
    idx = index.strip().upper()
    if idx not in _SUPPORTED:
        return {"index": idx, "available": False, "insight": None, "errors": ["unsupported index"]}

    payload = read_insight(idx)
    if not payload:
        return {
            "index": idx,
            "available": False,
            "insight": None,
            "stale_seconds": -1,
            "message": "AI analysis temporarily unavailable. Live market data remains active.",
        }

    return {
        "index": idx,
        "available": True,
        "insight": payload,
        "stale_seconds": _stale_seconds(payload),
    }