"""
sniper/intraday/candle.py

Exact first-5-minute-candle detection for the Intraday Sniper.

Session conventions (match the rest of TradeAssist Pro):
    * NSE F&O cash/derivatives session: 09:15:00 – 15:30:00 IST, Mon–Fri.
    * Holidays: `marketdata.expiry_calendar.NSE_HOLIDAYS` (single source of truth).
    * Bar timestamp convention: 1-minute bars from Upstox are labelled with the
      OPENING minute (a bar stamped 09:19 closes at 09:20). The reference
      candle therefore covers bars with `09:15 <= ts < 09:20 IST`.

The candle is only finalised after its interval has closed (now >= 09:20 IST).

Handled edge cases (per strategy Phase 7):
    market holiday, delayed open, missing candles, partial candle,
    duplicate candle, bad timestamp, timezone conversion.
"""

from __future__ import annotations

import datetime
import logging
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

SESSION_OPEN_MIN = 9 * 60 + 15          # 09:15 IST
REFERENCE_DURATION_MIN = 5               # first 5-minute candle
# Bars belonging to the reference candle: 09:15,09:16,09:17,09:18,09:19
REFERENCE_END_MIN = SESSION_OPEN_MIN + REFERENCE_DURATION_MIN  # 09:20 (exclusive)

# Status codes — do NOT invent a reference candle when the opening bar is absent
NO_BARS = "no_bars"
NOT_FINALISED = "not_finalised"
OPENING_BAR_MISSING = "opening_bar_missing"
WINDOW_INCOMPLETE = "window_incomplete"
DUPLICATES_DROPPED = "duplicates_dropped"
OK = "ok"


def now_ist() -> datetime.datetime:
    return datetime.datetime.now(IST)


def is_trading_day(d: datetime.date) -> bool:
    from marketdata.expiry_calendar import NSE_HOLIDAYS

    if d.weekday() >= 5:
        return False
    return d not in NSE_HOLIDAYS


def in_session_window(t: datetime.datetime) -> bool:
    mins = t.hour * 60 + t.minute
    return SESSION_OPEN_MIN <= mins < REFERENCE_END_MIN


def _parse_ts(raw) -> Optional[datetime.datetime]:
    """Parse a 1-min bar timestamp (Upstox ISO or naive). Naive → IST."""
    if isinstance(raw, datetime.datetime):
        dt = raw
    else:
        s = str(raw)
        try:
            dt = datetime.datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def _normalise_bars(raw_bars: List[Dict]) -> Dict:
    """
    Normalise + de-duplicate bars. Returns {bars, dropped_duplicates, bad_ts}.
    Keeps the LAST occurrence of a duplicate timestamp (most recent data wins).
    """
    bars: Dict[str, Dict] = {}
    dropped = 0
    bad = 0
    for raw in raw_bars or []:
        try:
            ts = _parse_ts(raw.get("ts"))
            if ts is None:
                bad += 1
                continue
            o = float(raw.get("open"))
            h = float(raw.get("high"))
            l = float(raw.get("low"))
            c = float(raw.get("close"))
        except (TypeError, ValueError):
            bad += 1
            continue
        key = ts.isoformat()
        if key in bars:
            dropped += 1
        bars[key] = {
            "ts": ts.isoformat(),
            "dt": ts,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": float(raw.get("volume") or 0),
        }
    ordered = sorted(bars.values(), key=lambda b: b["dt"])
    return {"bars": ordered, "dropped_duplicates": dropped, "bad_timestamps": bad}


def first_5m_candle(
    raw_bars: List[Dict],
    as_of: Optional[datetime.datetime] = None,
    trading_day: Optional[datetime.datetime] = None,
) -> Dict:
    """
    Compute the first 5-minute reference candle.

    Args:
        raw_bars: list of 1-min bars {ts, open, high, low, close, volume}.
        as_of: evaluation time (defaults to now IST). Pass a time to replay.
        trading_day: the trading date whose reference candle is sought.

    Returns dict with:
        status, candle (None unless finalised+complete),
        bars_used, total_bars, warnings[], reference_window, traded_at
    """
    traded_at = as_of or now_ist()
    traded_at = traded_at.astimezone(IST)
    day = trading_day or traded_at.date()

    norm = _normalise_bars(raw_bars)
    bars = norm["bars"]
    warnings: List[str] = []
    if norm["dropped_duplicates"]:
        warnings.append(f"dropped {norm['dropped_duplicates']} duplicate bar(s)")
    if norm["bad_timestamps"]:
        warnings.append(f"skipped {norm['bad_timestamps']} unparseable bar(s)")

    if not bars:
        return {
            "status": NO_BARS,
            "candle": None,
            "bars_used": 0,
            "total_bars": len(bars),
            "warnings": warnings,
            "reference_window": "09:15-09:20 IST",
            "traded_at": traded_at.isoformat(),
        }

    # Bars whose *opening* minute is inside the reference window (bars start 09:15..09:19)
    window_bars = [b for b in bars if in_session_window(b["dt"]) and b["dt"].date() == day]

    if not window_bars:
        return {
            "status": OPENING_BAR_MISSING,
            "candle": None,
            "bars_used": 0,
            "total_bars": len(window_bars),
            "warnings": warnings + ["no bar opens inside 09:15-09:20 window (delayed open?)"],
            "reference_window": "09:15-09:20 IST",
            "traded_at": traded_at.isoformat(),
        }

    # Finalisation gate — only after the interval closes
    if traded_at.hour * 60 + traded_at.minute + traded_at.second / 60.0 < REFERENCE_END_MIN:
        return {
            "status": NOT_FINALISED,
            "candle": None,
            "bars_used": len(window_bars),
            "total_bars": len(window_bars),
            "warnings": warnings + ["reference interval has not closed yet"],
            "reference_window": "09:15-09:20 IST",
            "traded_at": traded_at.isoformat(),
        }

    expected = 5
    if len(window_bars) < expected:
        return {
            "status": WINDOW_INCOMPLETE,
            "candle": None,
            "bars_used": len(window_bars),
            "total_bars": len(window_bars),
            "warnings": warnings + [
                f"reference window incomplete ({len(window_bars)}/{expected} minutes present)"
            ],
            "reference_window": "09:15-09:20 IST",
            "traded_at": traded_at.isoformat(),
        }

    if len(window_bars) > expected:
        # Extra bars (rare — a late 09:20 bar spills in) are ignored, not merged.
        window_bars = window_bars[:expected]
        warnings.append("truncated window bars beyond 09:19")

    first = window_bars[0]
    last = window_bars[-1]
    candle = {
        "ts_start": first["ts"],
        "ts_end": last["ts"],  # 09:19 bar = closes at 09:20
        "open": first["open"],
        "high": round(max(b["high"] for b in window_bars), 2),
        "low": round(min(b["low"] for b in window_bars), 2),
        "close": last["close"],
        "bars_used": len(window_bars),
        "window": "09:15-09:20 IST",
    }
    status = OK
    if norm["dropped_duplicates"]:
        status = DUPLICATES_DROPPED
    return {
        "status": status,
        "candle": candle,
        "bars_used": len(window_bars),
        "total_bars": len(window_bars),
        "warnings": warnings,
        "reference_window": "09:15-09:20 IST",
        "traded_at": traded_at.isoformat(),
    }