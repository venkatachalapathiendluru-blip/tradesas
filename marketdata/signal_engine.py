"""
Unified Signal Engine — single authoritative signal source.

Replaces accounts/signal_engine._compute_signal() (dead code),
marketdata/master_signal_engine.py (partially broken),
and optionchain/signal_engine_v2.py (state machine issues).

Architecture:
  Layer 1 — Component providers (read external data, return scores)
  Layer 2 — Fusion layer (combine scores into direction + confidence)
  Layer 3 — Enrichment (quality grade, narrative, scenarios)
  Layer 4 — Persistence (TradeSignal, PredictionSnapshot)

Call compute_signal(index) for the authoritative signal.
"""

from __future__ import annotations
import math
import logging
from decimal import Decimal
from typing import Optional

logger = logging.getLogger(__name__)

# ── Component weights (sum = 100) ─────────────────────────────────────
COMPONENT_WEIGHTS = {
    "pcr": 18,
    "vix": 15,
    "oi_wall": 15,
    "fii_flow": 12,
    "day_trend": 12,
    "max_pain": 10,
    "pivot": 8,
    "backtest": 5,
    "pattern": 5,
}

# ── Confidence thresholds ──────────────────────────────────────────────
CONF_HIGH = 65
CONF_MED = 40
CONF_LOW = 0

# ── Quality thresholds ─────────────────────────────────────────────────
GRADE_THRESHOLDS = [
    (82, "A+", "Institutional Setup"),
    (68, "A", "Strong Signal"),
    (52, "B", "Tradable Setup"),
    (38, "C", "Risky Setup"),
    (0, "D", "Avoid Today"),
]

# ── Types ──────────────────────────────────────────────────────────────


class ComponentResult:
    __slots__ = ("bias", "weight", "score")

    def __init__(self, bias: float, weight: int, score: float):
        self.bias = bias  # -1 .. +1 direction intensity
        self.weight = weight  # base weight from COMPONENT_WEIGHTS
        self.score = score  # adjusted score (bias * weight + modifier)


class UnifiedSignal:
    """Complete signal output."""

    def __init__(self):
        self.direction: str = "NEUTRAL"  # BULLISH | BEARISH | NEUTRAL
        self.trade_action: str = "WAIT"  # BUY_CE | BUY_PE | WAIT | AVOID
        self.confidence: str = "LOW"  # HIGH | MEDIUM | LOW
        self.confidence_score: int = 0  # 0-100
        self.quality_grade: str = "D"  # A+ | A | B | C | D
        self.quality_label: str = "Avoid Today"
        self.market_regime: str = "neutral"
        self.stability: str = "MODERATE"
        self.entry_zone: tuple[float, float] | None = None
        self.stop_loss: float | None = None
        self.targets: list[float] | None = None
        self.rr_ratio: float = 0.0
        self.component_scores: dict[str, ComponentResult] = {}
        self.reason: str = ""
        self.explanation: str = ""
        self.ai_coach: str = ""
        self.blockers: list[str] = []
        self.blocked: bool = False


# ── Layer 1: Component providers ──────────────────────────────────────


def _score_pcr(pcr: float) -> ComponentResult:
    """PCR: above 1.1 = bullish (put support), below 0.9 = bearish."""
    w = COMPONENT_WEIGHTS["pcr"]
    if pcr >= 1.30:
        return ComponentResult(0.9, w, 0.9 * w)
    if pcr >= 1.10:
        return ComponentResult(0.5, w, 0.5 * w)
    if pcr <= 0.70:
        return ComponentResult(-0.9, w, -0.9 * w)
    if pcr <= 0.90:
        return ComponentResult(-0.5, w, -0.5 * w)
    return ComponentResult(0.0, w, 0.0)


def _score_vix(vix: float) -> ComponentResult:
    """VIX: low = bullish premium, high = bearish/risky."""
    w = COMPONENT_WEIGHTS["vix"]
    if vix < 13:
        return ComponentResult(0.7, w, 0.7 * w)
    if vix < 16:
        return ComponentResult(0.3, w, 0.3 * w)
    if vix > 26:
        return ComponentResult(-1.0, w, -1.0 * w)
    if vix > 22:
        return ComponentResult(-0.7, w, -0.7 * w)
    if vix > 18:
        return ComponentResult(-0.3, w, -0.3 * w)
    return ComponentResult(0.0, w, 0.0)


def _score_oi_walls(
    ce_wall_oi: float, pe_wall_oi: float, ce_wall_dist: float, pe_wall_dist: float
) -> ComponentResult:
    """OI wall proximity: near a wall = resistance."""
    w = COMPONENT_WEIGHTS["oi_wall"]
    if ce_wall_oi <= 0 and pe_wall_oi <= 0:
        return ComponentResult(0.0, w, 0.0)
    ce_strength = ce_wall_oi / max(ce_wall_oi + pe_wall_oi, 1)
    pe_strength = pe_wall_oi / max(ce_wall_oi + pe_wall_oi, 1)
    bias = pe_strength - ce_strength
    return ComponentResult(bias, w, bias * w)


def _score_day_trend(change_pct: float) -> ComponentResult:
    """Day momentum: strong move = follow that direction."""
    w = COMPONENT_WEIGHTS["day_trend"]
    if change_pct > 1.0:
        return ComponentResult(0.8, w, 0.8 * w)
    if change_pct > 0.5:
        return ComponentResult(0.5, w, 0.5 * w)
    if change_pct < -1.0:
        return ComponentResult(-0.8, w, -0.8 * w)
    if change_pct < -0.5:
        return ComponentResult(-0.5, w, -0.5 * w)
    return ComponentResult(0.0, w, 0.0)


def _score_max_pain(dist_pct: float) -> ComponentResult:
    """Max pain gravity: spot far above = bearish pull, below = bullish."""
    w = COMPONENT_WEIGHTS["max_pain"]
    if abs(dist_pct) < 0.3:
        return ComponentResult(0.0, w, 0.0)
    if dist_pct > 1.5:
        return ComponentResult(-0.6, w, -0.6 * w)
    if dist_pct > 0.5:
        return ComponentResult(-0.3, w, -0.3 * w)
    if dist_pct < -1.5:
        return ComponentResult(0.6, w, 0.6 * w)
    if dist_pct < -0.5:
        return ComponentResult(0.3, w, 0.3 * w)
    return ComponentResult(0.1, w, 0.1 * w)


# ── Layer 2: Fusion ───────────────────────────────────────────────────


def _fuse_signals(components: dict[str, ComponentResult]) -> tuple[str, int, list[str]]:
    """Combine component scores into net direction + confidence."""
    net_score = sum(c.score for c in components.values())
    max_possible = sum(c.weight for c in components.values() if abs(c.bias) > 0)
    if max_possible == 0:
        return "NEUTRAL", 0, []
    conf_pct = min(100, round(abs(net_score) / max_possible * 100))
    direction = (
        "BULLISH" if net_score > 8 else ("BEARISH" if net_score < -8 else "NEUTRAL")
    )
    return direction, conf_pct, []


def _classify_regime(vix: float, pcr: float, change_pct: float) -> str:
    """Classify market regime."""
    if vix > 26:
        return "panic"
    if vix > 22:
        return "high_volatility"
    if vix > 18:
        return "elevated_volatility"
    if change_pct > 0.5:
        return "bullish"
    if change_pct < -0.5:
        return "bearish"
    if pcr >= 1.2:
        return "put_supported"
    if pcr <= 0.8:
        return "call_dominated"
    if abs(change_pct) < 0.15:
        return "range_bound"
    return "neutral"


def _market_stability(vix: float, dte: int, change_pct: float) -> tuple[str, float]:
    """Market stability index 0-100."""
    score = 100.0
    if vix > 26:
        score -= 40
    elif vix > 22:
        score -= 25
    elif vix > 18:
        score -= 10
    if dte == 0:
        score -= 20
    elif dte <= 2:
        score -= 8
    if abs(change_pct) > 1.5:
        score -= 15
    elif abs(change_pct) > 1.0:
        score -= 8
    score = max(0, min(100, score))
    if score >= 65:
        return "STABLE", score
    if score >= 35:
        return "MODERATE", score
    return "DANGEROUS", score


def _quality_grade(conf_pct: int, vix: float, dte: int) -> tuple[str, str]:
    """Grade quality: A+ through D."""
    adj = conf_pct
    if vix > 22:
        adj -= 10
    if dte == 0:
        adj -= 8
    elif dte <= 2:
        adj -= 4
    adj = max(0, min(100, adj))
    for threshold, grade, label in GRADE_THRESHOLDS:
        if adj >= threshold:
            return grade, label
    return "D", "Avoid Today"


def _trade_action(direction: str, conf_pct: int, regime: str) -> tuple[str, list[str]]:
    """Determine trade action + blockers."""
    blockers = []
    if regime == "panic":
        return "AVOID", ["VIX > 26 — panic regime, no trades"]
    if conf_pct < CONF_MED:
        blockers.append(f"Low confidence ({conf_pct}%) — minimum {CONF_MED}% required")
        return "WAIT", blockers
    if direction == "NEUTRAL":
        return "WAIT", ["No clear directional bias — net score near neutral"]
    action = "BUY_CE" if direction == "BULLISH" else "BUY_PE"
    return action, blockers


# ── Layer 3: Entry / SL / Targets ─────────────────────────────────────


def _entry_prices(
    direction: str, spot: float, atm: int, step: int, vix: float, dte: int
) -> dict:
    """Compute entry zone, targets, and stop loss."""
    is_ce = direction == "BULLISH"
    atm_premium = _estimate_premium(spot, atm, vix, dte, "CE" if is_ce else "PE")
    entry_min = round(atm_premium * 0.85, 2)
    entry_max = round(atm_premium * 1.0, 2)
    if vix > 22:
        sl_mult, t1_mult, t2_mult = 0.5, 1.8, 2.5
    elif vix > 18:
        sl_mult, t1_mult, t2_mult = 0.6, 1.5, 2.0
    else:
        sl_mult, t1_mult, t2_mult = 0.7, 1.5, 2.0
    stop_loss = round(atm_premium * sl_mult, 2)
    t1 = round(atm_premium * t1_mult, 2)
    t2 = round(atm_premium * t2_mult, 2)
    risk = entry_max - stop_loss
    reward = t1 - entry_max
    rr = round(reward / risk, 2) if risk > 0 else 0
    return {
        "entry_lo": entry_min,
        "entry_hi": entry_max,
        "stop_loss": stop_loss,
        "target1": t1,
        "target2": t2,
        "risk_per_lot": round(risk, 2),
        "reward_per_lot": round(reward, 2),
        "rr_ratio": rr,
    }


def _estimate_premium(
    spot: float, strike: int, vix: float, dte: int, opt_type: str
) -> float:
    """Quick Black-Scholes premium estimate."""

    S, K = spot, float(strike)
    T = max(dte, 1) / 365.0
    sigma = (vix / 100.0) if vix > 0 else 0.15
    if T == 0:
        return max(0, (S - K) if opt_type == "CE" else (K - S))

    # Rational approximation for N(x) — Abramowitz & Stegun 26.2.17
    def _ncdf(x):
        t = 1 / (1 + 0.2316419 * abs(x))
        p = t * (
            0.319381530
            + t
            * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429)))
        )
        cdf = 1 - math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi) * p
        return cdf if x >= 0 else 1 - cdf

    try:
        d1 = (math.log(S / K) + (0.05 + sigma**2 / 2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        if opt_type == "CE":
            price = S * _ncdf(d1) - K * math.exp(-0.05 * T) * _ncdf(d2)
        else:
            price = K * math.exp(-0.05 * T) * _ncdf(-d2) - S * _ncdf(-d1)
        return max(price, 0.05)
    except Exception:
        intrinsic = max(0, (S - K) if opt_type == "CE" else (K - S))
        time_val = 0.4 * S * sigma * math.sqrt(T)
        return round(intrinsic + time_val, 2)


# ── Layer 4: AI Coach ─────────────────────────────────────────────────


def _ai_coach(direction: str, grade: str, regime: str, blockers: list[str]) -> str:
    """Generate natural-language trading guidance."""
    if grade in ("D",):
        return "No trade today. Wait for better conditions."
    if blockers:
        return f"Setup blocked: {'; '.join(blockers[:2])}. Stay patient."
    if grade in ("A+", "A"):
        return f"High-confidence {direction.lower()} setup. Quality matches institutional criteria."
    if grade == "B":
        return f"Tradable {direction.lower()} opportunity. Use proper position sizing."
    return f"Marginal {direction.lower()} bias. Consider waiting for confirmation."


# ── PUBLIC API ─────────────────────────────────────────────────────────


def compute_signal(
    spot: float,
    vix: float,
    pcr: float,
    max_pain: int,
    ce_wall_oi: float = 0,
    pe_wall_oi: float = 0,
    ce_wall_dist: float = 999,
    pe_wall_dist: float = 999,
    change_pct: float = 0,
    dte: int = 7,
    atm: int = 0,
    step: int = 50,
    vix_available: bool = True,
) -> UnifiedSignal:
    """
    Compute the authoritative trade signal.

    Args:
        spot: Current spot price
        vix: India VIX value
        pcr: Put-Call ratio
        max_pain: Max pain strike
        ce_wall_oi: Highest CE OI above ATM
        pe_wall_oi: Highest PE OI below ATM
        ce_wall_dist: Distance from spot to CE wall
        pe_wall_dist: Distance from spot to PE wall
        change_pct: Day change percentage
        dte: Days to expiry
        atm: ATM strike
        step: Strike interval

    Returns:
        UnifiedSignal with all computed fields
    """
    result = UnifiedSignal()

    # Layer 1: Compute all component scores
    components = {
        "pcr": _score_pcr(pcr),
        # No current VIX → neutral component; the caller's default VIX (15)
        # used to score +0.3 bullish on missing data.
        "vix": _score_vix(vix) if vix_available else ComponentResult(0.0, COMPONENT_WEIGHTS["vix"], 0.0),
        "oi_wall": _score_oi_walls(ce_wall_oi, pe_wall_oi, ce_wall_dist, pe_wall_dist),
        "day_trend": _score_day_trend(change_pct),
        "max_pain": _score_max_pain(
            (spot - max_pain) / max(spot, 1) * 100 if max_pain else 0
        ),
    }
    result.component_scores = components

    # Layer 2: Fuse into direction + confidence
    direction, conf_pct, _ = _fuse_signals(components)
    result.direction = direction
    result.confidence_score = conf_pct
    if conf_pct >= CONF_HIGH:
        result.confidence = "HIGH"
    elif conf_pct >= CONF_MED:
        result.confidence = "MEDIUM"
    else:
        result.confidence = "LOW"

    # Market regime
    result.market_regime = _classify_regime(vix, pcr, change_pct)
    result.stability, _ = _market_stability(vix, dte, change_pct)

    # Quality grade
    grade, label = _quality_grade(conf_pct, vix, dte)
    result.quality_grade = grade
    result.quality_label = label

    # Trade action
    action, blockers = _trade_action(direction, conf_pct, result.market_regime)
    result.trade_action = action
    result.blockers = blockers
    result.blocked = action == "AVOID"

    # Entry / SL / Targets (only if actionable)
    if action in ("BUY_CE", "BUY_PE") and atm > 0:
        prices = _entry_prices(direction, spot, atm, step, vix, dte)
        result.entry_zone = (prices["entry_lo"], prices["entry_hi"])
        result.stop_loss = prices["stop_loss"]
        result.targets = [prices["target1"], prices["target2"]]
        result.rr_ratio = prices["rr_ratio"]

    # AI coach
    result.ai_coach = _ai_coach(direction, grade, result.market_regime, blockers)

    # Reason string
    if result.blocked:
        result.reason = f"BLOCKED: {'; '.join(blockers)}"
    elif action == "WAIT":
        result.reason = f"WAIT: {result.market_regime} regime, confidence {conf_pct}%"
    else:
        result.reason = f"{action} | {grade} | Confidence: {conf_pct}% | Regime: {result.market_regime}"

    return result
