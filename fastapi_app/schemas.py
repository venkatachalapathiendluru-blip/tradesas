"""Pydantic v2 response schemas for all FastAPI endpoints."""

from __future__ import annotations
from typing import Optional, Any
from pydantic import BaseModel

# ── Realtime ──────────────────────────────────────────────────────────────────


class SignalSchema(BaseModel):
    direction: str = "WAIT"  # CE / PE / WAIT
    confidence: int = 0  # 0-100
    confidence_label: str = "LOW"  # HIGH / MEDIUM / LOW
    quality_grade: str = ""
    premium: float = 0.0
    entry_lo: float = 0.0
    entry_hi: float = 0.0
    entry_window: str = ""
    sl: float = 0.0
    t1: float = 0.0
    t2: float = 0.0
    dte: int = 0
    straddle: float = 0.0
    iv: float = 0.0
    iv_state: str = ""
    breakeven: float = 0.0
    ce_wall: int = 0
    pe_wall: int = 0
    direction_bias: str = "SIDEWAYS"
    trend_strength: float = 0.0
    trade_permission: str = "WAIT"
    action_code: str = "WAIT"
    action_message: str = "No clear directional bias"
    market_regime: str = "SIDEWAYS"
    regime_label: str = "Sideways / Range-Bound"
    continuation_probability: float = 0.0
    risk_level: str = "MODERATE"
    explanation: str = ""
    scenario: dict[str, Any] = {}
    confidence_decomposed: dict[str, float] = {}
    historical_analog: dict[str, Any] = {}
    entry_state: str = "WATCHING"
    entry_trigger: dict[str, Any] = {}
    smart_money: dict[str, Any] = {}
    news_impact: dict[str, Any] = {}
    multi_timeframe: dict[str, Any] = {}
    safety_blockers: list[str] = []
    phase2_unavailable: bool = False
    stability_index: float = 0.0  # 0-1 market stability (0-100 score / 100)


class ChainStrike(BaseModel):
    strike: int
    ce: float = 0.0
    pe: float = 0.0
    ce_oi: int = 0
    pe_oi: int = 0
    ce_chg_oi: int = 0
    pe_chg_oi: int = 0
    ce_iv: float = 0.0
    pe_iv: float = 0.0
    ce_theta: float = 0.0
    pe_theta: float = 0.0


class RealtimeResponse(BaseModel):
    status: str = "live"  # "live" | "closed" | "warming"
    index: str
    spot: float
    change: float = 0.0  # day's point change
    change_pct: float = 0.0  # day's % change
    vix: float
    # VIX provenance (optionchain/vix.py): vix is 0.0 unless vix_status == "available"
    vix_status: str = "unavailable"
    vix_display: str = "N/A"
    vix_source: Optional[str] = None
    vix_observed_at: Optional[float] = None
    vix_age_s: Optional[float] = None
    pcr: float
    atm: int
    expiry: str = ""
    max_pain: int = 0
    ce_wall: int = 0
    pe_wall: int = 0
    signal: SignalSchema
    chain: list[ChainStrike] = []
    ts: str = ""
    age_s: float = 0.0
    ms: float = 0.0
    # Data provenance: "upstox" | "angelone" | "synthetic". Lets the UI label
    # estimated (Black-Scholes) data explicitly instead of as live tape.
    source: str = ""


# ── Safety ────────────────────────────────────────────────────────────────────


class SafetyScore(BaseModel):
    index: str
    overall_score: int
    atr_score: int = 0
    vix_score: int = 0
    oi_score: int = 0
    iv_score: int = 0
    structure_score: int = 0
    verdict: str
    risk_level: str
    suggested_side: str
    reasoning: str = ""
    positive_factors: list[str] = []
    negative_factors: list[str] = []
    data_source: str = "live_cache"


class SafetyResponse(BaseModel):
    scores: list[SafetyScore]
    ts: str = ""


# ── Option Chain ──────────────────────────────────────────────────────────────


class OptionChainMeta(BaseModel):
    index: str
    spot: float
    atm: int
    vix: float
    # VIX provenance (optionchain/vix.py): vix is 0.0 unless vix_status == "available"
    vix_status: str = "unavailable"
    vix_display: str = "N/A"
    vix_source: Optional[str] = None
    vix_observed_at: Optional[float] = None
    vix_age_s: Optional[float] = None
    pcr: float
    expiry: str = ""
    max_pain: int = 0
    ce_wall: int = 0
    pe_wall: int = 0
    signal: SignalSchema


class OptionChainResponse(BaseModel):
    meta: OptionChainMeta
    strikes: list[ChainStrike]
    ms: float = 0.0


# ── War Room ─────────────────────────────────────────────────────────────────


class SignalHistoryItem(BaseModel):
    id: int = 0
    generated_at: str = ""
    index: str = ""
    direction: str = ""
    strike: int = 0
    confidence: str = ""
    confidence_score: float = 0.0
    entry_lo: float = 0.0
    entry_hi: float = 0.0
    stop_loss: float = 0.0
    target1: float = 0.0
    target2: float = 0.0
    outcome: str = ""
    pnl_pct: float | None = None


class PositionSummary(BaseModel):
    open_count: int = 0
    day_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    risk_open: float = 0.0


class WarRoomResponse(RealtimeResponse):
    safety: SafetyScore | None = None
    recent_signals: list[SignalHistoryItem] = []
    position_summary: PositionSummary = PositionSummary()
    recommendations: list[str] = []
