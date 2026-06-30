"""
institutional_scoring.py — Pure scoring functions for the Institutional Data Engine.

All functions take raw numbers only (no Django, no I/O, no Redis).
Designed for unit-testability — zero side effects.

Signals scored:
  FII Futures Long/Short Ratio
  FII Index Futures Positioning
  Client Positioning (contrarian)
  Pro Trader Positioning
  OI Build-up Classification (Long Build-up / Long Unwinding / Short Build-up / Short Covering)
  Weekly PCR
  Monthly / Rolling PCR
  OI Concentration Zones (call wall / put wall)
  OI Momentum (rate of change)
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# OI Build-up Classification
# ─────────────────────────────────────────────────────────────────────────────

OI_BUILDUP_LABELS: Dict[str, str] = {
    "LONG_BUILDUP": "Long Build-up",
    "LONG_UNWINDING": "Long Unwinding",
    "SHORT_BUILDUP": "Short Build-up",
    "SHORT_COVERING": "Short Covering",
    "UNCHANGED": "Unchanged",
}

# Directional implication for each build-up type
OI_BUILDUP_DIRECTION: Dict[str, str] = {
    "LONG_BUILDUP": "BULLISH",
    "SHORT_COVERING": "BULLISH",
    "LONG_UNWINDING": "BEARISH",
    "SHORT_BUILDUP": "BEARISH",
    "UNCHANGED": "NEUTRAL",
}


def classify_oi_buildup(
    current_oi: int,
    prev_oi: int,
    current_price: float,
    prev_price: float,
    oi_threshold_pct: float = 0.5,
    price_threshold_pct: float = 0.05,
) -> str:
    """
    Classify the OI + Price combination into an institutional positioning type.

    Long Build-up  : OI ↑  Price ↑  — fresh longs entering (BULLISH)
    Short Covering : OI ↓  Price ↑  — shorts exiting (mild BULLISH)
    Short Build-up : OI ↑  Price ↓  — fresh shorts entering (BEARISH)
    Long Unwinding : OI ↓  Price ↓  — longs exiting (BEARISH)
    Unchanged      : OI change < threshold

    Returns one of: LONG_BUILDUP, SHORT_COVERING, SHORT_BUILDUP, LONG_UNWINDING, UNCHANGED
    """
    if prev_oi <= 0 or prev_price <= 0:
        return "UNCHANGED"

    oi_chg_pct = (current_oi - prev_oi) / prev_oi * 100
    price_chg_pct = (current_price - prev_price) / prev_price * 100

    if abs(oi_chg_pct) < oi_threshold_pct:
        return "UNCHANGED"

    oi_up = oi_chg_pct > 0
    price_up = price_chg_pct > price_threshold_pct
    price_dn = price_chg_pct < -price_threshold_pct

    if oi_up and price_up:
        return "LONG_BUILDUP"
    if oi_up and price_dn:
        return "SHORT_BUILDUP"
    if not oi_up and price_up:
        return "SHORT_COVERING"
    if not oi_up and price_dn:
        return "LONG_UNWINDING"
    return "UNCHANGED"


# ─────────────────────────────────────────────────────────────────────────────
# Individual Scoring Components
# ─────────────────────────────────────────────────────────────────────────────


def score_fii_futures(
    fii_long: int,
    fii_short: int,
) -> Tuple[float, str]:
    """
    FII index futures net positioning — highest-weight signal (±25 pts).

    FII are the smartest money in Indian markets. Their net futures position
    is the most reliable leading indicator available.

    Returns (score -25..+25, detail_string)
    """
    total = fii_long + fii_short
    if total == 0:
        return 0.0, "FII futures data unavailable"

    net = fii_long - fii_short
    ratio = fii_long / max(fii_short, 1)

    net_pct = net / total * 100

    if ratio >= 2.5 or net_pct > 40:
        return 25.0, f"FII strongly net long (L/S ratio {ratio:.2f}, net {net:+,})"
    elif ratio >= 1.5 or net_pct > 20:
        return 18.0, f"FII net long (L/S ratio {ratio:.2f}, net {net:+,})"
    elif ratio >= 1.1:
        return 8.0, f"FII mildly long (L/S ratio {ratio:.2f})"
    elif ratio >= 0.9:
        return 0.0, f"FII balanced (L/S ratio {ratio:.2f})"
    elif ratio >= 0.6:
        return -8.0, f"FII mildly short (L/S ratio {ratio:.2f})"
    elif ratio >= 0.4:
        return -18.0, f"FII net short (L/S ratio {ratio:.2f}, net {net:+,})"
    else:
        return -25.0, f"FII strongly net short (L/S ratio {ratio:.2f}, net {net:+,})"


def score_fii_long_short_ratio(ratio: float) -> Tuple[float, str]:
    """
    FII Long/Short Ratio standalone (when only ratio is available, not raw counts).
    Alias used when participant data comes as a single ratio metric.
    """
    if ratio <= 0:
        return 0.0, "FII L/S ratio unavailable"
    return score_fii_futures(int(ratio * 100), 100)[0], f"FII L/S ratio: {ratio:.2f}"


def score_client_positioning(
    client_long: int,
    client_short: int,
    fii_long: int,
    fii_short: int,
) -> Tuple[float, str]:
    """
    Client (retail) positioning — contrarian indicator (±10 pts).

    Retail traders are systematically wrong at market turns.
    FII vs Client divergence is one of the strongest signals in Indian markets:
      Clients Short + FII Long → strongest bullish setup
      Clients Long  + FII Short → strongest bearish setup
    """
    client_net = client_long - client_short
    fii_net = fii_long - fii_short
    total = client_long + client_short

    if total == 0:
        return 0.0, "Client positioning data unavailable"

    client_net_pct = client_net / total * 100

    divergence = (client_net > 0) != (fii_net > 0)  # opposite sides

    if client_net < 0 and fii_net > 0:
        return 10.0, "Clients net short, FII net long — classic bull divergence"
    elif client_net > 0 and fii_net < 0:
        return -10.0, "Clients net long, FII net short — classic bear divergence"
    elif client_net_pct < -15:
        return (
            5.0,
            f"Clients heavily short ({client_net_pct:.1f}%) — contrarian bullish",
        )
    elif client_net_pct > 15:
        return (
            -5.0,
            f"Clients heavily long ({client_net_pct:.1f}%) — contrarian bearish",
        )
    elif client_net < 0:
        return 2.0, "Clients mildly short — mildly contrarian bullish"
    elif client_net > 0:
        return -2.0, "Clients mildly long — mildly contrarian bearish"
    return 0.0, "Clients balanced"


def score_pro_positioning(
    pro_long: int,
    pro_short: int,
    fii_long: int,
    fii_short: int,
) -> Tuple[float, str]:
    """
    Proprietary (dealer desk) positioning (±8 pts).

    Pro traders are slightly informed — alignment with FII increases signal strength.
    """
    total = pro_long + pro_short
    if total == 0:
        return 0.0, "Pro trader data unavailable"

    pro_net = pro_long - pro_short
    fii_net = fii_long - fii_short

    ratio = pro_long / max(pro_short, 1)

    if pro_net > 0 and fii_net > 0:
        return 8.0, f"Pro aligned with FII — both net long (Pro L/S {ratio:.2f})"
    elif pro_net < 0 and fii_net < 0:
        return -8.0, f"Pro aligned with FII — both net short (Pro L/S {ratio:.2f})"
    elif pro_net > 0:
        return 3.0, f"Pro net long vs FII positioning (Pro L/S {ratio:.2f})"
    elif pro_net < 0:
        return -3.0, f"Pro net short vs FII positioning (Pro L/S {ratio:.2f})"
    return 0.0, "Pro balanced"


def score_pcr(
    pcr: float,
    label: str = "",
    weight: float = 1.0,
) -> Tuple[float, str]:
    """
    Put/Call Ratio scoring — contrarian mean-reversion signal (±20 pts × weight).

    PCR > 1.5 = heavy put buying = option sellers will defend the market (bullish)
    PCR < 0.7 = heavy call buying = market likely overextended (bearish)
    PCR 0.8-1.2 = neutral balanced positioning
    """
    if pcr <= 0:
        return 0.0, f"{label}PCR data unavailable"

    tag = label or "PCR"

    if pcr >= 2.0:
        raw = 20.0
        desc = f"{tag} {pcr:.2f} — extreme fear/put buying, strong mean-reversion buy signal"
    elif pcr >= 1.5:
        raw = 14.0
        desc = f"{tag} {pcr:.2f} — put-heavy, bullish bias (put writers will defend)"
    elif pcr >= 1.2:
        raw = 7.0
        desc = f"{tag} {pcr:.2f} — mildly put-heavy, slight bullish tilt"
    elif pcr >= 0.8:
        raw = 0.0
        desc = f"{tag} {pcr:.2f} — balanced (neutral)"
    elif pcr >= 0.6:
        raw = -7.0
        desc = f"{tag} {pcr:.2f} — call-heavy, slight bearish tilt"
    elif pcr >= 0.4:
        raw = -14.0
        desc = f"{tag} {pcr:.2f} — heavy call buying, bearish (overbought)"
    else:
        raw = -20.0
        desc = f"{tag} {pcr:.2f} — extreme call excess, strongly bearish"

    return raw * weight, desc


def score_oi_buildup(buildup: str) -> Tuple[float, str]:
    """
    OI Build-up scoring (±20 pts).

    Long Build-up is the most bullish; Short Build-up most bearish.
    Short Covering is technically bullish but weaker (exits, not new longs).
    """
    _scores: Dict[str, Tuple[float, str]] = {
        "LONG_BUILDUP": (
            20.0,
            "Long build-up (OI↑ + Price↑) — fresh institutional longs entering",
        ),
        "SHORT_COVERING": (
            10.0,
            "Short covering (OI↓ + Price↑) — trapped shorts exiting",
        ),
        "UNCHANGED": (0.0, "OI unchanged — no directional commitment"),
        "LONG_UNWINDING": (
            -10.0,
            "Long unwinding (OI↓ + Price↓) — institutional longs exiting",
        ),
        "SHORT_BUILDUP": (
            -20.0,
            "Short build-up (OI↑ + Price↓) — fresh institutional shorts entering",
        ),
    }
    return _scores.get(buildup, (0.0, f"Unknown OI pattern: {buildup}"))


def score_oi_momentum(
    oi_chg_pct: float,
    price_chg_pct: float = 0.0,
) -> Tuple[float, str]:
    """
    OI Momentum — rate of change in total open interest (±10 pts).

    High OI growth = new money entering (conviction trade).
    Rapid OI decline = position unwinding (uncertainty).
    """
    if abs(oi_chg_pct) < 0.5:
        return 0.0, f"OI stable ({oi_chg_pct:+.1f}%) — existing positions holding"

    if oi_chg_pct > 15:
        score = 10.0
        desc = f"Strong OI build (+{oi_chg_pct:.1f}%) — high conviction"
    elif oi_chg_pct > 5:
        score = 6.0
        desc = f"Moderate OI growth (+{oi_chg_pct:.1f}%) — new positions"
    elif oi_chg_pct > 0:
        score = 2.0
        desc = f"Mild OI growth (+{oi_chg_pct:.1f}%)"
    elif oi_chg_pct > -5:
        score = -2.0
        desc = f"Mild OI decline ({oi_chg_pct:.1f}%) — some position exit"
    elif oi_chg_pct > -15:
        score = -6.0
        desc = f"Moderate OI unwind ({oi_chg_pct:.1f}%) — liquidation"
    else:
        score = -10.0
        desc = f"Heavy OI unwind ({oi_chg_pct:.1f}%) — forced exit"

    return score, desc


def score_oi_concentration(
    current_price: float,
    max_call_oi_strike: Optional[float],
    max_put_oi_strike: Optional[float],
) -> Tuple[float, str]:
    """
    OI Concentration Zones — gamma wall analysis (±10 pts).

    Max Call OI = resistance gamma wall (market makers short calls here)
    Max Put OI  = support put wall (market makers short puts here)

    Spot above call wall → gamma squeeze possible (bullish)
    Spot below put wall  → put wall broken (bearish)
    Inside the range     → direction depends on proximity
    """
    if not max_call_oi_strike or not max_put_oi_strike or not current_price:
        return 0.0, "OI concentration data unavailable"

    above_call_wall = current_price > max_call_oi_strike
    below_put_wall = current_price < max_put_oi_strike
    call_dist_pct = (max_call_oi_strike - current_price) / current_price * 100
    put_dist_pct = (current_price - max_put_oi_strike) / current_price * 100

    if above_call_wall:
        return 10.0, (
            f"Spot {current_price:.0f} above call wall {max_call_oi_strike:.0f} "
            "— gamma squeeze, option sellers forced to delta hedge upward"
        )
    if below_put_wall:
        return -10.0, (
            f"Spot {current_price:.0f} below put wall {max_put_oi_strike:.0f} "
            "— put wall broken, dealers hedge downward"
        )

    # Inside the range — lean toward whichever wall is closer
    if call_dist_pct < put_dist_pct:
        return -4.0, (
            f"Spot closer to call wall {max_call_oi_strike:.0f} "
            f"({call_dist_pct:.1f}% away) — moderate resistance overhead"
        )
    else:
        return 4.0, (
            f"Spot closer to put wall {max_put_oi_strike:.0f} "
            f"({put_dist_pct:.1f}% below) — put wall providing support"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Master Scoring Function
# ─────────────────────────────────────────────────────────────────────────────

_SENTIMENT_LABELS = [
    (75, "Strong Bullish"),
    (60, "Bullish"),
    (40, "Neutral"),
    (25, "Bearish"),
    (0, "Strong Bearish"),
]


def sentiment_label(score: int) -> str:
    for threshold, label in _SENTIMENT_LABELS:
        if score >= threshold:
            return label
    return "Strong Bearish"


def compute_institutional_sentiment_score(
    fii_idx_long: int,
    fii_idx_short: int,
    client_long: int,
    client_short: int,
    pro_long: int,
    pro_short: int,
    oi_buildup: str,
    weekly_pcr: float,
    monthly_pcr: float,
    oi_chg_pct: float,
    price_chg_pct: float,
    current_price: float,
    max_call_oi_strike: Optional[float],
    max_put_oi_strike: Optional[float],
) -> Tuple[int, str, List[str]]:
    """
    Compute Institutional Sentiment Score (0-100) from all available signals.

    Scoring breakdown (max raw points):
      FII futures net         ±25   (most important — smart money direction)
      OI build-up type        ±20   (current market dynamic)
      Weekly PCR              ±16   (20 × 0.8 weight)
      Monthly/rolling PCR     ±10   (20 × 0.5 weight)
      OI momentum             ±10   (speed of OI change)
      OI concentration        ±10   (gamma wall analysis)
      Client divergence       ±10   (contrarian)
      Pro alignment           ±8    (dealer confirmation)

    Total raw range: -109 to +109 → normalized to 0-100.

    Returns (score 0-100, sentiment_label, drivers_list)
    """
    total = 0.0
    drivers: List[str] = []

    # FII Futures Net (±25)
    s, d = score_fii_futures(fii_idx_long, fii_idx_short)
    total += s
    drivers.append(d)

    # Client Divergence (±10)
    s, d = score_client_positioning(
        client_long, client_short, fii_idx_long, fii_idx_short
    )
    total += s
    drivers.append(d)

    # Pro Alignment (±8)
    s, d = score_pro_positioning(pro_long, pro_short, fii_idx_long, fii_idx_short)
    total += s
    drivers.append(d)

    # OI Build-up (±20)
    s, d = score_oi_buildup(oi_buildup)
    total += s
    drivers.append(d)

    # Weekly PCR (±16 — 0.8 weight)
    if weekly_pcr > 0:
        s, d = score_pcr(weekly_pcr, "Weekly PCR", weight=0.8)
        total += s
        drivers.append(d)

    # Monthly PCR (±10 — 0.5 weight)
    if monthly_pcr > 0 and abs(monthly_pcr - weekly_pcr) > 0.05:
        s, d = score_pcr(monthly_pcr, "Monthly PCR", weight=0.5)
        total += s
        drivers.append(d)

    # OI Momentum (±10)
    s, d = score_oi_momentum(oi_chg_pct, price_chg_pct)
    total += s
    drivers.append(d)

    # OI Concentration Zones (±10)
    s, d = score_oi_concentration(current_price, max_call_oi_strike, max_put_oi_strike)
    total += s
    drivers.append(d)

    # Normalize: raw range ≈ -109..+109 → 0..100
    normalized = int(((total + 109) / 218) * 100)
    normalized = max(0, min(100, normalized))

    label = sentiment_label(normalized)
    active_drivers = [d for d in drivers if d and "unavailable" not in d]

    return normalized, label, active_drivers
