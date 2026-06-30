"""
swing_detector.py — Institutional Market Structure: pure detection functions.

All functions take raw Python lists (no pandas, no Django, no I/O).
Designed for unit-testability — zero side effects.

Concepts implemented:
  HH / HL / LH / LL  — pivot-based market structure
  BOS                 — Break of Structure (price closes beyond last swing)
  CHOCH               — Change of Character (first opposing swing after trend)
  Liquidity Sweep     — Wick beyond equal highs/lows, close back inside
  Bull Trap / Bear Trap — False breakouts that trap retail
  Displacement Candle — Large-body institutional entry/exit candle
  Opening Range       — First 15-min H/L; ORB / ORBd vs that range
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# Swing Detection
# ─────────────────────────────────────────────────────────────────────────────


def detect_swings(
    highs: List[float],
    lows: List[float],
    lookback: int = 3,
) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    """
    Return (swing_highs, swing_lows) as lists of (index, price).

    A swing high at i: highs[i] >= every value in [i-lookback, i+lookback]
    A swing low  at i: lows[i]  <= every value in [i-lookback, i+lookback]

    Uses >= / <= so that flat pivots are counted (plateau = pivot point).
    """
    n = len(highs)
    if n < 2 * lookback + 1:
        return [], []

    sh, sl = [], []
    for i in range(lookback, n - lookback):
        window_before_h = highs[i - lookback : i]
        window_after_h = highs[i + 1 : i + lookback + 1]
        if all(highs[i] >= h for h in window_before_h + window_after_h):
            sh.append((i, highs[i]))

        window_before_l = lows[i - lookback : i]
        window_after_l = lows[i + 1 : i + lookback + 1]
        if all(lows[i] <= l for l in window_before_l + window_after_l):
            sl.append((i, lows[i]))

    return sh, sl


# ─────────────────────────────────────────────────────────────────────────────
# Structure Event Classification (HH / HL / LH / LL)
# ─────────────────────────────────────────────────────────────────────────────


def classify_structure_events(
    swing_highs: List[Tuple[int, float]],
    swing_lows: List[Tuple[int, float]],
) -> List[Dict]:
    """
    Label each swing point vs. the previous swing of the same type.

    Returns a list of event dicts sorted by candle index:
      {kind: HH|HL|LH|LL|SH|SL, price, idx}

    First swing high / low has no predecessor → kind = SH / SL (seed).
    """
    events: List[Dict] = []

    prev_sh: Optional[float] = None
    for idx, price in swing_highs:
        if prev_sh is None:
            kind = "SH"
        elif price > prev_sh:
            kind = "HH"
        else:
            kind = "LH"
        events.append({"kind": kind, "price": price, "idx": idx})
        prev_sh = price

    prev_sl: Optional[float] = None
    for idx, price in swing_lows:
        if prev_sl is None:
            kind = "SL"
        elif price > prev_sl:
            kind = "HL"
        else:
            kind = "LL"
        events.append({"kind": kind, "price": price, "idx": idx})
        prev_sl = price

    events.sort(key=lambda e: e["idx"])
    return events


# ─────────────────────────────────────────────────────────────────────────────
# Break of Structure (BOS)
# ─────────────────────────────────────────────────────────────────────────────


def detect_bos(
    current_close: float,
    swing_highs: List[Tuple[int, float]],
    swing_lows: List[Tuple[int, float]],
) -> Optional[Dict]:
    """
    Bullish BOS : current_close > most recent swing high.
    Bearish BOS : current_close < most recent swing low.

    Returns {direction, level, type} or None.
    """
    if not swing_highs and not swing_lows:
        return None

    last_sh = swing_highs[-1][1] if swing_highs else None
    last_sl = swing_lows[-1][1] if swing_lows else None

    if last_sh is not None and current_close > last_sh:
        return {"direction": "BULLISH", "level": last_sh, "type": "BOS"}
    if last_sl is not None and current_close < last_sl:
        return {"direction": "BEARISH", "level": last_sl, "type": "BOS"}
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Change of Character (CHOCH)
# ─────────────────────────────────────────────────────────────────────────────


def detect_choch(
    events: List[Dict],
    min_trend_swings: int = 2,
) -> Optional[Dict]:
    """
    CHOCH = first structural swing that opposes an established trend.

    Logic:
      Uptrend   (≥ min_trend_swings of HH or HL) → first LH or LL = CHOCH BEARISH
      Downtrend (≥ min_trend_swings of LH or LL) → first HL or HH = CHOCH BULLISH

    Seed events (SH / SL) are ignored in trend counting.
    Returns {direction, price, idx, type, detail} or None.
    """
    meaningful = [e for e in events if e["kind"] not in ("SH", "SL")]
    if len(meaningful) < min_trend_swings + 1:
        return None

    last = meaningful[-1]
    prior = meaningful[-(min_trend_swings + 1) : -1]

    prior_kinds = [e["kind"] for e in prior]
    prior_bullish = all(k in ("HH", "HL") for k in prior_kinds)
    prior_bearish = all(k in ("LH", "LL") for k in prior_kinds)

    if prior_bullish and last["kind"] in ("LH", "LL"):
        return {
            "direction": "BEARISH",
            "price": last["price"],
            "idx": last["idx"],
            "type": "CHOCH",
            "detail": f"First {last['kind']} after {len(prior)} bullish swings",
        }
    if prior_bearish and last["kind"] in ("HH", "HL"):
        return {
            "direction": "BULLISH",
            "price": last["price"],
            "idx": last["idx"],
            "type": "CHOCH",
            "detail": f"First {last['kind']} after {len(prior)} bearish swings",
        }
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Liquidity Sweeps
# ─────────────────────────────────────────────────────────────────────────────


def _find_equal_levels(
    swing_points: List[Tuple[int, float]],
    tolerance_pct: float = 0.001,
) -> List[float]:
    """
    Return list of price levels where ≥ 2 swing points are within tolerance_pct.
    These are liquidity pools (equal highs / equal lows).
    """
    prices = [p for _, p in swing_points]
    pools: List[float] = []
    seen: set = set()
    for i, a in enumerate(prices):
        for j in range(i + 1, len(prices)):
            b = prices[j]
            if abs(a - b) / max(a, 0.01) <= tolerance_pct:
                avg = round((a + b) / 2, 2)
                key = round(avg, 1)
                if key not in seen:
                    pools.append(avg)
                    seen.add(key)
    return pools


def detect_liquidity_sweep(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    swing_highs: List[Tuple[int, float]],
    swing_lows: List[Tuple[int, float]],
    tolerance_pct: float = 0.001,
) -> Optional[Dict]:
    """
    Buy-side sweep  : wick exceeds an equal-high pool, close back below it → BEARISH implication.
    Sell-side sweep : wick exceeds an equal-low  pool, close back above it → BULLISH implication.

    Returns {direction, swept_level, interpretation} or None.
    """
    if len(closes) < 3:
        return None

    eq_highs = _find_equal_levels(swing_highs, tolerance_pct)
    eq_lows = _find_equal_levels(swing_lows, tolerance_pct)

    current_high = highs[-1]
    current_low = lows[-1]
    current_close = closes[-1]

    # Buy-side liquidity swept (highs)
    for level in eq_highs:
        wick_exceeds = current_high > level * (1 + tolerance_pct)
        closed_below = current_close < level
        if wick_exceeds and closed_below:
            return {
                "direction": "BUY_SIDE",
                "swept_level": level,
                "confirmed": True,
                "interpretation": "BEARISH",
            }

    # Sell-side liquidity swept (lows)
    for level in eq_lows:
        wick_exceeds = current_low < level * (1 - tolerance_pct)
        closed_above = current_close > level
        if wick_exceeds and closed_above:
            return {
                "direction": "SELL_SIDE",
                "swept_level": level,
                "confirmed": True,
                "interpretation": "BULLISH",
            }

    return None


# ─────────────────────────────────────────────────────────────────────────────
# Bull Trap / Bear Trap
# ─────────────────────────────────────────────────────────────────────────────


def detect_bull_trap(
    closes: List[float],
    highs: List[float],
    swing_highs: List[Tuple[int, float]],
    pdh: Optional[float] = None,
    orh: Optional[float] = None,
    lookback: int = 5,
) -> bool:
    """
    Bull trap: price wick or close above a resistance level, then close back below within lookback.

    Resistance candidates: recent swing highs, PDH, ORH.
    Pattern:
      candle[i].high > level  AND  (candle[i].close < level OR candle[i+1].close < level)
    """
    if len(closes) < lookback + 1:
        return False

    levels = [p for _, p in swing_highs[-3:]]
    if pdh:
        levels.append(pdh)
    if orh:
        levels.append(orh)
    if not levels:
        return False

    start = max(0, len(closes) - lookback - 1)
    for level in levels:
        for i in range(start, len(closes)):
            if highs[i] > level * 1.0005:
                if closes[i] < level:  # intrabar: wick above, close below
                    return True
                if (
                    i + 1 < len(closes) and closes[i + 1] < level
                ):  # two-bar: next bar closes below
                    return True
    return False


def detect_bear_trap(
    closes: List[float],
    lows: List[float],
    swing_lows: List[Tuple[int, float]],
    pdl: Optional[float] = None,
    orl: Optional[float] = None,
    lookback: int = 5,
) -> bool:
    """
    Bear trap: price wick or close below support, then close back above within lookback.

    Support candidates: recent swing lows, PDL, ORL.
    """
    if len(closes) < lookback + 1:
        return False

    levels = [p for _, p in swing_lows[-3:]]
    if pdl:
        levels.append(pdl)
    if orl:
        levels.append(orl)
    if not levels:
        return False

    start = max(0, len(closes) - lookback - 1)
    for level in levels:
        for i in range(start, len(closes)):
            if lows[i] < level * 0.9995:
                if closes[i] > level:  # intrabar: wick below, close above
                    return True
                if (
                    i + 1 < len(closes) and closes[i + 1] > level
                ):  # two-bar: next bar closes above
                    return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# Displacement Candle
# ─────────────────────────────────────────────────────────────────────────────


def detect_displacement(
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    body_mult: float = 2.0,
    body_ratio: float = 0.55,
    min_candles: int = 10,
) -> Optional[Dict]:
    """
    A displacement candle has:
      - Body > body_mult × recent average body size
      - Body covers ≥ body_ratio of the full range (strong close, little wick)

    Returns {direction, magnitude, body, avg_body, body_ratio_val} or None.
    """
    if len(closes) < min_candles:
        return None

    bodies = [abs(closes[i] - opens[i]) for i in range(len(closes))]
    avg_body = sum(bodies[-min_candles:]) / min_candles
    if avg_body == 0:
        return None

    last_body = bodies[-1]
    if last_body < body_mult * avg_body:
        return None

    last_range = highs[-1] - lows[-1]
    ratio = last_body / max(last_range, 0.01)
    if ratio < body_ratio:
        return None

    direction = "BULLISH" if closes[-1] > opens[-1] else "BEARISH"
    return {
        "direction": direction,
        "magnitude": round(last_body / avg_body, 2),
        "body": round(last_body, 2),
        "avg_body": round(avg_body, 2),
        "body_ratio_val": round(ratio, 2),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Opening Range
# ─────────────────────────────────────────────────────────────────────────────


def compute_opening_range(
    highs: List[float],
    lows: List[float],
    times: List,  # list of datetime-like objects supporting .hour / .minute
    or_minutes: int = 15,  # capture window (9:15 → 9:30 AM IST)
    open_hour: int = 9,
    open_minute: int = 15,
) -> Tuple[Optional[float], Optional[float]]:
    """
    Return (orh, orl) from candles within the first or_minutes of the session.
    Returns (None, None) if no opening-range candles found.
    """
    or_highs, or_lows = [], []
    for i, t in enumerate(times):
        h, m = t.hour, t.minute
        elapsed = (h - open_hour) * 60 + (m - open_minute)
        if 0 <= elapsed < or_minutes:
            or_highs.append(highs[i])
            or_lows.append(lows[i])

    if not or_highs:
        return None, None
    return max(or_highs), min(or_lows)


# ─────────────────────────────────────────────────────────────────────────────
# Score helpers (pure)
# ─────────────────────────────────────────────────────────────────────────────


def compute_market_structure_score(
    events: List[Dict],
    bos: Optional[Dict],
    choch: Optional[Dict],
    displacement: Optional[Dict],
    bull_trap: bool,
    bear_trap: bool,
) -> int:
    """
    Market Structure Score (0-100): measures trend clarity, not direction.

    - 0  = completely choppy, no structure
    - 50 = 50/50 bull-bear events (mixed)
    - 100 = perfectly one-directional structure
    """
    recent = [e for e in events if e["kind"] not in ("SH", "SL")][-8:]
    n = len(recent)
    if n == 0:
        return 0

    bull_c = sum(1 for e in recent if e["kind"] in ("HH", "HL"))
    bear_c = sum(1 for e in recent if e["kind"] in ("LH", "LL"))
    dominant = max(bull_c, bear_c)

    # Map 0.5…1.0 dominance → 0…100 clarity
    clarity = dominant / n
    base = int(max(0.0, (clarity - 0.5) / 0.5) * 100)

    # Adjustments
    if bos:
        base = min(100, base + 10)
    if displacement:
        base = min(100, base + 8)
    if choch:
        base = max(0, base - 15)
    if bull_trap or bear_trap:
        base = max(0, base - 12)

    return max(0, min(100, base))


def compute_institutional_bias_score(
    events: List[Dict],
    bos: Optional[Dict],
    choch: Optional[Dict],
    sweep: Optional[Dict],
    displacement: Optional[Dict],
    current_price: float,
    vpie: Dict,
    pdh: Optional[float],
    pdl: Optional[float],
) -> int:
    """
    Institutional Bias Score (0-100): directional smart-money conviction.

    > 60  = bullish institutional bias
    < 40  = bearish institutional bias
    40-60 = neutral / equilibrium
    """
    bull = 0
    bear = 0

    # ── VPIE context ─────────────────────────────────────────────────────────
    poc = vpie.get("poc")
    vah = vpie.get("vah")
    val = vpie.get("val")
    if poc and vah and val and current_price:
        if current_price > vah:
            bull += 15
        elif current_price < val:
            bear += 15
        elif current_price > poc:
            bull += 7
        else:
            bear += 7

    # ── Liquidity sweep (price tends to reverse after sweep) ─────────────────
    if sweep:
        interp = sweep.get("interpretation", "")
        if interp == "BULLISH":
            bull += 20
        elif interp == "BEARISH":
            bear += 20

    # ── CHOCH direction ───────────────────────────────────────────────────────
    if choch:
        if choch["direction"] == "BULLISH":
            bull += 15
        else:
            bear += 15

    # ── BOS direction ─────────────────────────────────────────────────────────
    if bos:
        if bos["direction"] == "BULLISH":
            bull += 10
        else:
            bear += 10

    # ── Displacement ─────────────────────────────────────────────────────────
    if displacement:
        if displacement["direction"] == "BULLISH":
            bull += 10
        else:
            bear += 10

    # ── PDH/PDL context (space to run) ───────────────────────────────────────
    if pdh and current_price and current_price < pdh * 0.9975:
        bull += 5  # room to rally up to PDH
    if pdl and current_price and current_price > pdl * 1.0025:
        bear += 5  # room to fall down to PDL

    total = bull + bear
    if total == 0:
        return 50
    if bull >= bear:
        return min(100, int(50 + (bull / total) * 50))
    else:
        return max(0, int(50 - (bear / total) * 50))


def compute_trade_readiness_score(
    mss: int,
    ibs: int,
    structure_type: str,
    bos: Optional[Dict],
    choch: Optional[Dict],
    bull_trap: bool,
    bear_trap: bool,
    orb: bool,
    orbd: bool,
    vpie: Dict,
    current_price: float,
    orh: Optional[float] = None,
    orl: Optional[float] = None,
) -> int:
    """
    Trade Readiness Score (0-100): how actionable is the current setup?

    High TRS = clear setup with institutional confirmation.
    Low TRS  = unclear or conflicting signals; better to wait.
    """
    score = 0

    # Structure clarity
    if mss >= 70:
        score += 25
    elif mss >= 50:
        score += 15

    # Institutional bias conviction
    bias_strength = abs(ibs - 50)
    if bias_strength >= 25:
        score += 20
    elif bias_strength >= 15:
        score += 10

    # BOS confirmation
    if bos:
        score += 15

    # Trap penalty
    if bull_trap or bear_trap:
        score -= 20

    # ORB / ORBd confirmed
    if orb or orbd:
        score += 15

    # VPIE alignment
    poc = vpie.get("poc")
    vah = vpie.get("vah")
    val = vpie.get("val")
    if poc and vah and val and current_price:
        aligned = (structure_type == "BULLISH" and current_price > vah) or (
            structure_type == "BEARISH" and current_price < val
        )
        opposing = (structure_type == "BULLISH" and current_price < val) or (
            structure_type == "BEARISH" and current_price > vah
        )
        if aligned:
            score += 10
        if opposing:
            score -= 10

    # Inside OR = no edge yet
    if orh and orl and current_price and orl <= current_price <= orh:
        score -= 5

    # CHOCH = valid reversal entry
    if choch:
        score += 10

    return max(0, min(100, score))


def determine_output(
    events: List[Dict],
    bos: Optional[Dict],
    choch: Optional[Dict],
    mss: int,
    ibs: int,
) -> Tuple[str, int]:
    """
    Determine primary market structure label and confidence.

    Returns (structure_type, confidence) where:
      structure_type ∈ {BULLISH, BEARISH, RANGE, REVERSAL}
      confidence     ∈ 0-100
    """
    meaningful = [e for e in events if e["kind"] not in ("SH", "SL")]
    recent = meaningful[-6:] if len(meaningful) >= 6 else meaningful
    bull_c = sum(1 for e in recent if e["kind"] in ("HH", "HL"))
    bear_c = sum(1 for e in recent if e["kind"] in ("LH", "LL"))

    # REVERSAL takes priority when CHOCH is fresh
    if choch:
        raw_conf = min(85, 40 + mss // 4 + (15 if bos else 0))
        return "REVERSAL", max(30, raw_conf)

    # BULLISH
    if bull_c > bear_c and ibs >= 55:
        n = max(len(recent), 1)
        trend_clarity = (bull_c / n) * 100
        confidence = int(min(95, (trend_clarity * 0.5) + (ibs * 0.5)))
        return "BULLISH", confidence

    # BEARISH
    if bear_c > bull_c and ibs <= 45:
        n = max(len(recent), 1)
        trend_clarity = (bear_c / n) * 100
        confidence = int(min(95, (trend_clarity * 0.5) + ((100 - ibs) * 0.5)))
        return "BEARISH", confidence

    # RANGE
    range_confidence = max(10, min(80, 80 - mss))
    return "RANGE", range_confidence
