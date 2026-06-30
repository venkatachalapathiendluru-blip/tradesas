"""
Trading Narrative Engine — explains WHY the signal is what it is.

Turns structured signal data into clear, professional trader language.
Answers: Should I trade? Which side? Why? Why not?
"""

from __future__ import annotations
from marketdata.signal_engine import UnifiedSignal

# ── Regime labels ────────────────────────────────────────────────────
REGIME_LABELS = {
    "panic": "Panic — market in distress, no trades",
    "high_volatility": "High volatility — wide spreads, reduced position size",
    "elevated_volatility": "Elevated volatility — favor defined-risk strategies",
    "bullish": "Bullish momentum — trend followers active",
    "bearish": "Bearish momentum — sellers in control",
    "put_supported": "Put support active — downside protected",
    "call_dominated": "Call dominance — upside bias",
    "range_bound": "Range-bound — mean reversion likely",
    "neutral": "No clear directional bias",
}

# ── Component labels ─────────────────────────────────────────────────
COMPONENT_LABELS = {
    "pcr": "Put-Call Ratio",
    "vix": "Volatility Index",
    "oi_wall": "OI Wall Structure",
    "day_trend": "Day Momentum",
    "max_pain": "Max Pain Gravity",
}

BIAS_LABELS = {
    1: "Strongly Bullish",
    2: "Bullish",
    3: "Mildly Bullish",
    4: "Neutral",
    5: "Mildly Bearish",
    6: "Bearish",
    7: "Strongly Bearish",
}


def _bias_label(bias: float) -> str:
    if bias > 0.7:
        return "Strongly Bullish"
    if bias > 0.3:
        return "Bullish"
    if bias > 0:
        return "Mildly Bullish"
    if bias < -0.7:
        return "Strongly Bearish"
    if bias < -0.3:
        return "Bearish"
    if bias < 0:
        return "Mildly Bearish"
    return "Neutral"


def _direction_label(direction: str) -> str:
    return {
        "BULLISH": "Bullish",
        "BEARISH": "Bearish",
        "NEUTRAL": "Neutral",
    }.get(direction, direction)


def _conf_label(conf: int) -> str:
    if conf >= 80:
        return "High"
    if conf >= 65:
        return "Good"
    if conf >= 40:
        return "Moderate"
    return "Low"


# ── Public API ───────────────────────────────────────────────────────


def headline(signal: UnifiedSignal) -> str:
    """One-line headline: the first thing a trader sees."""
    if signal.blocked:
        return f"NO TRADE — {signal.quality_label}"
    if signal.trade_action == "WAIT":
        regime_desc = REGIME_LABELS.get(signal.market_regime, signal.market_regime)
        return f"WAIT — {regime_desc} | Confidence: {signal.confidence_score}%"
    action = "Buy Call" if signal.trade_action == "BUY_CE" else "Buy Put"
    rr = f"R:R {signal.rr_ratio:.1f}" if signal.rr_ratio > 0 else ""
    return f"{action} | {signal.quality_grade} | Confidence: {signal.confidence_score}% {rr}"


def summary(signal: UnifiedSignal) -> str:
    """2-3 sentence summary for the decision strip."""
    parts = []
    if signal.blocked:
        parts.append("No trade recommended.")
        if signal.blockers:
            parts.append(signal.blockers[0])
        return " ".join(parts)
    if signal.trade_action == "WAIT":
        parts.append("Conditions not met for entry.")
        regime_desc = REGIME_LABELS.get(signal.market_regime, signal.market_regime)
        parts.append(regime_desc)
        if signal.blockers:
            parts.append(signal.blockers[0])
        return " ".join(parts)
    action = "Call" if signal.trade_action == "BUY_CE" else "Put"
    parts.append(
        f"{signal.quality_grade}-grade {action} setup ({signal.confidence_score}% confidence)."
    )
    parts.append(
        f"Entry: {signal.entry_zone[0]:.0f}-{signal.entry_zone[1]:.0f} | SL: {signal.stop_loss:.0f}"
    )
    return " | ".join(parts)


def component_breakdown(signal: UnifiedSignal) -> list[dict]:
    """Detailed component-by-component analysis."""
    breakdown = []
    for name, comp in signal.component_scores.items():
        breakdown.append(
            {
                "name": COMPONENT_LABELS.get(name, name),
                "key": name,
                "bias_label": _bias_label(comp.bias),
                "bias": round(comp.bias, 2),
                "weight": comp.weight,
                "score": round(comp.score, 1),
                "contribution": f"{comp.score:+.1f} pts",
            }
        )
    return sorted(breakdown, key=lambda x: abs(x["score"]), reverse=True)


def regime_description(signal: UnifiedSignal) -> str:
    """Plain-language regime description."""
    return REGIME_LABELS.get(signal.market_regime, signal.market_regime)


def trading_guidance(signal: UnifiedSignal) -> str:
    """Action-specific guidance."""
    if signal.blocked:
        return "Do not enter any new positions. Focus on capital protection."
    if signal.trade_action == "WAIT":
        return "Stay on sidelines. Wait for clearer setup or trigger confirmation."
    action = "Call" if signal.trade_action == "BUY_CE" else "Put"
    if signal.quality_grade in ("A+", "A"):
        return f"High-conviction {action} trade. Consider full position size within entry zone."
    if signal.quality_grade == "B":
        return f"Tradable {action} opportunity. Use 50-75% of normal position size."
    return f"Marginal {action} bias. Use 25-50% position size and tight stops."


def risk_warnings(signal: UnifiedSignal) -> list[str]:
    """Specific risk warnings for this signal."""
    warnings = []
    if signal.market_regime in ("panic", "high_volatility"):
        warnings.append("Extreme volatility — options premiums are inflated")
    if signal.confidence_score < 40:
        warnings.append("Low signal conviction — wait for confirmation")
    if signal.blockers:
        warnings.extend(signal.blockers)
    if not signal.blocked and signal.trade_action != "WAIT":
        if signal.rr_ratio < 1.0:
            warnings.append(f"Risk-reward is below 1:1 ({signal.rr_ratio:.1f})")
    return warnings


def psychological_note(signal: UnifiedSignal) -> str:
    """Behavioral psychology guidance for the trader."""
    if signal.trade_action in ("AVOID", "WAIT"):
        return "FOMO is the most expensive emotion in trading. Skipping a low-confidence trade is a win for your capital."
    if signal.quality_grade in ("A+", "A"):
        return "High-quality setups are rare. Trust the process, execute the plan, let the R:R work."
    if signal.quality_grade == "B":
        return "Good setups still need discipline. Stick to the entry zone and never move your stop loss wider."
    return "Be extra cautious. Consider whether this trade meets your minimum criteria."


def full_report(signal: UnifiedSignal) -> str:
    """Complete narrative report."""
    lines = []
    lines.append("=" * 50)
    lines.append(f"  {headline(signal)}")
    lines.append("=" * 50)
    lines.append("")
    lines.append(f"Decision: {signal.trade_action}")
    lines.append(f"Direction: {_direction_label(signal.direction)}")
    lines.append(f"Confidence: {signal.confidence_score}% ({signal.confidence})")
    lines.append(f"Quality: {signal.quality_grade} — {signal.quality_label}")
    lines.append(f"Regime: {regime_description(signal)}")
    lines.append(f"Stability: {signal.stability}")
    lines.append("")
    if signal.trade_action not in ("AVOID", "WAIT") and signal.entry_zone:
        lines.append("TRADE PLAN")
        lines.append(
            f"  Entry Zone: {signal.entry_zone[0]:.0f} - {signal.entry_zone[1]:.0f}"
        )
        lines.append(f"  Stop Loss:  {signal.stop_loss:.0f}")
        if signal.targets:
            for i, t in enumerate(signal.targets, 1):
                lines.append(f"  Target {i}:   {t:.0f}")
        lines.append(f"  R:R Ratio:  {signal.rr_ratio:.2f}")
        lines.append("")
    lines.append("GUIDANCE")
    lines.append(f"  {trading_guidance(signal)}")
    lines.append(f"  {psychological_note(signal)}")
    lines.append("")
    if signal.blockers:
        lines.append("BLOCKERS")
        for b in signal.blockers:
            lines.append(f"  ⚠ {b}")
        lines.append("")
    if not signal.blocked and signal.trade_action != "WAIT":
        warnings = risk_warnings(signal)
        if warnings:
            lines.append("RISK WARNINGS")
            for w in warnings:
                lines.append(f"  ⚠ {w}")
            lines.append("")
    lines.append("COMPONENT BREAKDOWN")
    for c in component_breakdown(signal):
        lines.append(f"  {c['name']:20s} {c['bias_label']:18s} ({c['contribution']})")
    lines.append("")
    lines.append(f"AI Coach: {signal.ai_coach}")
    lines.append("=" * 50)
    return "\n".join(lines)
