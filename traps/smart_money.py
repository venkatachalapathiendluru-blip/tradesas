"""
Smart Money Concepts (SMC) for option buyers.
Detects: Order Blocks, Fair Value Gaps, Liquidity levels, Max Pain dynamics.
Runs daily at 8:45 AM to produce SmartMoneyLevel objects.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


def _get_candles(index: str, n: int = 30) -> List[Dict]:
    from marketdata.models import MarketRecord

    qs = (
        MarketRecord.objects.filter(index=index.upper())
        .order_by("-date")[:n]
        .values("date", "open", "high", "low", "close", "points")
    )
    result = []
    for r in qs:
        result.append(
            {
                "date": r["date"],
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "points": float(r["points"]),
            }
        )
    return result  # newest first


# ── Order Block Detection ───────────────────────────────────────────────────


def find_order_blocks(candles: List[Dict]) -> List[Dict]:
    """
    Bullish OB: last bearish candle before a significant upward move.
    Bearish OB: last bullish candle before a significant downward move.
    """
    if len(candles) < 5:
        return []

    blocks = []
    # Work chronologically (reverse list)
    chron = list(reversed(candles))

    for i in range(1, len(chron) - 3):
        c = chron[i]
        nxt1 = chron[i + 1]
        nxt2 = chron[i + 2]

        # Bullish OB: bearish candle followed by 2 strong bullish candles
        if (
            c["close"] < c["open"]  # bearish candle
            and nxt1["close"] > nxt1["open"]  # next bullish
            and nxt2["close"] > nxt2["open"]  # next-next bullish
            and nxt2["high"] > c["high"] * 1.003
        ):  # strong move up
            strength = min(100, int(abs(nxt2["high"] - c["high"]) / c["high"] * 2000))
            blocks.append(
                {
                    "type": "ORDER_BLOCK_BULL",
                    "date": c["date"],
                    "price": (c["high"] + c["low"]) / 2,
                    "price_high": c["high"],
                    "price_low": c["low"],
                    "strength": max(strength, 50),
                    "description": f"Bullish OB from {c['date']} — institutions bought here",
                }
            )

        # Bearish OB: bullish candle followed by 2 strong bearish candles
        if (
            c["close"] > c["open"]
            and nxt1["close"] < nxt1["open"]
            and nxt2["close"] < nxt2["open"]
            and nxt2["low"] < c["low"] * 0.997
        ):
            strength = min(100, int(abs(c["low"] - nxt2["low"]) / c["low"] * 2000))
            blocks.append(
                {
                    "type": "ORDER_BLOCK_BEAR",
                    "date": c["date"],
                    "price": (c["high"] + c["low"]) / 2,
                    "price_high": c["high"],
                    "price_low": c["low"],
                    "strength": max(strength, 50),
                    "description": f"Bearish OB from {c['date']} — institutions sold here",
                }
            )

    # Keep only the 3 most recent / strongest per type
    bull_obs = sorted(
        [b for b in blocks if b["type"] == "ORDER_BLOCK_BULL"],
        key=lambda x: x["strength"],
        reverse=True,
    )[:3]
    bear_obs = sorted(
        [b for b in blocks if b["type"] == "ORDER_BLOCK_BEAR"],
        key=lambda x: x["strength"],
        reverse=True,
    )[:3]
    return bull_obs + bear_obs


# ── Fair Value Gap Detection ─────────────────────────────────────────────────


def find_fvg(candles: List[Dict]) -> List[Dict]:
    """
    FVG: 3-candle pattern where candle[0].high < candle[2].low (bullish gap)
         or candle[0].low > candle[2].high (bearish gap).
    Price tends to return and fill these gaps.
    """
    if len(candles) < 3:
        return []

    gaps = []
    chron = list(reversed(candles))

    for i in range(len(chron) - 2):
        c1, c2, c3 = chron[i], chron[i + 1], chron[i + 2]

        # Bullish FVG: gap up — c1.high < c3.low
        if c3["low"] > c1["high"]:
            gap_size = c3["low"] - c1["high"]
            gap_pct = gap_size / c1["high"] * 100
            if gap_pct >= 0.15:  # at least 0.15% gap
                gaps.append(
                    {
                        "type": "FVG_BULL",
                        "date": c2["date"],
                        "price": (c1["high"] + c3["low"]) / 2,
                        "price_low": c1["high"],
                        "price_high": c3["low"],
                        "strength": min(100, int(gap_pct * 40)),
                        "description": f"Bullish FVG {c1['date']}→{c3['date']}: unfilled gap {c1['high']:.0f}–{c3['low']:.0f}",
                    }
                )

        # Bearish FVG: gap down — c1.low > c3.high
        if c1["low"] > c3["high"]:
            gap_size = c1["low"] - c3["high"]
            gap_pct = gap_size / c3["high"] * 100
            if gap_pct >= 0.15:
                gaps.append(
                    {
                        "type": "FVG_BEAR",
                        "date": c2["date"],
                        "price": (c3["high"] + c1["low"]) / 2,
                        "price_high": c1["low"],
                        "price_low": c3["high"],
                        "strength": min(100, int(gap_pct * 40)),
                        "description": f"Bearish FVG {c1['date']}→{c3['date']}: unfilled gap {c3['high']:.0f}–{c1['low']:.0f}",
                    }
                )

    # Return most recent 4 gaps
    return sorted(gaps, key=lambda x: x["date"], reverse=True)[:4]


# ── Liquidity Levels (equal highs / equal lows) ──────────────────────────────


def find_liquidity_levels(candles: List[Dict]) -> List[Dict]:
    """
    Equal highs/lows where stop clusters form.
    These are institutional TARGETS — price sweeps them then reverses.
    """
    if len(candles) < 5:
        return []

    avg_range = sum(c["high"] - c["low"] for c in candles[:10]) / min(10, len(candles))
    tolerance = avg_range * 0.20

    levels = []
    highs = [(c["date"], c["high"]) for c in candles[:15]]
    lows = [(c["date"], c["low"]) for c in candles[:15]]

    # Find equal highs
    for i in range(len(highs) - 1):
        cluster = [highs[i]]
        for j in range(i + 1, len(highs)):
            if abs(highs[j][1] - highs[i][1]) <= tolerance:
                cluster.append(highs[j])
        if len(cluster) >= 2:
            lvl_price = sum(h[1] for h in cluster) / len(cluster)
            levels.append(
                {
                    "type": "LIQUIDITY_HIGH",
                    "date": cluster[0][0],
                    "price": lvl_price,
                    "price_high": lvl_price + tolerance / 2,
                    "price_low": lvl_price - tolerance / 2,
                    "strength": min(100, len(cluster) * 25),
                    "description": f"Equal highs cluster at {lvl_price:.0f} ({len(cluster)} touches) — stop-hunt target",
                }
            )
            break

    # Find equal lows
    for i in range(len(lows) - 1):
        cluster = [lows[i]]
        for j in range(i + 1, len(lows)):
            if abs(lows[j][1] - lows[i][1]) <= tolerance:
                cluster.append(lows[j])
        if len(cluster) >= 2:
            lvl_price = sum(l[1] for l in cluster) / len(cluster)
            levels.append(
                {
                    "type": "LIQUIDITY_LOW",
                    "date": cluster[0][0],
                    "price": lvl_price,
                    "price_high": lvl_price + tolerance / 2,
                    "price_low": lvl_price - tolerance / 2,
                    "strength": min(100, len(cluster) * 25),
                    "description": f"Equal lows cluster at {lvl_price:.0f} ({len(cluster)} touches) — stop-hunt target",
                }
            )
            break

    return levels


# ── Support / Resistance ─────────────────────────────────────────────────────


def find_sr_levels(candles: List[Dict]) -> List[Dict]:
    """Key S/R from previous day high/low, weekly extremes."""
    if not candles:
        return []

    prev = candles[0]
    week = candles[:5]

    return [
        {
            "type": "PREV_HIGH",
            "date": prev["date"],
            "price": prev["high"],
            "price_high": prev["high"],
            "price_low": prev["high"],
            "strength": 75,
            "description": f"Previous day high: {prev['high']:.0f}",
        },
        {
            "type": "PREV_LOW",
            "date": prev["date"],
            "price": prev["low"],
            "price_high": prev["low"],
            "price_low": prev["low"],
            "strength": 75,
            "description": f"Previous day low: {prev['low']:.0f}",
        },
        {
            "type": "WEEKLY_HIGH",
            "date": week[0]["date"],
            "price": max(c["high"] for c in week),
            "price_high": max(c["high"] for c in week),
            "price_low": max(c["high"] for c in week),
            "strength": 85,
            "description": f"Weekly high: {max(c['high'] for c in week):.0f}",
        },
        {
            "type": "WEEKLY_LOW",
            "date": week[0]["date"],
            "price": min(c["low"] for c in week),
            "price_high": min(c["low"] for c in week),
            "price_low": min(c["low"] for c in week),
            "strength": 85,
            "description": f"Weekly low: {min(c['low'] for c in week):.0f}",
        },
    ]


# ── Master: compute and save all levels ─────────────────────────────────────


def compute_and_save_levels(index: str) -> int:
    """Run all SMC detectors and persist to SmartMoneyLevel."""
    from .models import SmartMoneyLevel
    from optionchain import data_cache

    idx = index.upper()
    today = date.today()

    # Deactivate yesterday's levels
    SmartMoneyLevel.objects.filter(index=idx, date__lt=today).update(is_active=False)

    candles = _get_candles(idx, 30)
    if not candles:
        return 0

    all_raw = []
    all_raw.extend(find_order_blocks(candles))
    all_raw.extend(find_fvg(candles))
    all_raw.extend(find_liquidity_levels(candles))
    all_raw.extend(find_sr_levels(candles))

    # Max pain from live cache
    cached = data_cache.get(idx)
    if cached and cached.get("max_pain"):
        all_raw.append(
            {
                "type": "MAX_PAIN",
                "date": today,
                "price": float(cached["max_pain"]),
                "price_high": float(cached["max_pain"]),
                "price_low": float(cached["max_pain"]),
                "strength": 80,
                "description": f"Max Pain: {cached['max_pain']:.0f} — weekly options expiry magnet",
            }
        )

    # Bulk create (skip if already exists for today)
    SmartMoneyLevel.objects.filter(index=idx, date=today).delete()
    objs = [
        SmartMoneyLevel(
            index=idx,
            date=today,
            level_type=r["type"],
            price=r["price"],
            price_high=r.get("price_high", r["price"]),
            price_low=r.get("price_low", r["price"]),
            strength=r.get("strength", 50),
            description=r.get("description", ""),
            is_active=True,
        )
        for r in all_raw
    ]
    SmartMoneyLevel.objects.bulk_create(objs)
    return len(objs)


def get_levels_for_display(index: str) -> List[Dict]:
    """Return today's (or most recent) levels as dicts for the dashboard."""
    from .models import SmartMoneyLevel

    idx = index.upper()
    qs = SmartMoneyLevel.objects.filter(index=idx, is_active=True).order_by("price")

    return [
        {
            "type": lvl.level_type,
            "label": lvl.get_level_type_display(),
            "price": lvl.price,
            "price_high": lvl.price_high,
            "price_low": lvl.price_low,
            "strength": lvl.strength,
            "description": lvl.description,
            "color": lvl.color_class,
            "is_bullish": lvl.is_bullish,
        }
        for lvl in qs
    ]
