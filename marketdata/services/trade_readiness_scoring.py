"""
Trade Readiness Engine — pure scoring functions.

All functions take plain numbers and return (score: int, detail: str).
No I/O, no DB, no cache — fully unit-testable.

Pillars (total max = 100 pts):
  1. VIX Condition          0-15  direction-agnostic
  2. PCR Signal             0-15  direction-adjusted
  3. OI Build-up            0-15  direction-adjusted
  4. Market Structure       0-20  MSS + TRS + events
  5. Volume Profile (VPIE)  0-15  direction-adjusted
  6. Institutional (IDE)    0-10  direction-adjusted
  7. Momentum               0-10  direction-adjusted
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# 1 · VIX  (0-15 pts, direction-agnostic)
# ─────────────────────────────────────────────────────────────────────────────


def score_vix(vix: float) -> Tuple[int, str]:
    """VIX level → 0-15 pts. Lower VIX = cheaper premiums = better for buyers."""
    if vix <= 0:
        return 7, "VIX unavailable — neutral"
    if vix < 13:
        return 15, f"VIX {vix:.1f} — ultra-low fear, ideal option-buying environment"
    if vix < 15:
        return 12, f"VIX {vix:.1f} — low volatility, favorable premium"
    if vix < 18:
        return 8, f"VIX {vix:.1f} — moderate vol, standard risk"
    if vix < 20:
        return 4, f"VIX {vix:.1f} — elevated VIX, tighten size"
    if vix < 25:
        return 2, f"VIX {vix:.1f} — high fear, premium decay accelerates"
    return 0, f"VIX {vix:.1f} — extreme fear, avoid buying options"


# ─────────────────────────────────────────────────────────────────────────────
# 2 · PCR  (0-15 pts, direction-adjusted)
# ─────────────────────────────────────────────────────────────────────────────


def _pcr_score_table(pcr_adj: float) -> int:
    if pcr_adj >= 1.5:
        return 15
    if pcr_adj >= 1.2:
        return 12
    if pcr_adj >= 0.9:
        return 8
    if pcr_adj >= 0.7:
        return 4
    return 0


def score_pcr(pcr: float, direction: str = "BULLISH") -> Tuple[int, str]:
    """
    PCR (Put-Call Ratio) → 0-15 pts.

    BULLISH: high PCR (put-heavy) = extreme fear = contrarian buy signal.
    BEARISH: low PCR (call-heavy) = extreme greed = contrarian sell signal.
    """
    if pcr <= 0:
        return 7, "PCR unavailable — neutral"

    pcr_adj = pcr if direction != "BEARISH" else (1.9 - pcr)  # flip for bears

    s = _pcr_score_table(pcr_adj)

    if direction == "BEARISH":
        labels = {
            15: f"PCR {pcr:.2f} — extreme call-writing signals market topping",
            12: f"PCR {pcr:.2f} — call-heavy, bearish pressure confirmed",
            8: f"PCR {pcr:.2f} — balanced OI, neutral",
            4: f"PCR {pcr:.2f} — put-heavy, caution for bears",
            0: f"PCR {pcr:.2f} — extreme put-writing, market bottoming — fade bear thesis",
        }
    else:
        labels = {
            15: f"PCR {pcr:.2f} — extreme put-writing, market bottoming",
            12: f"PCR {pcr:.2f} — put-heavy, bullish contrarian signal",
            8: f"PCR {pcr:.2f} — balanced OI, neutral",
            4: f"PCR {pcr:.2f} — call-heavy, caution for bulls",
            0: f"PCR {pcr:.2f} — extreme call-writing, bearish pressure — fade bull thesis",
        }
    return s, labels[s]


# ─────────────────────────────────────────────────────────────────────────────
# 3 · OI Build-up  (0-15 pts, direction-adjusted)
# ─────────────────────────────────────────────────────────────────────────────

_OI_BULL_SCORES: Dict[str, Tuple[int, str]] = {
    "LONG_BUILDUP": (15, "Long build-up — buyers adding as price rises"),
    "SHORT_COVERING": (12, "Short covering — bears exiting, supply removed"),
    "UNCHANGED": (7, "OI unchanged — no directional commitment"),
    "LONG_UNWINDING": (3, "Long unwinding — longs profit-taking"),
    "SHORT_BUILDUP": (0, "Short build-up — institutional shorts adding"),
}
_OI_BEAR_SCORES: Dict[str, Tuple[int, str]] = {
    "SHORT_BUILDUP": (15, "Short build-up — sellers adding conviction"),
    "LONG_UNWINDING": (12, "Long unwinding — bulls exiting, demand removed"),
    "UNCHANGED": (7, "OI unchanged — no directional commitment"),
    "SHORT_COVERING": (3, "Short covering — bear supply removal, caution"),
    "LONG_BUILDUP": (0, "Long build-up — bull strength counters bear thesis"),
}


def score_oi_buildup(buildup_type: str, direction: str = "BULLISH") -> Tuple[int, str]:
    """OI build-up classification → 0-15 pts, direction-adjusted."""
    table = _OI_BULL_SCORES if direction != "BEARISH" else _OI_BEAR_SCORES
    return table.get(buildup_type, (7, f"OI build-up unknown: {buildup_type}"))


# ─────────────────────────────────────────────────────────────────────────────
# 4 · Market Structure  (0-20 pts)
# ─────────────────────────────────────────────────────────────────────────────


def score_market_structure(
    mss: int,
    trs: int,
    ibs: int,
    has_bos: bool,
    has_choch: bool,
    has_trap: bool,
) -> Tuple[int, str]:
    """
    Market Structure Engine outputs → 0-20 pts.

    mss = Market Structure Score (0-100, clarity of trend)
    trs = Trade Readiness Score  (0-100, MSE-internal readiness)
    ibs = Institutional Bias Score (0-100, directional bias)
    """
    # Base: weighted blend of MSS (structural clarity) and TRS (execution readiness)
    base = round((mss * 0.35 + trs * 0.65) * 0.15)  # 0-15 pts

    # Bias bonus: strong directional conviction from IBS
    bias_strength = abs(ibs - 50)  # 0-50
    bias_bonus = round(bias_strength / 50 * 3)  # 0-3 pts

    # Structural event adjustments
    event_adj = 0
    notes: List[str] = []
    if has_bos:
        event_adj += 2
        notes.append("BOS confirmed +2")
    if has_choch:
        event_adj += 1
        notes.append("CHOCH signal +1")
    if has_trap:
        event_adj -= 8
        notes.append("ACTIVE TRAP -8")

    score = max(0, min(20, base + bias_bonus + event_adj))

    detail = f"MSS {mss}/100 · TRS {trs}/100 · IBS {ibs}/100"
    if notes:
        detail += " · " + ", ".join(notes)

    return score, detail


# ─────────────────────────────────────────────────────────────────────────────
# 5 · Volume Profile / VPIE  (0-15 pts, direction-adjusted)
# ─────────────────────────────────────────────────────────────────────────────


def score_vpie(
    current_price: float,
    vah: Optional[float],
    poc: Optional[float],
    val: Optional[float],
    direction: str = "BULLISH",
) -> Tuple[int, str]:
    """
    Price position within session's Volume Profile → 0-15 pts.

    BULLISH: above VAH = 15 (strong buyer control).
    BEARISH: below VAL = 15 (strong seller control).
    """
    if not (vah and poc and val and current_price > 0):
        return 7, "Volume profile unavailable — neutral"

    if direction == "BEARISH":
        # Flip: above VAH = bad for bears, below VAL = good
        if current_price < val:
            return 15, f"Price {current_price:.0f} below VAL {val:.0f} — seller control"
        if current_price < poc:
            return (
                12,
                f"Price {current_price:.0f} in lower value area [VAL {val:.0f} – POC {poc:.0f}]",
            )
        if abs(current_price - poc) / poc < 0.002:
            return 8, f"Price {current_price:.0f} at POC {poc:.0f} — decision zone"
        if current_price < vah:
            return (
                4,
                f"Price {current_price:.0f} in upper value area [POC {poc:.0f} – VAH {vah:.0f}]",
            )
        return (
            0,
            f"Price {current_price:.0f} above VAH {vah:.0f} — buyer control, counters bear thesis",
        )
    else:
        if current_price > vah:
            return (
                15,
                f"Price {current_price:.0f} above VAH {vah:.0f} — buyer in full control",
            )
        if current_price > poc:
            return (
                12,
                f"Price {current_price:.0f} in upper value area [POC {poc:.0f} – VAH {vah:.0f}]",
            )
        if abs(current_price - poc) / poc < 0.002:
            return 8, f"Price {current_price:.0f} at POC {poc:.0f} — decision zone"
        if current_price > val:
            return (
                4,
                f"Price {current_price:.0f} in lower value area [VAL {val:.0f} – POC {poc:.0f}]",
            )
        return 0, f"Price {current_price:.0f} below VAL {val:.0f} — seller control"


# ─────────────────────────────────────────────────────────────────────────────
# 6 · Institutional Alignment / IDE  (0-10 pts, direction-adjusted)
# ─────────────────────────────────────────────────────────────────────────────


def score_institutional(ide_score: int, direction: str = "BULLISH") -> Tuple[int, str]:
    """
    Institutional Data Engine score (0-100) → 0-10 pts.
    IDE score >50 = net institutional bullish.
    """
    if direction == "BEARISH":
        # For bears: low IDE (bearish institutional) = aligned
        ide_adj = 100 - ide_score
    else:
        ide_adj = ide_score

    if ide_adj >= 75:
        return (
            10,
            f"Institutional strongly {'bullish' if direction != 'BEARISH' else 'bearish'} (IDE {ide_score}/100)",
        )
    if ide_adj >= 60:
        return (
            8,
            f"Institutional {'bullish' if direction != 'BEARISH' else 'bearish'} (IDE {ide_score}/100)",
        )
    if ide_adj >= 45:
        return 5, f"Institutional neutral (IDE {ide_score}/100)"
    if ide_adj >= 30:
        return (
            2,
            f"Institutional {'bearish' if direction != 'BEARISH' else 'bullish'} — against direction (IDE {ide_score}/100)",
        )
    return (
        0,
        f"Institutional strongly {'bearish' if direction != 'BEARISH' else 'bullish'} — strongly against direction (IDE {ide_score}/100)",
    )


# ─────────────────────────────────────────────────────────────────────────────
# 7 · Momentum  (0-10 pts, direction-adjusted)
# ─────────────────────────────────────────────────────────────────────────────


def score_momentum(
    price_change_pct: float, direction: str = "BULLISH"
) -> Tuple[int, str]:
    """
    Intraday momentum (% change from prev close) → 0-10 pts.
    BULLISH: positive change is aligned. BEARISH: negative change is aligned.
    """
    pct = price_change_pct if direction != "BEARISH" else -price_change_pct

    if pct > 1.5:
        return (
            10,
            f"Strong momentum +{price_change_pct:.2f}% — {'bulls' if direction == 'BULLISH' else 'bears'} in control",
        )
    if pct > 0.8:
        return (
            8,
            f"Momentum {price_change_pct:+.2f}% — aligned with {direction.lower()} thesis",
        )
    if pct > 0.3:
        return 6, f"Mild momentum {price_change_pct:+.2f}% — directional"
    if pct > -0.3:
        return 5, f"Flat momentum {price_change_pct:+.2f}% — no conviction"
    if pct > -0.8:
        return 3, f"Momentum {price_change_pct:+.2f}% — opposing direction"
    if pct > -1.5:
        return 1, f"Momentum {price_change_pct:+.2f}% — strongly opposing"
    return 0, f"Momentum {price_change_pct:+.2f}% — directional reversal underway"


# ─────────────────────────────────────────────────────────────────────────────
# Direction Detection
# ─────────────────────────────────────────────────────────────────────────────


def determine_direction(
    mse_structure: str,
    mse_ibs: int,
    ide_score: int,
) -> str:
    """
    Determine dominant trade direction from MSE + IDE consensus.

    Returns: BULLISH | BEARISH | RANGE | REVERSAL
    """
    if mse_structure == "REVERSAL":
        # Use IBS to determine which way the reversal leans
        return "BULLISH" if mse_ibs >= 50 else "BEARISH"

    mse_bull = mse_structure == "BULLISH" and mse_ibs >= 55
    mse_bear = mse_structure == "BEARISH" and mse_ibs <= 45
    ide_bull = ide_score >= 60
    ide_bear = ide_score <= 40

    # Strong consensus required for high-conviction calls
    if mse_bull and ide_bull:
        return "BULLISH"
    if mse_bear and ide_bear:
        return "BEARISH"

    # Weak consensus — one side agreeing, other neutral
    if mse_bull and not ide_bear:
        return "BULLISH"
    if mse_bear and not ide_bull:
        return "BEARISH"

    return "RANGE"


# ─────────────────────────────────────────────────────────────────────────────
# Category & Risk Level
# ─────────────────────────────────────────────────────────────────────────────

_CATEGORIES = [
    (86, "High Conviction"),
    (71, "Strong"),
    (51, "Moderate"),
    (31, "Watch"),
    (0, "Avoid"),
]

_CATEGORY_COLORS = {
    "High Conviction": "#22c55e",
    "Strong": "#4ade80",
    "Moderate": "#eab308",
    "Watch": "#f97316",
    "Avoid": "#ef4444",
}


def get_category(score: int) -> str:
    for threshold, label in _CATEGORIES:
        if score >= threshold:
            return label
    return "Avoid"


def get_category_color(category: str) -> str:
    return _CATEGORY_COLORS.get(category, "#6366F1")


def get_risk_level(
    score: int,
    vix: float,
    has_trap: bool,
    is_reversal: bool = False,
) -> str:
    """Returns Low | Moderate | High | Extreme."""
    if has_trap or vix > 28:
        return "Extreme"
    if score < 31 or vix > 23:
        return "High"
    if is_reversal or score < 51 or vix > 18:
        return "High"
    if score < 71 or vix > 15:
        return "Moderate"
    return "Low"


# ─────────────────────────────────────────────────────────────────────────────
# Entry Zone & Invalidation Level
# ─────────────────────────────────────────────────────────────────────────────


def compute_entry_zone(
    direction: str,
    current_price: float,
    vah: Optional[float],
    poc: Optional[float],
    val: Optional[float],
    last_swing_high: Optional[float],
    last_swing_low: Optional[float],
) -> Optional[Tuple[float, float]]:
    """
    Compute the ideal spot-price entry zone for the given direction.

    Returns (entry_low, entry_high) or None if RANGE / no data.
    Both values are spot-price levels. Traders buy CE/PE when spot
    enters this range.
    """
    if current_price <= 0:
        return None

    if direction == "BULLISH":
        # Ideal: buy on pullback toward POC or recent swing high turned support
        if poc and current_price > poc:
            low = round(poc * 0.999, 1)
            high = round(min(current_price * 1.001, vah or current_price * 1.003), 1)
            return (low, high)
        if last_swing_high and current_price > last_swing_high * 0.998:
            # Breakout: entry just above old resistance
            low = round(last_swing_high * 0.999, 1)
            high = round(last_swing_high * 1.004, 1)
            return (low, high)
        # Fallback: near-market entry
        return (round(current_price * 0.997, 1), round(current_price * 1.001, 1))

    if direction == "BEARISH":
        # Ideal: buy PE on bounce toward POC or recent swing low turned resistance
        if poc and current_price < poc:
            high = round(poc * 1.001, 1)
            low = round(max(current_price * 0.999, val or current_price * 0.997), 1)
            return (low, high)
        if last_swing_low and current_price < last_swing_low * 1.002:
            high = round(last_swing_low * 1.001, 1)
            low = round(last_swing_low * 0.996, 1)
            return (low, high)
        return (round(current_price * 0.999, 1), round(current_price * 1.003, 1))

    return None  # RANGE — no clear entry zone


def compute_invalidation_level(
    direction: str,
    current_price: float,
    last_swing_high: Optional[float],
    last_swing_low: Optional[float],
    prev_day_high: Optional[float],
    prev_day_low: Optional[float],
    vah: Optional[float],
    val: Optional[float],
) -> Optional[float]:
    """
    Compute the spot-price level where the trade thesis is invalidated.

    BULLISH: close below this = bull thesis broken.
    BEARISH: close above this = bear thesis broken.
    """
    if current_price <= 0:
        return None

    if direction == "BULLISH":
        candidates = [
            x for x in [last_swing_low, prev_day_low, val] if x and x < current_price
        ]
        if candidates:
            return round(max(candidates), 1)  # highest floor = tightest SL
        return round(current_price * 0.993, 1)  # 0.7% below as fallback

    if direction == "BEARISH":
        candidates = [
            x for x in [last_swing_high, prev_day_high, vah] if x and x > current_price
        ]
        if candidates:
            return round(min(candidates), 1)  # lowest ceiling = tightest SL
        return round(current_price * 1.007, 1)

    return None  # RANGE


# ─────────────────────────────────────────────────────────────────────────────
# Explanation Builder
# ─────────────────────────────────────────────────────────────────────────────


def build_explanation(
    score: int,
    category: str,
    direction: str,
    risk_level: str,
    component_details: List[Tuple[str, int, int, str]],  # (pillar, score, max, detail)
    invalidation_price: Optional[float],
    entry_zone: Optional[Tuple[float, float]],
    current_price: float,
) -> str:
    """
    Build a 3-sentence human-readable explanation.
    """
    direction_str = {
        "BULLISH": "buy CE (calls)",
        "BEARISH": "buy PE (puts)",
        "RANGE": "stand aside",
    }.get(direction, direction.lower())

    sentences = [
        f"Trade Readiness Score is {score}/100 ({category}), suggesting the best action is to {direction_str}.",
    ]

    # Top contributors (positive)
    sorted_comps = sorted(
        component_details, key=lambda x: x[1] / max(x[2], 1), reverse=True
    )
    top_positive = [
        f"{name} ({s}/{mx})" for name, s, mx, _ in sorted_comps[:3] if s >= mx * 0.6
    ]
    if top_positive:
        sentences.append(f"Strongest signals: {', '.join(top_positive)}.")

    # Weakest / risk factors
    weakest = [
        f"{name} ({s}/{mx})"
        for name, s, mx, _ in sorted_comps
        if s <= mx * 0.35 and s < mx
    ]
    if weakest[:2]:
        sentences.append(f"Risk factors: {', '.join(weakest[:2])}.")

    if risk_level in ("High", "Extreme"):
        sentences.append(
            f"Risk level is {risk_level} — reduce position size or wait for confirmation."
        )
    elif invalidation_price:
        sentences.append(
            f"Thesis invalidated if {'spot falls' if direction == 'BULLISH' else 'spot rises'} "
            f"{'below' if direction == 'BULLISH' else 'above'} {invalidation_price:,.0f}."
        )

    return " ".join(sentences)


# ─────────────────────────────────────────────────────────────────────────────
# Master Aggregation
# ─────────────────────────────────────────────────────────────────────────────


def compute_trade_readiness(
    vix: float,
    pcr: float,
    oi_buildup: str,
    mss: int,
    trs: int,
    ibs: int,
    has_bos: bool,
    has_choch: bool,
    has_trap: bool,
    current_price: float,
    vah: Optional[float],
    poc: Optional[float],
    val: Optional[float],
    ide_score: int,
    price_change_pct: float,
    direction: str,
) -> Tuple[int, str, str, str, List[str], List[Tuple[str, int, int, str]]]:
    """
    Master aggregation function.

    Returns:
        (score, category, risk_level, direction, drivers, component_details)

    component_details: list of (pillar_name, pillar_score, pillar_max, detail_str)
    """
    # Score each pillar
    s_vix, d_vix = score_vix(vix)
    s_pcr, d_pcr = score_pcr(pcr, direction)
    s_oi, d_oi = score_oi_buildup(oi_buildup, direction)
    s_ms, d_ms = score_market_structure(mss, trs, ibs, has_bos, has_choch, has_trap)
    s_vp, d_vp = score_vpie(current_price, vah, poc, val, direction)
    s_inst, d_inst = score_institutional(ide_score, direction)
    s_mom, d_mom = score_momentum(price_change_pct, direction)

    total = s_vix + s_pcr + s_oi + s_ms + s_vp + s_inst + s_mom
    total = max(0, min(100, total))

    category = get_category(total)
    risk_level = get_risk_level(total, vix, has_trap, has_choch)

    components = [
        ("VIX Condition", s_vix, 15, d_vix),
        ("PCR Signal", s_pcr, 15, d_pcr),
        ("OI Build-up", s_oi, 15, d_oi),
        ("Market Structure", s_ms, 20, d_ms),
        ("Volume Profile", s_vp, 15, d_vp),
        ("Institutional", s_inst, 10, d_inst),
        ("Momentum", s_mom, 10, d_mom),
    ]

    drivers = [detail for _, _, _, detail in components]

    return total, category, risk_level, direction, drivers, components
