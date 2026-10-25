"""
Master Signal Engine — single brain for TradeAssist.

Aggregates PCR · VIX · OI Walls · FII/DII · Momentum · Max Pain · Pivot
into one scored, quality-graded trade recommendation.

Call  compute_master_signal()  from views instead of _compute_trade_decision().
_compute_trade_decision() now wraps this for backward compatibility.
"""

from __future__ import annotations
import logging
import math
import datetime as dt
from typing import Optional

logger = logging.getLogger(__name__)

# ── Signal weight table ───────────────────────────────────────────
# Weights represent maximum contribution to net_score.
# IV Rank and OI Change share the vix/oi_wall buckets (half-weight only).
#
# Signal categories (used for score_breakdown and derivatives gate):
#   PRICE_ACTION:     mtf, day_trend, intraday_vel
#   DERIVATIVES:      pcr, oi_wall, max_pain, fii_flow
#   MARKET_STRUCTURE: vix, pivot, backtest, pattern
_W = {
    "pcr": 8,  # was 18 — new thresholds: ±8 max, neutral zone 0.95–1.05
    "vix": 6,  # was 15 — max VIX contribution now ±3 (half weight)
    "oi_wall": 15,  # OI Walls + OI Change; lower activation threshold now
    "fii_flow": 12,
    "day_trend": 12,  # Day momentum + Global Cue share this
    "max_pain": 10,
    "pivot": 4,  # Simple pivot (reduced — CPR is more precise)
    "cpr": 8,  # Central Pivot Range: TC/BC/width → trending vs range-bound
    "backtest": 5,
    "pattern": 5,
    "vp": 6,  # Volume Profile (market structure, not price action)
    "regime": 5,  # 1-Year historical context
    "tre": 9,  # Trade Readiness Engine — already combines MSE+IDE+VPIE consensus,
    # kept modest since #21-23 (smc/gex/trap below) independently cover
    # overlapping structure/order-flow ground.
}

# Category → signal key mapping (for score_breakdown)
_PRICE_ACTION_KEYS = {"mtf", "day_trend", "intraday_vel"}
_DERIVATIVES_KEYS = {"pcr", "oi_wall", "max_pain", "fii_flow"}
_MARKET_STRUCTURE_KEYS = {
    "vix",
    "pivot",
    "cpr",
    "backtest",
    "pattern",
    "vp",
    "regime",
    "us_markets",
    "macro_news",
    "smc",
    "gex",
    "trap",
    "tre",
    "storm",
    "overnight",
}


# ─────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────


def _quality_grade(conf_pct: int, vix: float, dte: int) -> tuple[str, str, str]:
    """(grade, label, color)"""
    adj = conf_pct
    # Graduated VIX penalty — dangerously high VIX is a hard downgrade
    if vix > 26:
        adj -= 30
    elif vix > 24:
        adj -= 20
    elif vix > 22:
        adj -= 10
    if dte == 0:
        adj -= 8
    elif dte <= 2:
        adj -= 4
    adj = max(0, min(100, adj))

    if adj >= 82:
        return "A+", "Institutional Setup", "var(--green)"
    if adj >= 68:
        return "A", "Strong Signal", "var(--green)"
    if adj >= 52:
        return "B", "Tradable Setup", "var(--blue)"
    if adj >= 38:
        return "C", "Risky Setup", "var(--gold)"
    return "D", "Avoid Today", "var(--red)"


def _dynamic_targets(
    direction: str,
    spot: float,
    atm: int,
    step: int,
    vix: float,
    dte: int,
    live_pct: float,
    index: str,
    atm_ce_ltp: float,
    atm_pe_ltp: float,
    conf_pct: int = 60,
) -> tuple[Optional[dict], Optional[dict]]:
    """
    DTE-first target sizing for intraday option buyers.

    The old VIX-based approach set T1 at 35-60% above LTP — unreachable on
    choppy days and punished by theta on near-expiry options.

    New approach: base T1 on DTE so targets are achievable within the session.
    For 5 DTE ATM options at ₹100, a 15% T1 requires only ~30pts NIFTY move.
    For 1 DTE, decay is fast so T1 must be even tighter (8-10%).

    R:R is maintained by tightening SL in proportion — approximately 1.5:1 at T1.
    """
    # SL — DTE-first: near-expiry has fast decay, tight SL protects capital
    if dte == 0:
        sl_mult = 0.90  # expiry day: 10% SL (grab and go)
    elif dte <= 2:
        sl_mult = 0.88  # 1-2 DTE: 12% SL
    elif dte <= 5:
        sl_mult = 0.85  # 3-5 DTE: 15% SL (weekly normal)
    elif vix > 22:
        sl_mult = 0.80  # high VIX: 20% SL (premium volatile)
    else:
        sl_mult = 0.82  # longer DTE: 18% SL

    # T1 base — tighter on near-expiry, wider when more time remains
    if dte == 0:
        t1_mult = 1.10  # 10% T1 — expiry day, grab quick
    elif dte <= 2:
        t1_mult = 1.13  # 13% T1 — 1-2 DTE
    elif dte <= 5:
        t1_mult = 1.18  # 18% T1 — normal weekly (most signals)
    elif abs(live_pct) > 1.2:
        t1_mult = 1.22  # trending day bonus
    else:
        t1_mult = 1.20  # longer DTE

    # VIX bonus: high-vol days allow bigger swings
    if vix > 22:
        t1_mult += 0.07
    elif vix > 18:
        t1_mult += 0.04

    # Confidence scaling — smaller range (was 40-100%, now 60-100%)
    # Keeps targets achievable even on strong signals
    if conf_pct >= 75:
        _t_scale = 1.00
    elif conf_pct >= 60:
        _t_scale = 0.90
    elif conf_pct >= 45:
        _t_scale = 0.80
    elif conf_pct >= 30:
        _t_scale = 0.70
    else:
        _t_scale = 0.60

    t1_mult = 1.0 + (t1_mult - 1.0) * _t_scale

    # T2 adds 80% of the T1 increment → R:R at T2 ≈ 3:1
    t2_mult = t1_mult + (t1_mult - 1.0) * 0.80

    def _build(side: str, ltp: float, strike: int) -> dict:
        ltp = max(ltp, 5.0)
        return {
            "side": side,
            "strike": strike,
            "entry_lo": round(ltp * 0.96, 1),  # ±4% entry zone (was ±6%)
            "entry_hi": round(ltp * 1.04, 1),
            "sl": round(ltp * sl_mult, 1),
            "t1": round(ltp * t1_mult, 1),
            "t2": round(ltp * t2_mult, 1),
        }

    if direction == "BULLISH":
        st = _build("CE", atm_ce_ltp, atm)
        lt_ltp = max(atm_ce_ltp * 0.60, 10)
        lt = _build("CE", lt_ltp, atm + step)
        lt["t1"] = round(lt["t1"] * 1.2, 1)
        lt["t2"] = round(lt["t2"] * 1.2, 1)
        return st, lt

    if direction == "BEARISH":
        st = _build("PE", atm_pe_ltp, atm)
        lt_ltp = max(atm_pe_ltp * 0.60, 10)
        lt = _build("PE", lt_ltp, atm - step)
        lt["t1"] = round(lt["t1"] * 1.2, 1)
        lt["t2"] = round(lt["t2"] * 1.2, 1)
        return st, lt

    return None, None


def compute_range_zones(
    spot: float,
    step: int,
    day_high: Optional[float],
    day_low: Optional[float],
    max_pain: float,
    ce_wall: int,
    pe_wall: int,
    atm_ce_ltp: float,
    atm_pe_ltp: float,
    vix: float,
    dte: int,
) -> Optional[dict]:
    """
    Bi-directional Range Oscillation detector.

    Strategy: market bounces between key S/R boundaries. Instead of riding
    only one side all day, generate:
      - PE signal when spot is near the UPPER boundary (resistance)
      - CE signal when spot is near the LOWER boundary (support)

    Boundaries are derived from OI walls (ce_wall = resistance, pe_wall = support)
    anchored by max_pain and the day's observed range.

    Returns a dict with:
      mode         - RANGE / TRENDING / WIDE_RANGE
      upper        - resistance level (PE zone starts here)
      lower        - support level (CE zone starts here)
      range_pts    - upper - lower
      range_pct    - range as % of spot
      position_pct - where spot is in the range (0=at lower, 100=at upper)
      zone         - PE_ZONE / CE_ZONE / NEUTRAL
      zone_signal  - 'PE' or 'CE' or None (what to trade right now)
      pe_entry / pe_sl / pe_t1  - levels for PE trade (at top)
      ce_entry / ce_sl / ce_t1  - levels for CE trade (at bottom)
      note         - explanation string
    """
    if not (spot and day_high and day_low and ce_wall and pe_wall):
        return None

    # ── Derive range boundaries from OI walls ─────────────────────
    # ce_wall (max call OI) = resistance ceiling
    # pe_wall (max put OI) = support floor
    # Use max_pain to anchor if walls are far out
    raw_upper = min(ce_wall, max_pain + 4 * step) if max_pain else ce_wall
    raw_lower = max(pe_wall, max_pain - 4 * step) if max_pain else pe_wall

    # Clamp to day's observed range (walls can't be beyond what price has done)
    upper = min(raw_upper, day_high + step)
    lower = max(raw_lower, day_low - step)

    # Ensure meaningful range
    if upper <= lower:
        upper = round(spot / step + 2) * step
        lower = round(spot / step - 2) * step

    range_pts = upper - lower
    range_pct = range_pts / spot * 100

    # ── Market mode classification ─────────────────────────────────
    if range_pct > 1.2:
        mode = "WIDE_RANGE"  # too wide to range-trade safely
    elif range_pct > 0.7:
        mode = "TRENDING"  # likely trending, not range-bound
    else:
        mode = "RANGE"  # tight range — oscillation likely

    # Where is spot right now in the range?
    position_pct = int((spot - lower) / max(range_pts, 1) * 100)

    # ── Zone detection with proximity buffer ──────────────────────
    # PE zone: top 25% of range (spot near resistance → sell calls, buy puts)
    # CE zone: bottom 25% of range (spot near support → sell puts, buy calls)
    proximity = max(range_pts * 0.25, step)  # 25% of range or 1 step

    if spot >= upper - proximity:
        zone = "PE_ZONE"
        zone_signal = "PE"
        note = (
            f"Spot near resistance {upper:,} — bearish reversal zone. "
            f"PE entry as market hits call wall. T1 = {lower:,}."
        )
    elif spot <= lower + proximity:
        zone = "CE_ZONE"
        zone_signal = "CE"
        note = (
            f"Spot near support {lower:,} — bullish reversal zone. "
            f"CE entry as market hits put wall. T1 = {upper:,}."
        )
    else:
        zone = "NEUTRAL"
        zone_signal = None
        note = (
            f"Spot in mid-range {lower:,}–{upper:,}. "
            f"Wait for price to reach PE zone ({upper:,}) or CE zone ({lower:,})."
        )

    # ── Trade levels for each zone ────────────────────────────────
    # PE trade (at upper boundary): target = lower boundary
    pe_ltp = max(atm_pe_ltp, 5.0)
    pe_t1 = round(pe_ltp * 1.20, 1)  # 20% gain — range leg delivers this
    pe_t2 = round(pe_ltp * 1.40, 1)  # 40% if range breaks (full leg)
    pe_sl = round(pe_ltp * 0.85, 1)  # 15% SL (tight — reversal should hold)
    pe_entry = round(pe_ltp * 0.97, 1)

    # CE trade (at lower boundary): target = upper boundary
    ce_ltp = max(atm_ce_ltp, 5.0)
    ce_t1 = round(ce_ltp * 1.20, 1)
    ce_t2 = round(ce_ltp * 1.40, 1)
    ce_sl = round(ce_ltp * 0.85, 1)
    ce_entry = round(ce_ltp * 0.97, 1)

    return {
        "mode": mode,
        "upper": upper,
        "lower": lower,
        "range_pts": int(range_pts),
        "range_pct": round(range_pct, 2),
        "position_pct": position_pct,
        "zone": zone,
        "zone_signal": zone_signal,
        "note": note,
        # PE levels (trade at top of range)
        "pe_entry": pe_entry,
        "pe_sl": pe_sl,
        "pe_t1": pe_t1,
        "pe_t2": pe_t2,
        "pe_ltp": round(pe_ltp, 1),
        # CE levels (trade at bottom of range)
        "ce_entry": ce_entry,
        "ce_sl": ce_sl,
        "ce_t1": ce_t1,
        "ce_t2": ce_t2,
        "ce_ltp": round(ce_ltp, 1),
        # meta
        "ce_wall": ce_wall,
        "pe_wall": pe_wall,
        "max_pain": max_pain,
    }


def _ai_coach(
    direction: str,
    signals: list[dict],
    vix: float,
    pcr: float,
    dte: int,
    live_pct: float,
    no_trade_reason: Optional[str],
) -> str:
    """Natural-language trading narrative from aggregated signals."""
    if no_trade_reason:
        return (
            f"Capital protection mode is active today. {no_trade_reason} "
            "Sitting out a bad day is a trade in itself — protect your capital "
            "and wait for a cleaner setup tomorrow."
        )

    if direction == "NEUTRAL":
        return (
            "Market signals are mixed today with no clear directional edge. "
            "PCR and OI show balanced positioning between bulls and bears. "
            "Avoid forcing a trade — let the market show its hand first, "
            "ideally after 10:00 AM when the opening noise settles."
        )

    bull_sigs = [s for s in signals if s["bias"] == "BULLISH"]
    bear_sigs = [s for s in signals if s["bias"] == "BEARISH"]
    lines = []

    if direction == "BULLISH":
        lines.append("The setup favors CE buyers today.")
        if pcr >= 1.2:
            lines.append(
                f"PCR {pcr:.2f} shows excess put writing — "
                "institutional sellers are protecting the downside, "
                "implying the market expects an upside move."
            )
        if live_pct > 0.5:
            lines.append(
                f"Spot is trending +{live_pct:.1f}% today, "
                "confirming the bullish bias with price action."
            )
        if vix < 16:
            lines.append(
                f"VIX {vix:.1f} is low — premiums are cheap "
                "and IV crush risk is minimal for buyers."
            )
        elif vix > 20:
            lines.append(
                f"VIX {vix:.1f} is elevated — use reduced quantity "
                "and keep stop loss tight."
            )
        if dte <= 2:
            lines.append(
                f"Only {dte} day(s) to expiry — time decay is fast. "
                "Enter only on confirmation and book T1 without hesitation."
            )
        lines.append(
            f"{len(bull_sigs)} bullish signal(s) align. "
            "Enter on a dip to the entry zone, not by chasing the current price."
        )
    else:  # BEARISH
        lines.append("The setup favors PE buyers today.")
        if pcr <= 0.85 and pcr > 0:
            lines.append(
                f"PCR {pcr:.2f} shows excess call writing — "
                "bearish positioning from institutional writers."
            )
        if live_pct < -0.5:
            lines.append(
                f"Spot is falling {live_pct:.1f}% today — "
                "momentum supports downside continuation."
            )
        if vix > 20:
            lines.append(
                f"Elevated VIX {vix:.1f} amplifies downside moves — "
                "good for PE buyers if the trend continues."
            )
        if dte <= 2:
            lines.append(
                f"Near expiry ({dte}d) — premiums decay fast. "
                "Book at T1, do not hold for T2."
            )
        lines.append(
            f"{len(bear_sigs)} bearish signal(s) align. "
            "Wait for a small bounce to enter — not at the lows."
        )

    return " ".join(lines)


def _execution_state_from_entry(entry_status: Optional[dict]) -> dict:
    """
    Compute signal lifecycle state from entry_status dict.
    Returns {state, label, color, icon, desc}
    """
    if not entry_status:
        return {
            "state": "PREPARING",
            "label": "PREPARING",
            "color": "var(--blue)",
            "icon": "bi-hourglass-split",
            "desc": "Signal forming — wait for market to open",
        }

    s = entry_status.get("status", "UNKNOWN")
    m = {
        "EARLY": (
            "PREPARING",
            "var(--blue)",
            "bi-hourglass-split",
            "Premium below entry zone — wait for setup to mature",
        ),
        "VALID": (
            "READY",
            "var(--green)",
            "bi-play-circle-fill",
            "Best entry window is NOW — premium in valid zone",
        ),
        "LATE": (
            "ACTIVE",
            "var(--gold)",
            "bi-lightning-charge-fill",
            "Slightly late — reduce qty 50%, set tighter SL",
        ),
        "CHASE": (
            "INVALIDATED",
            "var(--red)",
            "bi-x-octagon-fill",
            "Premium moved too far — do not chase, wait for re-entry",
        ),
        "EXPIRED": (
            "EXITED",
            "var(--red)",
            "bi-flag-fill",
            "Signal expired — target zone reached, do not enter",
        ),
    }
    state, color, icon, desc = m.get(
        s, ("UNKNOWN", "var(--t3)", "bi-question-circle", "Check premium manually")
    )
    return {
        "state": state,
        "label": state.replace("_", " "),
        "color": color,
        "icon": icon,
        "desc": desc,
    }


# ─────────────────────────────────────────────────────────────────
# Sub-signal builders
# ─────────────────────────────────────────────────────────────────


def _sig(
    name: str,
    key: str,
    bias: str,
    value: str,
    reason: str,
    weight_override: Optional[int] = None,
) -> dict:
    w = weight_override if weight_override is not None else _W.get(key, 0)
    base_w = _W.get(key, 0)  # full potential weight for denominator
    score = w if bias == "BULLISH" else (-w if bias == "BEARISH" else 0)
    return {
        "name": name,
        "key": key,
        "bias": bias,
        "weight": w,
        "base_weight": base_w,
        "value": value,
        "reason": reason,
        "score": score,
    }


def _build_pcr_signal(pcr: float) -> dict:
    # Tighter neutral zone (0.95–1.05) forces confirmation before granting bullish/bearish.
    # Max weight ±8 (down from ±18) so derivatives can't single-handedly drive direction.
    if pcr >= 1.10:
        return _sig(
            "PCR",
            "pcr",
            "BULLISH",
            f"{pcr:.2f}",
            f"PCR {pcr:.2f} — put writing dominant. Institutional sellers confident in upside. "
            f"CE buyers confirmed by derivatives.",
        )
    if pcr >= 1.05:
        return _sig(
            "PCR",
            "pcr",
            "BULLISH",
            f"{pcr:.2f}",
            f"PCR {pcr:.2f} — mild put writing. Slight bullish derivatives lean.",
            _W["pcr"] // 2,
        )
    if pcr > 0 and pcr <= 0.90:
        return _sig(
            "PCR",
            "pcr",
            "BEARISH",
            f"{pcr:.2f}",
            f"PCR {pcr:.2f} — call writing heavy. Market expects downside. PE buyers confirmed by derivatives.",
        )
    if pcr > 0 and pcr <= 0.95:
        return _sig(
            "PCR",
            "pcr",
            "BEARISH",
            f"{pcr:.2f}",
            f"PCR {pcr:.2f} — slight call-heavy lean. Mild derivatives warning for CE buyers.",
            _W["pcr"] // 2,
        )
    return _sig(
        "PCR",
        "pcr",
        "NEUTRAL",
        f"{pcr:.2f}",
        f"PCR {pcr:.2f} — neutral zone (0.95–1.05). No derivatives confirmation either way.",
        0,
    )


def _build_vix_signal(vix: float) -> dict:
    # Backtest finding: VIX 15–18 is the "no-man's land" for option buyers
    # (26% WR, −9.1% avg P&L on NIFTY 90d). VIX<15 (55% WR) and VIX>18 (45% WR
    # but +14% avg P&L on premium expansion) are the sweet spots.
    if vix > 22:
        return _sig(
            "India VIX",
            "vix",
            "BEARISH",
            f"{vix:.1f}",
            f"VIX {vix:.1f} > 22 — extreme fear. Premiums very expensive; risk of IV crush.",
        )
    if vix > 18:
        return _sig(
            "India VIX",
            "vix",
            "NEUTRAL",
            f"{vix:.1f}",
            f"VIX {vix:.1f} — elevated but premium expansion on winning trades is strong. "
            f"Use strict SL. Backtest: 45% WR, +14% avg P&L in this zone.",
            _W["vix"] // 2,
        )
    if 15 <= vix <= 18:
        # No-man's land: not cheap enough, not high enough for expansion
        return _sig(
            "India VIX",
            "vix",
            "NEUTRAL",
            f"{vix:.1f}",
            f"VIX {vix:.1f} — no-man's land for option buyers. Backtest: only 26% WR "
            f"in VIX 15–18 zone. Wait for VIX to drop below 15 or rise above 18.",
            0,
        )
    if vix < 13:
        return _sig(
            "India VIX",
            "vix",
            "BULLISH",
            f"{vix:.1f}",
            f"VIX {vix:.1f} — very low fear. Options cheap. Ideal: backtest 55%+ WR here.",
        )
    # 13–15: decent zone
    return _sig(
        "India VIX",
        "vix",
        "BULLISH",
        f"{vix:.1f}",
        f"VIX {vix:.1f} — low-moderate. Options affordable. Good entry zone.",
        _W["vix"] // 2,
    )


def _build_oi_signal(
    top_call_oi: list, top_put_oi: list, spot: float
) -> Optional[dict]:
    if not (top_call_oi and top_put_oi and spot):
        return None
    ce_wall = top_call_oi[0]["strike"]
    ce_oi = top_call_oi[0]["oi"]
    pe_wall = top_put_oi[0]["strike"]
    pe_oi = top_put_oi[0]["oi"]
    val = f"CE:{ce_wall} PE:{pe_wall}"
    if ce_wall > spot and pe_wall < spot:
        if pe_oi > ce_oi * 1.20:
            return _sig(
                "OI Walls",
                "oi_wall",
                "BULLISH",
                val,
                f"Strong put support at {pe_wall} vs call wall {ce_wall}. "
                f"Put OI clearly dominant — upside bias confirmed by OI structure.",
                10,
            )
        if pe_oi > ce_oi * 1.08:
            return _sig(
                "OI Walls",
                "oi_wall",
                "BULLISH",
                val,
                f"Moderate put support at {pe_wall}. CE wall {ce_wall}. "
                f"Put OI slightly heavier — mild upside bias.",
                5,
            )
        if ce_oi > pe_oi * 1.20:
            return _sig(
                "OI Walls",
                "oi_wall",
                "BEARISH",
                val,
                f"Heavy call wall at {ce_wall} — strong resistance ceiling. "
                f"Call OI clearly dominant — downside bias confirmed by OI structure.",
                10,
            )
        if ce_oi > pe_oi * 1.08:
            return _sig(
                "OI Walls",
                "oi_wall",
                "BEARISH",
                val,
                f"Moderate call wall at {ce_wall}. CE OI slightly heavier — mild resistance.",
                5,
            )
    return _sig(
        "OI Walls",
        "oi_wall",
        "NEUTRAL",
        val,
        f"OI balanced — CE:{ce_wall} PE:{pe_wall}. No directional OI conviction. "
        f"Derivatives not supporting CE or PE.",
        0,
    )


def _build_maxpain_signal(max_pain: float, spot: float) -> Optional[dict]:
    if not (max_pain and spot):
        return None
    diff_pct = (spot - max_pain) / max_pain * 100
    if diff_pct > 1.5:
        return _sig(
            "Max Pain",
            "max_pain",
            "BEARISH",
            f"{max_pain:,.0f}",
            f"Spot {diff_pct:.1f}% above max pain {max_pain:,.0f}. "
            "Gravitational pull back expected as expiry nears.",
        )
    if diff_pct < -1.5:
        return _sig(
            "Max Pain",
            "max_pain",
            "BULLISH",
            f"{max_pain:,.0f}",
            f"Spot {abs(diff_pct):.1f}% below max pain {max_pain:,.0f}. "
            "Upside magnet active — spot tends to drift toward max pain.",
        )
    return _sig(
        "Max Pain",
        "max_pain",
        "NEUTRAL",
        f"{max_pain:,.0f}",
        f"Spot near max pain {max_pain:,.0f}. Options in equilibrium.",
        0,
    )


def _build_pivot_signal(pivot: Optional[dict], spot: float) -> Optional[dict]:
    if not (pivot and spot):
        return None
    P = pivot["P"]
    R1 = pivot["R1"]
    S1 = pivot["S1"]
    if spot > R1:
        return _sig(
            "Pivot",
            "pivot",
            "BULLISH",
            f"R1:{R1}",
            f"Spot {spot:,.0f} above R1 {R1}. Bullish breakout confirmed above resistance.",
        )
    if spot > P:
        return _sig(
            "Pivot",
            "pivot",
            "BULLISH",
            f"PP:{P}",
            f"Spot above pivot {P}. Bullish bias. Next target R1 {R1}.",
            _W["pivot"] // 2,
        )
    if spot < S1:
        return _sig(
            "Pivot",
            "pivot",
            "BEARISH",
            f"S1:{S1}",
            f"Spot {spot:,.0f} below S1 {S1}. Bearish breakdown confirmed.",
        )
    if spot < P:
        return _sig(
            "Pivot",
            "pivot",
            "BEARISH",
            f"PP:{P}",
            f"Spot below pivot {P}. Bearish pressure. Watch S1 {S1}.",
            _W["pivot"] // 2,
        )
    return _sig(
        "Pivot",
        "pivot",
        "NEUTRAL",
        f"PP:{P}",
        f"Spot at pivot {P}. Neutral — wait for clear breakout direction.",
        0,
    )


def _build_cpr_signal(pivot: Optional[dict], spot: float) -> Optional[dict]:
    """
    Central Pivot Range (CPR) signal.
    TC = Top Central = 2×P − BC
    BC = Bottom Central = (H+L)/2
    Width % = (TC−BC)/P × 100

    Position bias:
      Above TC → BULLISH (spot has cleared supply, institutions long)
      Below BC → BEARISH (spot under demand, institutions short)
      Inside   → NEUTRAL (wait for breakout)

    Width modifier:
      Narrow CPR (< 0.15%) → high-conviction trending day → full weight
      Wide CPR   (> 0.40%) → range-bound day → halve weight (mean-reversion, not trend)
    """
    if not (pivot and spot and pivot.get("TC") and pivot.get("BC")):
        return None
    TC = float(pivot["TC"])
    BC = float(pivot["BC"])
    P = float(pivot["P"])
    wp = float(pivot.get("width_pct", 0))
    is_narrow = pivot.get("is_narrow", False)
    is_wide = pivot.get("is_wide", False)

    width_tag = (
        f"Narrow({wp:.2f}%)"
        if is_narrow
        else (f"Wide({wp:.2f}%)" if is_wide else f"{wp:.2f}%")
    )
    weight = (
        _W["cpr"]
        if is_narrow
        else (_W["cpr"] // 2 if is_wide else int(_W["cpr"] * 0.75))
    )

    if spot > TC:
        trend_note = (
            "Narrow CPR — strong trending day. Premium decay won't kill CE buyer."
            if is_narrow
            else ("Wide CPR — range day. Bulls may fade at R1." if is_wide else "")
        )
        return _sig(
            "CPR",
            "cpr",
            "BULLISH",
            f"Above TC {TC:,.0f} · {width_tag}",
            f"Spot {spot:,.0f} above Top Central {TC:,.0f} (PP {P:,.0f}). "
            f"CPR cleared — institutional bias BULLISH. {trend_note}",
            weight,
        )
    if spot < BC:
        trend_note = (
            "Narrow CPR — strong trending day. PE buyer has directional momentum."
            if is_narrow
            else ("Wide CPR — range day. Bears may fade at S1." if is_wide else "")
        )
        return _sig(
            "CPR",
            "cpr",
            "BEARISH",
            f"Below BC {BC:,.0f} · {width_tag}",
            f"Spot {spot:,.0f} below Bottom Central {BC:,.0f} (PP {P:,.0f}). "
            f"Below CPR — institutional bias BEARISH. {trend_note}",
            weight,
        )
    # Inside CPR → consolidation, no directional edge
    dist_tc = round((TC - spot) / P * 100, 2)
    dist_bc = round((spot - BC) / P * 100, 2)
    return _sig(
        "CPR",
        "cpr",
        "NEUTRAL",
        f"Inside CPR {BC:,.0f}–{TC:,.0f}",
        f"Spot inside CPR ({BC:,.0f}–{TC:,.0f}). "
        f"{'Narrow CPR: explosive breakout imminent — watch for close above TC or below BC.' if is_narrow else 'Wait for confirmed breakout above TC or breakdown below BC before entering.'} "
        f"TC distance {dist_tc}%, BC distance {dist_bc}%.",
        0,
    )


def _build_fii_signal(net_flow: float) -> Optional[dict]:
    if not net_flow:
        return None
    if net_flow > 2000:
        return _sig(
            "FII+DII Flow",
            "fii_flow",
            "BULLISH",
            f"+{net_flow:,.0f}Cr",
            f"Institutional buying ₹{net_flow:,.0f}Cr today. Strong smart money inflow — follow the big players.",
        )
    if net_flow > 500:
        return _sig(
            "FII+DII Flow",
            "fii_flow",
            "BULLISH",
            f"+{net_flow:,.0f}Cr",
            f"Moderate institutional buying ₹{net_flow:,.0f}Cr. Supportive for bulls.",
            _W["fii_flow"] // 2,
        )
    if net_flow < -2000:
        return _sig(
            "FII+DII Flow",
            "fii_flow",
            "BEARISH",
            f"{net_flow:,.0f}Cr",
            f"Heavy institutional selling ₹{abs(net_flow):,.0f}Cr. Strong bearish signal — smart money exiting.",
        )
    if net_flow < -500:
        return _sig(
            "FII+DII Flow",
            "fii_flow",
            "BEARISH",
            f"{net_flow:,.0f}Cr",
            f"Moderate institutional selling ₹{abs(net_flow):,.0f}Cr. Mildly bearish.",
            _W["fii_flow"] // 2,
        )
    return _sig(
        "FII+DII Flow",
        "fii_flow",
        "NEUTRAL",
        f"{net_flow:+,.0f}Cr",
        f"FII+DII near neutral ₹{net_flow:+,.0f}Cr. Not directional today.",
        0,
    )


def _build_momentum_signal(live_pct: float) -> Optional[dict]:
    if abs(live_pct) < 0.1:
        return None
    # Extreme moves: direction is confirmed but chase risk is high — half weight
    if live_pct > 3.0:
        return _sig(
            "Day Momentum",
            "day_trend",
            "BULLISH",
            f"+{live_pct:.1f}%",
            f"Extreme surge +{live_pct:.1f}% — trend confirmed but CHASE RISK is high. "
            "CE premiums are expensive. Wait for a pullback before entering.",
            _W["day_trend"] // 2,
        )
    if live_pct < -3.0:
        return _sig(
            "Day Momentum",
            "day_trend",
            "BEARISH",
            f"{live_pct:.1f}%",
            f"Extreme fall {live_pct:.1f}% — breakdown confirmed but CHASE RISK is high. "
            "PE premiums are inflated. Wait for a dead-cat bounce before entering.",
            _W["day_trend"] // 2,
        )
    if live_pct > 1.5:
        return _sig(
            "Day Momentum",
            "day_trend",
            "BULLISH",
            f"+{live_pct:.1f}%",
            f"Spot trending +{live_pct:.1f}% today. Strong momentum — CE buyers have edge. Enter on first pullback.",
        )
    if live_pct > 0.4:
        return _sig(
            "Day Momentum",
            "day_trend",
            "BULLISH",
            f"+{live_pct:.1f}%",
            f"Positive momentum +{live_pct:.1f}%. Moderate bullish bias.",
            _W["day_trend"] // 2,
        )
    if live_pct < -1.5:
        return _sig(
            "Day Momentum",
            "day_trend",
            "BEARISH",
            f"{live_pct:.1f}%",
            f"Spot falling {live_pct:.1f}% today. Strong downside — PE buyers have edge. Enter on first bounce.",
        )
    if live_pct < -0.4:
        return _sig(
            "Day Momentum",
            "day_trend",
            "BEARISH",
            f"{live_pct:.1f}%",
            f"Negative momentum {live_pct:.1f}%. Moderate bearish bias.",
            _W["day_trend"] // 2,
        )
    return _sig(
        "Day Momentum",
        "day_trend",
        "NEUTRAL",
        f"{live_pct:+.1f}%",
        f"Minimal movement {live_pct:+.1f}%. No momentum signal yet.",
        0,
    )


# ── Signal #16: Intraday Velocity (HOD/LOD distance) ────────────────────────
# Catches sudden falls/rallies that day-change (live_pct) undersells.
# A -1% fall in 20 minutes is far more significant than -1% over 5 hours.
# Reads the rolling_high / rolling_low stored by the signal_orchestrator.
_W["intraday_vel"] = (
    10  # raised from 7 — a 1.5%+ HOD drop must decisively override neutral AI
)


def _build_intraday_velocity_signal(
    index: str,
    spot: float,
    day_high: Optional[float] = None,
    day_low: Optional[float] = None,
) -> Optional[dict]:
    try:
        from django.core.cache import cache

        high = day_high or float(cache.get(f"orchestrator:rolling_high:{index}") or 0)
        low = day_low or float(cache.get(f"orchestrator:rolling_low:{index}") or 0)
        if not high or not low or not spot:
            return None
        fall_pct = (high - spot) / high * 100  # how far below day high
        rally_pct = (spot - low) / low * 100  # how far above day low
        if fall_pct >= 1.0:
            # Strong confirmed breakdown — full weight, overrides NEUTRAL AI
            return _sig(
                "Intraday Velocity",
                "intraday_vel",
                "BEARISH",
                f"-{fall_pct:.1f}% from HOD",
                f"Spot fell {fall_pct:.1f}% from intraday high {high:.0f}. "
                f"Momentum breakdown confirmed — PE buyers have edge.",
            )
        if fall_pct >= 0.4:
            return _sig(
                "Intraday Velocity",
                "intraday_vel",
                "BEARISH",
                f"-{fall_pct:.1f}% from HOD",
                f"Spot {fall_pct:.1f}% below intraday high — bearish reversal in play.",
                _W["intraday_vel"] // 2,
            )
        if rally_pct >= 1.0:
            return _sig(
                "Intraday Velocity",
                "intraday_vel",
                "BULLISH",
                f"+{rally_pct:.1f}% from LOD",
                f"Spot rallied {rally_pct:.1f}% from intraday low {low:.0f}. "
                f"Recovery confirmed — CE buyers have edge.",
            )
        if rally_pct >= 0.4:
            return _sig(
                "Intraday Velocity",
                "intraday_vel",
                "BULLISH",
                f"+{rally_pct:.1f}% from LOD",
                f"Spot {rally_pct:.1f}% above intraday low — bullish drift.",
                _W["intraday_vel"] // 2,
            )
    except Exception:
        pass
    return None


# ── Signal #3b: Multi-Timeframe Confluence ───────────────────────────────────
# Module-level cache to avoid calling yfinance on every 3s refresh
_MTF_CACHE: dict = {}  # index → (epoch, signal_dict)
_MTF_TTL = 22 * 60  # 22 min — matches the 20-min Celery signal tick so the
# next tick reuses the cached yfinance result instead of
# paying ~1s per index on every run (was 5 min: always cold)

_MTF_TICKER = {
    "NIFTY": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX": "^BSESN",
}
_W["mtf"] = 8  # was 14 — reduced so trend alone can't drive Grade A without derivatives


def _mtf_ema_bias(close, fast=9, slow=21) -> str:
    """Return BULLISH/BEARISH/NEUTRAL from EMA fast/slow crossover."""
    if len(close) < slow + 2:
        return "NEUTRAL"
    ema_f = float(close.ewm(span=fast, adjust=False).mean().iloc[-1])
    ema_s = float(close.ewm(span=slow, adjust=False).mean().iloc[-1])
    if ema_f > ema_s * 1.0005:
        return "BULLISH"
    if ema_f < ema_s * 0.9995:
        return "BEARISH"
    return "NEUTRAL"


def _build_mtf_signal(index: str) -> Optional[dict]:
    """
    Multi-timeframe EMA confluence: 5-min + 15-min + daily.
    All 3 agree → HIGH weight signal.
    2/3 agree → MEDIUM weight.
    Conflict → NEUTRAL (no edge, don't trade).

    Result cached 5 min to avoid spamming yfinance.
    """
    import time as _t

    now = _t.time()
    cached = _MTF_CACHE.get(index)
    if cached and (now - cached[0]) < _MTF_TTL:
        return cached[1]

    try:
        import yfinance as _yf
        import warnings as _w

        _w.filterwarnings("ignore")

        ticker = _MTF_TICKER.get(index, "^NSEI")

        # 5-min: last 1 day
        d5 = _yf.download(
            ticker,
            period="1d",
            interval="5m",
            progress=False,
            auto_adjust=True,
            timeout=8,
        )
        # 15-min: last 5 days
        d15 = _yf.download(
            ticker,
            period="5d",
            interval="15m",
            progress=False,
            auto_adjust=True,
            timeout=8,
        )
        # Daily: last 60 days
        d1d = _yf.download(
            ticker,
            period="60d",
            interval="1d",
            progress=False,
            auto_adjust=True,
            timeout=8,
        )

        if d5 is None or len(d5) < 10:
            return None
        if d15 is None or len(d15) < 10:
            return None
        if d1d is None or len(d1d) < 15:
            return None

        # Flatten MultiIndex columns if present (yfinance sometimes does this)
        for df in (d5, d15, d1d):
            if hasattr(df.columns, "droplevel"):
                try:
                    df.columns = df.columns.droplevel(1)
                except Exception:
                    pass

        b5 = _mtf_ema_bias(d5["Close"].dropna())
        b15 = _mtf_ema_bias(d15["Close"].dropna())
        b1d = _mtf_ema_bias(d1d["Close"].dropna())

        biases = [b5, b15, b1d]
        bulls = biases.count("BULLISH")
        bears = biases.count("BEARISH")
        labels = {"BULLISH": "↑", "BEARISH": "↓", "NEUTRAL": "—"}
        val = f"5m{labels[b5]} 15m{labels[b15]} D{labels[b1d]}"

        if bulls == 3:
            result = _sig(
                "Multi-TF",
                "mtf",
                "BULLISH",
                val,
                f"ALL 3 timeframes BULLISH (5min+15min+daily EMAs aligned). "
                "Strongest entry condition for CE buyers.",
                _W["mtf"],
            )
        elif bears == 3:
            result = _sig(
                "Multi-TF",
                "mtf",
                "BEARISH",
                val,
                f"ALL 3 timeframes BEARISH (5min+15min+daily EMAs aligned). "
                "Strongest entry condition for PE buyers.",
                _W["mtf"],
            )
        elif bulls == 2:
            # Which timeframe disagrees?
            conflict = next(
                tf
                for tf, b in zip(["5min", "15min", "daily"], biases)
                if b != "BULLISH"
            )
            result = _sig(
                "Multi-TF",
                "mtf",
                "BULLISH",
                val,
                f"2/3 timeframes BULLISH. {conflict} not yet aligned — wait for confirmation "
                "or enter with reduced size.",
                _W["mtf"] // 2,
            )
        elif bears == 2:
            conflict = next(
                tf
                for tf, b in zip(["5min", "15min", "daily"], biases)
                if b != "BEARISH"
            )
            result = _sig(
                "Multi-TF",
                "mtf",
                "BEARISH",
                val,
                f"2/3 timeframes BEARISH. {conflict} not yet aligned — wait for confirmation "
                "or enter with reduced size.",
                _W["mtf"] // 2,
            )
        else:
            result = _sig(
                "Multi-TF",
                "mtf",
                "NEUTRAL",
                val,
                f"Timeframes CONFLICTING (5min:{b5} 15min:{b15} Daily:{b1d}). "
                "No edge when timeframes disagree — wait for alignment before buying options.",
                0,
            )

        _MTF_CACHE[index] = (now, result)
        logger.info(
            "MTF %s: 5m=%s 15m=%s D=%s → %s", index, b5, b15, b1d, result["bias"]
        )
        return result

    except Exception as _e:
        logger.debug("MTF signal skipped for %s: %s", index, _e)
        return None


def _build_backtest_signal(winrate: Optional[float]) -> Optional[dict]:
    """Information only — never a direction vote (21 Oct 2026).

    The cache (``backtest_wr_<index>``, accounts/tasks) stores a FRACTION
    (0.472) but this read it as a percent, so every reading fell to the last
    branch: a −5 BEARISH vote ("Only 0% win rate") on every score since at
    least Jun 2026. With direction bars at +5 / −6 that meant CE needed +10
    and PE only −1. A strategy's past win rate also says nothing about where
    the market goes next, so even a correct reading must not vote."""
    if winrate is None:
        return None
    pct = winrate * 100 if winrate <= 1 else winrate
    return _sig(
        "Backtest",
        "backtest",
        "NEUTRAL",
        f"{pct:.0f}%",
        f"90-day backtest win rate {pct:.0f}% — context only, not a direction vote.",
        0,
    )


# ── Signal #15: Sensibull (unusual flow + IV percentile) ─────────────────────


def _build_sensibull_signal(index: str) -> Optional[dict]:
    """
    Proxy to external_feeds.get_sensibull_signal().
    Returns None silently when SENSIBULL_API_KEY not set.
    """
    try:
        from marketdata.external_feeds import get_sensibull_signal

        return get_sensibull_signal(index)
    except Exception as _e:
        logger.debug("Sensibull proxy error for %s: %s", index, _e)
        return None


# ── Signal #13: Orderflow (CVD + Footprint + VWAP + OI Flow) ─────────────────


def _build_orderflow_signal(index: str) -> Optional[dict]:
    """
    Reads the Option Buyer Cockpit score from traps/signal_composer.py.
    5 conditions: VWAP, CVD, Footprint, OI change, POC.
    Score ≥4 → strong directional signal. Score ≤2 → NEUTRAL.
    """
    try:
        from traps.signal_composer import get_trading_signal

        sig = get_trading_signal(index)
        if not sig or not sig.get("has_data"):
            return None

        direction = sig.get("signal", "WAIT")  # CE_BUY / PE_BUY / WAIT
        score = int(sig.get("score", 0))
        total = int(sig.get("max_score", 5))
        conds_text = f"{score}/{total} conditions"

        if direction == "CE_BUY" and score >= 4:
            return _sig(
                "Orderflow",
                "oi_wall",
                "BULLISH",
                conds_text,
                f"Orderflow BULLISH: CVD rising, CE buy-imbalances, spot above VWAP. "
                f"{conds_text} aligned — buyers hitting the ask on calls.",
                _W["oi_wall"] if score == 5 else _W["oi_wall"] // 2,
            )
        if direction == "CE_BUY" and score == 3:
            return _sig(
                "Orderflow",
                "oi_wall",
                "BULLISH",
                conds_text,
                f"Mild bullish orderflow ({conds_text}). CVD trending up but not all gates open.",
                _W["oi_wall"] // 3,
            )
        if direction == "PE_BUY" and score >= 4:
            return _sig(
                "Orderflow",
                "oi_wall",
                "BEARISH",
                conds_text,
                f"Orderflow BEARISH: CVD falling, PE buy-imbalances, spot below VWAP. "
                f"{conds_text} aligned — sellers hitting the bid, buyers loading PEs.",
                _W["oi_wall"] if score == 5 else _W["oi_wall"] // 2,
            )
        if direction == "PE_BUY" and score == 3:
            return _sig(
                "Orderflow",
                "oi_wall",
                "BEARISH",
                conds_text,
                f"Mild bearish orderflow ({conds_text}). CVD falling but not all gates open.",
                _W["oi_wall"] // 3,
            )
        return _sig(
            "Orderflow",
            "oi_wall",
            "NEUTRAL",
            conds_text,
            f"Orderflow mixed ({conds_text}). CVD undecided — no edge from volume analysis.",
            0,
        )
    except Exception as _e:
        logger.debug("Orderflow signal skipped for %s: %s", index, _e)
        return None


# ── AI Signals: Claude Opus + Google Gemini 2.5 consensus ────────────────────
# Two independent AI models vote on the trade. If they agree → high weight.
# If they disagree → neutral (conflicting opinions = no edge = wait).
# Cache: 20 min per index to avoid API costs on every page refresh.
# MARKET HOURS ONLY: API calls blocked outside 9:00 AM – 3:30 PM IST on weekdays.
_AI_CACHE: dict = {}  # index → (epoch, claude_signal_dict)
_GEMINI_CACHE: dict = {}  # index → (epoch, gemini_signal_dict)
_AI_CACHE_TTL = 20 * 60  # 20 minutes


def _is_market_hours() -> bool:
    """True only during NSE live trading hours: Mon–Fri 9:00 AM – 3:30 PM IST."""
    import datetime, pytz

    now = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:  # Sat/Sun
        return False
    mins = now.hour * 60 + now.minute
    return 540 <= mins <= 930  # 9:00 AM (540) to 3:30 PM (930)


_AI_SYSTEM_PROMPT = (
    "You are an expert Indian F&O option buyer with 15 years of NSE trading experience. "
    "You specialise in intraday NIFTY/SENSEX/BANKNIFTY option buying. "
    "Always reply with ONLY valid JSON. No markdown, no explanation outside JSON."
)


def _build_ai_prompt(index, direction, conf_pct, signals, spot, vix, pcr, live_pct):
    bull = [s["name"] for s in signals if s["bias"] == "BULLISH"]
    bear = [s["name"] for s in signals if s["bias"] == "BEARISH"]
    return (
        f"Analyse {index} for an intraday F&O option buy trade.\n\n"
        f"Market data: Spot={spot:.0f} India_VIX={vix:.1f} PCR={pcr:.2f} DayChange={live_pct:+.1f}%\n"
        f"Signal engine verdict: {direction} at {conf_pct}% confidence\n"
        f"Bullish signals firing: {', '.join(bull) or 'none'}\n"
        f"Bearish signals firing: {', '.join(bear) or 'none'}\n\n"
        f"Give your INDEPENDENT verdict as a 15-year Indian option buyer.\n"
        f"Return ONLY this JSON (no other text): "
        f'{{"direction":"BULLISH"|"BEARISH"|"NEUTRAL","confidence":0-100,"reason":"max 12 words"}}'
    )


def _parse_ai_json(text: str) -> dict:
    """Extract and parse JSON from an AI response string."""
    import json as _json

    text = text.strip()
    if "{" in text:
        text = text[text.index("{") : text.rindex("}") + 1]
    return _json.loads(text)


def _build_ai_signal(
    index: str,
    direction: str,
    conf_pct: int,
    signals: list,
    spot: float,
    vix: float,
    pcr: float,
    live_pct: float,
) -> Optional[dict]:
    """
    Claude Opus: primary AI verdict on the trade.
    Opus used for highest quality financial reasoning.
    Only called during market hours (9:00–3:30 IST) to avoid wasting API credits.
    Cost: ~₹200-300/month with prompt caching enabled.
    Cache: 20 min per index.
    """
    import time as _time

    now = _time.time()
    cached = _AI_CACHE.get(index)
    if cached and (now - cached[0]) < _AI_CACHE_TTL:
        return cached[1]

    # Only call API during live market hours — saves credits, no value outside hours
    if not _is_market_hours():
        logger.debug("Claude skipped (outside market hours): %s", index)
        return None

    try:
        import os
        import anthropic

        try:
            from django.conf import settings as _s

            key = getattr(_s, "ANTHROPIC_API_KEY", "") or os.environ.get(
                "ANTHROPIC_API_KEY", ""
            )
        except Exception:
            key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            return None

        prompt = _build_ai_prompt(
            index, direction, conf_pct, signals, spot, vix, pcr, live_pct
        )
        client = anthropic.Anthropic(api_key=key)
        resp = client.messages.create(
            model="claude-opus-4-8",
            max_tokens=100,
            timeout=8,
            system=[
                {
                    "type": "text",
                    "text": _AI_SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": prompt}],
        )
        data = _parse_ai_json(resp.content[0].text)

        ai_dir = str(data.get("direction", "NEUTRAL")).upper()
        ai_conf = int(data.get("confidence", 50))
        ai_rsn = str(data.get("reason", "Claude analysis"))[:80]

        bias, weight = "NEUTRAL", 0
        if ai_dir == "BULLISH" and ai_conf >= 60:
            bias, weight = "BULLISH", (10 if ai_conf >= 75 else 6)
        elif ai_dir == "BEARISH" and ai_conf >= 60:
            bias, weight = "BEARISH", (10 if ai_conf >= 75 else 6)

        result = _sig(
            "AI·Claude",
            "pattern",
            bias,
            f"{ai_dir[:4]} {ai_conf}%",
            f"Claude: {ai_rsn}",
            weight,
        )
        _AI_CACHE[index] = (now, result)
        logger.info("Claude signal %s: %s conf=%d — %s", index, ai_dir, ai_conf, ai_rsn)
        return result

    except Exception as _e:
        logger.debug("Claude AI signal skipped for %s: %s", index, _e)
        return None


def _build_gemini_signal(
    index: str,
    direction: str,
    conf_pct: int,
    signals: list,
    spot: float,
    vix: float,
    pcr: float,
    live_pct: float,
) -> Optional[dict]:
    """
    Google Gemini 2.5 Flash: free second-opinion AI signal.
    Free tier: 1,500 calls/day (enough for 3 indices × 20 calls/day).
    Only called during market hours (9:00–3:30 IST) to conserve quota.
    Cache: 20 min per index (same TTL as Claude).
    """
    import time as _time

    now = _time.time()
    cached = _GEMINI_CACHE.get(index)
    if cached and (now - cached[0]) < _AI_CACHE_TTL:
        return cached[1]

    # Only call API during live market hours
    if not _is_market_hours():
        logger.debug("Gemini skipped (outside market hours): %s", index)
        return None

    try:
        import os

        try:
            from django.conf import settings as _s

            key = getattr(_s, "GEMINI_API_KEY", "") or os.environ.get(
                "GEMINI_API_KEY", ""
            )
        except Exception:
            key = os.environ.get("GEMINI_API_KEY", "")
        if not key:
            return None

        from google import genai
        from google.genai import types as gtypes

        client = genai.Client(api_key=key)

        prompt = _build_ai_prompt(
            index, direction, conf_pct, signals, spot, vix, pcr, live_pct
        )
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=gtypes.GenerateContentConfig(
                system_instruction=_AI_SYSTEM_PROMPT,
                max_output_tokens=200,
                temperature=0.2,
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        data = _parse_ai_json(resp.text)

        ai_dir = str(data.get("direction", "NEUTRAL")).upper()
        ai_conf = int(data.get("confidence", 50))
        ai_rsn = str(data.get("reason", "Gemini analysis"))[:80]

        bias, weight = "NEUTRAL", 0
        if ai_dir == "BULLISH" and ai_conf >= 60:
            bias, weight = "BULLISH", (10 if ai_conf >= 75 else 6)
        elif ai_dir == "BEARISH" and ai_conf >= 60:
            bias, weight = "BEARISH", (10 if ai_conf >= 75 else 6)

        result = _sig(
            "AI·Gemini",
            "pattern",
            bias,
            f"{ai_dir[:4]} {ai_conf}%",
            f"Gemini: {ai_rsn}",
            weight,
        )
        _GEMINI_CACHE[index] = (now, result)
        logger.info("Gemini signal %s: %s conf=%d — %s", index, ai_dir, ai_conf, ai_rsn)
        return result

    except ImportError:
        logger.debug("google-genai not installed. Run: pip install google-genai")
        return None
    except Exception as _e:
        logger.debug("Gemini signal skipped for %s: %s", index, _e)
        return None


def _build_iv_rank_signal(vix: float) -> Optional[dict]:
    """
    IV Rank based on INDIA VIX historical range (approx 9–28).
    Low IV = cheap options = ideal for buyers.
    High IV = expensive options = IV crush risk, avoid buying.
    """
    iv_rank = round(max(0, min(100, (vix - 9.1) / (27.9 - 9.1) * 100)))
    if iv_rank <= 20:
        return _sig(
            "IV Rank",
            "vix",
            "BULLISH",
            f"{iv_rank}%",
            f"IV Rank {iv_rank}% — options are CHEAP. Ideal for buyers: low IV crush risk, good risk/reward.",
            _W["vix"] // 2,
        )
    if iv_rank <= 40:
        return _sig(
            "IV Rank",
            "vix",
            "BULLISH",
            f"{iv_rank}%",
            f"IV Rank {iv_rank}% — options reasonably priced. Buyers have acceptable edge.",
            _W["vix"] // 3,
        )
    if iv_rank >= 75:
        return _sig(
            "IV Rank",
            "vix",
            "BEARISH",
            f"{iv_rank}%",
            f"IV Rank {iv_rank}% — options EXPENSIVE. High IV crush risk for buyers. Reduce quantity.",
            _W["vix"] // 2,
        )
    if iv_rank >= 60:
        return _sig(
            "IV Rank",
            "vix",
            "BEARISH",
            f"{iv_rank}%",
            f"IV Rank {iv_rank}% — elevated IV. Buyers pay inflated premium; use smaller size.",
            _W["vix"] // 3,
        )
    return _sig(
        "IV Rank",
        "vix",
        "NEUTRAL",
        f"{iv_rank}%",
        f"IV Rank {iv_rank}% — normal. Neither cheap nor expensive for buyers.",
        0,
    )


def _build_oi_change_signal(
    top_call_oi: list, top_put_oi: list, option_data: list
) -> Optional[dict]:
    """
    OI Change direction — are new positions being ADDED (trend strengthening)
    or squared off (trend reversing)?
    Uses call_oi_change vs put_oi_change from option chain data.
    """
    if not option_data:
        return None
    try:
        total_ce_chg = sum(float(r.get("call_oi_change", 0) or 0) for r in option_data)
        total_pe_chg = sum(float(r.get("put_oi_change", 0) or 0) for r in option_data)
        net = (
            total_pe_chg - total_ce_chg
        )  # +ve = puts building (bullish) -ve = calls building (bearish)
        if abs(net) < 50000:  # below noise floor
            return _sig(
                "OI Change",
                "oi_wall",
                "NEUTRAL",
                "Flat",
                "OI changes are minimal — no strong directional conviction from new positions.",
                0,
            )
        if net > 500000:
            return _sig(
                "OI Change",
                "oi_wall",
                "BULLISH",
                f"+{net/100000:.1f}L PE",
                f"Put OI building strongly (+{net/100000:.1f}L net). Writers selling puts = bullish conviction.",
                _W["oi_wall"] // 2,
            )
        if net > 100000:
            return _sig(
                "OI Change",
                "oi_wall",
                "BULLISH",
                f"+{net/100000:.1f}L PE",
                f"More put OI added than calls (+{net/100000:.1f}L). Mild bullish OI flow.",
                _W["oi_wall"] // 3,
            )
        if net < -500000:
            return _sig(
                "OI Change",
                "oi_wall",
                "BEARISH",
                f"+{abs(net)/100000:.1f}L CE",
                f"Call OI building strongly (+{abs(net)/100000:.1f}L net). Writers selling calls = bearish.",
                _W["oi_wall"] // 2,
            )
        if net < -100000:
            return _sig(
                "OI Change",
                "oi_wall",
                "BEARISH",
                f"+{abs(net)/100000:.1f}L CE",
                f"More call OI added than puts. Mild bearish OI flow.",
                _W["oi_wall"] // 3,
            )
        return _sig(
            "OI Change",
            "oi_wall",
            "NEUTRAL",
            "Balanced",
            "OI changes balanced between calls and puts — no directional conviction.",
            0,
        )
    except Exception:
        return None


def _build_banknifty_signal(banknifty_pct: Optional[float] = None) -> Optional[dict]:
    """
    BankNifty leads NIFTY 70-80% of the time.
    A strong BankNifty trend gives directional confirmation.
    """
    if banknifty_pct is None or abs(banknifty_pct) < 0.2:
        return None
    if banknifty_pct >= 1.0:
        return _sig(
            "Bank Nifty",
            "day_trend",
            "BULLISH",
            f"+{banknifty_pct:.1f}%",
            f"BankNifty surging +{banknifty_pct:.1f}% — financials leading; strong confirmation for NIFTY bulls.",
            _W["day_trend"] // 2,
        )
    if banknifty_pct >= 0.5:
        return _sig(
            "Bank Nifty",
            "day_trend",
            "BULLISH",
            f"+{banknifty_pct:.1f}%",
            f"BankNifty positive +{banknifty_pct:.1f}% — mild confirmation for bullish bias.",
            _W["day_trend"] // 3,
        )
    if banknifty_pct <= -1.0:
        return _sig(
            "Bank Nifty",
            "day_trend",
            "BEARISH",
            f"{banknifty_pct:.1f}%",
            f"BankNifty falling {banknifty_pct:.1f}% — financials weak; bearish pressure on NIFTY.",
            _W["day_trend"] // 2,
        )
    if banknifty_pct <= -0.5:
        return _sig(
            "Bank Nifty",
            "day_trend",
            "BEARISH",
            f"{banknifty_pct:.1f}%",
            f"BankNifty negative {banknifty_pct:.1f}% — mild bearish confirmation.",
            _W["day_trend"] // 3,
        )
    return None


def _build_vp_signal(vp: Optional[dict], spot: float, step: int) -> Optional[dict]:
    """
    Volume Profile signal — one of the most reliable structural signals.

    Rules (derived from standard VP trading):
      Spot > VAH (breakout):  BULLISH +3  — buyers absorbed supply, demand in control
      Spot ≈ VAH (within 1½ steps below): BEARISH -2  — approaching resistance, rejection likely
      Inside VA, above POC:   BULLISH +1  — above equilibrium, slight edge
      Inside VA, at POC:      NEUTRAL  0  — equilibrium, no edge
      Inside VA, below POC:   BEARISH -1  — below equilibrium, slight edge
      Spot ≈ VAL (within 1½ steps above): BULLISH +1  — approaching support, bounce likely
      Spot < VAL (breakdown): BEARISH -3  — sellers broke demand zone
    """
    if not vp or not spot:
        return None
    try:
        poc = vp.get("poc", 0)
        vah = vp.get("vah", 0)
        val = vp.get("val", 0)
        if not poc or not vah or not val:
            return None

        near_band = step * 1.5  # within 1.5 strike-steps = "near"

        if spot > vah + near_band:
            # Clear breakout above VAH — buyers in full control
            return _sig(
                "Vol Profile",
                "vp",
                "BULLISH",
                f">{vah}",
                f"Spot {spot:.0f} broke above VAH {vah} — buyers absorbed supply. "
                f"Strong CE bias. POC {poc}, VAH {vah}.",
                _W["vp"],
            )

        if spot >= vah - near_band and spot <= vah + near_band:
            # Near VAH — resistance test. Probability: rejection > breakout
            return _sig(
                "Vol Profile",
                "vp",
                "BEARISH",
                f"≈VAH{vah}",
                f"Spot {spot:.0f} near VAH {vah} — resistance zone. "
                f"High-volume rejection risk. Prefer PE until sustained break above {vah}.",
                _W["vp"] // 2,
            )

        if spot >= val - near_band and spot <= val + near_band:
            # Near VAL — support test. Probability: bounce > breakdown
            return _sig(
                "Vol Profile",
                "vp",
                "BULLISH",
                f"≈VAL{val}",
                f"Spot {spot:.0f} near VAL {val} — demand zone. "
                f"Put writers defend this level. Watch for bounce (CE) or breakdown (PE) signal.",
                _W["vp"] // 3,
            )

        if spot < val - near_band:
            # Clear breakdown below VAL — sellers in full control
            return _sig(
                "Vol Profile",
                "vp",
                "BEARISH",
                f"<{val}",
                f"Spot {spot:.0f} broke below VAL {val} — demand zone failed. "
                f"Strong PE bias. Next support: POC {poc} if price re-enters VA.",
                _W["vp"],
            )

        # Inside VA — use POC as pivot
        if abs(spot - poc) <= near_band:
            return _sig(
                "Vol Profile",
                "vp",
                "NEUTRAL",
                f"≈POC{poc}",
                f"Spot {spot:.0f} at POC {poc} — market equilibrium. "
                f"Volume Profile offers no directional edge here. Wait for VA edge break.",
                0,
            )
        if spot > poc:
            return _sig(
                "Vol Profile",
                "vp",
                "BULLISH",
                f">{poc}",
                f"Spot {spot:.0f} inside VA, above POC {poc} — slight bullish structure. "
                f"VAH {vah} is resistance, VAL {val} is support.",
                _W["vp"] // 4,
            )
        return _sig(
            "Vol Profile",
            "vp",
            "BEARISH",
            f"<{poc}",
            f"Spot {spot:.0f} inside VA, below POC {poc} — slight bearish structure. "
            f"VAH {vah} is resistance, VAL {val} is support.",
            _W["vp"] // 4,
        )
    except Exception:
        return None


def _build_hist_signal(hist: Optional[dict], spot: float) -> Optional[dict]:
    """
    Historical context signal — derived from 1-year MarketRecord daily data.
    Factors: EMA stack (20/50/200), FII trend, VIX regime, 52W position.
    Weighted: BULLISH if 3+ of 4 factors agree, BEARISH if 3+ bearish.
    """
    if not hist or not spot:
        return None
    try:
        ema_trend = hist.get("ema_trend", "NEUTRAL")
        fii_trend = hist.get("fii_trend", "NEUTRAL")
        vix_regime = hist.get(
            "vix_regime", "NORMAL"
        )  # CHEAP=buy-friendly, EXPENSIVE=bad for buyers
        w52_pct = hist.get("w52_pct", 50)
        w52_high = hist.get("w52_high", 0)
        w52_low = hist.get("w52_low", 0)
        ema20 = hist.get("ema20", 0)
        ema50 = hist.get("ema50", 0)
        ema200 = hist.get("ema200", 0)
        nearest_r = hist.get("nearest_resistance", 0)
        nearest_s = hist.get("nearest_support", 0)
        vix_pct = hist.get("vix_pct", 50)
        fii_5d = hist.get("fii_5d", 0)

        bull = sum(
            [
                ema_trend == "BULLISH",
                fii_trend == "BULLISH",
                vix_regime in ("CHEAP", "NORMAL"),
                w52_pct > 50,
            ]
        )
        bear = sum(
            [
                ema_trend == "BEARISH",
                fii_trend == "BEARISH",
                vix_regime == "EXPENSIVE",
                w52_pct < 50,
            ]
        )

        ema_txt = (
            f"EMA20 {ema20:.0f} / EMA50 {ema50:.0f} / EMA200 {ema200:.0f}"
            if ema20
            else "EMAs unavailable"
        )
        fii_txt = (
            f"FII 5d net ₹{fii_5d:+.0f}Cr — {fii_trend.lower()} institutional flow"
        )
        vix_txt = f"VIX at {vix_pct:.0f}th pctl vs 1yr — {vix_regime.lower()} options"
        w52_txt = f"52W range: spot at {w52_pct:.0f}% (low {w52_low:.0f} → high {w52_high:.0f})"
        r_txt = f"Nearest resistance {nearest_r:.0f}, support {nearest_s:.0f}"

        reason = (
            f"Historical bias {bull}/{bear} (bull/bear factors). "
            f"{ema_txt}. {fii_txt}. {vix_txt}. {w52_txt}. {r_txt}."
        )

        if bull >= 3:
            return _sig(
                "1Y History", "regime", "BULLISH", f"{bull}/4", reason, _W["regime"]
            )
        if bear >= 3:
            return _sig(
                "1Y History",
                "regime",
                "BEARISH",
                f"{bear}/4 bear",
                reason,
                _W["regime"],
            )
        return _sig("1Y History", "regime", "NEUTRAL", f"{bull}/{bear}", reason, 0)
    except Exception:
        return None


def _build_global_cue_signal(
    gift_nifty_change_pct: Optional[float] = None,
) -> Optional[dict]:
    """
    SGX/Gift Nifty pre-market gap signal.
    A positive gap suggests bullish open; negative gap = bearish open.
    Only relevant before market open (used as a leading indicator).
    """
    if gift_nifty_change_pct is None:
        return None
    pct = float(gift_nifty_change_pct)
    if pct > 0.5:
        return _sig(
            "Global Cue",
            "day_trend",
            "BULLISH",
            f"+{pct:.1f}%",
            f"Gift Nifty / SGX up {pct:.1f}% — bullish global cue. Expect gap-up open.",
            _W["day_trend"] // 2,
        )
    if pct < -0.5:
        return _sig(
            "Global Cue",
            "day_trend",
            "BEARISH",
            f"{pct:.1f}%",
            f"Gift Nifty / SGX down {pct:.1f}% — bearish global cue. Expect gap-down open.",
            _W["day_trend"] // 2,
        )
    return _sig(
        "Global Cue",
        "day_trend",
        "NEUTRAL",
        f"{pct:+.1f}%",
        f"Gift Nifty near flat ({pct:+.1f}%). Neutral global cue — domestic factors dominate.",
        0,
    )


_W["us_markets"] = 10  # US market moves directly impact NIFTY intraday


def _build_us_markets_signal() -> Optional[dict]:
    """
    Reads cached Dow/S&P500/Nasdaq futures from TradingView scanner.
    Fires when US markets are meaningfully directional — catches Fed-driven
    global risk-off/risk-on that flows through to NIFTY afternoon session.
    """
    try:
        from django.core.cache import cache

        gm = cache.get("global_markets_v4") or {}
        if not gm or len(gm) < 2:
            # Try fetching live if cache is cold
            try:
                from marketdata.views import _fetch_global_markets

                gm = _fetch_global_markets() or {}
            except Exception:
                pass
        if not gm:
            return None

        avg_pct = float(gm.get("global_bias_pct", 0) or 0)
        dow_pct = float(gm.get("dow", {}).get("change_pct", 0) or 0)
        sp_pct = float(gm.get("sp500", {}).get("change_pct", 0) or 0)
        nq_pct = float(gm.get("nasdaq", {}).get("change_pct", 0) or 0)

        down_count = sum(1 for p in [dow_pct, sp_pct, nq_pct] if p < -0.4)
        up_count = sum(1 for p in [dow_pct, sp_pct, nq_pct] if p > 0.4)

        if avg_pct <= -0.7 or (avg_pct <= -0.4 and down_count >= 2):
            return _sig(
                "US Markets",
                "us_markets",
                "BEARISH",
                f"Dow{dow_pct:+.1f}% S&P{sp_pct:+.1f}% NQ{nq_pct:+.1f}%",
                f"US markets under pressure (Dow{dow_pct:+.1f}%, S&P{sp_pct:+.1f}%, "
                f"Nasdaq{nq_pct:+.1f}%). Global risk-off — NIFTY faces FII selling.",
            )
        if avg_pct >= 0.7 or (avg_pct >= 0.4 and up_count >= 2):
            return _sig(
                "US Markets",
                "us_markets",
                "BULLISH",
                f"Dow{dow_pct:+.1f}% S&P{sp_pct:+.1f}% NQ{nq_pct:+.1f}%",
                f"US markets rallying (Dow{dow_pct:+.1f}%, S&P{sp_pct:+.1f}%, "
                f"Nasdaq{nq_pct:+.1f}%). Risk-on globally — NIFTY tailwind.",
            )
        return None
    except Exception:
        return None


_W["macro_news"] = 8  # High-impact macro news overrides neutral AI sentiment


def _build_macro_news_signal() -> Optional[dict]:
    """
    Reads live news bundle for high-impact macro events (Fed, RBI, crude, trade war).
    Fires when 2+ macro categories are active AND sentiment is directional.
    Catches 'Fed rate expectation' type moves that slow indicators miss.
    """
    try:
        from marketdata.news_engine import get_news_intelligence

        bundle = get_news_intelligence()
        # Contract fix (no new semantics, no new weights, no new thresholds):
        # get_news_intelligence() returns
        #   {articles, sentiment, high_impact_alert, news_sentiment_score,
        #    last_updated, total_count}
        # It has never returned a top-level "categories" tally or a top-level
        # "score". Reading those keys always produced {} and 50, so
        # active_macro was always [] and this weight-8 signal could never fire.
        #
        # Both inputs are now read from the canonical keys that already exist:
        #   * the 0-100 mood score -> bundle["news_sentiment_score"]
        #     (equivalently bundle["sentiment"]["score"])
        #   * the per-category tally -> counted from each article's existing
        #     "categories" list. Every threshold below (>=2 macro categories,
        #     deviation <= -10 / >= 10) and the _W["macro_news"] = 8 weight are
        #     unchanged. If the canonical score is absent the signal stays
        #     silent rather than assuming a neutral 50.
        score_raw = bundle.get("news_sentiment_score")
        if score_raw is None:
            return None
        try:
            score = float(score_raw)
        except (TypeError, ValueError):
            return None

        cats: dict = {}
        for _art in bundle.get("articles") or []:
            for _cat in _art.get("categories") or []:
                cats[_cat] = cats.get(_cat, 0) + 1

        macro_cats = {
            "FED_POLICY",
            "US_MARKETS",
            "RBI_POLICY",
            "CRUDE_OIL",
            "TRADE_WAR",
            "GEOPOLITICAL",
        }
        active_macro = [c for c in macro_cats if cats.get(c, 0) > 0]

        if not active_macro:
            return None

        deviation = score - 50  # negative = bearish, positive = bullish

        if len(active_macro) >= 2 and deviation <= -10:
            return _sig(
                "Macro News",
                "macro_news",
                "BEARISH",
                " + ".join(active_macro[:2]),
                f"Macro bearish news active: {', '.join(active_macro)}. "
                f"News sentiment {score:g}/100 — institutional risk-off triggered.",
            )
        if len(active_macro) >= 2 and deviation >= 10:
            return _sig(
                "Macro News",
                "macro_news",
                "BULLISH",
                " + ".join(active_macro[:2]),
                f"Macro bullish news: {', '.join(active_macro)}. "
                f"News sentiment {score:g}/100 — risk-on environment.",
            )
        return None
    except Exception:
        return None


# ── Signal #21: SMC Order Blocks + Liquidity Sweeps ──────────────────────────

_W["smc"] = 8  # Supply/demand OBs and liquidity level sweeps


def _build_smc_signal(index: str, spot: float, step: int) -> Optional[dict]:
    """
    Smart Money Concepts: detects order blocks and liquidity sweeps.
    - Bearish OB: last bullish candle before an institutional drop → supply zone → PE
    - Bullish OB: last bearish candle before an institutional rally → demand zone → CE
    - Liquidity sweep: equal highs/lows swept then reversed → institutional trap → reversal
    Fires only when spot is INSIDE an OB or a fresh sweep occurred in last 2 sessions.
    """
    try:
        from traps.smart_money import (
            _get_candles,
            find_order_blocks,
            find_liquidity_levels,
        )

        candles = _get_candles(index, 30)
        if len(candles) < 5:
            return None

        obs = find_order_blocks(candles)
        liq = find_liquidity_levels(candles)

        # 1. Check if spot is inside an active Order Block
        for ob in obs:
            ob_low = float(ob.get("price_low", 0))
            ob_high = float(ob.get("price_high", 0))
            ob_type = ob.get("type", "")
            if ob_low <= 0 or ob_high <= 0:
                continue
            if ob_low <= spot <= ob_high:
                strength = ob.get("strength", 50)
                contrib = max(3, int(_W["smc"] * strength / 100))
                if ob_type == "ORDER_BLOCK_BEAR":
                    return _sig(
                        "SMC Order Block",
                        "smc",
                        "BEARISH",
                        f"Bearish OB {ob_low:.0f}–{ob_high:.0f}",
                        f"Price inside bearish order block ({ob_low:.0f}–{ob_high:.0f}). "
                        f"Institutions sold here before the last drop. "
                        f"Supply zone active — PE entry favoured.",
                        contrib,
                    )
                elif ob_type == "ORDER_BLOCK_BULL":
                    return _sig(
                        "SMC Order Block",
                        "smc",
                        "BULLISH",
                        f"Bullish OB {ob_low:.0f}–{ob_high:.0f}",
                        f"Price inside bullish order block ({ob_low:.0f}–{ob_high:.0f}). "
                        f"Institutions accumulated here before the last rally. "
                        f"Demand zone active — CE entry favoured.",
                        contrib,
                    )

        # 2. Check for recent liquidity sweep (last 2 candles swept a cluster, now reversed)
        for lvl in liq:
            lvl_price = float(lvl.get("price", 0))
            lvl_type = lvl.get("type", "")
            if not lvl_price:
                continue
            tol = lvl_price * 0.003
            recent = candles[:2]
            if lvl_type == "LIQUIDITY_HIGH":
                swept = any(c["high"] >= lvl_price - tol for c in recent)
                if swept and spot < lvl_price * 0.997:
                    return _sig(
                        "Liquidity Sweep",
                        "smc",
                        "BEARISH",
                        f"Swept highs {lvl_price:.0f}",
                        f"Smart money swept equal highs at {lvl_price:.0f} (triggered stop orders), "
                        f"now reversing bearish. Institutional liquidity grab — PE setup.",
                        _W["smc"] // 2,
                    )
            elif lvl_type == "LIQUIDITY_LOW":
                swept = any(c["low"] <= lvl_price + tol for c in recent)
                if swept and spot > lvl_price * 1.003:
                    return _sig(
                        "Liquidity Sweep",
                        "smc",
                        "BULLISH",
                        f"Swept lows {lvl_price:.0f}",
                        f"Smart money swept equal lows at {lvl_price:.0f} (triggered stop orders), "
                        f"now recovering bullish. Liquidity hunt complete — CE setup.",
                        _W["smc"] // 2,
                    )
        return None
    except Exception as _e:
        logger.debug("SMC signal skipped for %s: %s", index, _e)
        return None


# ── Signal #22: GEX (Gamma Exposure) ─────────────────────────────────────────

_W["gex"] = 7  # Dealer gamma positioning amplifies or dampens moves


def _build_gex_signal(index: str, spot: float) -> Optional[dict]:
    """
    Gamma Exposure from live option chain.
    - Negative GEX: dealers are short gamma → must sell into falls, buy into rallies
      to hedge → this AMPLIFIES moves. Below GEX flip = bearish acceleration.
    - Positive GEX: dealers long gamma → sell rallies, buy dips → DAMPENS moves.
    Only fires directional signal when GEX is negative and significant.
    """
    try:
        from traps.cvd_engine import get_gex

        gex = get_gex(index)
        if not gex.get("has_data"):
            return None
        total_gex = float(gex.get("total_gex", 0) or 0)  # in millions
        flip_level = float(gex.get("flip_level", 0) or 0)
        is_positive = gex.get("is_positive", True)

        if abs(total_gex) < 0.5:
            return None

        if not is_positive:
            if flip_level and spot < flip_level:
                return _sig(
                    "GEX",
                    "gex",
                    "BEARISH",
                    f"−GEX · Flip {flip_level:.0f}",
                    f"Negative GEX ({total_gex:+.1f}M). Dealers short gamma → sell into falls to hedge. "
                    f"Spot {spot:.0f} < flip {flip_level:.0f} = bearish acceleration zone. "
                    f"Institutional hedging amplifies downside.",
                    _W["gex"],
                )
            elif flip_level and spot > flip_level:
                return _sig(
                    "GEX",
                    "gex",
                    "BULLISH",
                    f"−GEX · Flip {flip_level:.0f}",
                    f"Negative GEX ({total_gex:+.1f}M). Dealers short gamma — "
                    f"spot {spot:.0f} > flip {flip_level:.0f} = bullish acceleration zone. "
                    f"Dealer hedging buys amplify the rally.",
                    _W["gex"],
                )
        else:
            if total_gex > 1.0:
                return _sig(
                    "GEX",
                    "gex",
                    "NEUTRAL",
                    f"+GEX {total_gex:+.1f}M",
                    f"Positive GEX ({total_gex:+.1f}M). Dealers long gamma — sell rallies, buy dips. "
                    f"Expect range-bound action. Directional options carry extra IV decay risk.",
                    0,
                )
        return None
    except Exception as _e:
        logger.debug("GEX signal skipped for %s: %s", index, _e)
        return None


# ── Signal #23: Trap Detection (Bull/Bear Trap from price action) ─────────────

_W["trap"] = 6  # Bull/bear trap from failed breakout/breakdown


def _build_trap_detection_signal(index: str) -> Optional[dict]:
    """
    Detects bull and bear traps from recent price action:
    - Bull Trap: price broke above resistance then failed → smart money distributed → BEARISH
    - Bear Trap: price broke below support then recovered → smart money accumulated → BULLISH
    Requires trap score ≥ 50 to avoid noise.
    """
    try:
        from traps.detector import detect_all_traps

        raw_traps = detect_all_traps(index)
        if not raw_traps:
            return None
        strong = sorted(raw_traps, key=lambda t: t.get("score", 0), reverse=True)
        top = strong[0]
        trap_type = top.get("type", "")
        trap_score = int(top.get("score", 0))
        if trap_score < 50:
            return None
        reasons_text = "; ".join((top.get("reasons") or [])[:2])
        contrib = max(3, int(_W["trap"] * trap_score / 100))
        if trap_type == "BUYER_TRAP":
            return _sig(
                "Bull Trap",
                "trap",
                "BEARISH",
                f"Score {trap_score}/100",
                f"Bull trap (score {trap_score}/100): {reasons_text}. "
                f"Failed breakout above resistance — smart money distributed. PE favoured.",
                contrib,
            )
        if trap_type == "SELLER_TRAP":
            return _sig(
                "Bear Trap",
                "trap",
                "BULLISH",
                f"Score {trap_score}/100",
                f"Bear trap (score {trap_score}/100): {reasons_text}. "
                f"Breakdown below support recovered — smart money accumulated. CE favoured.",
                contrib,
            )
        return None
    except Exception as _e:
        logger.debug("Trap signal skipped for %s: %s", index, _e)
        return None


def _build_tre_signal(index: str) -> Optional[dict]:
    """
    Trade Readiness Engine (marketdata/tre_engine.py) — a composite 0-100
    readiness score that already combines Market Structure (MSE), Institutional
    Data (IDE) and Volume Profile (VPIE) consensus into one number. Folds in as
    a single corroborating signal at a modest weight, since #21-23 above
    (SMC order blocks, GEX, trap detection) independently cover overlapping
    structure/order-flow ground — TRE is a second opinion, not new hard data.
    Cheap to call: TRE has its own 2-minute in-process cache.
    """
    try:
        from marketdata.tre_engine import get_tre_result

        tre = get_tre_result(index)
        if not tre or tre.get("error"):
            return None
        direction = tre.get("direction", "RANGE")
        if direction not in ("BULLISH", "BEARISH"):
            return None
        score = int(tre.get("score", 50))
        category = tre.get("category", "")
        explanation = (tre.get("explanation") or "")[:140]
        return _sig(
            "Trade Readiness",
            "tre",
            direction,
            f"{score}/100",
            f"Trade Readiness Engine: {category} ({score}/100) — {explanation}",
        )
    except Exception as _e:
        logger.debug("TRE signal skipped for %s: %s", index, _e)
        return None


# ─────────────────────────────────────────────────────────────────
# Standalone helpers (can be called from views independently)
# ─────────────────────────────────────────────────────────────────


def capital_sizing(quality_grade: str) -> dict:
    """How much capital to deploy based on signal quality."""
    table = {
        "A+": {
            "pct": 100,
            "label": "Full Size",
            "desc": "Institutional-grade setup — use your full planned capital.",
        },
        "A": {
            "pct": 70,
            "label": "70% Size",
            "desc": "Strong signal — slightly reduced for safety.",
        },
        "B": {
            "pct": 50,
            "label": "Half Size",
            "desc": "Moderate setup — halve your normal quantity.",
        },
        "C": {
            "pct": 25,
            "label": "Quarter Size",
            "desc": "Risky setup — 1 lot only, very tight SL, exit at T1.",
        },
        "D": {
            "pct": 10,
            "label": "Min Lot",
            "desc": "Weak signal — 1 lot minimum, cut loss quickly. Grade D = high risk.",
        },
    }
    s = table.get(quality_grade, table["B"])
    s["grade"] = quality_grade
    return s


def market_stability_index(vix: float, pcr: float, live_pct: float, dte: int) -> dict:
    """Score market stability 0–100 and label it."""
    score = 75  # baseline
    if vix > 22:
        score -= 25
    elif vix > 18:
        score -= 15
    elif vix < 13:
        score += 10

    if abs(live_pct) > 2.5:
        score -= 12  # too volatile
    elif abs(live_pct) < 0.2 and dte > 3:
        score -= 5  # dead market

    if dte == 0:
        score -= 22
    elif dte <= 2:
        score -= 12

    pcr_dist = abs((pcr or 1.0) - 1.0)
    score -= min(12, int(pcr_dist * 15))

    score = max(0, min(100, score))

    if score >= 75:
        label, color, icon = "STABLE", "var(--green)", "bi-shield-check"
    elif score >= 55:
        label, color, icon = "MODERATE", "var(--blue)", "bi-shield-half"
    elif score >= 35:
        label, color, icon = "UNSTABLE", "var(--gold)", "bi-exclamation-triangle"
    else:
        label, color, icon = "DANGEROUS", "var(--red)", "bi-shield-x"

    bullets = []
    if vix < 16:
        bullets.append({"ok": True, "text": f"VIX {vix:.1f} — calm market"})
    elif vix > 20:
        bullets.append({"ok": False, "text": f"VIX {vix:.1f} — elevated fear"})
    if dte == 0:
        bullets.append({"ok": False, "text": "Expiry day — extreme decay risk"})
    elif dte <= 2:
        bullets.append({"ok": False, "text": f"Only {dte}d to expiry — high theta"})
    else:
        bullets.append({"ok": True, "text": f"{dte} days to expiry — time buffer"})
    if pcr and pcr >= 1.1:
        bullets.append({"ok": True, "text": f"PCR {pcr:.2f} — balanced OI"})
    elif pcr and pcr < 0.85:
        bullets.append({"ok": False, "text": f"PCR {pcr:.2f} — bearish OI"})
    if abs(live_pct) < 0.8:
        bullets.append({"ok": True, "text": "Spot movement controlled"})
    elif abs(live_pct) > 2:
        bullets.append({"ok": False, "text": "High intraday volatility"})

    return {
        "score": score,
        "label": label,
        "color": color,
        "icon": icon,
        "bullets": bullets,
    }


def premium_heat(velocity_5m_pct: float) -> dict:
    """Classify premium movement into a heat level."""
    v = abs(velocity_5m_pct)
    if v > 18:
        return {
            "heat": "OVERHEATED",
            "label": "OVERHEATED",
            "color": "var(--red)",
            "css": "heat-overheated",
            "desc": "Premium spiking — high chase risk. Wait for cooldown.",
        }
    if v > 8:
        return {
            "heat": "HOT",
            "label": "HOT",
            "color": "var(--gold)",
            "css": "heat-hot",
            "desc": "Strong momentum. Enter carefully at lower end of zone.",
        }
    if v > 2:
        return {
            "heat": "WARM",
            "label": "WARM",
            "color": "var(--green)",
            "css": "heat-warm",
            "desc": "Healthy premium movement. Good entry conditions.",
        }
    return {
        "heat": "COOL",
        "label": "COOL",
        "color": "var(--blue)",
        "css": "heat-cool",
        "desc": "Premium slow or stable. Wait for momentum before entry.",
    }


def signal_maturity(entry_status_key: str) -> dict:
    """Signal lifecycle stage from entry_status."""
    m = {
        "EARLY": (
            "EARLY",
            "Fresh Breakout",
            "var(--blue)",
            "Signal just forming — optimal entry ahead.",
        ),
        "VALID": (
            "CONFIRMED",
            "Confirmed Setup",
            "var(--green)",
            "Best entry moment — signal validated by price.",
        ),
        "LATE": (
            "EXTENDED",
            "Extended Move",
            "var(--gold)",
            "Risk increasing — reduce size 50%, tighter SL.",
        ),
        "CHASE": (
            "EXHAUSTED",
            "Signal Exhausted",
            "var(--red)",
            "Move over — wait for pullback or next signal.",
        ),
        "EXPIRED": (
            "EXHAUSTED",
            "Signal Expired",
            "var(--red)",
            "Target already reached — do not enter now.",
        ),
        "UNKNOWN": (
            "EARLY",
            "Forming",
            "var(--t3)",
            "Check live premium before acting.",
        ),
    }
    k = entry_status_key or "UNKNOWN"
    s, label, color, desc = m.get(k, m["UNKNOWN"])
    return {"stage": s, "label": label, "color": color, "desc": desc}


def session_phase(ist_hour: int, ist_minute: int) -> dict:
    """Classify current market session into a trading phase."""
    t = ist_hour * 60 + ist_minute
    phases = [
        (
            9 * 60 + 15,
            "PRE_OPEN",
            "Pre-Market",
            "var(--t3)",
            "bi-moon-stars",
            "Market not open yet. Review signals and prepare your plan.",
        ),
        (
            9 * 60 + 30,
            "VOLATILE_OPEN",
            "Volatile Open",
            "var(--red)",
            "bi-lightning-charge-fill",
            "9:15–9:30 is the most dangerous window. Do NOT trade the open.",
        ),
        (
            11 * 60,
            "TREND_FORMATION",
            "Trend Formation",
            "var(--green)",
            "bi-graph-up-arrow",
            "Best entry window. Trend establishing — buy on first pullback.",
        ),
        (
            13 * 60,
            "STABLE_TREND",
            "Stable Trend",
            "var(--blue)",
            "bi-activity",
            "Second entry window if original setup still holds. Manage open positions.",
        ),
        (
            14 * 60 + 30,
            "SLOW_DECAY",
            "Slow Decay",
            "var(--gold)",
            "bi-hourglass-split",
            "Theta increasing. Book profits on open trades. No fresh entries.",
        ),
        (
            15 * 60 + 30,
            "EXIT_ZONE",
            "Exit Zone",
            "var(--red)",
            "bi-flag-fill",
            "Exit ALL positions. Do NOT enter new trades this late.",
        ),
        (
            999 * 60,
            "CLOSED",
            "Market Closed",
            "var(--t3)",
            "bi-moon",
            "Market closed. Review today's trades and plan for tomorrow.",
        ),
    ]
    for cutoff, phase, label, color, icon, desc in phases:
        if t < cutoff:
            return {
                "phase": phase,
                "label": label,
                "color": color,
                "icon": icon,
                "desc": desc,
            }
    return {
        "phase": "CLOSED",
        "label": "Market Closed",
        "color": "var(--t3)",
        "icon": "bi-moon",
        "desc": "Market closed.",
    }


def missed_entry_recovery(
    current_premium: float, entry_hi: float, t1: float, direction: str, spot: float
) -> Optional[dict]:
    """
    When the premium has moved past the entry zone, suggest a re-entry
    level on pullback instead of just showing CHASE RISK.
    """
    if not current_premium or not entry_hi or current_premium <= entry_hi * 1.15:
        return None
    # Ideal re-entry: pull back into the upper half of the original entry zone
    re_lo = round(entry_hi * 0.98, 1)
    re_hi = round(entry_hi * 1.08, 1)
    return {
        "has_recovery": True,
        "re_entry_lo": re_lo,
        "re_entry_hi": re_hi,
        "message": f"Wait for premium to pull back to ₹{re_lo}–{re_hi} before entering. Do NOT chase.",
    }


# ─────────────────────────────────────────────────────────────────
# Main entry point
# ─────────────────────────────────────────────────────────────────


def _build_storm_day_signal(index: str) -> Optional[dict]:
    """
    #25 — Storm-Day / Overnight-OI pre-load.

    Phase A (pre-open): reads the last completed session's stored full option
    chain (OISnapshot) → evening structural lean (weight ±6).
    Phase B (live, confirmed): early-session storm confirmation (gap + no
    reclaim + velocity/break) → STRONG directional signal (weight ±12) that
    decisively flips the master engine toward PE/CE.
    """
    try:
        from marketdata.storm_day import sub_signal as _storm_sub_signal

        return _storm_sub_signal(index)
    except Exception as exc:
        logger.debug("storm_day sub_signal %s failed: %s", index, exc)
        return None


# ─────────────────────────────────────────────────────────────────
# compute_master_signal — aggregate all sub-signals
# ─────────────────────────────────────────────────────────────────


def compute_master_signal(
    index: str,
    spot: float,
    vix: float,
    pcr: Optional[float],
    max_pain: Optional[float],
    top_call_oi: list,
    top_put_oi: list,
    pivot: Optional[dict],
    dte: int,
    atm_ce_ltp: float,
    atm_pe_ltp: float,
    step: int,
    net_flow: Optional[float],
    live_pct: float,
    option_data: list,
    backtest_winrate: Optional[float] = None,
    gift_nifty_change_pct: Optional[float] = None,
    banknifty_change_pct: Optional[float] = None,
    ema20: Optional[float] = None,
    day_high: Optional[float] = None,
    day_low: Optional[float] = None,
    vp_data: Optional[dict] = None,  # FRVP: poc, vah, val from frvp_engine
    hist_ctx: Optional[dict] = None,  # 1-year historical context from MarketRecord
    vix_available: bool = True,  # False: no current India VIX → no VIX / IV-rank vote
) -> dict:
    """
    Aggregate all signals into a single master recommendation dict.
    Template-compatible: same keys as the old _compute_trade_decision() dict
    PLUS new keys: quality_grade, quality_label, quality_color,
                   ai_coach, no_trade_reason, why_bullets, net_score.
    """
    vix_f = float(vix or 15.0)
    pcr_f = float(pcr or 0)
    nf = float(net_flow or 0)
    atm = round(spot / step) * step if spot else 0

    # ── Collect sub-signals ──────────────────────────────────────
    # PCR with momentum-aware override: during strong intraday moves, PCR lags
    # OI prints by 15-30 min. Neutralize when either net change OR HOD pullback is large.
    _fall_from_hod = (
        (day_high - spot) / day_high * 100
        if day_high and spot and day_high > spot
        else 0.0
    )
    _rally_from_lod = (
        (spot - day_low) / day_low * 100 if day_low and spot and spot > day_low else 0.0
    )
    _pcr_sig = _build_pcr_signal(pcr_f)
    if (
        (live_pct <= -1.0 or _fall_from_hod >= 0.4)
        and _pcr_sig
        and _pcr_sig["bias"] == "BULLISH"
    ):
        _pcr_sig = _sig(
            "PCR",
            "pcr",
            "NEUTRAL",
            _pcr_sig["value"],
            f"PCR {pcr_f:.2f} bullish but overridden — spot {'-'+str(round(live_pct,1))+'%' if live_pct <= -1 else str(round(_fall_from_hod,1))+'% off HOD'} "
            f"(OI lags price by 15-30 min during sudden moves). Neutral.",
            0,
        )
    elif (
        (live_pct >= 1.0 or _rally_from_lod >= 0.4)
        and _pcr_sig
        and _pcr_sig["bias"] == "BEARISH"
    ):
        _pcr_sig = _sig(
            "PCR",
            "pcr",
            "NEUTRAL",
            _pcr_sig["value"],
            f"PCR {pcr_f:.2f} bearish but overridden — spot +{live_pct:.1f}% "
            f"(OI lags price by 15-30 min during sudden moves). Neutral.",
            0,
        )

    raw: list[Optional[dict]] = [
        _pcr_sig,
        # Missing VIX is not evidence: the default 15.0 used to read as a
        # "no-man's land" VIX value and an IV-rank BULLISH vote.
        _build_vix_signal(vix_f) if vix_available else _sig(
            "India VIX", "vix", "NEUTRAL", "N/A",
            "VIX unavailable — no current reading; VIX not scored.", 0),
        _build_iv_rank_signal(vix_f) if vix_available else None,
        _build_oi_signal(top_call_oi, top_put_oi, spot),
        _build_oi_change_signal(top_call_oi, top_put_oi, option_data),
        _build_maxpain_signal(float(max_pain) if max_pain else 0, spot),
        _build_pivot_signal(pivot, spot),
        _build_cpr_signal(pivot, spot),
        _build_fii_signal(nf),
        _build_momentum_signal(live_pct),
        _build_banknifty_signal(banknifty_change_pct),
        _build_global_cue_signal(gift_nifty_change_pct),
        _build_backtest_signal(backtest_winrate),
        _build_orderflow_signal(index),  # #13: CVD+Footprint+VWAP (live)
        _build_mtf_signal(index),  # #14: 5min+15min+daily EMA confluence
        _build_sensibull_signal(index),  # #15: unusual flow + IV percentile (paid)
        _build_intraday_velocity_signal(
            index, spot, day_high=day_high, day_low=day_low
        ),  # #16: HOD/LOD distance (fast fall/rally)
        _build_vp_signal(
            vp_data, spot, step
        ),  # #17: Volume Profile structure (POC/VAH/VAL)
        _build_hist_signal(hist_ctx, spot),  # #18: 1-year historical: EMA+FII+VIX+52W
        _build_us_markets_signal(),  # #19: Dow/S&P500/Nasdaq futures (global risk-off/on)
        _build_macro_news_signal(),  # #20: Fed/RBI/crude macro news sentiment
        _build_smc_signal(
            index, spot, step
        ),  # #21: SMC order blocks + liquidity sweeps
        _build_gex_signal(
            index, spot
        ),  # #22: Gamma Exposure — amplified vs dampened moves
        _build_trap_detection_signal(
            index
        ),  # #23: Bull/bear trap from failed breakouts
        _build_tre_signal(
            index
        ),  # #24: Trade Readiness Engine (MSE+IDE+VPIE consensus, second opinion)
        _build_storm_day_signal(index),  # #25: Storm-Day (overnight OI pre-load + live storm confirmation)
    ]
    signals = [s for s in raw if s is not None]

    # ── Score aggregation ────────────────────────────────────────
    bull_score = sum(1 for s in signals if s["bias"] == "BULLISH")
    bear_score = sum(1 for s in signals if s["bias"] == "BEARISH")
    net_score = sum(s["score"] for s in signals)

    # ── Score breakdown by category (Price Action / Derivatives / Market Structure)
    score_breakdown = {
        "price_action": sum(
            s["score"] for s in signals if s.get("key") in _PRICE_ACTION_KEYS
        ),
        "derivatives": sum(
            s["score"] for s in signals if s.get("key") in _DERIVATIVES_KEYS
        ),
        "market_structure": sum(
            s["score"] for s in signals if s.get("key") in _MARKET_STRUCTURE_KEYS
        ),
    }

    # Confidence = how decisive are the DIRECTIONAL signals (neutral signals carry no edge).
    _dir_abs = [
        abs(s["score"]) for s in signals if s["bias"] != "NEUTRAL" and s["score"] != 0
    ]
    _directional_max = sum(_dir_abs) or 1
    _raw_conf = abs(net_score) / _directional_max * 100 if _dir_abs else 0
    # Confidence caps based on signal count — prevents synthetic/weekend data inflation
    active_signals = len(
        [s for s in signals if s["bias"] != "NEUTRAL" and s["score"] != 0]
    )
    if active_signals < 2:
        _raw_conf = min(_raw_conf, 45)
    elif active_signals < 3:
        _raw_conf = min(_raw_conf, 65)
    conf_pct = min(100, round(_raw_conf))

    # PCR sweet spot is ALREADY scored inside _build_pcr_signal() (PCR ≥ 1.05
    # → bullish/put-writing, PCR ≤ 0.95 → bearish/call-writing). The old
    # +8 CE boost here treated PCR 0.7–0.9 as bullish, contradicting that
    # sub-signal scoring for the exact same input — the engine both punished
    # and rewarded the same PCR reading. PCR now contributes exactly once.

    # Wednesday penalty: mid-week reversals produce 17.6% WR (worst day)
    # Use IST to avoid UTC server returning wrong weekday before 5:30 AM IST.
    import pytz as _pytz_wed
    _ist_wed = _pytz_wed.timezone("Asia/Kolkata")
    _today_ist_weekday = dt.datetime.now(_ist_wed).weekday()
    if _today_ist_weekday == 2:
        conf_pct = max(0, conf_pct - 12)

    # Direction thresholds. Near-symmetric: the old -12 bearish bar (vs +5
    # bullish) was calibrated on outcome data later found corrupted (phantom
    # -100% losses, wrong-expiry BS pricing hit PE stats hardest) and it made
    # the engine sit NEUTRAL through full trend-down days (Jul 8: -1.56%,
    # zero TREND signals). PE stays slightly stricter (-6) because put buyers
    # also fight IV crush on bounces; real quality control is downstream —
    # EMA20 trend filter, 62% confidence floor, whipsaw + quality gates.
    if net_score > 5:
        direction = "BULLISH"
    elif net_score < -6:
        direction = "BEARISH"
    else:
        direction = "NEUTRAL"

    # ── Signals #15 + #16: AI Dual-Model Consensus ───────────────────────────
    # Claude Sonnet (paid, best reasoning) + Google Gemini Flash (free).
    # Both models get same data independently. Agreement = strong confirmation.
    # Disagreement = conflicting opinions = signals cancel each other → wait.
    _claude_sig = _build_ai_signal(
        index, direction, conf_pct, signals, spot, vix_f, pcr_f, live_pct
    )
    _gemini_sig = _build_gemini_signal(
        index, direction, conf_pct, signals, spot, vix_f, pcr_f, live_pct
    )

    # Consensus: if both models present, check if they agree
    if _claude_sig and _gemini_sig:
        c_bias = _claude_sig["bias"]
        g_bias = _gemini_sig["bias"]
        if c_bias != "NEUTRAL" and g_bias != "NEUTRAL" and c_bias != g_bias:
            # Models disagree — downgrade both to neutral (mixed AI opinion = wait)
            _claude_sig = _sig(
                "AI·Claude",
                "pattern",
                "NEUTRAL",
                _claude_sig["value"] + "⚡",
                f"Claude says {c_bias} but Gemini says {g_bias}. AI split — no edge.",
                0,
            )
            _gemini_sig = _sig(
                "AI·Gemini",
                "pattern",
                "NEUTRAL",
                _gemini_sig["value"] + "⚡",
                f"Gemini says {g_bias} but Claude says {c_bias}. AI split — wait.",
                0,
            )
            logger.info(
                "AI SPLIT for %s: Claude=%s Gemini=%s — both neutralised",
                index,
                c_bias,
                g_bias,
            )
        elif c_bias != "NEUTRAL" and g_bias != "NEUTRAL" and c_bias == g_bias:
            # Both agree — boost weights (consensus is stronger signal)
            logger.info("AI CONSENSUS for %s: both say %s", index, c_bias)

    # ── AI Advisory Shadow (P0 boundary: NEVER enters aggregation) ─────────
    # Claude Sonnet (paid, best reasoning) + Google Gemini Flash (free).
    # Both models get same data independently and provide advisory opinions.
    # AI output is stored in ai_shadow for UI display + audit ONLY. It must
    # never feed net_score, direction, confidence, eligibility, or execution.
    _claude_sig = _build_ai_signal(
        index, direction, conf_pct, signals, spot, vix_f, pcr_f, live_pct
    )
    _gemini_sig = _build_gemini_signal(
        index, direction, conf_pct, signals, spot, vix_f, pcr_f, live_pct
    )

    # Build advisory shadow record — mirrors tests/ai_shadow_helpers.py
    _present = [s for s in (_claude_sig, _gemini_sig) if s]
    if _claude_sig and _gemini_sig:
        _c_bias, _g_bias = _claude_sig["bias"], _gemini_sig["bias"]
        if _c_bias != "NEUTRAL" and _g_bias != "NEUTRAL" and _c_bias != _g_bias:
            _agreement = "DISAGREE"
        elif _c_bias != "NEUTRAL" and _g_bias != "NEUTRAL" and _c_bias == _g_bias:
            _agreement = "AGREE"
        else:
            # At least one NEUTRAL → treat as agreement on that NEUTRAL edge
            _agreement = "AGREE"
        logger.info(
            "AI %s for %s: Claude=%s Gemini=%s",
            _agreement, index, _c_bias, _g_bias,
        )
    elif _claude_sig or _gemini_sig:
        _agreement = "ONE_PRESENT"
    else:
        _agreement = "NONE"

    ai_shadow = {
        "advisory_only": True,
        "agreement": _agreement,
        "signals": _present,
        "available": len(_present),
        "providers": {},
    }
    # Always include both providers so callers don't need KeyError guards
    if _claude_sig:
        ai_shadow["providers"]["claude"] = {
            "direction": _claude_sig["bias"],
            "bias": _claude_sig["bias"],
            "score": _claude_sig["score"],
            "available": True,
        }
    else:
        ai_shadow["providers"]["claude"] = {"direction": None, "available": False}
    if _gemini_sig:
        ai_shadow["providers"]["gemini"] = {
            "direction": _gemini_sig["bias"],
            "bias": _gemini_sig["bias"],
            "score": _gemini_sig["score"],
            "available": True,
        }
    else:
        ai_shadow["providers"]["gemini"] = {"direction": None, "available": False}

    # AI signals are EXCLUDED from `signals` — direction/confidence/net_score
    # were computed above (lines 2715-2774) and are FINAL.  AI is advisory only.

    confidence = "HIGH" if conf_pct >= 65 else ("MEDIUM" if conf_pct >= 40 else "LOW")

    # ── Trend alignment filter (EMA + MACD from daily technicals) ───
    # A 15-year trader never fights the daily trend. CE entry requires
    # spot > EMA20; PE entry requires spot < EMA20.
    # Exception: bypass the EMA20 filter when intraday momentum is strong
    # (≥1.2% move). A sudden fall/rally IS the trend — EMA20 is too slow
    # to reflect it, so blocking here misses the best PE/CE entries.
    _trend_conflict = False
    _trend_conflict_reason = ""
    _strong_momentum = abs(live_pct) >= 1.2
    if ema20 and spot and not _strong_momentum:
        if direction == "BULLISH" and spot < ema20 * 0.998:
            _trend_conflict = True
            _gap_pct = round((ema20 - spot) / ema20 * 100, 1)
            _unblock_spot = int(ema20 * 0.998)
            _trend_conflict_reason = (
                f"CE blocked — spot {spot:,.0f} is {_gap_pct}% below EMA20 {ema20:,.0f}. "
                f"Buying calls against a downtrend needs 72% confidence (current: {conf_pct}%). "
                f"Need spot ≥ {_unblock_spot:,} or bull confidence ≥ 72%."
            )
        elif direction == "BEARISH" and spot > ema20 * 1.002:
            _trend_conflict = True
            _gap_pct = round((spot - ema20) / ema20 * 100, 1)
            _unblock_spot = int(ema20 * 1.002)
            _trend_conflict_reason = (
                f"PE blocked — spot {spot:,.0f} is {_gap_pct}% above EMA20 {ema20:,.0f}. "
                f"Buying puts against an uptrend needs 72% confidence (current: {conf_pct}%). "
                f"Need spot ≤ {_unblock_spot:,} or bear confidence ≥ 72%."
            )

    # ── Premium skew filter ───────────────────────────────────────
    # Don't buy PE when CE premium is > 1.6× PE (market makers pricing upside).
    # Don't buy CE when PE premium is > 1.6× CE (market makers pricing downside).
    _skew_conflict = False
    _skew_reason = ""
    if atm_ce_ltp > 0 and atm_pe_ltp > 0:
        _ce_pe_ratio = atm_ce_ltp / atm_pe_ltp
        if direction == "BEARISH" and _ce_pe_ratio > 1.6:
            _skew_conflict = True
            _skew_reason = (
                f"PE entry risky — CE ₹{atm_ce_ltp:.0f} vs PE ₹{atm_pe_ltp:.0f} "
                f"({_ce_pe_ratio:.1f}×). Market makers pricing significant upside."
            )
        elif direction == "BULLISH" and _ce_pe_ratio > 0 and (1 / _ce_pe_ratio) > 1.6:
            _skew_conflict = True
            _skew_reason = (
                f"CE entry risky — PE ₹{atm_pe_ltp:.0f} vs CE ₹{atm_ce_ltp:.0f} "
                f"({1/_ce_pe_ratio:.1f}×). Market makers pricing significant downside."
            )

    # ── No-trade check ────────────────────────────────────────────
    no_trade_reason: Optional[str] = None
    if vix_f > 26:
        no_trade_reason = (
            f"VIX {vix_f:.1f} is dangerously high — premiums are extremely "
            "expensive and IV crush risk is severe for option buyers."
        )
    elif direction == "NEUTRAL":
        no_trade_reason = (
            "No clear directional signal today. Signals are too mixed "
            "to risk capital with acceptable risk/reward."
        )
    elif dte == 0 and conf_pct < 68:
        no_trade_reason = (
            f"Expiry day with only {conf_pct}% signal confidence — "
            "time decay destroys low-probability options by afternoon."
        )
    elif _trend_conflict and conf_pct < 72:
        # Trend conflict only blocks when confidence is not overwhelming
        no_trade_reason = _trend_conflict_reason
    elif _skew_conflict and conf_pct < 65:
        no_trade_reason = _skew_reason
    # NOTE: directional + LOW confidence is NOT a no-trade.
    # Grade C/D handles this via capital sizing (smaller quantity).

    # ── Derivatives confirmation gate ────────────────────────────
    # Count derivatives signals that agree with the chosen direction.
    # Used for: Grade gate, confidence cap, TREND_ONLY warning.
    _deriv_confirming = sum(
        1
        for s in signals
        if s.get("key") in _DERIVATIVES_KEYS
        and s["bias"] not in ("NEUTRAL",)
        and s["score"] != 0
        and (
            (direction == "BULLISH" and s["bias"] == "BULLISH")
            or (direction == "BEARISH" and s["bias"] == "BEARISH")
        )
    )
    _deriv_conflicting = sum(
        1
        for s in signals
        if s.get("key") in _DERIVATIVES_KEYS
        and s["bias"] not in ("NEUTRAL",)
        and s["score"] != 0
        and (
            (direction == "BULLISH" and s["bias"] == "BEARISH")
            or (direction == "BEARISH" and s["bias"] == "BULLISH")
        )
    )

    # TREND_ONLY_SIGNAL: price action driving but derivatives not confirming
    _pa_aligned = any(
        s.get("key") in _PRICE_ACTION_KEYS
        and s["bias"] == direction.replace("NEUTRAL", "")
        for s in signals
    )
    trend_only_signal = (
        direction != "NEUTRAL" and _pa_aligned and _deriv_confirming == 0
    )

    # Confidence cap: if <2 derivatives confirm, cap at 65%
    # This prevents EMA+VIX alone from reaching Grade A
    if _deriv_confirming < 2:
        conf_pct = min(conf_pct, 65)

    # Recompute direction after potential conf_pct cap (scores unchanged, direction stable)
    # (direction doesn't change, only conf_pct is capped)

    # ── Quality grade ─────────────────────────────────────────────
    quality_grade, quality_label, quality_color = _quality_grade(conf_pct, vix_f, dte)

    # Derivatives gate: Grade A or A+ requires ≥2 derivatives confirming.
    # Without institutional confirmation, even strong EMA + low VIX = Grade B max.
    if quality_grade in ("A+", "A") and _deriv_confirming < 2:
        quality_grade = "B"
        quality_label = "Tradable Setup"
        quality_color = "var(--blue)"

    # Grade D with a clear direction → warn heavily but still trade (1-lot only)
    capital = capital_sizing(quality_grade)
    stability = market_stability_index(vix_f, pcr_f, live_pct, dte)

    # ── Dynamic targets (confidence-aware) ───────────────────────────────
    short_term_trade, long_term_trade = _dynamic_targets(
        direction,
        spot,
        atm,
        step,
        vix_f,
        dte,
        live_pct,
        index,
        atm_ce_ltp,
        atm_pe_ltp,
        conf_pct=conf_pct,
    )

    # ── Trigger / Avoid ───────────────────────────────────────────
    if direction == "BULLISH":
        trigger = (
            f"Enter {atm} CE after a 5-min green candle closing above "
            f"{round(spot * 1.002):,}. Confirm with rising volume."
        )
        avoid = (
            f"Avoid if spot falls below {round(spot * 0.995):,} or "
            f"VIX spikes above {vix_f + 3:.0f}."
        )
    elif direction == "BEARISH":
        trigger = (
            f"Enter {atm} PE after a 5-min red candle closing below "
            f"{round(spot * 0.998):,}. Confirm with rising volume."
        )
        avoid = (
            f"Avoid if spot recovers above {round(spot * 1.005):,} or "
            f"PCR rises back above 1.2."
        )
    else:
        trigger = (
            "Wait for a clear breakout above resistance or breakdown below "
            "support — confirmed with volume. Do not trade the range."
        )
        avoid = (
            "Avoid buying in sideways conditions — premium sellers have the "
            "advantage when direction is unclear."
        )

    # ── Timeframe / hold note ─────────────────────────────────────
    if dte == 0:
        timeframe = "Intraday only"
        hold_note = "Exit ALL by 2:45 PM. No overnight on expiry."
    elif dte <= 2:
        timeframe = "Intraday preferred"
        hold_note = "Book T1 before 2:30 PM. Near-expiry overnight is dangerous."
    elif dte <= 7:
        timeframe = "1–2 day hold"
        hold_note = "Can hold overnight if T1 not hit. Trail SL to entry after T1."
    else:
        timeframe = "2–5 day swing"
        hold_note = "Swing trade setup. Trail SL to entry after T1 hit."

    # ── Lot size (one lot notation for display) ───────────────────
    try:
        from marketdata.models import get_index_config
        lot = get_index_config(index)["lot_size"]
    except Exception:
        lot = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index, 65)

    # ── Watch levels ──────────────────────────────────────────────
    watch_levels = []
    if pivot:
        watch_levels = [
            {"label": "Pivot", "value": pivot["P"]},
            {"label": "R1", "value": pivot["R1"]},
            {"label": "S1", "value": pivot["S1"]},
        ]
    if max_pain:
        watch_levels.append({"label": "Max Pain", "value": int(max_pain)})

    # ── Lean direction (for NEUTRAL days — directional hint without trade) ──
    if net_score > 3:
        net_lean = "SLIGHT_BULLISH"
    elif net_score < -3:
        net_lean = "SLIGHT_BEARISH"
    else:
        net_lean = "NEUTRAL"

    # ── OI wall strikes for display ────────────────────────────────
    ce_wall_strike = top_call_oi[0]["strike"] if top_call_oi else None
    pe_wall_strike = top_put_oi[0]["strike"] if top_put_oi else None

    # ── Trigger levels: price that would likely flip the signal ────
    bear_trigger_price = pivot["S1"] if pivot else round(spot * 0.99 / step) * step
    bull_trigger_price = pivot["R1"] if pivot else round(spot * 1.01 / step) * step
    bear_trigger_hint = (
        f"Break below {bear_trigger_price:,} (S1) with volume → BUY PE signal"
    )
    bull_trigger_hint = f"Break above {bull_trigger_price:,} (R1) with volume + PCR > 1.15 → BUY CE signal"

    # ── AI narrative ──────────────────────────────────────────────
    ai_coach_text = _ai_coach(
        direction, signals, vix_f, pcr_f, dte, live_pct, no_trade_reason
    )

    # ── Why bullets ───────────────────────────────────────────────
    why_bullets = []
    for s in signals:
        why_bullets.append(
            {
                "label": s["name"],
                "text": s["reason"],
                "positive": s["bias"] == "BULLISH",
                "negative": s["bias"] == "BEARISH",
                "neutral": s["bias"] == "NEUTRAL",
                "icon": (
                    "bi-check-circle-fill"
                    if s["bias"] == "BULLISH"
                    else (
                        "bi-x-circle-fill"
                        if s["bias"] == "BEARISH"
                        else "bi-dash-circle-fill"
                    )
                ),
                "value": s["value"],
            }
        )

    return {
        # Core (backward-compatible keys)
        "direction": direction,
        "confidence": confidence,
        "conf_pct": conf_pct,
        "timeframe": timeframe,
        "hold_note": hold_note,
        "bull_score": bull_score,
        "bear_score": bear_score,
        "signals": signals,
        "short_term_trade": short_term_trade,
        "long_term_trade": long_term_trade,
        "watch_levels": watch_levels,
        "trigger": trigger,
        "avoid": avoid,
        "atm": atm,
        "lot": lot,
        "dte": dte,
        "vix": vix_f,
        # New keys
        "net_score": net_score,
        "quality_grade": quality_grade,
        "quality_label": quality_label,
        "quality_color": quality_color,
        "no_trade_reason": no_trade_reason,
        "ai_coach": ai_coach_text,
        "why_bullets": why_bullets,
        "capital_sizing": capital,
        "stability": stability,
        # Lean + trigger levels (used by SKIP card on NEUTRAL days)
        "net_lean": net_lean,
        "ce_wall_strike": ce_wall_strike,
        "pe_wall_strike": pe_wall_strike,
        "bear_trigger_price": bear_trigger_price,
        "bull_trigger_price": bull_trigger_price,
        "bear_trigger_hint": bear_trigger_hint,
        "bull_trigger_hint": bull_trigger_hint,
        # Derivatives quality gate (new)
        "trade_side": (
            "CE" if direction == "BULLISH" else ("PE" if direction == "BEARISH" else "")
        ),
        "score_breakdown": score_breakdown,
        "trend_only_signal": trend_only_signal,
        "deriv_confirmed": _deriv_confirming,
        "deriv_conflicting": _deriv_conflicting,
        "ai_shadow": ai_shadow,
    }


# ─────────────────────────────────────────────────────────────────
# Single public API — reads data_cache and computes full signal
# Used by: views.py, accounts/tasks.py (Telegram), alert_engine.py
# ─────────────────────────────────────────────────────────────────


def generate_trade_signal_for_index(index: str) -> Optional[dict]:
    """
    One-call entry point. Reads the live data cache (populated every 3s by
    the Angel One background thread), runs compute_master_signal, and returns
    a fully-enriched signal dict — or None when market is closed / no data.

    Returned dict includes all compute_master_signal keys PLUS:
      index, spot, atm, step, atm_ce_ltp, atm_pe_ltp, vix, pcr, dte, expiry,
      strike  (chosen strike for the recommended direction),
      entry_lo, entry_hi, stop_loss, target1, target2,
      scenarios  (list of 3 trade scenario dicts for the UI),
      confidence_score  (0-100 int, same as conf_pct),
    """
    import datetime as _dt
    import pytz as _pytz

    # ── Data from live cache ──────────────────────────────────────
    try:
        from optionchain import data_cache as _dc
        from optionchain.services import STEP_MAP, _expiry_list, _next_expiry
    except Exception:
        return None

    dc = _dc.get(index)
    if not dc or not dc.get("spot"):
        return None

    # Staleness guard: reject data older than 2 minutes. Stale cache (WebSocket
    # disconnect, API outage) produces wrong signals based on old prices.
    try:
        _cache_age_s = _dc.get_age(index)
        if _cache_age_s > 120:
            logger.warning(
                "generate_trade_signal_for_index: %s cache is %.0fs old (>2min) — "
                "refusing to generate signal on stale data",
                index, _cache_age_s,
            )
            return None
    except Exception:
        pass  # get_age may fail on first run; allow through

    spot = float(dc["spot"])
    # VIX only when the cache shows a current, provider-sourced reading
    # (optionchain/vix.py). Otherwise the engine's existing 15.0 default is
    # used, as before for missing VIX — and the signal says so (vix_status).
    from optionchain import vix as _vixmod

    vix, vix_status = _vixmod.for_decision(dc, 15.0)
    if vix_status != _vixmod.AVAILABLE:
        logger.warning(
            "generate_trade_signal_for_index: %s VIX %s — VIX-based checks use the engine default %.1f",
            index, vix_status, vix,
        )
    # Use explicit None check so PCR=0.0 doesn't silently default to neutral 1.0
    _pcr_raw = dc.get("pcr")
    pcr = float(_pcr_raw) if _pcr_raw is not None else 1.0
    max_pain = float(dc.get("max_pain") or 0)
    step = STEP_MAP.get(index, 50)
    _today = _dt.date.today()
    expiry_list = _expiry_list(index)
    expiry = dc.get("expiry") or expiry_list[0]
    chain = dc.get("chain", {})

    # DTE — the real days-to-expiry of the contract actually being traded.
    # Previously swapped to next week's expiry when dte==0 ("so signal stays
    # actionable"), but atm_ce_ltp/atm_pe_ltp below still come from today's
    # real, fast-decaying chain — feeding the swapped dte=7 into
    # _dynamic_targets() meant the dedicated tight expiry-day stop (10% SL)
    # never engaged; a normal-week ~15-18% stop was used on a same-day-expiry
    # option instead. Keep dte truthful so the existing dte==0 branches
    # (tight SL, quality-grade penalty, "exit by 2:45pm" note) actually apply.
    try:
        exp_date = _dt.datetime.strptime(expiry, "%d-%b-%Y").date()
        dte = max((exp_date - _today).days, 0)
    except Exception:
        dte = 7

    atm = round(spot / step) * step
    atm_row = chain.get(atm, chain.get(atm + step, chain.get(atm - step, {})))
    atm_ce_ltp = float(atm_row.get("ce", 0) or 0)
    atm_pe_ltp = float(atm_row.get("pe", 0) or 0)
    atm_iv = float(atm_row.get("ce_iv") or dc.get("atm_iv") or vix)

    # OI walls — format as dicts compatible with _build_oi_signal
    ce_wall = int(dc.get("ce_wall") or 0)
    pe_wall = int(dc.get("pe_wall") or 0)
    top_call_oi = (
        [{"strike": ce_wall, "oi": dc.get("total_call_oi", 0)}] if ce_wall else []
    )
    top_put_oi = (
        [{"strike": pe_wall, "oi": dc.get("total_put_oi", 0)}] if pe_wall else []
    )

    # Live % change (day trend)
    live_pct = float(dc.get("change_pct") or 0)

    # Day high/low — try DC cache first, then yfinance (cached 5 min) as fallback
    _day_high: Optional[float] = None
    _day_low: Optional[float] = None
    try:
        _dh = dc.get("day_high")
        _dl = dc.get("day_low")
        if _dh and float(_dh) > 0:
            _day_high = float(_dh)
        if _dl and float(_dl) > 0:
            _day_low = float(_dl)
    except Exception:
        pass
    if not _day_high or not _day_low:
        try:
            from django.core.cache import cache as _hlcache

            _TICKER = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
            _hl_key = f"intraday_hl:{index}"
            _hl = _hlcache.get(_hl_key)
            if not _hl:
                import yfinance as _yf

                _df = _yf.download(
                    _TICKER.get(index, "^NSEI"),
                    period="1d",
                    interval="5m",
                    progress=False,
                    auto_adjust=True,
                )
                if not _df.empty:
                    _hl = {
                        "high": float(_df["High"].max()),
                        "low": float(_df["Low"].min()),
                    }
                    _hlcache.set(_hl_key, _hl, timeout=300)
            if _hl:
                _day_high = _day_high or _hl.get("high")
                _day_low = _day_low or _hl.get("low")
        except Exception:
            pass

    # FII net flow (best-effort from cached market data)
    net_flow = 0.0
    try:
        from django.core.cache import cache as _djcache

        net_flow = float(_djcache.get("fii_net_flow", 0) or 0)
    except Exception:
        pass

    # Backtest winrate from cache
    backtest_wr = None
    try:
        from django.core.cache import cache as _djcache2

        backtest_wr = _djcache2.get(f"backtest_wr_{index}")
        if backtest_wr is not None:
            backtest_wr = float(backtest_wr)
    except Exception:
        pass

    # ── EMA20 from daily technicals (trend alignment filter) ─────
    _ema20 = None
    try:
        from django.core.cache import cache as _teccache

        _tech = _teccache.get(f"nightplan:candles:{index}")
        if _tech:
            from marketdata.night_engine import _compute_technicals

            _ema20 = _compute_technicals(_tech).get("ema20")
        if not _ema20:
            # Fallback: read from dc signal field
            _sig_dc = dc.get("signal") or {}
            _raw_ema = _sig_dc.get("ema20")
            _ema20 = float(_raw_ema) if _raw_ema and float(_raw_ema) > 0 else None
    except Exception:
        pass

    # ── Gift Nifty / global cue estimate ─────────────────────────
    gift_pct: Optional[float] = None
    try:
        from marketdata.views import _fetch_global_markets, _gift_nifty_live

        _gm = _fetch_global_markets()
        gift_pct, _ = _gift_nifty_live(live_pct, _gm)
    except Exception:
        pass
    if gift_pct is None and abs(live_pct) >= 0.3:
        gift_pct = live_pct  # fallback: use actual day change

    # ── Volume Profile (FRVP) — 5-day POC/VAH/VAL ───────────────
    _vp_data: Optional[dict] = None
    try:
        from marketdata.frvp_engine import compute_frvp_cached

        _vp_data = compute_frvp_cached(index, days=5, ttl=3600)
    except Exception:
        pass

    # ── Historical context — 1-year EMA/FII/VIX/52W ─────────────
    _hist_ctx: Optional[dict] = None
    try:
        from marketdata.historical_context import get_historical_context

        _hist_ctx = get_historical_context(index)
    except Exception:
        pass

    # ── Previous day OHLC → CPR + Pivot ─────────────────────────
    _pivot: Optional[dict] = None
    try:
        from marketdata.models import MarketRecord as _MR

        _pr = _MR.objects.filter(index=index, interval="1d").order_by("-date").first()
        if _pr and _pr.high and _pr.low and _pr.close:
            _h, _lo, _c = float(_pr.high), float(_pr.low), float(_pr.close)
            _P = (_h + _lo + _c) / 3
            _bc_raw = (_h + _lo) / 2
            _tc_raw = 2 * _P - _bc_raw
            _TC = max(_tc_raw, _bc_raw)
            _BC = min(_tc_raw, _bc_raw)
            _w = _TC - _BC
            _wp = round(_w / _P * 100, 3)
            _pivot = {
                "date": _pr.date,
                "high": round(_h, 0),
                "low": round(_lo, 0),
                "close": round(_c, 0),
                "P": round(_P, 0),
                "TC": round(_TC, 0),
                "BC": round(_BC, 0),
                "width": round(_w, 0),
                "width_pct": _wp,
                "is_narrow": _wp < 0.15,
                "is_wide": _wp > 0.40,
                "R1": round(2 * _P - _lo, 0),
                "R2": round(_P + (_h - _lo), 0),
                "R3": round(_h + 2 * (_P - _lo), 0),
                "S1": round(2 * _P - _h, 0),
                "S2": round(_P - (_h - _lo), 0),
                "S3": round(_lo - 2 * (_h - _P), 0),
            }
            if spot:
                _tc, _bc = _pivot["TC"], _pivot["BC"]
                if spot > _tc:
                    _pivot["cpr_position"] = "ABOVE_CPR"
                    _pivot["cpr_bias"] = "BULLISH"
                    _pivot["cpr_label"] = f"Above TC {_tc:,.0f}"
                elif spot < _bc:
                    _pivot["cpr_position"] = "BELOW_CPR"
                    _pivot["cpr_bias"] = "BEARISH"
                    _pivot["cpr_label"] = f"Below BC {_bc:,.0f}"
                else:
                    _pivot["cpr_position"] = "INSIDE_CPR"
                    _pivot["cpr_bias"] = "NEUTRAL"
                    _pivot["cpr_label"] = f"Inside CPR {_bc:,.0f}–{_tc:,.0f}"
    except Exception as _pe:
        logger.debug("CPR pivot build failed for %s: %s", index, _pe)

    # ── Run master signal ─────────────────────────────────────────
    signal = compute_master_signal(
        index=index,
        spot=spot,
        vix=vix,
        vix_available=(vix_status == _vixmod.AVAILABLE),
        pcr=pcr,
        max_pain=max_pain,
        top_call_oi=top_call_oi,
        top_put_oi=top_put_oi,
        pivot=_pivot,
        dte=dte,
        atm_ce_ltp=atm_ce_ltp,
        atm_pe_ltp=atm_pe_ltp,
        step=step,
        net_flow=net_flow,
        live_pct=live_pct,
        gift_nifty_change_pct=gift_pct,
        ema20=_ema20,
        option_data=[],
        backtest_winrate=backtest_wr,
        day_high=_day_high,
        day_low=_day_low,
        vp_data=_vp_data,
        hist_ctx=_hist_ctx,
    )

    direction = signal["direction"]  # BULLISH / BEARISH / NEUTRAL

    # NEUTRAL = no edge → return a WAIT signal (not None) so the daily setup
    # page shows WAIT instead of falling back to a stale cached BUY CE/PE.
    if direction == "NEUTRAL":
        _signals = signal.get("signals", [])
        _bsc = sum(1 for s in _signals if s.get("bias") == "BULLISH")
        _brc = sum(1 for s in _signals if s.get("bias") == "BEARISH")
        return {
            "index": index,
            "spot": spot,
            "direction": "NEUTRAL",
            "trade_side": "",
            "trade_action": "WAIT",
            "conf_pct": int(signal.get("conf_pct", 0) or 0),
            "quality_grade": "D",
            "quality_label": "Conflicting — Wait",
            "no_trade_reason": "Conflicting signals — no clear direction",
            "ai_coach": signal.get("ai_coach") or "Conflicting signals — stay out.",
            "bull_score": _bsc,
            "bear_score": _brc,
            "net_lean": "NEUTRAL",
            "net_score": signal.get("net_score", 0),
            "signals": _signals,
            "why_bullets": signal.get("why_bullets", []),
            "score_breakdown": signal.get("score_breakdown", {}),
            "trend_only_signal": signal.get("trend_only_signal", False),
            "deriv_confirmed": signal.get("deriv_confirmed", 0),
        }

    # ── Strike + premium selection ────────────────────────────────
    if direction == "BULLISH":
        premium = atm_ce_ltp or 0
        strike = atm
        opp_premium = atm_pe_ltp or 0
        opp_strike = atm
        trade_side = "CE"
        opp_side = "PE"
        reversal_trigger = f"Spot breaks below {atm - step:,}"
    else:  # BEARISH
        premium = atm_pe_ltp or 0
        strike = atm
        opp_premium = atm_ce_ltp or 0
        opp_strike = atm
        trade_side = "PE"
        opp_side = "CE"
        reversal_trigger = f"Spot breaks above {atm + step:,}"

    if premium < 1:
        logger.warning(
            "compute_master_signal(%s): premium=%.2f < 1 for %s %s — no ATM LTP, skipping signal",
            index,
            premium,
            direction,
            trade_side,
        )
        return None

    # ── SL / Targets (from master signal dynamic_targets) ─────────
    # NOTE: _dynamic_targets._build() stores SL under key "sl" (not "stop_loss")
    st = signal.get("short_term_trade") or {}
    entry_lo = float(st.get("entry_lo") or round(premium * 0.96, 1))
    entry_hi = float(st.get("entry_hi") or round(premium * 1.04, 1))
    stop_loss = float(st.get("sl") or st.get("stop_loss") or round(premium * 0.85, 1))
    target1 = float(st.get("t1") or round(premium * 1.18, 1))
    target2 = float(st.get("t2") or round(premium * 1.34, 1))

    # ── 3 Scenarios ───────────────────────────────────────────────
    conf_pct = signal.get("conf_pct", 50)
    grade = signal.get("quality_grade", "C")

    # Approximate wait times for each scenario
    ist_tz = _pytz.timezone("Asia/Kolkata")
    now_ist = _dt.datetime.now(ist_tz)
    # Next 15-min bar
    mins_into_bar = now_ist.minute % 15
    wait_pullback_min = max(5, 15 - mins_into_bar)
    # Next 30-min assessment
    wait_next_min = max(10, 30 - now_ist.minute % 30)

    pullback_entry_lo = round(entry_lo * 0.82, 1)
    pullback_entry_hi = round(entry_hi * 0.88, 1)

    scenarios = [
        {
            "num": 1,
            "label": "NOW",
            "sublabel": "Best entry if premium is in zone",
            "action": f"BUY {trade_side}",
            "strike": strike,
            "side": trade_side,
            "entry_lo": entry_lo,
            "entry_hi": entry_hi,
            "stop_loss": stop_loss,
            "target1": target1,
            "target2": target2,
            "wait": "Enter immediately",
            "wait_min": 0,
            "condition": f"Premium in ₹{entry_lo}–₹{entry_hi} range",
            "color": "green",
            "grade": grade,
            "active": True,
        },
        {
            "num": 2,
            "label": "PULLBACK",
            "sublabel": "Wait for cheaper entry",
            "action": f"BUY {trade_side}",
            "strike": strike,
            "side": trade_side,
            "entry_lo": pullback_entry_lo,
            "entry_hi": pullback_entry_hi,
            "stop_loss": round(pullback_entry_hi * 0.65, 1),
            "target1": round(pullback_entry_hi * 1.55, 1),
            "target2": round(pullback_entry_hi * 2.10, 1),
            "wait": f"~{wait_pullback_min}–{wait_pullback_min + 10} min",
            "wait_min": wait_pullback_min,
            "condition": f"If premium dips to ₹{pullback_entry_lo}–₹{pullback_entry_hi}",
            "color": "blue",
            "grade": "B",
            "active": False,
        },
        {
            "num": 3,
            "label": "REVERSAL",
            "sublabel": "Counter-trade if market flips",
            "action": f"BUY {opp_side}",
            "strike": opp_strike,
            "side": opp_side,
            "entry_lo": round(opp_premium * 0.92, 1),
            "entry_hi": round(opp_premium * 1.08, 1),
            "stop_loss": round(opp_premium * 0.75, 1),
            "target1": round(opp_premium * 1.50, 1),
            "target2": round(opp_premium * 2.00, 1),
            "wait": f"~{wait_next_min}–{wait_next_min + 15} min",
            "wait_min": wait_next_min,
            "condition": reversal_trigger,
            "color": "orange",
            "grade": "C",
            "active": False,
        },
    ]

    signal_instrument_key = ""
    signal_exchange_segment = ""
    try:
        signal_row = chain.get(int(strike), {}) or {}
        signal_instrument_key = str(
            signal_row.get(
                "call_instrument_key" if trade_side == "CE" else "put_instrument_key"
            )
            or ""
        ).strip()
        if "|" in signal_instrument_key:
            signal_exchange_segment = signal_instrument_key.split("|", 1)[0]
    except Exception:
        pass

    signal.update(
        {
            "index": index,
            "spot": spot,
            "atm": atm,
            "step": step,
            "atm_ce_ltp": atm_ce_ltp,
            "atm_pe_ltp": atm_pe_ltp,
            "vix": vix,
            "vix_status": vix_status,
            "pcr": pcr,
            "dte": dte,
            "expiry": expiry,
            "instrument_key": signal_instrument_key,
            "exchange_segment": signal_exchange_segment,
            "trade_side": trade_side,
            "strike": strike,
            "premium": premium,
            "entry_lo": entry_lo,
            "entry_hi": entry_hi,
            "stop_loss": stop_loss,
            "target1": target1,
            "target2": target2,
            "confidence_score": conf_pct,
            "scenarios": scenarios,
            "atm_iv": atm_iv,
        }
    )

    # ── Range Oscillation Zones ───────────────────────────────────
    try:
        _ce_wall = int(top_call_oi[0]["strike"]) if top_call_oi else 0
        _pe_wall = int(top_put_oi[0]["strike"]) if top_put_oi else 0
        range_zones = compute_range_zones(
            spot=spot,
            step=step,
            day_high=_day_high,
            day_low=_day_low,
            max_pain=max_pain or 0,
            ce_wall=_ce_wall,
            pe_wall=_pe_wall,
            atm_ce_ltp=atm_ce_ltp,
            atm_pe_ltp=atm_pe_ltp,
            vix=vix,
            dte=dte,
        )
        signal["range_zones"] = range_zones
    except Exception:
        signal["range_zones"] = None

    # ML Signal Enhancement — feature-based confidence adjustment (Phase 5)
    try:
        from marketdata.services.ml_signal_enhancer import enhance_signal as _ml_enhance
        signal = _ml_enhance(signal, index)
    except Exception:
        pass  # non-fatal; signal works fine without ML layer

    return signal
