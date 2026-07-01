"""
strategy/plugins/utils.py — Shared indicator and helper utilities for all strategy plugins.

Import selectively to avoid circular imports:
    from strategy.plugins.utils import ema, atr, rsi, bs_atm, nearest_atm_strike
"""
from __future__ import annotations

import math
from typing import List, Optional, Tuple


# ── Technical Indicators ──────────────────────────────────────────────────────

def ema(prices: List[float], period: int) -> float:
    if not prices:
        return 0.0
    n = min(period, len(prices))
    k = 2.0 / (n + 1)
    val = sum(prices[:n]) / n
    for p in prices[n:]:
        val = p * k + val * (1 - k)
    return val


def sma(prices: List[float], period: int) -> float:
    if not prices:
        return 0.0
    window = prices[-period:] if len(prices) >= period else prices
    return sum(window) / len(window)


def atr(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> float:
    if len(closes) < 2:
        return (highs[-1] - lows[-1]) if highs and lows else 0.0
    trs = [max(highs[j] - lows[j], abs(highs[j] - closes[j-1]), abs(lows[j] - closes[j-1]))
           for j in range(1, len(closes))]
    n = min(period, len(trs))
    return sum(trs[-n:]) / n if trs else 0.0


def rsi(prices: List[float], period: int = 14) -> float:
    if len(prices) < period + 1:
        return 50.0
    deltas = [prices[i+1] - prices[i] for i in range(len(prices)-1)]
    gains  = [d for d in deltas if d > 0]
    losses = [-d for d in deltas if d < 0]
    avg_g  = sum(gains[-period:]) / period if gains else 0.0001
    avg_l  = sum(losses[-period:]) / period if losses else 0.0001
    rs = avg_g / avg_l
    return 100 - (100 / (1 + rs))


def vwap_from_candles(candles: List[dict]) -> float:
    total_pv = 0.0
    total_v  = 0.0
    for c in candles:
        h = float(c.get("high") or c.get("h") or 0)
        l = float(c.get("low")  or c.get("l") or 0)
        cl = float(c.get("close") or c.get("c") or 0)
        v = float(c.get("volume") or c.get("vol") or 0)
        tp = (h + l + cl) / 3
        total_pv += tp * v
        total_v  += v
    return total_pv / total_v if total_v > 0 else 0.0


def bollinger_bands(prices: List[float], period: int = 20, std_mult: float = 2.0) -> Tuple[float, float, float]:
    """Returns (upper, middle, lower)."""
    if len(prices) < period:
        p = prices[-1] if prices else 0
        return p, p, p
    window = prices[-period:]
    mid = sum(window) / period
    variance = sum((x - mid) ** 2 for x in window) / period
    std = math.sqrt(variance)
    return mid + std_mult * std, mid, mid - std_mult * std


def donchian(highs: List[float], lows: List[float], period: int = 20) -> Tuple[float, float]:
    """Returns (upper_channel, lower_channel)."""
    upper = max(highs[-period:]) if highs else 0.0
    lower = min(lows[-period:])  if lows  else 0.0
    return upper, lower


def supertrend(highs: List[float], lows: List[float], closes: List[float],
               period: int = 10, multiplier: float = 3.0) -> Tuple[str, float]:
    """Returns (direction, supertrend_level). 'BULL' or 'BEAR'."""
    if len(closes) < period + 2:
        return "BULL", closes[-1] if closes else 0.0
    _atr = atr(highs, lows, closes, period)
    hl2 = (highs[-1] + lows[-1]) / 2
    upper = hl2 + multiplier * _atr
    lower = hl2 - multiplier * _atr
    prev_close = closes[-2]
    direction = "BULL" if prev_close > lower else "BEAR"
    level = lower if direction == "BULL" else upper
    return direction, level


def cpr(prev_high: float, prev_low: float, prev_close: float) -> dict:
    """Central Pivot Range for a session."""
    pivot  = (prev_high + prev_low + prev_close) / 3
    bc     = (prev_high + prev_low) / 2
    tc     = (pivot - bc) + pivot
    r1 = 2 * pivot - prev_low
    r2 = pivot + (prev_high - prev_low)
    s1 = 2 * pivot - prev_high
    s2 = pivot - (prev_high - prev_low)
    return {"pivot": pivot, "bc": bc, "tc": tc,
            "r1": r1, "r2": r2, "s1": s1, "s2": s2,
            "width": abs(tc - bc)}


# ── Options ──────────────────────────────────────────────────────────────────

def bs_atm(spot: float, dte_days: int, vix: float) -> float:
    sigma = (vix / 100) * 0.78
    t = max(dte_days, 1) / 365
    return max(spot * sigma * math.sqrt(t) * 0.3989, 10.0)


def bs_call(S: float, K: float, t: float, sigma: float) -> float:
    if t <= 0:
        return max(S - K, 0)
    d1 = (math.log(S / K) + 0.5 * sigma ** 2 * t) / (sigma * math.sqrt(t))
    d2 = d1 - sigma * math.sqrt(t)
    return S * _N(d1) - K * _N(d2)


def bs_put(S: float, K: float, t: float, sigma: float) -> float:
    if t <= 0:
        return max(K - S, 0)
    d1 = (math.log(S / K) + 0.5 * sigma ** 2 * t) / (sigma * math.sqrt(t))
    d2 = d1 - sigma * math.sqrt(t)
    return K * _N(-d2) - S * _N(-d1)


def _N(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def nearest_atm_strike(spot: float, step: int) -> int:
    return int(round(spot / step) * step)


def otm_strike(spot: float, step: int, otm_pct: float, is_ce: bool) -> int:
    direction = 1 if is_ce else -1
    raw = spot * (1 + direction * otm_pct / 100)
    return nearest_atm_strike(raw, step)


# ── Market helpers ────────────────────────────────────────────────────────────

def is_market_hours() -> bool:
    import pytz
    from django.utils import timezone
    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False
    t = now.hour * 60 + now.minute
    return (9 * 60 + 15) <= t <= (15 * 60 + 30)


def get_candles(market_data: dict, tf: str = "5m") -> List[dict]:
    key = f"candles_{tf}" if not tf.startswith("candles_") else tf
    return market_data.get(key) or market_data.get("candles_5m") or []


def extract_ohlcv(candles: List[dict]) -> Tuple[List, List, List, List]:
    """Returns (opens, highs, lows, closes)."""
    opens  = [float(c.get("open")  or c.get("o") or 0) for c in candles]
    highs  = [float(c.get("high")  or c.get("h") or 0) for c in candles]
    lows   = [float(c.get("low")   or c.get("l") or 0) for c in candles]
    closes = [float(c.get("close") or c.get("c") or 0) for c in candles]
    return opens, highs, lows, closes


def get_index_step(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index).get("strike_step", 50)
    except Exception:
        return {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index.upper(), 50)


def get_lot_size(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index).get("lot_size", 65)
    except Exception:
        return {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index.upper(), 65)
