"""
Big-move watchdog — catches sharp index moves BETWEEN the 5-minute signal beats.

Why: the signal engine wakes every 5 minutes and its rapid path
(generate_trade_signals(rapid=True), which bypasses the professional
entry-window gate) was wired only to a manual button. Sharp falls like
2026-07-08 (-1.56%, a ~400-pt slide) produced zero signals while every
component that could have caught it sat waiting for its next beat.

How: every minute during market hours, record each index's spot into a
rolling 15-minute history (Django cache). When the move from ~8-15 minutes
ago exceeds the threshold, fire one rapid signal-generation pass. A 30-min
per-index cooldown stops re-triggering on the same move; the engine's own
quality gates (confidence floor, whipsaw, EMA20 trend filter) still decide
whether a signal actually fires.
"""

from __future__ import annotations

import logging
import time

from celery import shared_task
from django.core.cache import cache

logger = logging.getLogger(__name__)

_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")
_WINDOW_SEC = 900        # keep 15 min of spot history
_MIN_BASE_AGE = 480      # compare against a sample at least 8 min old
_MOVE_THRESHOLD_PCT = 0.35  # 0.35% in ≤15 min = big move for an index
_COOLDOWN_SEC = 1800     # one trigger per index per 30 min


@shared_task(name="marketdata.big_move_watchdog", bind=True, max_retries=0)
def big_move_watchdog(self):
    import pytz
    from datetime import datetime

    now_ist = datetime.now(pytz.timezone("Asia/Kolkata"))
    mins = now_ist.hour * 60 + now_ist.minute
    # 9:20–15:15 — same floor as signal generation (pre-9:20 data is unreliable)
    if not (now_ist.weekday() < 5 and 560 <= mins <= 915):
        return "outside market hours"

    try:
        from optionchain import data_cache
    except ImportError:
        return "data_cache unavailable"

    fired = []
    for index in _INDICES:
        try:
            dc = data_cache.get(index) or {}
            spot = float(dc.get("spot") or 0)
            if not spot:
                continue

            key = f"bmw:hist:{index}"
            now = time.time()
            hist = [
                (t, s) for (t, s) in (cache.get(key) or []) if now - t <= _WINDOW_SEC
            ]
            hist.append((now, spot))
            cache.set(key, hist, _WINDOW_SEC * 2)

            # Oldest sample that is at least _MIN_BASE_AGE old
            base = next(((t, s) for (t, s) in hist if now - t >= _MIN_BASE_AGE), None)
            if not base:
                continue
            move_pct = (spot - base[1]) / base[1] * 100

            if abs(move_pct) >= _MOVE_THRESHOLD_PCT:
                cd_key = f"bmw:cooldown:{index}"
                if cache.get(cd_key):
                    continue
                cache.set(cd_key, 1, _COOLDOWN_SEC)
                logger.warning(
                    "BIG MOVE %s: %+.2f%% in %.0f min (spot %.0f → %.0f) — "
                    "firing rapid signal scan",
                    index, move_pct, (now - base[0]) / 60, base[1], spot,
                )
                from accounts.tasks import generate_trade_signals

                generate_trade_signals.delay(rapid=True)
                fired.append(f"{index}:{move_pct:+.2f}%")
        except Exception as exc:
            logger.debug("big_move_watchdog %s failed: %s", index, exc)

    return f"fired: {', '.join(fired)}" if fired else "no big moves"
