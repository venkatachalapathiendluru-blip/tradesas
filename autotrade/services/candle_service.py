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
UPSTOX_BASE_V3 = "https://api.upstox.com/v3"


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

    # The cache holds the FULL day; each caller trims. Caching the trimmed list
    # (the key has no n_bars) gave the bot runner the scalp scanner's last 25
    # bars: VWAP over ~2 h and no 09:15–09:30 bars for ORB (16 Oct 2026).
    cache_key = f"candles_5m_svc:{instrument_key}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached[-n_bars:]

    candles = _fetch_from_upstox(instrument_key, interval="5minute")
    if candles:
        cache.set(cache_key, candles, CACHE_TTL)
        return candles[-n_bars:]

    return []


def get_candles_1m(instrument_key: str, n_bars: int = 390) -> list:
    """Fetch 1-minute candles — same logic, different interval."""
    if not instrument_key:
        return []

    cache_key = f"candles_1m_svc:{instrument_key}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached[-n_bars:]

    candles = _fetch_from_upstox(instrument_key, interval="1minute")
    if candles:
        cache.set(cache_key, candles, 60)
        return candles[-n_bars:]

    return []


def get_candles_15m(instrument_key: str, n_bars: int = 26) -> list:
    """Fetch 15-minute candles."""
    if not instrument_key:
        return []

    cache_key = f"candles_15m_svc:{instrument_key}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached[-n_bars:]

    candles = _fetch_from_upstox(instrument_key, interval="15minute")
    if candles:
        cache.set(cache_key, candles, 120)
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

        # v2 intraday accepts only 1minute / 30minute — "5minute" and
        # "15minute" got HTTP 400 ("Interval accepts one of (1minute,30minute)")
        # so get_candles_5m always returned [] and bots fell back to
        # volume-less index-spot candles (16 Oct 2026). v3 serves N-minute bars.
        _v3 = {"5minute": "minutes/5", "15minute": "minutes/15"}
        if interval in _v3:
            url = (f"{UPSTOX_BASE_V3}/historical-candle/intraday/"
                   f"{quote(instrument_key, safe='')}/{_v3[interval]}")
        else:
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

    Filters instrument_type="FUT": without it, once FUT rows existed beside
    CE/PE rows for the same index name, the lookup could return an option's
    key. Index futures supply volume for the option signals; futures
    TRADING was removed (20 Oct 2026) — this is a data lookup only.

    instrument: e.g. "NIFTY_FUT", "RELIANCE_FUT", "GOLD_MCX"
    """
    try:
        from datetime import date

        from autotrade.models import UpstoxInstrumentCache

        rec = (UpstoxInstrumentCache.objects
               .filter(name=instrument.replace("_FUT", ""), instrument_type="FUT", expiry__gte=date.today())
               .order_by("expiry").first())
        return rec.instrument_key if rec else None
    except Exception as exc:
        logger.debug("[CANDLE SVC] instrument_key lookup failed for %s: %s", instrument, exc)
        return None
