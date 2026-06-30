"""
marketdata/historical_context.py — Historical Market Context Engine

Derives structural context from 1-year MarketRecord daily data:
  - EMA 20/50/200 (trend stack)
  - 52-week high/low (key S/R)
  - VIX percentile (is current fear cheap or expensive vs history)
  - FII trend (20d avg vs 5d avg — institutional momentum)
  - ATR 14 (average true range for position sizing)
  - Historical support/resistance from swing highs/lows

Used by master_signal_engine and scalp_engine for structural bias.
Cached in Redis for 4h — refreshed by daily_auto_update command.
"""

from __future__ import annotations
import math
import logging
from typing import Optional
from django.core.cache import cache

logger = logging.getLogger(__name__)

_CACHE_TTL = 4 * 3600  # 4 hours


def _ema(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    k = 2 / (period + 1)
    result = [sum(values[:period]) / period]
    for v in values[period:]:
        result.append(v * k + result[-1] * (1 - k))
    return result


def _atr(rows: list[dict], period: int = 14) -> float:
    trs = []
    for i in range(1, len(rows)):
        h = float(rows[i]["high"])
        l = float(rows[i]["low"])
        pc = float(rows[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < period:
        return trs[-1] if trs else 0
    # Wilder's smoothing
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return round(atr, 2)


def _swing_levels(
    rows: list[dict], lookback: int = 5
) -> tuple[list[float], list[float]]:
    """Return significant swing highs and swing lows from recent 60 days."""
    rows60 = rows[-60:]
    highs, lows = [], []
    for i in range(lookback, len(rows60) - lookback):
        h = float(rows60[i]["high"])
        l = float(rows60[i]["low"])
        if all(
            h >= float(rows60[i + j]["high"])
            for j in range(-lookback, lookback + 1)
            if j != 0
        ):
            highs.append(h)
        if all(
            l <= float(rows60[i + j]["low"])
            for j in range(-lookback, lookback + 1)
            if j != 0
        ):
            lows.append(l)
    return highs, lows


def compute_historical_context(index: str, days: int = 365) -> Optional[dict]:
    """
    Compute full historical context dict from MarketRecord daily data.
    Returns None if insufficient data.
    """
    import datetime
    from marketdata.models import MarketRecord

    cutoff = datetime.date.today() - datetime.timedelta(days=days)
    rows = list(
        MarketRecord.objects.filter(index=index, interval="1d", date__gte=cutoff)
        .order_by("date")
        .values(
            "date", "open", "high", "low", "close", "vix", "fii_net", "pcr", "volume"
        )
    )

    if len(rows) < 20:
        return None

    closes = [float(r["close"]) for r in rows if r["close"]]
    highs = [float(r["high"]) for r in rows if r["high"]]
    lows = [float(r["low"]) for r in rows if r["low"]]
    vix_series = [float(r["vix"]) for r in rows if r.get("vix") and float(r["vix"]) > 0]
    fii_series = [
        float(r["fii_net"])
        for r in rows
        if r.get("fii_net") and float(r["fii_net"]) != 0
    ]

    spot = closes[-1] if closes else 0

    # ── EMAs ─────────────────────────────────────────────────────────────────
    ema20 = _ema(closes, 20)
    ema50 = _ema(closes, 50)
    ema200 = _ema(closes, 200)

    ema20_val = round(ema20[-1], 2) if ema20 else 0
    ema50_val = round(ema50[-1], 2) if ema50 else 0
    ema200_val = round(ema200[-1], 2) if ema200 else 0

    # EMA trend: +1 for each bullish condition
    ema_bull = 0
    ema_bear = 0
    if ema20_val and spot:
        if spot > ema20_val:
            ema_bull += 1
        else:
            ema_bear += 1
    if ema50_val and spot:
        if spot > ema50_val:
            ema_bull += 1
        else:
            ema_bear += 1
    if ema200_val and spot:
        if spot > ema200_val:
            ema_bull += 1
        else:
            ema_bear += 1
    if ema20_val and ema50_val:
        if ema20_val > ema50_val:
            ema_bull += 1
        else:
            ema_bear += 1

    ema_trend = (
        "BULLISH"
        if ema_bull > ema_bear
        else ("BEARISH" if ema_bear > ema_bull else "NEUTRAL")
    )

    # ── 52-week high/low ─────────────────────────────────────────────────────
    w52_high = round(max(highs), 2) if highs else 0
    w52_low = round(min(lows), 2) if lows else 0
    w52_range = w52_high - w52_low
    w52_pct = round((spot - w52_low) / w52_range * 100, 1) if w52_range else 50

    # ── ATR 14 ───────────────────────────────────────────────────────────────
    atr14 = _atr(rows) if len(rows) >= 15 else 0

    # ── VIX percentile ───────────────────────────────────────────────────────
    vix_current = vix_series[-1] if vix_series else 0
    if len(vix_series) >= 10:
        vix_sorted = sorted(vix_series)
        below = sum(1 for v in vix_sorted if v <= vix_current)
        vix_pct = round(below / len(vix_sorted) * 100, 1)
    else:
        vix_pct = 50.0
    # Low VIX percentile = cheap options (good to buy), high = expensive options (bad to buy)
    vix_regime = (
        "CHEAP" if vix_pct < 30 else ("EXPENSIVE" if vix_pct > 70 else "NORMAL")
    )

    # ── FII trend ────────────────────────────────────────────────────────────
    fii_5d = round(sum(fii_series[-5:]), 0) if len(fii_series) >= 5 else 0
    fii_20d = round(sum(fii_series[-20:]), 0) if len(fii_series) >= 20 else 0
    # FII momentum: recent 5d vs 20d average per day
    fii_5d_avg = fii_5d / 5 if fii_5d else 0
    fii_20d_avg = fii_20d / 20 if fii_20d else 0
    fii_trend = (
        "BULLISH"
        if fii_5d_avg > fii_20d_avg and fii_5d > 0
        else ("BEARISH" if fii_5d_avg < fii_20d_avg and fii_5d < 0 else "NEUTRAL")
    )

    # ── Swing support/resistance ──────────────────────────────────────────────
    swing_highs, swing_lows = _swing_levels(rows)
    # Nearest resistance above spot, nearest support below spot
    res_levels = sorted([h for h in swing_highs if h > spot])
    sup_levels = sorted([l for l in swing_lows if l < spot], reverse=True)
    nearest_resistance = res_levels[0] if res_levels else w52_high
    nearest_support = sup_levels[0] if sup_levels else w52_low

    # ── Overall historical bias ───────────────────────────────────────────────
    # Counts: EMA trend + FII trend + VIX regime (cheap = buy-friendly)
    h_bull = sum(
        [
            ema_trend == "BULLISH",
            fii_trend == "BULLISH",
            vix_regime
            in ("CHEAP", "NORMAL"),  # cheap/normal IV = better to buy options
            w52_pct > 50,  # spot in upper half of 52W range
        ]
    )
    h_bear = sum(
        [
            ema_trend == "BEARISH",
            fii_trend == "BEARISH",
            vix_regime == "EXPENSIVE",  # expensive IV = option buyer disadvantage
            w52_pct < 50,
        ]
    )
    hist_bias = (
        "BULLISH" if h_bull > h_bear else ("BEARISH" if h_bear > h_bull else "NEUTRAL")
    )

    return {
        # EMAs
        "ema20": ema20_val,
        "ema50": ema50_val,
        "ema200": ema200_val,
        "ema_trend": ema_trend,
        "ema_bull": ema_bull,
        "ema_bear": ema_bear,
        # 52W
        "w52_high": w52_high,
        "w52_low": w52_low,
        "w52_pct": w52_pct,  # where spot sits in 52W range (0=at low, 100=at high)
        # Volatility
        "atr14": atr14,
        "vix_current": round(vix_current, 2),
        "vix_pct": vix_pct,  # VIX percentile vs 1-year history
        "vix_regime": vix_regime,  # CHEAP / NORMAL / EXPENSIVE
        # FII flow
        "fii_5d": int(fii_5d),
        "fii_20d": int(fii_20d),
        "fii_trend": fii_trend,
        # Structure
        "nearest_resistance": round(nearest_resistance, 0),
        "nearest_support": round(nearest_support, 0),
        "swing_highs": [round(h, 0) for h in swing_highs[-3:]],
        "swing_lows": [round(l, 0) for l in swing_lows[-3:]],
        # Summary
        "hist_bias": hist_bias,
        "hist_bull": h_bull,
        "hist_bear": h_bear,
        "data_days": len(rows),
    }


def get_historical_context(index: str) -> Optional[dict]:
    """Cached wrapper — 4h TTL. Call this everywhere instead of compute directly."""
    key = f"hist_ctx:{index.upper()}"
    cached = cache.get(key)
    if cached:
        return cached
    result = compute_historical_context(index)
    if result:
        cache.set(key, result, _CACHE_TTL)
    return result


def invalidate_historical_context(index: str = None):
    """Call after daily data update to force recompute."""
    if index:
        cache.delete(f"hist_ctx:{index.upper()}")
    else:
        for idx in ("NIFTY", "BANKNIFTY", "SENSEX"):
            cache.delete(f"hist_ctx:{idx}")
