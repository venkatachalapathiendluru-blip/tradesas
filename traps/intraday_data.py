"""
Intraday VWAP + Volume Profile from Upstox 1-minute candles.
Cached 2 minutes to avoid hammering the API.

VWAP  = Σ(Typical Price × Volume) / Σ(Volume)
POC   = price level with highest volume (Point of Control)
VAH   = upper edge of 70% value area
VAL   = lower edge of 70% value area
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

INSTRUMENT_KEY = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
}
CACHE_TTL = 120  # 2 minutes


def fetch_intraday_candles(index: str) -> List[Dict]:
    """
    Fetch today's 1-minute candles for the index from Upstox.
    Returns list of dicts: {ts, open, high, low, close, volume}
    """
    from optionchain.upstox import get_access_token, _session, BASE_URL

    token = get_access_token()
    if not token:
        return []

    idx_key = INSTRUMENT_KEY.get(index.upper())
    if not idx_key:
        return []

    try:
        from urllib.parse import quote

        encoded = quote(idx_key, safe="")
        url = f"{BASE_URL}/historical-candle/intraday/{encoded}/1minute"
        hdrs = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        r = _session().get(url, headers=hdrs, timeout=5)
        if r.status_code != 200:
            logger.debug("Upstox intraday %s HTTP %d", index, r.status_code)
            return []

        raw = r.json()
        if raw.get("status") != "success":
            return []

        candles = raw.get("data", {}).get("candles", [])
        result = []
        for c in candles:
            if len(c) < 6:
                continue
            result.append(
                {
                    "ts": c[0],
                    "open": float(c[1]),
                    "high": float(c[2]),
                    "low": float(c[3]),
                    "close": float(c[4]),
                    "volume": float(c[5]),
                }
            )
        result.sort(key=lambda x: x["ts"])  # oldest first
        return result

    except Exception as e:
        logger.debug("Intraday fetch error for %s: %s", index, e)
        return []


def compute_vwap(candles: List[Dict]) -> float:
    """VWAP = Σ(Typical Price × Volume) / Σ(Volume)"""
    num = den = 0.0
    for c in candles:
        tp = (c["high"] + c["low"] + c["close"]) / 3
        vol = c["volume"]
        num += tp * vol
        den += vol
    return round(num / den, 2) if den else 0.0


def compute_volume_profile(candles: List[Dict], bucket_size: float = 50.0) -> Dict:
    """
    Bucket volume by price level, find POC, VAH, VAL (70% value area).
    bucket_size: NIFTY=50, SENSEX=100
    """
    if not candles:
        return {"poc": 0, "vah": 0, "val": 0, "buckets": []}

    # Build volume-by-bucket map
    vol_map: Dict[float, float] = {}
    for c in candles:
        # distribute candle volume across price buckets it touched
        lo_bucket = round(c["low"] / bucket_size) * bucket_size
        hi_bucket = round(c["high"] / bucket_size) * bucket_size
        n_buckets = max(1, int((hi_bucket - lo_bucket) / bucket_size) + 1)
        per_bucket = c["volume"] / n_buckets
        b = lo_bucket
        while b <= hi_bucket + 0.01:
            vol_map[b] = vol_map.get(b, 0) + per_bucket
            b += bucket_size

    if not vol_map:
        return {"poc": 0, "vah": 0, "val": 0, "buckets": []}

    # POC = price with max volume
    poc = max(vol_map, key=lambda k: vol_map[k])

    # Value area = 70% of total volume around POC
    total_vol = sum(vol_map.values())
    target_vol = total_vol * 0.70

    sorted_prices = sorted(vol_map.keys())
    poc_idx = sorted_prices.index(poc)

    # Expand above/below poc until we capture 70%
    lo_idx = hi_idx = poc_idx
    area_vol = vol_map[poc]
    while area_vol < target_vol:
        can_go_up = hi_idx + 1 < len(sorted_prices)
        can_go_down = lo_idx - 1 >= 0
        if not can_go_up and not can_go_down:
            break
        up_vol = vol_map[sorted_prices[hi_idx + 1]] if can_go_up else -1
        down_vol = vol_map[sorted_prices[lo_idx - 1]] if can_go_down else -1
        if up_vol >= down_vol:
            hi_idx += 1
            area_vol += vol_map[sorted_prices[hi_idx]]
        else:
            lo_idx -= 1
            area_vol += vol_map[sorted_prices[lo_idx]]

    vah = sorted_prices[hi_idx]
    val = sorted_prices[lo_idx]

    buckets = [
        {
            "price": p,
            "volume": round(vol_map[p], 0),
            "is_poc": p == poc,
            "is_vah": p == vah,
            "is_val": p == val,
        }
        for p in sorted_prices
    ]

    return {"poc": poc, "vah": vah, "val": val, "buckets": buckets}


def get_intraday_levels(index: str) -> Dict:
    """
    Cached call: fetch candles, compute VWAP + Volume Profile.
    Returns {vwap, poc, vah, val, candles_count, has_data}
    """
    from django.core.cache import cache

    idx = index.upper()
    cache_key = f"intraday_levels_{idx}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    bucket = {"NIFTY": 50.0, "BANKNIFTY": 100.0, "SENSEX": 100.0}.get(idx, 50.0)

    candles = fetch_intraday_candles(idx)
    if not candles:
        result = {
            "vwap": 0,
            "poc": 0,
            "vah": 0,
            "val": 0,
            "candles_count": 0,
            "has_data": False,
        }
        cache.set(cache_key, result, timeout=60)
        return result

    vwap = compute_vwap(candles)
    profile = compute_volume_profile(candles, bucket_size=bucket)

    result = {
        "vwap": vwap,
        "poc": profile["poc"],
        "vah": profile["vah"],
        "val": profile["val"],
        "buckets": profile["buckets"][-20:],  # top 20 price levels for chart
        "candles_count": len(candles),
        "has_data": bool(vwap and profile["poc"]),
    }
    cache.set(cache_key, result, timeout=CACHE_TTL)
    return result
