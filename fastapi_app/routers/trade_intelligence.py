"""
/api/v2/trade-intelligence/* — Phase 8 Trade Memory retrieval API.

Per-tenant secured retrieval over ``mbie.trade_memory`` evidence. Auth is a
FastAPI dependency validating ``X-API-Key`` against the existing
``accounts.APIToken`` model (the same per-user key the rest of the platform
uses). Every lookup is tenant-scoped to the token's user — a cross-user
trade_id returns 404 (never a leak).

Endpoints (all read-only; the writer hooks live on the execution side):
  GET  /api/v2/trade-intelligence/memories            — latest N for the user
  GET  /api/v2/trade-intelligence/memories/{trade_id} — one memory (404 if absent)
  GET  /api/v2/trade-intelligence/memories/{trade_id}/timeline  — event timeline
  GET  /api/v2/trade-intelligence/memories/{trade_id}/summary   — deterministic summary
  GET  /api/v2/trade-intelligence/memories/{trade_id}/review    — fact/evidence/interpretation

No secrets, broker tokens, or other tenants' data ever enter responses.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from django.contrib.auth.models import User
from django.utils import timezone

router = APIRouter(prefix="/api/v2/trade-intelligence", tags=["trade-intelligence"])


def _get_api_user(token_key: str) -> User:
    from accounts.models import APIToken

    if not token_key:
        raise HTTPException(status_code=401, detail="X-API-Key header required")
    try:
        token = APIToken.objects.select_related("user").get(
            key=token_key, is_active=True
        )
    except APIToken.DoesNotExist:
        raise HTTPException(status_code=401, detail="Invalid or inactive API key")

    if token.is_expired():
        raise HTTPException(status_code=403, detail="API key expired")

    # Touch last_used (mirrors DRF APIKeyAuthentication) — best-effort.
    try:
        token.last_used = timezone.now()
        token.save(update_fields=["last_used"])
    except Exception:
        pass
    return token.user


def require_user(
    x_api_key: str = Query(default="", alias="X-API-Key", description="User API token"),
) -> User:
    """FastAPI dependency: X-API-Key → active APIToken → owning user."""
    return _get_api_user(x_api_key)


def _memory_dict(mem) -> dict:
    return {
        "trade_id": mem.trade_id,
        "index": mem.index,
        "symbol": mem.symbol,
        "trade_type": mem.trade_type,
        "action": mem.action,
        "quantity": mem.quantity,
        "lot_size": mem.lot_size,
        "source_system": mem.source_system,
        "source_trade_pk": mem.source_trade_pk,
        "entry_price_actual": float(mem.entry_price_actual) if mem.entry_price_actual is not None else None,
        "exit_price_actual": float(mem.exit_price_actual) if mem.exit_price_actual is not None else None,
        "exit_fill_verified": mem.exit_fill_verified,
        "t1_exit_verified": mem.t1_exit_verified,
        "net_pnl": float(mem.net_pnl) if mem.net_pnl is not None else None,
        "pnl_pct": float(mem.pnl_pct) if mem.pnl_pct is not None else None,
        "exit_reason": mem.exit_reason,
        "is_synthetic": mem.is_synthetic,
        "data_quality": mem.data_quality,
        "data_source": mem.data_source,
        "timestamp_requested": mem.timestamp_requested.isoformat() if mem.timestamp_requested else None,
        "timestamp_executed": mem.timestamp_executed.isoformat() if mem.timestamp_executed else None,
        "timestamp_closed": mem.timestamp_closed.isoformat() if mem.timestamp_closed else None,
        "residual_open_qty": mem.residual_open_qty,
        "residual_reconciled": mem.residual_reconciled,
    }


@router.get("/memories")
def list_memories(
    limit: int = Query(default=50, ge=1, le=500),
    index: str = Query(default=""),
    user: User = Depends(require_user),
):
    """Latest trade memories for the authenticated user (tenant-scoped)."""
    from mbie.trade_memory.services import get_trade_memories_for_user

    memories = get_trade_memories_for_user(
        user, limit=limit, index=index.strip().upper() or None
    )
    return {
        "user": user.username,
        "count": len(memories),
        "memories": [_memory_dict(m) for m in memories],
    }


@router.get("/memories/{trade_id}")
def get_memory(trade_id: str, user: User = Depends(require_user)):
    """Fetch one trade memory; 404 when absent or owned by another user."""
    from mbie.trade_memory.services import get_trade_memory_by_id

    mem = get_trade_memory_by_id(trade_id, user)
    if mem is None:
        raise HTTPException(status_code=404, detail="Trade memory not found")
    return _memory_dict(mem)


@router.get("/memories/{trade_id}/timeline")
def get_timeline(trade_id: str, user: User = Depends(require_user)):
    """Deterministic event timeline for a trade memory."""
    from mbie.trade_memory.services import get_trade_memory_by_id
    from mbie.trade_memory.timeline import build_trade_timeline_summary

    mem = get_trade_memory_by_id(trade_id, user)
    if mem is None:
        raise HTTPException(status_code=404, detail="Trade memory not found")
    return {"trade_id": mem.trade_id, "timeline": build_trade_timeline_summary(mem)}


@router.get("/memories/{trade_id}/summary")
def get_summary(trade_id: str, user: User = Depends(require_user)):
    """Deterministic outcome + learning summary (facts only, no AI)."""
    from mbie.trade_memory.learning import generate_learning_reflections
    from mbie.trade_memory.outcomes import classify_trade_outcome
    from mbie.trade_memory.services import get_trade_memory_by_id

    mem = get_trade_memory_by_id(trade_id, user)
    if mem is None:
        raise HTTPException(status_code=404, detail="Trade memory not found")
    return {
        "trade_id": mem.trade_id,
        "outcome": classify_trade_outcome(mem),
        "learning": generate_learning_reflections(mem),
    }


@router.get("/memories/{trade_id}/review")
def get_review(
    trade_id: str,
    with_ai: bool = Query(default=False),
    user: User = Depends(require_user),
):
    """
    Structured trade review (fact/evidence/interpretation/unknown).

    ``with_ai`` is opt-in; when False or when AI is unavailable, only the
    deterministic rule-based interpretation is returned. Never blocks on the
    hot path and never leaks secrets/other tenants.
    """
    from mbie.trade_memory.services import get_trade_memory_by_id

    mem = get_trade_memory_by_id(trade_id, user)
    if mem is None:
        raise HTTPException(status_code=404, detail="Trade memory not found")

    if with_ai:
        from mbie.trade_memory.ai_review import create_ai_trade_review

        return create_ai_trade_review(mem)

    from mbie.trade_memory.review import create_trade_review

    return create_trade_review(mem)