"""
Signal Engine v2 — weighted direction intelligence.

Architecture layers:
  1. Market structure layer   (closing pattern, EOD structure analysis)
  2. Scenario engine          (bull/bear/sideways probabilities)
  3. Risk engine              (VIX, DTE, IV — execution viability)
  4. Direction engine          (weighted 40/25/15/10/10 formula)
  5. Permission layer          (gating rules → BUY_CE / BUY_PE / WAIT / AVOID)
  6. Explanation layer         (human-readable reasoning)

DEPRECATED: Use marketdata.signal_engine.compute_signal() instead.

Core innovation over v1:
  - Direction bias is NOT from raw bull/bear vote count
  - Uses weighted composition: closing structure 40%, momentum 25%,
    smart money 15%, OI structure 10%, broader trend 10%
  - Regime describes MARKET CONDITIONS, not permission
  - Regime values: TRENDING_BULLISH, TRENDING_BEARISH, SIDEWAYS,
    EXPIRY_TRAP, VOLATILE, REVERSAL_FORMING
  - Trade permission values: BUY_CE, BUY_PE, WAIT, AVOID
"""

import datetime
import math
from typing import Optional
import warnings

warnings.warn(
    "signal_engine_v2 is deprecated. Use marketdata.signal_engine.compute_signal instead.",
    DeprecationWarning,
    stacklevel=2,
)


# ── Signal weights ──────────────────────────────────────────────────────────
SIGNAL_WEIGHTS = {
    "pcr": 5,
    "vix": 4,
    "oi_walls": 4,
    "max_pain": 3,
    "premium_skew": 3,
    "dte": 3,
    "iv_level": 2,
}

# ── Professional label maps ────────────────────────────────────────────────

REGIME_LABELS = {
    "TRENDING_BULLISH": "Bullish Trend",
    "TRENDING_BEARISH": "Bearish Trend",
    "STRONG_BULLISH": "Strong Bullish",
    "STRONG_BEARISH": "Strong Bearish",
    "SIDEWAYS": "Sideways / Range-Bound",
    "EXPIRY_TRAP": "Expiry Volatility Risk",
    "VOLATILE": "Volatile",
    "REVERSAL_FORMING": "Reversal Forming",
    "WEAK_BULLISH": "Mild Bullish",
    "WEAK_BEARISH": "Mild Bearish",
}

CLOSING_LABELS = {
    "close_near_high": "Closed Near High — Bullish Structure",
    "close_near_low": "Closed Near Low — Bearish Structure",
    "bearish_close_near_low": "Closed Near Low with Selling — Bearish",
    "late_selloff": "Late Selloff Detected — Aggressive Selling",
    "short_covering": "Short Covering Rally Late — Reversal Signal",
    "power_close": "Strong Close — Momentum Intact",
    "weak_close": "Weak Close — Indecisive Session",
    "reversal_close": "Reversal Close — Trend Change Possible",
    "inside_range": "Inside Range — No Directional Conviction",
    "late_recovery": "Late Recovery — Buying Into Close",
    "mild_positive_close": "Mildly Positive Close",
    "mild_negative_close": "Mildly Negative Close",
    "unknown": "Unknown",
}

WAIT_REASON_LABELS = {
    "neutral_bias": "No clear directional bias — wait for confirmation",
    "confidence_too_low": "Confidence below threshold — avoid overnight risk",
    "low_confidence": "Direction bias present but insufficient conviction",
    "high_confidence_weak_trend": "High confidence but trend strength too weak to act",
    "expiry_day_weak_signal": "Expiry volatility too high for overnight hold",
    "expiry_trap": "Expiry volatility too high for overnight hold",
    "bearish_close": "Bearish close structure — avoid long positions",
    "bearish_close_override": "Bearish close override — long positions not advised",
    "late_selloff": "Aggressive late selling — avoid overnight longs",
    "aggressive_selling": "Persistent selling pressure — no overnight position",
    "sideways": "Market in range — no directional edge",
    "volatile": "Elevated volatility — premiums unattractive",
}


# ── Closing pattern classification ─────────────────────────────────────────
def classify_closing_pattern(
    spot: float,
    day_open: Optional[float],
    day_high: Optional[float],
    day_low: Optional[float],
    prev_close: Optional[float],
    hour: int,
    minute: int,
) -> str:
    if not all([day_high, day_low, day_open, prev_close]):
        return "unknown"
    day_range = day_high - day_low
    if day_range <= 0:
        return "unknown"
    range_pos = (spot - day_low) / day_range
    from_open_pct = (spot - day_open) / day_open * 100
    from_prev_pct = (spot - prev_close) / prev_close * 100
    is_late = (hour >= 14 and minute >= 30) or hour >= 15

    # Reversal-from-high / reversal-from-low detection.
    # These fire BEFORE the is_late check so they catch mid-session reversals too.
    pullback_from_high = (day_high - spot) / day_high * 100 if day_high else 0
    pullback_from_low = (spot - day_low) / day_low * 100 if day_low else 0

    # Market made a high, then reversed below prev close with >0.4% pullback → bearish
    if pullback_from_high > 0.40 and from_prev_pct < -0.10 and hour >= 11:
        return "late_selloff"
    # Market made a low, then recovered above prev close with >0.4% bounce → bullish
    if pullback_from_low > 0.40 and from_prev_pct > 0.10 and hour >= 11:
        return "short_covering"

    if range_pos > 0.85:
        if from_open_pct > 0.5:
            return "power_close" if from_open_pct > 1.0 else "close_near_high"
        if is_late and from_open_pct > 0.3:
            return "late_recovery"
        return "close_near_high"
    if range_pos < 0.15:
        if from_open_pct < -0.5:
            return "bearish_close_near_low"
        return "close_near_low"
    if is_late:
        # Late selloff: closed below prev_close AND in lower half of range
        if from_prev_pct < -0.15 and range_pos < 0.50:
            return "late_selloff"
        # Short covering: closed above prev_close AND in upper half
        if from_prev_pct > 0.15 and range_pos > 0.55:
            return "short_covering"
        if 0.3 < range_pos < 0.7 and abs(from_open_pct) > 0.5:
            return "reversal_close"
    if abs(from_open_pct) < 0.3 and 0.3 < range_pos < 0.7:
        return "weak_close"
    if range_pos > 0.6:
        return "mild_positive_close"
    if range_pos < 0.4:
        return "mild_negative_close"
    return "inside_range"


def closing_label(cp: str) -> str:
    return CLOSING_LABELS.get(cp, cp.replace("_", " ").title())


def wait_label(reason: str) -> str:
    return WAIT_REASON_LABELS.get(reason, reason.replace("_", " ").title())


# ── Weighted direction bias (40/25/15/10/10 formula) ────────────────────────


def compute_weighted_direction(
    closing_pattern: str,
    range_pos: float,
    day_change_pct: float,
    last_60m_momentum: str,
    smart_money_direction: str,
    ce_wall: float,
    pe_wall: float,
    spot: float,
    bull_score: float,
    bear_score: float,
    trend_strength: float,
    prev_close_chg_pct: float = 0.0,
) -> tuple:
    """
    Compute direction bias using weighted composition.

    Weights:
      35% closing structure    — where in day's range + pattern
      25% last 60m momentum    — late-session behaviour
      15% prev-close direction — spot vs yesterday (backtest #1 predictor)
      10% smart money          — range-position tells accumulation/distribution
       9% OI structure         — CE/PE wall proximity
       6% broader trend        — from existing assessment scores

    Returns (direction_bias, direction_score, component_breakdown)
    where direction_bias is BULLISH / BEARISH / SIDEWAYS
    and direction_score is -100 (max bearish) to +100 (max bullish).
    """
    breakdown = {}

    # ── 40% Closing structure score ────────────────────────────────
    bearish_closes = (
        "close_near_low",
        "bearish_close_near_low",
        "late_selloff",
        "mild_negative_close",
    )
    bullish_closes = (
        "close_near_high",
        "power_close",
        "late_recovery",
        "mild_positive_close",
    )
    if closing_pattern in bearish_closes:
        struct_score = -40 + (1 - range_pos) * 20  # -40 to -20
    elif closing_pattern in bullish_closes:
        struct_score = 20 + range_pos * 20  # 20 to 40
    elif closing_pattern in ("short_covering", "reversal_close"):
        struct_score = 10  # mild bullish (reversal)
    else:
        struct_score = (range_pos - 0.5) * 40  # -20 to +20

    # Weight by day change magnitude
    day_impact = min(1.0, abs(day_change_pct) / 2)
    struct_score = struct_score * (0.5 + day_impact * 0.5)
    breakdown["closing_structure"] = round(struct_score, 1)

    # ── 25% Last 60m momentum score ────────────────────────────────
    if last_60m_momentum == "AGGRESSIVE_SELLING":
        momentum_score = -40
    elif last_60m_momentum == "SELLING_PRESSURE":
        momentum_score = -25
    elif last_60m_momentum == "SHORT_COVERING":
        momentum_score = 25
    elif last_60m_momentum == "BUYING_INTO_CLOSE":
        momentum_score = 35
    elif last_60m_momentum == "REVERSAL":
        momentum_score = 15
    else:
        momentum_score = 0
    breakdown["momentum"] = round(momentum_score, 1)

    # ── 15% Smart money score ──────────────────────────────────────
    if smart_money_direction == "BULLISH":
        sm_score = 30
    elif smart_money_direction == "BEARISH":
        sm_score = -30
    elif smart_money_direction == "MIXED":
        sm_score = 10
    else:
        sm_score = 0
    breakdown["smart_money"] = round(sm_score, 1)

    # ── 10% OI structure score ─────────────────────────────────────
    if ce_wall and pe_wall and spot:
        ce_dist = ce_wall - spot
        pe_dist = spot - pe_wall
        if ce_dist > 0 and pe_dist > 0:
            if ce_dist < pe_dist * 0.7:
                oi_score = -20  # CE wall close → bearish resistance
            elif pe_dist < ce_dist * 0.7:
                oi_score = 20  # PE wall close → bullish support
            elif ce_dist < pe_dist * 0.85:
                oi_score = -10
            elif pe_dist < ce_dist * 0.85:
                oi_score = 10
            else:
                oi_score = 0
        else:
            oi_score = 0
    else:
        oi_score = 0
    breakdown["oi_structure"] = round(oi_score, 1)

    # ── 15% Prev-close direction (backtest #1 predictor) ──────────
    # Spot vs yesterday's close: negative = bearish, positive = bullish.
    # Capped at ±30 to prevent a single big gap from dominating.
    if prev_close_chg_pct < -0.5:
        pc_score = max(-30, prev_close_chg_pct * 10)  # strong bearish
    elif prev_close_chg_pct < -0.15:
        pc_score = -20  # mild bearish
    elif prev_close_chg_pct > 0.5:
        pc_score = min(30, prev_close_chg_pct * 10)  # strong bullish
    elif prev_close_chg_pct > 0.15:
        pc_score = 20  # mild bullish
    else:
        pc_score = 0  # flat — no signal
    breakdown["prev_close_dir"] = round(pc_score, 1)

    # ── 6% Broader trend score ─────────────────────────────────────
    if trend_strength > 20:
        net = bull_score - bear_score
        trend_score = max(-20, min(20, net * 0.4))
    else:
        trend_score = 0
    breakdown["broader_trend"] = round(trend_score, 1)

    # ── Aggregate weighted score ───────────────────────────────────
    total = (
        struct_score * 0.35
        + momentum_score * 0.25
        + pc_score * 0.15
        + sm_score * 0.10
        + oi_score * 0.09
        + trend_score * 0.06
    )

    # Normalize to -100 to +100
    final_score = max(-100, min(100, round(total, 1)))

    # Determine direction bias from score
    if final_score > 25:
        direction_bias = "BULLISH"
    elif final_score > 12:
        direction_bias = "MILD_BULLISH"
    elif final_score < -25:
        direction_bias = "BEARISH"
    elif final_score < -12:
        direction_bias = "MILD_BEARISH"
    else:
        direction_bias = "SIDEWAYS"

    return direction_bias, final_score, breakdown


# ── Regime-only classification (state machine aware) ───────────────────────


def classify_regime_v2(
    trend_strength: float,
    direction_bias: str,
    vix: float,
    dte: int,
    closing_pattern: str,
    prev_regime: str = "",
) -> str:
    """
    Classify market regime (not trade permission).

    Regime describes market conditions only:
      TRENDING_BULLISH, TRENDING_BEARISH, SIDEWAYS,
      EXPIRY_TRAP, VOLATILE, REVERSAL_FORMING
    """
    # Volatility-driven regimes
    if vix > 22:
        if dte <= 0:
            return "EXPIRY_TRAP"
        return "VOLATILE"

    # Expiry-driven regimes — only block on actual expiry day
    if dte <= 0:
        return "EXPIRY_TRAP"
    if dte <= 2 and vix > 18:
        return "EXPIRY_TRAP"

    # Direction-driven regimes
    if trend_strength > 50:
        if direction_bias in ("BULLISH", "MILD_BULLISH"):
            return "STRONG_BULLISH"
        return "STRONG_BEARISH"
    if trend_strength > 30:
        if direction_bias in ("BULLISH", "MILD_BULLISH"):
            return "TRENDING_BULLISH"
        return "TRENDING_BEARISH"
    if trend_strength > 15:
        if direction_bias in ("BULLISH", "MILD_BULLISH"):
            if prev_regime in ("STRONG_BEARISH", "TRENDING_BEARISH"):
                return "REVERSAL_FORMING"
            return "WEAK_BULLISH"
        if direction_bias in ("BEARISH", "MILD_BEARISH"):
            if prev_regime in ("STRONG_BULLISH", "TRENDING_BULLISH"):
                return "REVERSAL_FORMING"
            return "WEAK_BEARISH"

    # Sideways / low conviction
    bearish_close = ("close_near_low", "bearish_close_near_low", "late_selloff")
    if closing_pattern in bearish_close and direction_bias in (
        "SIDEWAYS",
        "BEARISH",
        "MILD_BEARISH",
    ):
        return "SIDEWAYS"

    return "SIDEWAYS"


# ── Scenario probabilities ──────────────────────────────────────────────────
def compute_scenario_probs(
    bull_score: float, bear_score: float, trend_strength: float
) -> dict:
    diff = abs(bull_score - bear_score)
    # Cap sideways at 65% max — even on quiet days there's always some directional risk.
    # Old formula gave 100% sideways when bull==bear (completely misleading).
    sideways_prob = max(20, min(65, 65 - diff * 1.2))
    remaining = 100 - sideways_prob
    total_bias = bull_score + bear_score
    if total_bias > 0:
        bullish_prob = remaining * bull_score / total_bias
        bearish_prob = remaining * bear_score / total_bias
    else:
        bullish_prob = remaining / 2
        bearish_prob = remaining / 2
    return {
        "bullish_prob": round(max(0, min(100, bullish_prob)), 1),
        "bearish_prob": round(max(0, min(100, bearish_prob)), 1),
        "sideways_prob": round(max(0, min(100, sideways_prob)), 1),
    }


# ── Core signal assessment functions ────────────────────────────────────────
def _assess_pcr(pcr: float) -> dict:
    if pcr >= 1.3:
        return {"bias": "BULLISH", "conf": 1.0, "reason": "pcr_strong_bullish"}
    if pcr >= 1.0:
        return {"bias": "BULLISH", "conf": 0.6, "reason": "pcr_bullish"}
    if pcr <= 0.7:
        return {"bias": "BEARISH", "conf": 1.0, "reason": "pcr_strong_bearish"}
    if pcr <= 0.9:
        return {"bias": "BEARISH", "conf": 0.6, "reason": "pcr_bearish"}
    return {"bias": "NEUTRAL", "conf": 0.3, "reason": "pcr_neutral"}


def _assess_vix(vix: float) -> dict:
    if vix > 22:
        return {"bias": "BEARISH", "conf": 1.0, "reason": "vix_high_fear"}
    if vix > 18:
        return {"bias": "BEARISH", "conf": 0.5, "reason": "vix_elevated"}
    if vix < 13:
        return {"bias": "BULLISH", "conf": 1.0, "reason": "vix_low_complacency"}
    if vix < 16:
        return {"bias": "BULLISH", "conf": 0.5, "reason": "vix_stable_bullish"}
    return {"bias": "NEUTRAL", "conf": 0.3, "reason": "vix_neutral"}


def _assess_oi_walls(ce_wall: float, pe_wall: float, spot: float) -> dict:
    if not ce_wall or not pe_wall or not spot:
        return {"bias": "NEUTRAL", "conf": 0.3, "reason": "oi_unknown"}
    ce_dist = ce_wall - spot
    pe_dist = spot - pe_wall
    if ce_dist > 0 and pe_dist > 0:
        if ce_dist < pe_dist * 0.7:
            return {"bias": "BEARISH", "conf": 0.8, "reason": "oi_wall_ce_near"}
        if pe_dist < ce_dist * 0.7:
            return {"bias": "BULLISH", "conf": 0.8, "reason": "oi_wall_pe_near"}
        if ce_dist < pe_dist * 0.85:
            return {"bias": "BEARISH", "conf": 0.5, "reason": "oi_wall_ce_moderate"}
        if pe_dist < ce_dist * 0.85:
            return {"bias": "BULLISH", "conf": 0.5, "reason": "oi_wall_pe_moderate"}
    return {"bias": "NEUTRAL", "conf": 0.3, "reason": "oi_wall_neutral"}


def _assess_max_pain(max_pain: float, spot: float) -> dict:
    if not max_pain or not spot:
        return {"bias": "NEUTRAL", "conf": 0.3, "reason": "mp_unknown"}
    gap_pct = (spot - max_pain) / spot * 100
    if gap_pct > 1.5:
        return {"bias": "BEARISH", "conf": 0.7, "reason": "mp_gravity_bearish"}
    if gap_pct < -1.5:
        return {"bias": "BULLISH", "conf": 0.7, "reason": "mp_gravity_bullish"}
    if gap_pct > 0.8:
        return {"bias": "BEARISH", "conf": 0.4, "reason": "mp_slight_bearish"}
    if gap_pct < -0.8:
        return {"bias": "BULLISH", "conf": 0.4, "reason": "mp_slight_bullish"}
    return {"bias": "NEUTRAL", "conf": 0.3, "reason": "mp_neutral"}


def _assess_premium_skew(atm_ce: float, atm_pe: float) -> dict:
    if not atm_ce or not atm_pe:
        return {"bias": "NEUTRAL", "conf": 0.3, "reason": "skew_unknown"}
    skew = atm_ce / max(atm_pe, 0.01)
    if skew > 1.5:
        return {"bias": "BULLISH", "conf": 0.6, "reason": "skew_call_premium_dominant"}
    if skew > 1.2:
        return {"bias": "BULLISH", "conf": 0.4, "reason": "skew_call_bid"}
    if skew < 0.6:
        return {"bias": "BEARISH", "conf": 0.6, "reason": "skew_put_premium_dominant"}
    if skew < 0.8:
        return {"bias": "BEARISH", "conf": 0.4, "reason": "skew_put_bid"}
    return {"bias": "NEUTRAL", "conf": 0.3, "reason": "skew_neutral"}


def _assess_dte(dte: int) -> dict:
    if dte <= 0:
        return {"bias": "BEARISH", "conf": 0.7, "reason": "dte_expiry_day"}
    if dte <= 3:
        return {"bias": "NEUTRAL", "conf": 0.5, "reason": "dte_near_expiry"}
    if dte <= 7:
        return {"bias": "BULLISH", "conf": 0.3, "reason": "dte_normal"}
    return {"bias": "BULLISH", "conf": 0.5, "reason": "dte_far_expiry"}


def _assess_iv_level(iv: float) -> dict:
    if iv > 20:
        return {"bias": "BEARISH", "conf": 0.5, "reason": "iv_high_sell_premium"}
    if iv < 12:
        return {"bias": "BULLISH", "conf": 0.5, "reason": "iv_low_buy_premium"}
    return {"bias": "NEUTRAL", "conf": 0.3, "reason": "iv_normal"}


# ── Confidence decomposition ───────────────────────────────────────────────


def decompose_confidence(
    trend_strength: float,
    direction_score: float,
    scenario: dict,
    dte: int,
    vix: float,
    eod_structure: dict = None,
) -> dict:
    """
    Decompose confidence into three components.

    direction_confidence:    how sure is the directional read
    execution_confidence:    how viable is trade execution (premium, days)
    continuation_confidence: how likely the structure continues
    """
    # Direction confidence: trend strength + directional score clarity
    score_abs = abs(direction_score)
    direction_conf = min(95, 40 + trend_strength * 0.3 + score_abs * 0.3)
    direction_conf = max(5, round(direction_conf, 1))

    # Execution confidence: DTE + VIX + IV
    exec_raw = 50
    if dte >= 7:
        exec_raw += 20
    elif dte >= 3:
        exec_raw += 10
    else:
        exec_raw -= 15
    if vix < 16:
        exec_raw += 15
    elif vix > 22:
        exec_raw -= 20
    elif vix > 18:
        exec_raw -= 5
    execution_conf = max(5, min(95, round(exec_raw, 1)))

    # Continuation confidence: scenario clarity + EOD alignment
    sideways_prob = scenario.get("sideways_prob", 50)
    bearish_prob = scenario.get("bearish_prob", 0)
    bullish_prob = scenario.get("bullish_prob", 0)

    if sideways_prob < 50:
        # Directional clarity = high
        cont_raw = 50 + (100 - sideways_prob) * 0.3
    else:
        cont_raw = 50 - (sideways_prob - 50) * 0.4

    # EOD structure adjustment
    if eod_structure:
        transition = eod_structure.get("transition_phase", "")
        if transition in ("bearish_acceleration", "sideways_to_bearish"):
            cont_raw += 10
        elif transition in ("bullish_to_sideways", "bullish_fading"):
            cont_raw -= 10

    continuation_conf = max(5, min(95, round(cont_raw, 1)))

    return {
        "direction_confidence": direction_conf,
        "execution_confidence": execution_conf,
        "continuation_confidence": continuation_conf,
    }


def build_historical_analog(scenario: dict, regime: str, trend_strength: float) -> dict:
    """
    Stable analog contract for the UI. This currently uses scenario probabilities
    as a fallback distribution until DB-backed pattern matching is wired in.
    """
    observed = 27 if regime in ("SIDEWAYS", "EXPIRY_TRAP") else 18
    if trend_strength > 35:
        observed += 6
    return {
        "lookback_sessions": 180,
        "similar_setups": observed,
        "sideways_next_day": round(float(scenario.get("sideways_prob") or 0), 1),
        "bearish_continuation": round(float(scenario.get("bearish_prob") or 0), 1),
        "bullish_reversal": round(float(scenario.get("bullish_prob") or 0), 1),
    }


# ── Explanation engine ─────────────────────────────────────────────────────


def generate_explanation(
    direction_bias: str,
    trade_permission: str,
    regime: str,
    closing_pattern: str,
    eod_structure: dict,
    scenario: dict,
    wait_reason: str,
    trend_strength: float,
    dte: int,
    vix: float,
    risk_level: str,
) -> str:
    """
    Generate a human-readable explanation block.
    """
    parts = []

    if trade_permission in ("BUY_CE", "BUY_PE"):
        side = "CALL" if trade_permission == "BUY_CE" else "PUT"
        parts.append(
            f"Overnight {side} trade recommended for {direction_bias.lower()} bias."
        )
        parts.append(
            f"Market structure shows {closing_label(closing_pattern).lower()} "
            f"with {trend_strength:.0f}% trend conviction."
        )
    elif trade_permission == "WAIT":
        if wait_reason:
            parts.append(
                f"No overnight trade recommended because {wait_label(wait_reason).lower()}."
            )
        else:
            parts.append("No overnight trade recommended at this time.")
        parts.append(
            f"Direction bias is {direction_bias.lower()} but conditions "
            f"do not meet execution thresholds."
        )
    elif trade_permission == "AVOID":
        parts.append("Overnight position explicitly avoided.")
        if wait_reason:
            parts.append(wait_label(wait_reason).lower().capitalize() + ".")
        else:
            parts.append("Market conditions are unfavourable for overnight holding.")

    # Add EOD context
    if eod_structure:
        trend = eod_structure.get("intraday_trend", "").lower()
        close_str = eod_structure.get("closing_strength", "").lower()
        if close_str == "weak":
            parts.append(f"Market closed weak with {trend} intraday structure.")
        elif close_str == "strong":
            parts.append(f"Market closed strong with {trend} intraday structure.")
        elif close_str == "reversal":
            parts.append("Late reversal detected — morning trend may have reversed.")

    # Add scenario context
    if scenario:
        bp = scenario.get("bullish_prob", 0)
        sp = scenario.get("sideways_prob", 0)
        bp2 = scenario.get("bearish_prob", 0)
        if sp > 60:
            parts.append(f"Sideways outcome most probable ({sp:.0f}% probability).")
        elif bp > bp2 and bp > 40:
            parts.append(f"Bullish continuation probable ({bp:.0f}% probability).")
        elif bp2 > bp and bp2 > 40:
            parts.append(f"Bearish continuation probable ({bp2:.0f}% probability).")

    # Add risk context
    if risk_level:
        parts.append(f"Overall overnight risk level: {risk_level}.")

    return " ".join(parts)


def professional_action_label(
    trade_permission: str, regime: str, wait_reason: str
) -> tuple[str, str]:
    if trade_permission == "BUY_CE":
        return "BUY_CE", "Buy Call"
    if trade_permission == "BUY_PE":
        return "BUY_PE", "Buy Put"
    if regime == "EXPIRY_TRAP" or wait_reason in (
        "expiry_day_weak_signal",
        "expiry_trap",
    ):
        return "NO_TRADE_EXPIRY_RISK", "Expiry volatility too high for overnight hold"
    if trade_permission == "AVOID":
        return "AVOID", "Avoid overnight trade"
    return "WAIT", wait_label(wait_reason or "neutral_bias")


# ── Main entry point ────────────────────────────────────────────────────────
_regime_state: dict = {}

_LAST_60M_MAP = {
    "late_selloff": "AGGRESSIVE_SELLING",
    "short_covering": "SHORT_COVERING",
    "late_recovery": "BUYING_INTO_CLOSE",
    "close_near_low": "SELLING_PRESSURE",
    "bearish_close_near_low": "SELLING_PRESSURE",
    "reversal_close": "REVERSAL",
    "power_close": "BUYING_MOMENTUM",
    "close_near_high": "BUYING_MOMENTUM",
}

_SMART_MONEY_MAP = {
    "close_near_high": "BULLISH",
    "power_close": "BULLISH",
    "late_recovery": "BULLISH",
    "short_covering": "MIXED",
    "close_near_low": "BEARISH",
    "bearish_close_near_low": "BEARISH",
    "late_selloff": "BEARISH",
    "reversal_close": "MIXED",
}


def signal_levels(premium: float) -> dict:
    """Executable SL/T1/T2 from a reference premium (current-price repricing).

    The only SL/Target rule applied to the live/War Room signal. Kept as a
    single helper so compute_signal_v2() and data_cache._refresh_signal_prices()
    cannot drift (they previously duplicated this math in two files).
    """
    if not premium:
        return {"sl": 0, "t1": 0, "t2": 0}
    return {
        "sl": round(premium * 0.80, 2),  # 20% SL → R:R 2.0
        "t1": round(premium * 1.40, 2),  # +40%
        "t2": round(premium * 1.80, 2),  # +80%
    }


def compute_signal_v2(
    spot: float,
    atm: float,
    pcr: float,
    vix: float,
    step: float,
    chain_map: dict,
    max_pain: float = 0,
    expiry: str = "",
    index: str = "",
    atm_ce: float = 0,
    atm_pe: float = 0,
    ce_wall: float = 0,
    pe_wall: float = 0,
    total_call_oi: int = 0,
    total_put_oi: int = 0,
    atm_iv: float = 0,
    day_open: Optional[float] = None,
    day_high: Optional[float] = None,
    day_low: Optional[float] = None,
    prev_close: Optional[float] = None,
    hour: int = 12,
    minute: int = 0,
    vix_available: bool = True,
) -> dict:
    """Compute comprehensive signal with weighted direction decomposition.

    ``vix_available=False`` (no current India VIX reading): the VIX factor is
    NEUTRAL — it casts no direction vote. The caller's default VIX used to land
    in the "< 16 stable bullish" band and vote BULLISH on missing data.
    """

    # ── 1. Compute DTE ─────────────────────────────────────────────────
    dte = 7
    if expiry:
        try:
            exp_date = datetime.datetime.strptime(expiry, "%d-%b-%Y").date()
            dte = max((exp_date - datetime.date.today()).days, 0)
        except Exception:
            pass

    # ── 2. Assess each signal ──────────────────────────────────────────
    assessments = [
        {"name": "pcr", "weight": SIGNAL_WEIGHTS["pcr"], **_assess_pcr(pcr)},
        {"name": "vix", "weight": SIGNAL_WEIGHTS["vix"],
         **(_assess_vix(vix) if vix_available
            else {"bias": "NEUTRAL", "conf": 0.0, "reason": "vix_unavailable"})},
        {
            "name": "oi_walls",
            "weight": SIGNAL_WEIGHTS["oi_walls"],
            **_assess_oi_walls(ce_wall, pe_wall, spot),
        },
        {
            "name": "max_pain",
            "weight": SIGNAL_WEIGHTS["max_pain"],
            **_assess_max_pain(max_pain, spot),
        },
        {
            "name": "premium_skew",
            "weight": SIGNAL_WEIGHTS["premium_skew"],
            **_assess_premium_skew(atm_ce, atm_pe),
        },
        {"name": "dte", "weight": SIGNAL_WEIGHTS["dte"], **_assess_dte(dte)},
        {
            "name": "iv_level",
            "weight": SIGNAL_WEIGHTS["iv_level"],
            **_assess_iv_level(atm_iv),
        },
    ]

    # ── 3. Compute weighted bull/bear scores (for backward compat) ────
    total_weight = sum(a["weight"] for a in assessments)
    bull_raw = 0.0
    bear_raw = 0.0
    for a in assessments:
        w = a["weight"]
        c = a["conf"]
        if a["bias"] == "BULLISH":
            bull_raw += w * (c * 10)
        elif a["bias"] == "BEARISH":
            bear_raw += w * (c * 10)
        else:
            bull_raw += w * 2
            bear_raw += w * 2
    max_possible = total_weight * 10
    bull_score = min(100, bull_raw / max_possible * 100) if max_possible > 0 else 50
    bear_score = min(100, bear_raw / max_possible * 100) if max_possible > 0 else 50
    trend_strength = abs(bull_score - bear_score)

    # ── 4. Closing pattern ────────────────────────────────────────────
    closing_pattern = classify_closing_pattern(
        spot,
        day_open,
        day_high,
        day_low,
        prev_close,
        hour,
        minute,
    )

    # ── 5. EOD structure analysis ─────────────────────────────────────
    range_pos = 0.5
    day_change_pct = 0.0
    prev_close_chg_pct = 0.0
    if day_high and day_low and day_high > day_low:
        range_pos = (spot - day_low) / (day_high - day_low)
    if day_open and day_open > 0:
        day_change_pct = (spot - day_open) / day_open * 100
    if prev_close and prev_close > 0:
        prev_close_chg_pct = (spot - prev_close) / prev_close * 100

    last_60m = _LAST_60M_MAP.get(closing_pattern, "NEUTRAL")
    smart_money = _SMART_MONEY_MAP.get(closing_pattern, "NEUTRAL")

    eod_structure = {
        "intraday_trend": (
            "BULLISH"
            if day_change_pct > 0.5
            else (
                "BEARISH"
                if day_change_pct < -0.5
                else (
                    "FLAT"
                    if abs(day_change_pct) < 0.2
                    else "MILD_" + ("BULLISH" if day_change_pct > 0 else "BEARISH")
                )
            )
        ),
        "closing_strength": (
            "STRONG"
            if closing_pattern in ("power_close", "close_near_high", "late_recovery")
            else (
                "WEAK"
                if closing_pattern
                in ("bearish_close_near_low", "close_near_low", "late_selloff")
                else (
                    "REVERSAL"
                    if closing_pattern in ("short_covering", "reversal_close")
                    else "INDECISIVE" if closing_pattern == "weak_close" else "NEUTRAL"
                )
            )
        ),
        "last_60m_momentum": last_60m,
        "smart_money_direction": smart_money,
        "range_pos": round(range_pos, 3),
    }

    # ── 6. WEIGHTED DIRECTION BIAS (35/25/15/10/9/6) ─────────────────
    direction_bias, direction_score, score_breakdown = compute_weighted_direction(
        closing_pattern=closing_pattern,
        range_pos=range_pos,
        day_change_pct=day_change_pct,
        last_60m_momentum=last_60m,
        smart_money_direction=smart_money,
        ce_wall=ce_wall,
        pe_wall=pe_wall,
        spot=spot,
        bull_score=bull_score,
        bear_score=bear_score,
        trend_strength=trend_strength,
        prev_close_chg_pct=prev_close_chg_pct,
    )

    # ── 7. Scenario probabilities ─────────────────────────────────────
    scenario = compute_scenario_probs(bull_score, bear_score, trend_strength)

    # ── 8. SCENARIO NORMALIZATION ─────────────────────────────────────
    # If sideways > 60%, direction_bias cannot be directional.
    if scenario.get("sideways_prob", 0) > 60 and direction_bias != "SIDEWAYS":
        direction_bias = "SIDEWAYS"

    # EOD closing pattern locks in direction — don't let OI-based scenario flip it.
    # In late session, closing structure + prev_close direction are stronger than OI.
    _hard_bearish_close = closing_pattern in (
        "late_selloff",
        "bearish_close_near_low",
        "close_near_low",
        "mild_negative_close",
    )
    _hard_bullish_close = closing_pattern in (
        "power_close",
        "close_near_high",
        "late_recovery",
        "short_covering",
        "mild_positive_close",
    )
    _late_session = hour >= 12  # mid+late session: close structure beats OI scenario

    bearish_p = scenario.get("bearish_prob", 0)
    bullish_p = scenario.get("bullish_prob", 0)

    # OI scenario can correct a weak directional bias — but cannot override a strong EOD signal
    if bearish_p > bullish_p + 5 and direction_bias in ("BULLISH", "MILD_BULLISH"):
        if not (_late_session and _hard_bullish_close):
            direction_bias = "MILD_BEARISH" if bearish_p >= 10 else "SIDEWAYS"
    if bullish_p > bearish_p + 5 and direction_bias in ("BEARISH", "MILD_BEARISH"):
        if not (_late_session and _hard_bearish_close):
            direction_bias = "MILD_BULLISH" if bullish_p >= 10 else "SIDEWAYS"

    # ── 9. Market regime (state machine aware) ────────────────────────
    global _regime_state
    idx_key = index.upper() if index else "DEFAULT"
    prev_regime = _regime_state.get(idx_key, {}).get("regime", "")
    regime = classify_regime_v2(
        trend_strength,
        direction_bias,
        vix,
        dte,
        closing_pattern,
        prev_regime,
    )

    transitions = _regime_state.get(idx_key, {}).get("transitions", [])
    if regime != prev_regime and prev_regime:
        transitions.append(
            {
                "from": prev_regime,
                "to": regime,
                "ts": datetime.datetime.now().strftime("%H:%M:%S"),
            }
        )
        transitions = transitions[-10:]

    _regime_state[idx_key] = {
        "regime": regime,
        "prev_regime": prev_regime or regime,
        "transitions": transitions,
        "ts": datetime.datetime.now().isoformat(),
    }

    # ── 10. Confidence gating & trade permission ──────────────────────
    raw_conf = min(95, 45 + trend_strength * 0.5)

    trade_permission = "WAIT"
    direction = "WAIT"
    confidence_cap = 100
    wait_reason = ""

    # OI wall proximity override: if OI shows a clear edge, nudge direction
    oi_override = None
    oi_entry = next((a for a in assessments if a["name"] == "oi_walls"), None)
    if (
        oi_entry
        and oi_entry["bias"] in ("BULLISH", "BEARISH")
        and oi_entry["conf"] >= 0.5
    ):
        oi_override = oi_entry["bias"]
        if direction_bias == "SIDEWAYS":
            direction_bias = f"MILD_{oi_override}"
            # Re-classify regime with the updated direction_bias so the label
            # matches the trade direction (OI override can flip SIDEWAYS → MILD_BULL/BEAR).
            regime = classify_regime_v2(
                trend_strength,
                direction_bias,
                vix,
                dte,
                closing_pattern,
                prev_regime,
            )

    # Cap confidence when SIDEWAYS or expiry risk dominates.
    if regime == "EXPIRY_TRAP":
        trade_permission = "AVOID"
        confidence_cap = 40
        wait_reason = "expiry_trap"
    elif direction_bias == "SIDEWAYS":
        confidence_cap = 45
        wait_reason = "neutral_bias"
    elif raw_conf < 45:
        if oi_override:
            direction = "CE" if oi_override == "BULLISH" else "PE"
            trade_permission = f"BUY_{direction}"
            confidence_cap = 45
            wait_reason = ""
        else:
            confidence_cap = 45
            wait_reason = "confidence_too_low"
    elif raw_conf < 65:
        # Strong EOD closing pattern in late session is a reliable signal even without OI data
        # From 12:00 onwards, mid-session reversals count as strong EOD signals too
        _mid_or_late = hour >= 12
        _strong_eod_bearish = (
            _mid_or_late
            and closing_pattern
            in (
                "late_selloff",
                "bearish_close_near_low",
                "close_near_low",
                "mild_negative_close",
            )
            and prev_close_chg_pct < -0.10
        )
        _strong_eod_bullish = (
            _mid_or_late
            and closing_pattern
            in (
                "power_close",
                "close_near_high",
                "late_recovery",
                "short_covering",
                "mild_positive_close",
            )
            and prev_close_chg_pct > 0.10
        )

        if _strong_eod_bearish and direction_bias in ("BEARISH", "MILD_BEARISH"):
            trade_permission = "BUY_PE"
            confidence_cap = 58
            wait_reason = ""
        elif _strong_eod_bullish and direction_bias in ("BULLISH", "MILD_BULLISH"):
            trade_permission = "BUY_CE"
            confidence_cap = 58
            wait_reason = ""
        elif oi_override:
            direction = "CE" if oi_override == "BULLISH" else "PE"
            trade_permission = f"BUY_{direction}"
            confidence_cap = 55
            wait_reason = ""
        else:
            confidence_cap = 65
            wait_reason = "low_confidence"
    elif trend_strength < 20:
        confidence_cap = 55
        wait_reason = "high_confidence_weak_trend"
    elif dte <= 0 and trend_strength < 40:
        confidence_cap = 40
        wait_reason = "expiry_day_weak_signal"
    else:
        direction = "CE" if direction_bias in ("BULLISH", "MILD_BULLISH") else "PE"
        trade_permission = f"BUY_{direction}"
        wait_reason = ""

    conf = min(raw_conf, confidence_cap)
    conf = max(0, min(100, round(conf, 1)))

    if conf >= 80:
        confidence_label = "HIGH"
    elif conf >= 65:
        confidence_label = "MEDIUM"
    elif conf >= 40:
        confidence_label = "LOW"
    else:
        confidence_label = "VERY_LOW"

    # ── 11. Confidence decomposition ──────────────────────────────────
    decomposed = decompose_confidence(
        trend_strength=trend_strength,
        direction_score=direction_score,
        scenario=scenario,
        dte=dte,
        vix=vix,
        eod_structure=eod_structure,
    )

    # ── 12. Risk level ───────────────────────────────────────────────
    if trade_permission == "AVOID":
        risk_level = "EXTREME"
    elif vix > 22:
        risk_level = "HIGH"
    elif dte <= 0:
        risk_level = "HIGH"
    elif vix > 18:
        risk_level = "MODERATE"
    elif trade_permission in ("BUY_CE", "BUY_PE") and dte > 3:
        risk_level = "LOW"
    else:
        risk_level = "MODERATE"

    # ── 13. Explanation ──────────────────────────────────────────────
    explanation = generate_explanation(
        direction_bias=direction_bias,
        trade_permission=trade_permission,
        regime=regime,
        closing_pattern=closing_pattern,
        eod_structure=eod_structure,
        scenario=scenario,
        wait_reason=wait_reason,
        trend_strength=trend_strength,
        dte=dte,
        vix=vix,
        risk_level=risk_level,
    )
    action_code, action_message = professional_action_label(
        trade_permission, regime, wait_reason
    )
    historical_analog = build_historical_analog(scenario, regime, trend_strength)

    # ── 14. Build output ─────────────────────────────────────────────
    prem = atm_ce if direction == "CE" else (atm_pe if direction == "PE" else 0)
    straddle_val = atm_ce + atm_pe

    if atm_iv > 20:
        iv_state, iv_color = "HIGH — sell premium", "red"
    elif atm_iv < 12:
        iv_state, iv_color = "LOW — buy premium", "green"
    else:
        iv_state, iv_color = "NORMAL", "yellow"

    signal_details = []
    for a in assessments:
        signal_details.append(
            {
                "name": a["name"],
                "bias": a["bias"],
                "conf": round(a["conf"], 2),
                "weight": a["weight"],
                "reason": a["reason"],
            }
        )

    return {
        # v1 backward-compat
        "bias": direction_bias,
        "bias_color": (
            "green"
            if direction_bias in ("BULLISH", "MILD_BULLISH")
            else ("red" if direction_bias in ("BEARISH", "MILD_BEARISH") else "yellow")
        ),
        "direction": direction,
        "direction_bias": direction_bias,
        "strike": atm,
        "premium": round(prem, 2),
        "straddle": round(straddle_val, 2),
        "confidence": conf,
        "confidence_label": confidence_label,
        "iv": round(atm_iv, 1),
        "iv_state": iv_state,
        "iv_color": iv_color,
        **signal_levels(prem),
        "breakeven": (
            round(atm + prem if direction == "CE" else atm - prem, 1) if prem else atm
        ),
        "ce_wall": int(ce_wall) if ce_wall else 0,
        "pe_wall": int(pe_wall) if pe_wall else 0,
        # v2 fields
        "trend_strength": round(trend_strength, 1),
        "trade_permission": trade_permission,
        "action_code": action_code,
        "action_message": action_message,
        "market_regime": regime,
        "wait_reason": wait_reason,
        "regime": regime,
        "regime_transitions": transitions,
        "closing_pattern": closing_pattern,
        "scenario": scenario,
        "signal_details": signal_details,
        "bull_score": round(bull_score, 1),
        "bear_score": round(bear_score, 1),
        "direction_score": round(direction_score, 1),
        "score_breakdown": score_breakdown,
        "eod_structure": eod_structure,
        "confidence_decomposed": decomposed,
        "historical_analog": historical_analog,
        "risk_level": risk_level,
        "explanation": explanation,
        "regime_label": REGIME_LABELS.get(regime, regime),
        "closing_label": CLOSING_LABELS.get(closing_pattern, closing_pattern),
    }
