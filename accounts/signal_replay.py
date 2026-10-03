"""
Path-aware signal outcome replay from the contract's real 1-minute candles.

Why: backdated resolution (signals still PENDING after their day — e.g. when
Celery/Redis was down and track_live_signal_outcomes missed the move) judged a
signal only by the modelled CLOSE premium plus an intraday SL check. A target
hit intraday was never seen: 2026-10-01 NIFTY 22400PE / 22350PE traded through
T1 and T2 by 14:00, fell back by 15:30, and were booked LOSS.

This replays the exact contract (TradeSignal.instrument_key) minute by minute
from the signal time with the SAME first-touch rules as the live tracker
(track_live_signal_outcomes):

  * T2 reached first → WIN_T2, T1 reached first → WIN_T1, SL first → LOSS
  * SL touches inside the 09:15–09:50 opening range are ignored (stop-hunt zone)
  * a minute whose range spans BOTH a target and the SL is ambiguous → LOSS
    (conservative: the order inside one bar is unknown)
  * exit at the level itself (T1/T2/SL), never at a better bar extreme

Returns None whenever real candles are unavailable — callers then keep their
existing close-based logic. Nothing here is modelled or estimated.
"""
from __future__ import annotations

import datetime as dt
import logging
from typing import Optional

logger = logging.getLogger(__name__)

UPSTOX_HIST = "https://api.upstox.com/v2/historical-candle"
OPENING_RANGE_END = dt.time(9, 50)
SESSION_END = dt.time(15, 30)


def fetch_minute_candles(instrument_key: str, day: dt.date) -> list:
    """Chronological 1-minute candles [{t, o, h, l, c}] for ``day`` (IST)."""
    if not instrument_key:
        return []
    try:
        import requests
        from urllib.parse import quote

        from django.core.cache import cache

        token = cache.get("upstox_access_token")
        if not token:
            return []
        ck = f"replay:candles:{instrument_key}:{day.isoformat()}"
        cached = cache.get(ck)
        if cached is not None:
            return cached
        import pytz

        today_ist = dt.datetime.now(pytz.timezone("Asia/Kolkata")).date()
        key = quote(instrument_key, safe="")
        # The historical endpoint excludes the running session; today's bars
        # come from the intraday endpoint (same row format).
        url = (
            f"{UPSTOX_HIST}/intraday/{key}/1minute"
            if day >= today_ist
            else f"{UPSTOX_HIST}/{key}/1minute/{day}/{day}"
        )
        r = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=10,
        )
        if r.status_code != 200:
            logger.info("replay: HTTP %s for %s %s", r.status_code, instrument_key, day)
            return []
        rows = (r.json().get("data") or {}).get("candles") or []
        out = []
        for row in rows:
            try:
                out.append({
                    "t": dt.datetime.fromisoformat(row[0]),
                    "o": float(row[1]), "h": float(row[2]),
                    "l": float(row[3]), "c": float(row[4]),
                })
            except (TypeError, ValueError, IndexError):
                continue
        out = [c for c in out if c["t"].date() == day]
        out.sort(key=lambda x: x["t"])
        # Only a completed past session is immutable enough to cache long.
        cache.set(ck, out, 6 * 3600 if day < today_ist else 60)
        return out
    except Exception as exc:
        logger.warning("replay: candle fetch failed for %s %s: %s", instrument_key, day, exc)
        return []


def replay_outcome(sig, candles: list) -> Optional[dict]:
    """First-touch outcome of ``sig`` over ``candles`` (see module doc).

    Returns {"outcome", "exit_price", "at", "note"} or None when no level was
    touched (or there are no candles after the signal)."""
    if not candles:
        return None
    gen = sig.generated_at
    tz = candles[0]["t"].tzinfo
    if tz is not None:
        gen = gen.astimezone(tz)
    # A bar that STARTED before the signal includes pre-signal prices.
    after = [c for c in candles if c["t"] >= gen and c["t"].time() <= SESSION_END]
    if not after:
        return None
    t1, t2, sl = float(sig.target1), float(sig.target2), float(sig.stop_loss)
    for c in after:
        hit_t2 = c["h"] >= t2
        hit_t1 = c["h"] >= t1
        hit_sl = c["l"] <= sl and c["t"].time() >= OPENING_RANGE_END
        stamp = c["t"].strftime("%H:%M")
        if hit_sl and (hit_t1 or hit_t2):
            return {"outcome": "LOSS", "exit_price": sl, "at": stamp,
                    "note": f"{stamp} bar spans T1 and SL — order unknown, booked SL"}
        if hit_t2:
            return {"outcome": "WIN_T2", "exit_price": t2, "at": stamp,
                    "note": f"T2 ₹{t2:.1f} hit {stamp} (bar high ₹{c['h']:.1f})"}
        if hit_t1:
            return {"outcome": "WIN_T1", "exit_price": t1, "at": stamp,
                    "note": f"T1 ₹{t1:.1f} hit {stamp} (bar high ₹{c['h']:.1f})"}
        if hit_sl:
            return {"outcome": "LOSS", "exit_price": sl, "at": stamp,
                    "note": f"SL ₹{sl:.1f} hit {stamp} (bar low ₹{c['l']:.1f})"}
    return None


def replay_signal(sig, signal_date: dt.date) -> Optional[dict]:
    """Fetch the contract's candles for ``signal_date`` and replay ``sig``."""
    return replay_outcome(sig, fetch_minute_candles(getattr(sig, "instrument_key", ""), signal_date))
