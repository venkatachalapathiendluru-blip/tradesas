"""Pydantic v2 response schemas for all FastAPI endpoints."""
from __future__ import annotations
from typing import Any
from pydantic import BaseModel


# ── Realtime ──────────────────────────────────────────────────────────────────

class SignalSchema(BaseModel):
    direction: str = "WAIT"           # CE / PE / WAIT
    confidence: int = 50              # 0-100
    confidence_label: str = "LOW"     # HIGH / MEDIUM / LOW
    premium: float = 0.0
    sl: float = 0.0
    t1: float = 0.0
    t2: float = 0.0
    straddle: float = 0.0
    iv: float = 0.0
    iv_state: str = ""
    bull_score: int = 0
    bear_score: int = 0
    breakeven: float = 0.0
    ce_wall: int = 0
    pe_wall: int = 0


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
    status: str = "live"        # "live" | "closed" | "warming"
    index: str
    spot: float
    change: float = 0.0         # day's point change
    change_pct: float = 0.0     # day's % change
    vix: float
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
