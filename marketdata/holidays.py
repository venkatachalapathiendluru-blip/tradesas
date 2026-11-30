"""
Exchange trading holidays — one dynamic source for the whole platform.

Source: Upstox ``GET /v2/market/holidays`` (the exchanges' official calendar,
including newly announced or shifted dates). A day counts as an F&O holiday
when its ``holiday_type`` is TRADING_HOLIDAY and NFO or BFO is closed.
SETTLEMENT_HOLIDAY / SPECIAL_TIMING days are trading days.

Resolution order (never raises):
  1. Redis copy, refreshed daily (24 h TTL) by ``marketdata.refresh_market_holidays``
  2. live fetch from Upstox
  3. last good copy (kept 45 days) — Upstox down / token expired
  4. static ``expiry_calendar.NSE_HOLIDAYS`` (verified 2026 list)

2026-10-02: Gandhi Jayanti — quick_execute accepted a paper order because its
gate only checked weekends + hours, and marketdata.market_utils carried a
hand-typed list that was missing 10 of 2026's holidays.
"""
from __future__ import annotations

import datetime as _dt
import logging
from typing import Dict, Optional

import pytz

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")
UPSTOX_HOLIDAYS_URL = "https://api.upstox.com/v2/market/holidays"
CACHE_KEY = "market_holidays:v1"
LAST_GOOD_KEY = "market_holidays:last_good:v1"
CACHE_TTL = 24 * 3600
LAST_GOOD_TTL = 45 * 24 * 3600
FO_SEGMENTS = {"NFO", "BFO"}
GENERIC_NAME = "Exchange holiday"  # static fallback carries no names

# New-entry session (IST). Exits/monitoring keep their own windows.
SESSION_OPEN = _dt.time(9, 15)
SESSION_CLOSE = _dt.time(15, 25)


def _static_holidays() -> Dict[_dt.date, str]:
    try:
        from marketdata.expiry_calendar import NSE_HOLIDAYS

        return {d: GENERIC_NAME for d in NSE_HOLIDAYS if d.weekday() < 5}
    except Exception:
        return {}


def fetch_from_upstox() -> Optional[Dict[_dt.date, str]]:
    """{date: description} of F&O trading holidays, or None on any failure."""
    try:
        import requests
        from django.core.cache import cache

        headers = {"Accept": "application/json"}
        token = cache.get("upstox_access_token")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = requests.get(UPSTOX_HOLIDAYS_URL, headers=headers, timeout=10)
        if r.status_code != 200:
            logger.warning("holidays: Upstox HTTP %s", r.status_code)
            return None
        out: Dict[_dt.date, str] = {}
        for h in (r.json() or {}).get("data") or []:
            if (h.get("holiday_type") or "").upper() != "TRADING_HOLIDAY":
                continue
            if not FO_SEGMENTS & set(h.get("closed_exchanges") or []):
                continue
            try:
                out[_dt.date.fromisoformat(h["date"])] = h.get("description") or "Exchange holiday"
            except (KeyError, ValueError):
                continue
        return out or None
    except Exception as exc:
        logger.warning("holidays: Upstox fetch failed: %s", exc)
        return None


def _store(holidays: Dict[_dt.date, str]) -> None:
    from django.core.cache import cache

    payload = {d.isoformat(): name for d, name in holidays.items()}
    cache.set(CACHE_KEY, payload, CACHE_TTL)
    cache.set(LAST_GOOD_KEY, payload, LAST_GOOD_TTL)


def refresh() -> int:
    """Re-fetch from Upstox; returns the number of holidays stored (0 = kept old)."""
    fresh = fetch_from_upstox()
    if fresh:
        _store(fresh)
        return len(fresh)
    return 0


FAIL_KEY = "market_holidays:fetch_failed:v1"
FAIL_TTL = 600  # after a failed fetch, wait 10 min before calling Upstox again


def _network_allowed() -> bool:
    import sys

    return "pytest" not in sys.modules


def get_holidays() -> Dict[_dt.date, str]:
    """Current F&O holiday map (see module doc for the fallback order)."""
    try:
        from django.core.cache import cache

        payload = cache.get(CACHE_KEY)
        if payload:
            return {_dt.date.fromisoformat(k): v for k, v in payload.items()}
        if _network_allowed() and not cache.get(FAIL_KEY):
            fresh = fetch_from_upstox()
            if fresh:
                _store(fresh)
                return fresh
            cache.set(FAIL_KEY, 1, FAIL_TTL)
        payload = cache.get(LAST_GOOD_KEY)
        if payload:
            return {_dt.date.fromisoformat(k): v for k, v in payload.items()}
    except Exception as exc:
        logger.debug("holidays: cache path failed: %s", exc)
    return _static_holidays()


def holiday_name(d: _dt.date) -> str:
    """Holiday description for ``d`` ('' when it is not an exchange holiday)."""
    return get_holidays().get(d, "")


def is_market_holiday(d: _dt.date) -> bool:
    return bool(holiday_name(d))


def is_trading_day(d: _dt.date) -> bool:
    return d.weekday() < 5 and not is_market_holiday(d)


def entry_block_reason(now: Optional[_dt.datetime] = None) -> str:
    """Why a NEW order must not be accepted right now ('' = allowed).
    Weekend, exchange holiday, or outside 09:15–15:25 IST."""
    now = (now or _dt.datetime.now(IST)).astimezone(IST)
    day = now.date()
    if day.weekday() >= 5:
        return "Market closed (weekend). Orders can be placed 9:15 AM – 3:25 PM IST on trading days."
    name = holiday_name(day)
    if name:
        label = "" if name == GENERIC_NAME else f" — {name}"
        return f"Market closed today{label} (exchange holiday). Orders are not accepted."
    if not (SESSION_OPEN <= now.time() <= SESSION_CLOSE):
        return (
            f"Market closed (now {now.strftime('%H:%M')} IST). Orders can be "
            "placed 9:15 AM – 3:25 PM IST on trading days."
        )
    return ""


def closed_day_reason(day: Optional[_dt.date] = None) -> str:
    """Why NO new trade may open on ``day`` at all ('' = trading day).
    Weekend or exchange holiday — the session-hours check stays with each
    caller's own window. Used by every automatic order path."""
    day = day or _dt.datetime.now(IST).date()
    if day.weekday() >= 5:
        return "market closed (weekend)"
    name = holiday_name(day)
    if name:
        return "market closed (exchange holiday)" if name == GENERIC_NAME else f"market closed ({name})"
    return ""
