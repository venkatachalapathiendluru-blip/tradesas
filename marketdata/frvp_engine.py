"""
marketdata/frvp_engine.py

Fixed Range Volume Profile (FRVP) calculator.
Computes POC, VAH, VAL and key volume nodes from the last N trading days
of intraday 5-min OHLCV data (yfinance).

Design:
  - Fully isolated — no imports from other app modules.
  - Always uses the most recent complete data → works for any future date.
  - Cached in Redis (1-hour TTL) so yfinance is not hit on every page load.
  - Returns None on any failure — the caller should degrade gracefully.
"""

import logging
from typing import Optional

logger = logging.getLogger(__name__)

# yfinance price symbols for each index (OHLC — no volume on index tickers)
_SYMBOLS = {
    "NIFTY": "^NSEI",
    "SENSEX": "^BSESN",
    "BANKNIFTY": "^NSEBANK",
}

# ETF proxies used solely for volume (highly correlated with index)
_VOL_PROXIES = {
    "NIFTY": "NIFTYBEES.NS",
    "SENSEX": "SENSEXBEES.BO",
    "BANKNIFTY": "BANKBEES.NS",
}

# Strike step (used as histogram bucket width)
_STEPS = {
    "NIFTY": 50,
    "SENSEX": 100,
    "BANKNIFTY": 100,
}

_VALUE_AREA_PCT = 0.70  # 70% of total volume = standard value area


def _fetch_intraday(index: str, days: int = 5) -> Optional[object]:
    """
    Return a DataFrame of 5-min bars with index OHLC + ETF volume merged by timestamp.
    Index tickers (^NSEI etc.) have no volume, so we pull volume from the tracking ETF.
    """
    try:
        import yfinance as yf
        import warnings

        price_sym = _SYMBOLS[index]
        vol_sym = _VOL_PROXIES[index]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            price_df = yf.Ticker(price_sym).history(
                period=f"{days}d", interval="5m", auto_adjust=True
            )
            vol_df = yf.Ticker(vol_sym).history(
                period=f"{days}d", interval="5m", auto_adjust=True
            )
        if price_df is None or price_df.empty:
            return None
        # Normalize index to UTC-naive for merge
        price_df.index = (
            price_df.index.tz_localize(None)
            if price_df.index.tzinfo is None
            else price_df.index.tz_convert("UTC").tz_localize(None)
        )
        if vol_df is not None and not vol_df.empty:
            vol_df.index = (
                vol_df.index.tz_localize(None)
                if vol_df.index.tzinfo is None
                else vol_df.index.tz_convert("UTC").tz_localize(None)
            )
            price_df["Volume"] = vol_df["Volume"].reindex(
                price_df.index, method="nearest", tolerance="5min"
            )
            price_df["Volume"] = price_df["Volume"].fillna(0)
        return price_df
    except Exception as exc:
        logger.debug("FRVP fetch failed for %s: %s", index, exc)
        return None


def _build_histogram(data, step: int) -> dict:
    """
    Build a {price_level: total_volume} histogram.
    Each 5-min bar contributes its volume to the bucket nearest its typical price.
    Falls back to equal weight (1 candle = 1 unit) when volume is unavailable.
    """
    # Check if volume is usable
    try:
        total_vol = float(data["Volume"].sum())
    except Exception:
        total_vol = 0.0
    use_vol = total_vol > 0

    vol_by_price: dict = {}
    for _, row in data.iterrows():
        try:
            high = float(row["High"])
            low = float(row["Low"])
            close = float(row["Close"])
            if high <= 0:
                continue
            volume = float(row["Volume"]) if use_vol else 1.0
            if use_vol and volume <= 0:
                continue
            typical = (high + low + close) / 3.0
            bucket = round(typical / step) * step
            vol_by_price[bucket] = vol_by_price.get(bucket, 0.0) + volume
        except Exception:
            continue
    return vol_by_price


def _value_area(vol_by_price: dict, poc: int) -> tuple:
    """
    Expand from POC until 70% of total volume is enclosed.
    Returns (vah, val).
    """
    sorted_prices = sorted(vol_by_price.keys())
    total_volume = sum(vol_by_price.values())
    target = total_volume * _VALUE_AREA_PCT

    if poc not in sorted_prices:
        return poc, poc

    va_vol = vol_by_price[poc]
    lo_idx = sorted_prices.index(poc)
    hi_idx = lo_idx

    while va_vol < target:
        can_up = hi_idx + 1 < len(sorted_prices)
        can_dn = lo_idx - 1 >= 0
        if not can_up and not can_dn:
            break
        up_vol = vol_by_price.get(sorted_prices[hi_idx + 1], 0) if can_up else 0
        dn_vol = vol_by_price.get(sorted_prices[lo_idx - 1], 0) if can_dn else 0
        # Take whichever side adds more volume (standard CME rule)
        if up_vol >= dn_vol and can_up:
            hi_idx += 1
            va_vol += up_vol
        elif can_dn:
            lo_idx -= 1
            va_vol += dn_vol
        else:
            hi_idx += 1
            va_vol += up_vol

    return sorted_prices[hi_idx], sorted_prices[lo_idx]


def compute_frvp(index: str, days: int = 5) -> Optional[dict]:
    """
    Compute FRVP for the last `days` trading days.

    Returns a dict with:
        poc          int   Point of Control (highest-volume price)
        vah          int   Value Area High (upper 70% boundary)
        val          int   Value Area Low  (lower 70% boundary)
        key_nodes    list  Top-5 volume nodes outside the value area
        inside_nodes list  Top-3 volume nodes inside the value area (excl POC)
        step         int   Bucket width used
        days         int   Days of data used
        data_from    str   Earliest date in dataset (YYYY-MM-DD)
        data_to      str   Latest date in dataset (YYYY-MM-DD)
        poc_vol_pct  float POC's share of total volume (%)
    """
    index = (index or "NIFTY").upper()
    step = _STEPS.get(index, 50)

    if index not in _SYMBOLS:
        return None

    data = _fetch_intraday(index, days=days)
    if data is None or data.empty:
        return None

    hist = _build_histogram(data, step)
    if not hist or len(hist) < 3:
        return None

    poc = max(hist, key=hist.get)
    vah, val = _value_area(hist, poc)
    total_vol = sum(hist.values())

    # Nodes outside value area (resistance above VAH, support below VAL)
    outside = {p: v for p, v in hist.items() if p > vah or p < val}
    # Nodes inside value area (excluding POC itself)
    inside = {p: v for p, v in hist.items() if val <= p <= vah and p != poc}

    key_nodes = sorted(
        [p for p, _ in sorted(outside.items(), key=lambda x: x[1], reverse=True)[:5]]
    )
    inside_nodes = sorted(
        [p for p, _ in sorted(inside.items(), key=lambda x: x[1], reverse=True)[:3]]
    )

    try:
        idx = data.index
        data_from = str(idx.min().date())
        data_to = str(idx.max().date())
    except Exception:
        data_from = data_to = ""

    poc_vol_pct = round(hist[poc] / total_vol * 100, 1) if total_vol else 0

    return {
        "poc": poc,
        "vah": vah,
        "val": val,
        "key_nodes": key_nodes,
        "inside_nodes": inside_nodes,
        "step": step,
        "days": days,
        "data_from": data_from,
        "data_to": data_to,
        "poc_vol_pct": poc_vol_pct,
    }


def compute_frvp_cached(index: str, days: int = 5, ttl: int = 3600) -> Optional[dict]:
    """
    Redis-cached wrapper around compute_frvp.
    TTL defaults to 1 hour — yfinance is only hit once per session.
    """
    _cache_key = f"frvp:{index.upper()}:{days}d"
    try:
        from django.core.cache import cache

        hit = cache.get(_cache_key)
        if hit:
            return hit
    except Exception:
        pass

    result = compute_frvp(index, days=days)
    if result:
        try:
            from django.core.cache import cache

            cache.set(_cache_key, result, ttl)
        except Exception:
            pass
    return result


def frvp_context(index: str, spot: float, days: int = 5) -> dict:
    """
    Compute FRVP and enrich with spot-relative context for the template.
    Always returns a safe dict — empty dict on any failure.
    """
    try:
        frvp = compute_frvp_cached(index, days=days)
        if not frvp or not spot:
            return {}

        poc = frvp["poc"]
        vah = frvp["vah"]
        val = frvp["val"]

        # Where is spot relative to value area?
        if spot > vah:
            zone = "ABOVE_VA"
            zone_label = "Above Value Area — supply zone"
            zone_css = "frvp-above"
        elif spot < val:
            zone = "BELOW_VA"
            zone_label = "Below Value Area — demand zone"
            zone_css = "frvp-below"
        else:
            zone = "INSIDE_VA"
            zone_label = "Inside Value Area — balanced"
            zone_css = "frvp-inside"

        # Distance from key levels (in points and %)
        def _dist(level):
            pts = round(spot - level)
            pct = round((spot - level) / level * 100, 2) if level else 0
            return {"pts": pts, "pct": pct, "above": pts > 0}

        # Proximity alert: within 0.3% of VAH/VAL/POC
        step = frvp["step"]
        near_vah = abs(spot - vah) / vah * 100 < 0.3 if vah else False
        near_val = abs(spot - val) / val * 100 < 0.3 if val else False
        near_poc = abs(spot - poc) / poc * 100 < 0.2 if poc else False

        proximity_note = None
        if near_vah and spot > vah - step:
            proximity_note = {
                "level": "VAH",
                "action": "resistance",
                "css": "warn",
                "msg": f"Spot near VAH {vah:,} — watch for rejection",
            }
        elif near_val and spot < val + step:
            proximity_note = {
                "level": "VAL",
                "action": "support",
                "css": "info",
                "msg": f"Spot near VAL {val:,} — watch for bounce or breakdown",
            }
        elif near_poc:
            proximity_note = {
                "level": "POC",
                "action": "equilibrium",
                "css": "neut",
                "msg": f"Spot at POC {poc:,} — market equilibrium, direction unclear",
            }

        return {
            **frvp,
            "zone": zone,
            "zone_label": zone_label,
            "zone_css": zone_css,
            "dist_poc": _dist(poc),
            "dist_vah": _dist(vah),
            "dist_val": _dist(val),
            "near_vah": near_vah,
            "near_val": near_val,
            "near_poc": near_poc,
            "proximity_note": proximity_note,
        }
    except Exception as exc:
        logger.debug("frvp_context failed for %s: %s", index, exc)
        return {}
