"""
autotrade/services/candle_service.py

Generic 5-minute OHLCV candle fetcher via Upstox v2 API.

Works for any Upstox instrument key — index, stock futures, MCX, currency.
Caches results in Redis for 90 seconds to avoid redundant API calls.

Usage:
    from autotrade.services.candle_service import get_candles_5m
    candles = get_candles_5m("NSE_FO|NIFTY26JULFUT")
    # Returns list of {time, open, high, low, close, volume}
"""

from __future__ import annotations

import logging
from typing import Optional

from django.core.cache import cache

logger = logging.getLogger(__name__)

CACHE_TTL = 90  # seconds
UPSTOX_BASE = "https://api.upstox.com/v2"


def get_candles_5m(
    instrument_key: str,
    n_bars: int = 78,  # full day of 5m bars (9:15–15:30 = 75 bars; add buffer)
) -> list:
    """
    Fetch today's intraday 5-minute candles for any Upstox instrument.

    Tries:
        1. Redis cache (90s TTL)
        2. Upstox /v2/historical-candle/intraday/{key}/5minute
        3. Empty list on failure

    Args:
        instrument_key: Upstox instrument_key, e.g. "NSE_INDEX|Nifty 50",
                        "NSE_FO|NIFTY26JULFUT", "MCX_FO|GOLDOCT26FUT", "CDS_FO|USDINRSEP26FUT"
        n_bars: maximum bars to return (most recent first → reversed to chronological)

    Returns:
        list of {time: str, open: float, high: float, low: float, close: float, volume: int}
        sorted chronologically (oldest first)
    """
    if not instrument_key:
        return []

    cache_key = f"candles_5m_svc:{instrument_key}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    candles = _fetch_from_upstox(instrument_key, interval="5minute")
    if candles:
        cache.set(cache_key, candles[-n_bars:], CACHE_TTL)
        return candles[-n_bars:]

    return []


def get_candles_1m(instrument_key: str, n_bars: int = 390) -> list:
    """Fetch 1-minute candles — same logic, different interval."""
    if not instrument_key:
        return []

    cache_key = f"candles_1m_svc:{instrument_key}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    candles = _fetch_from_upstox(instrument_key, interval="1minute")
    if candles:
        cache.set(cache_key, candles[-n_bars:], 60)
        return candles[-n_bars:]

    return []


def get_candles_15m(instrument_key: str, n_bars: int = 26) -> list:
    """Fetch 15-minute candles."""
    if not instrument_key:
        return []

    cache_key = f"candles_15m_svc:{instrument_key}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    candles = _fetch_from_upstox(instrument_key, interval="30minute")
    if candles:
        # aggregate pairs into 15m if needed — use 30m as best available intraday
        cache.set(cache_key, candles[-n_bars:], 120)
        return candles[-n_bars:]

    return []


def _fetch_from_upstox(instrument_key: str, interval: str = "5minute") -> list:
    """
    Call Upstox /v2/historical-candle/intraday/{instrument_key}/{interval}.
    Returns chronological OHLCV list or [] on any error.
    """
    try:
        import requests
        from urllib.parse import quote

        from django.core.cache import cache as _cache

        # Upstox token from platform auth (shared token used for data feed)
        token = _cache.get("upstox_access_token")
        if not token:
            logger.debug("[CANDLE SVC] No Upstox token — skipping %s", instrument_key)
            return []

        url = f"{UPSTOX_BASE}/historical-candle/intraday/{quote(instrument_key, safe='')}/{interval}"
        resp = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=8,
        )
        if resp.status_code != 200:
            logger.debug(
                "[CANDLE SVC] HTTP %d for %s %s", resp.status_code, instrument_key, interval
            )
            return []

        raw_candles = resp.json().get("data", {}).get("candles", [])
        # Upstox format: [timestamp_str, open, high, low, close, volume, oi]
        # timestamp: "2026-06-30T09:15:00+05:30"
        result = []
        for row in raw_candles:
            if len(row) < 6:
                continue
            try:
                result.append({
                    "time": row[0],
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": int(row[5]),
                })
            except (TypeError, ValueError):
                continue

        # Upstox returns newest-first; reverse to chronological
        result.reverse()
        return result

    except Exception as exc:
        logger.warning("[CANDLE SVC] Error fetching %s %s: %s", instrument_key, interval, exc)
        return []


def get_instrument_key_for_futures(instrument: str) -> Optional[str]:
    """
    Look up the Upstox instrument_key for a futures contract.

    Delegates to futures_orders.get_futures_instrument_key — the order-
    placement lookup, which correctly filters instrument_type="FUT". This
    function used to query UpstoxInstrumentCache without that filter, so
    once FUT rows existed alongside CE/PE rows for the same index name it
    could non-deterministically return an option's instrument key instead
    of the futures contract's.

    instrument: e.g. "NIFTY_FUT", "RELIANCE_FUT", "GOLD_MCX"
    """
    try:
        from autotrade.services.futures_orders import get_futures_instrument_key

        return get_futures_instrument_key(instrument)
    except Exception as exc:
        logger.debug("[CANDLE SVC] instrument_key lookup failed for %s: %s", instrument, exc)
        return None
