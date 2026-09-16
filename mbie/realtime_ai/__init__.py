"""
mbie.realtime_ai — Humanized Realtime AI (Phase 7).

The INTELLIGENCE plane of the three-plane architecture: consumes canonical
MarketState snapshots, persists a baseline, reuses the Phase 2 material-change
assessment as the sole generation trigger, and produces grounded
HumanizedInsight payloads — without ever entering the FAST MARKET-DATA or
EXECUTION planes.

Only AI path: mbie.langgraph_orchestration.request_market_intelligence
(which routes strictly through mbie.ai.gateway.get_gateway().generate()).
"""
from mbie.realtime_ai.contracts import (
    EvidenceKind,
    HumanizedInsight,
    InsightItem,
    InsightMetadata,
    InsightStatus,
)
from mbie.realtime_ai.trigger import evaluate_transition, should_trigger
from mbie.realtime_ai.monitor import run_insight_cycle, realtime_ai_sweep

__all__ = [
    "EvidenceKind",
    "HumanizedInsight",
    "InsightItem",
    "InsightMetadata",
    "InsightStatus",
    "evaluate_transition",
    "should_trigger",
    "run_insight_cycle",
    "realtime_ai_sweep",
]