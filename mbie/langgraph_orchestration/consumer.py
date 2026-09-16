"""
mbie.langgraph_orchestration.consumer — Production consumer boundary.

Clean service boundary for invoking the Phase 6 intelligence graph on demand.

Safety contract (matches Phases 1-6):
  - Read-only with respect to broker execution and trading strategy.
  - Never imports or calls broker/order/execution modules.
  - The AI Gateway (Phase 1) is the only AI path — no direct provider calls.
  - The returned payload is the validated StructuredResponseContract dict.
  - Inputs are validated before the graph runs; unsupported indices are rejected.

Intended callers: on-demand API endpoints, background intelligence tasks
(e.g. Celery), or operator tooling. It is NOT part of the realtime tick or
execution hot path.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from mbie.schemas import MarketState

logger = logging.getLogger("mbie.langgraph_orchestration.consumer")

SUPPORTED_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")


def build_market_state(
    index: str, *, now: Optional[datetime] = None
) -> MarketState:
    """Build a deterministic MarketState snapshot for ``index``.

    Uses the existing read-only serializer (``mbie.state.snapshot``), which
    reads from Redis/DB caches only and never makes network or broker calls.
    """
    from mbie.state import snapshot

    return snapshot(index, now=now)


def request_market_intelligence(
    index: str,
    request_id: Optional[str] = None,
    timestamp: Optional[str] = None,
    *,
    market_state: Optional[MarketState] = None,
    build_state_if_missing: bool = True,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Run the orchestration graph and return the final state dict.

    Args:
        index: Supported market index (NIFTY, SENSEX, BANKNIFTY).
        request_id: Optional correlation id (generated if omitted).
        timestamp: Optional ISO timestamp (generated if omitted).
        market_state: Pre-built MarketState; when omitted and
            ``build_state_if_missing`` is True, one is built via
            ``build_market_state``.
        build_state_if_missing: Build the snapshot when ``market_state`` is
            omitted. Disable to force a validation failure on missing state.
        now: Fixed instant used for default request_id-agnostic fields.

    Returns:
        Final graph state dict (contains ``structured_response`` and
        ``response_validation_passed``).

    Raises:
        ValueError: If ``index`` is unsupported.
    """
    idx = index.strip().upper()
    if idx not in SUPPORTED_INDICES:
        raise ValueError(
            f"Unsupported index: {index!r}. Must be one of {SUPPORTED_INDICES}"
        )

    rid = request_id or uuid.uuid4().hex
    ts = timestamp or (now or datetime.now(timezone.utc)).isoformat()

    state = market_state
    if state is None and build_state_if_missing:
        state = build_market_state(idx, now=now)

    from mbie.langgraph_orchestration import run_langgraph_orchestration

    logger.info(
        "Consumer request request_id=%s index=%s market_state=%s",
        rid,
        idx,
        "provided" if market_state is not None else "built",
    )
    return run_langgraph_orchestration(rid, idx, ts, market_state=state)