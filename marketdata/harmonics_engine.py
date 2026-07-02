"""
marketdata/harmonics_engine.py

Harmonic pattern detection (Gartley, Bat, Butterfly, Crab) for the war-room
"Harmonics Signal" card.

Approach: fractal swing-point detection over the last ~100 daily candles
(aggregated from MarketRecord's intraday snapshots — see _get_daily_candles),
then check the four most recent confirmed swings
(X-A-B-C) plus the current price acting as a developing D point against
each pattern's known Fibonacci ratio bands. When the current price sits
inside a pattern's D completion zone (PRZ — potential reversal zone), that
counts as the pattern completing now.

Returns the same shape as scalp_engine.compute_scalp_signal /
pdvp_signal_engine.get_pdvp_signal / traps.signal_composer.get_trading_signal
so it plugs into the identical save/display pipeline used by those.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

_STEP_MAP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
_LOT_MAP = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}

# Classic harmonic ratio bands. ab_xa is the AB retracement of XA; d_xa is
# the AD leg relative to XA (retracement from A for Gartley/Bat, extension
# beyond X for Butterfly/Crab — classic values 0.786 / 0.886 / 1.27 / 1.618).
# These are the two ratios that most distinctly separate the four patterns.
# Different patterns imply different typical move magnitudes, so SL/target
# sizing differs per pattern.
_PATTERNS = [
    ("Gartley", {"ab_xa": (0.55, 0.68), "d_xa": (0.72, 0.83), "sl_pct": 20, "t1_pct": 35, "t2_pct": 65}),
    ("Bat", {"ab_xa": (0.35, 0.55), "d_xa": (0.83, 0.92), "sl_pct": 18, "t1_pct": 30, "t2_pct": 55}),
    ("Butterfly", {"ab_xa": (0.70, 0.85), "d_xa": (1.20, 1.70), "sl_pct": 22, "t1_pct": 40, "t2_pct": 80}),
    ("Crab", {"ab_xa": (0.35, 0.65), "d_xa": (1.55, 1.75), "sl_pct": 25, "t1_pct": 45, "t2_pct": 90}),
]


def _get_daily_candles(index: str, max_days: int = 100) -> List[Dict]:
    """
    MarketRecord stores frequent intraday snapshots under one row per
    `(date, hour)`, not one row per trading day — so unlike
    traps.smart_money._get_candles (which intentionally uses raw recent
    snapshots for order-block detection), harmonic swings need genuine
    daily OHLC. Aggregates the most recent raw rows into one bar per
    calendar date: open = earliest snapshot, close = latest, high/low = max/min.
    Returns newest-first, same shape as traps.smart_money._get_candles.
    """
    from marketdata.models import MarketRecord

    import datetime as _dt

    raw = list(
        MarketRecord.objects.filter(index=index.upper())
        .order_by("-date", "-hour")
        .values("date", "hour", "open", "high", "low", "close")[:15000]
    )

    def _hr(row):
        return row["hour"] if row["hour"] is not None else _dt.time.min

    by_date: Dict = {}
    for r in raw:
        d = r["date"]
        bucket = by_date.setdefault(d, {"open": r, "close": r, "high": r["high"], "low": r["low"]})
        if _hr(r) <= _hr(bucket["open"]):
            bucket["open"] = r
        if _hr(r) >= _hr(bucket["close"]):
            bucket["close"] = r
        bucket["high"] = max(bucket["high"], r["high"])
        bucket["low"] = min(bucket["low"], r["low"])

    days = sorted(by_date.keys(), reverse=True)[:max_days]
    return [
        {
            "date": d,
            "open": float(by_date[d]["open"]["open"]),
            "high": float(by_date[d]["high"]),
            "low": float(by_date[d]["low"]),
            "close": float(by_date[d]["close"]["close"]),
        }
        for d in days
    ]


def _find_swings(candles: List[Dict], lookback: int = 5) -> List[Tuple[int, float, str]]:
    """
    Fractal swing detection. `candles` is newest-first.
    Returns [(chron_index, price, 'H'|'L'), ...] in chronological order,
    collapsed so consecutive same-type swings keep only the more extreme one
    (guarantees strict H/L alternation, which the pattern check relies on).
    """
    chron = list(reversed(candles))
    n = len(chron)
    raw = []
    for i in range(lookback, n - lookback):
        window = chron[i - lookback : i + lookback + 1]
        highs = [c["high"] for c in window]
        lows = [c["low"] for c in window]
        hi, lo = chron[i]["high"], chron[i]["low"]
        if hi == max(highs) and highs.count(hi) == 1:
            raw.append((i, hi, "H"))
        elif lo == min(lows) and lows.count(lo) == 1:
            raw.append((i, lo, "L"))

    cleaned: List[Tuple[int, float, str]] = []
    for s in raw:
        if cleaned and cleaned[-1][2] == s[2]:
            if (s[2] == "H" and s[1] > cleaned[-1][1]) or (
                s[2] == "L" and s[1] < cleaned[-1][1]
            ):
                cleaned[-1] = s
        else:
            cleaned.append(s)
    return cleaned


def _match_pattern(x: float, a: float, b: float, d_current: float) -> Optional[Tuple[str, dict, float]]:
    """Check X-A-B legs + developing D against each pattern's ratio bands.
    Returns (pattern_name, params, fit_score 0-1) for the first match, or None."""
    xa = a - x
    ab = b - a
    if xa == 0 or ab == 0:
        return None
    ab_xa = abs(ab / xa)
    # AD leg measured FROM A relative to XA — the classic definition. For a
    # textbook bullish Gartley (X=100, A=110, D=102.14) this is 0.786; measured
    # from X it would be 0.214 and every band here would fire at the wrong
    # price zone (shallow pullbacks for Gartley/Bat, breakouts PAST A for
    # Butterfly/Crab).
    ad_signed = (d_current - a) / xa
    # D must sit on the reversal side of A (price pulled back/extended against
    # the XA leg): ad_signed < 0 in both the bullish and bearish orientation.
    # Without this, abs() would also match when price runs beyond A in the
    # trend direction — a breakout, not a PRZ.
    if ad_signed >= 0:
        return None
    d_xa = abs(ad_signed)

    for name, params in _PATTERNS:
        lo1, hi1 = params["ab_xa"]
        lo2, hi2 = params["d_xa"]
        if lo1 <= ab_xa <= hi1 and lo2 <= d_xa <= hi2:
            mid1, mid2 = (lo1 + hi1) / 2, (lo2 + hi2) / 2
            fit1 = 1 - min(abs(ab_xa - mid1) / ((hi1 - lo1) / 2), 1)
            fit2 = 1 - min(abs(d_xa - mid2) / ((hi2 - lo2) / 2), 1)
            return name, params, (fit1 + fit2) / 2
    return None


def _atm_premium_estimate(spot: float, vix: float, dte: int = 5) -> float:
    """Off-market-hours ATM premium fallback (same formula used elsewhere)."""
    days = max(dte, 1)
    return max(round((spot * vix / 100 * math.sqrt(days / 365)) / 2.5, 1), 30.0)


def detect_harmonic_pattern(index: str) -> Dict:
    """
    Main entry point. Returns a dict shaped like the other war-room signal
    engines: {action, side, strike, trade: {...}, pattern_name, confidence, reason}.
    action is WAIT when no pattern is currently completing (the normal case
    most of the time — harmonic completions are relatively rare events).
    """
    idx = index.upper()
    try:
        from marketdata.models import get_index_config

        _cfg = get_index_config(idx)
        step = _cfg.get("strike_step", _STEP_MAP.get(idx, 50))
        lot = _cfg.get("lot_size", _LOT_MAP.get(idx, 65))
    except Exception:
        step = _STEP_MAP.get(idx, 50)
        lot = _LOT_MAP.get(idx, 65)

    try:
        candles = _get_daily_candles(idx, 100)
    except Exception:
        candles = []

    if len(candles) < 30:
        return {"action": "WAIT", "side": None, "reason": "Not enough daily history for swing analysis", "trade": None}

    swings = _find_swings(candles, lookback=5)
    if len(swings) < 4:
        return {"action": "WAIT", "side": None, "reason": "No clear swing structure yet", "trade": None}

    x, a, b, c = swings[-4:]
    current_price = list(reversed(candles))[-1]["close"]

    # Must strictly alternate — bullish setup is L,H,L,H (D completes as a low);
    # bearish setup is H,L,H,L (D completes as a high).
    types = (x[2], a[2], b[2], c[2])
    if types == ("L", "H", "L", "H"):
        bias = "BULLISH"
    elif types == ("H", "L", "H", "L"):
        bias = "BEARISH"
    else:
        return {"action": "WAIT", "side": None, "reason": "Swings not alternating cleanly", "trade": None}

    match = _match_pattern(x[1], a[1], b[1], current_price)
    if not match:
        return {"action": "WAIT", "side": None, "reason": "No harmonic pattern completing at current price", "trade": None}

    pattern_name, params, fit = match
    confidence = int(round(55 + fit * 30))  # 55-85

    try:
        from optionchain import data_cache

        cached = data_cache.get(idx) or {}
        spot = float(cached.get("spot", 0) or 0)
        vix = float(cached.get("vix", 15) or 15)
        chain = cached.get("chain", {}) or {}
    except Exception:
        spot, vix, chain = 0.0, 15.0, {}

    if not spot:
        spot = current_price  # daily close fallback when live feed unavailable

    atm = round(spot / step) * step if spot else 0
    side = "CE" if bias == "BULLISH" else "PE"
    action = "BUY_CE" if side == "CE" else "BUY_PE"

    atm_row = chain.get(str(atm), {}) or chain.get(atm, {}) or {}
    live_prem = float(atm_row.get("ce" if side == "CE" else "pe", 0) or 0)
    prem = live_prem if live_prem > 20 else _atm_premium_estimate(spot or atm, vix)
    prem = round(prem, 1)

    sl_pct, t1_pct, t2_pct = params["sl_pct"], params["t1_pct"], params["t2_pct"]
    trade = {
        "side": side,
        "strike": atm,
        "prem": prem,
        "entry_lo": round(prem * 0.97, 1),
        "entry_hi": round(prem * 1.03, 1),
        "sl": round(prem * (1 - sl_pct / 100), 1),
        "t1": round(prem * (1 + t1_pct / 100), 1),
        "t2": round(prem * (1 + t2_pct / 100), 1),
        "sl_pct": sl_pct,
        "t1_pct": t1_pct,
        "t2_pct": t2_pct,
        "lot": lot,
    }

    return {
        "action": action,
        "side": side,
        "strike": atm,
        "premium": prem,
        "trade": trade,
        "pattern_name": pattern_name,
        "confidence": confidence,
        "reason": f"{pattern_name} pattern completing {bias.lower()} at D — {confidence}% fit",
    }
