"""
marketdata/watchdog_tasks.py — pipeline health watchdog.

This platform's worst failure mode is SILENT infrastructure death, seen
repeatedly in the 2026-07-02 audits: the system crontab ran at wrong times
for weeks (UTC schedule on an IST box), the Upstox WS token died mid-session
and position monitoring went blind for 3 hours, and engine inputs quietly
starved when nobody opened certain pages. Every one of those would have been
a 1-minute fix if someone had been told the moment it happened.

pipeline_watchdog runs every 10 minutes during market hours and Telegram-
alerts the owner when any of these degrade:

  1. Market data feed staleness (data_cache.get_age per index)
  2. Upstox platform token death (is_authenticated) — intraday, not just 9AM
  3. Position monitor heartbeat  (set by autotrade.monitor_positions)
  4. Secondary signal engine heartbeat (set by generate_secondary_signals),
     main signal engine (generate_trade_signals) and the 1-second fast exit check
  5. System cron liveness (intraday.log mtime — daily_auto_update chain)

Each distinct issue alerts at most once per 2 hours (cache-throttled).
Known limitation: the watchdog itself rides Celery beat — if the whole
worker dies, nothing here fires. The @reboot start_trading.sh cron plus the
morning check_upstox_auth remain the outer safety net for that case.
"""

from __future__ import annotations

import datetime
import logging
import os
import time

import pytz
from celery import shared_task
from django.core.cache import cache

logger = logging.getLogger(__name__)

_IST = pytz.timezone("Asia/Kolkata")

FEED_STALE_SECS = 600        # 10 min without a data refresh = feed problem
MONITOR_STALE_SECS = 300     # monitor runs every 60s; 5 min gap = dead
SECONDARY_STALE_SECS = 1200  # secondary engines run every 5 min; 20 min = dead
MAIN_SIGNAL_STALE_SECS = 1200  # accounts.generate_trade_signals, every 5 min 9:20-15:25
FAST_EXIT_STALE_SECS = 180     # autotrade.fast_exit_check runs every 1 s — stops/targets
CRON_STALE_SECS = 1500       # intraday cron runs every 5 min; 25 min = dead
ALERT_THROTTLE_SECS = 7200   # one alert per distinct issue per 2 h

INTRADAY_LOG = "/home/venkat/trade/logs/intraday.log"


def _market_hours(now_ist) -> bool:
    if now_ist.weekday() >= 5:
        return False
    mins = now_ist.hour * 60 + now_ist.minute
    return 555 <= mins <= 930  # 9:15 – 15:30


def _check_issues(now_ist) -> list[str]:
    issues = []

    # 1. Feed freshness
    try:
        from optionchain import data_cache

        for idx in ("NIFTY", "SENSEX"):
            age = data_cache.get_age(idx)
            if age and age > FEED_STALE_SECS:
                issues.append(
                    f"📡 {idx} market data is {int(age // 60)} min stale — "
                    "WS/AngelOne feed likely down (monitoring is on fallback pricing)"
                )
    except Exception as exc:
        issues.append(f"📡 data_cache unreadable: {str(exc)[:60]}")

    # 2. Upstox token (intraday death, not just the 9 AM check)
    try:
        from optionchain.upstox import is_authenticated

        if not is_authenticated():
            issues.append(
                "🔑 Upstox token is DEAD — live prices degraded. "
                "Re-auth: /marketdata/upstox/auth/"
            )
    except Exception:
        pass

    # 3+4. Celery task heartbeats
    for key, stale, label in (
        ("hb:monitor_positions", MONITOR_STALE_SECS,
         "🫀 Position monitor (SL/target checks) has not run"),
        ("hb:secondary_signals", SECONDARY_STALE_SECS,
         "🫀 Secondary signal engines have not run"),
        ("hb:trade_signals", MAIN_SIGNAL_STALE_SECS,
         "🫀 Main signal engine (generate_trade_signals) has not run"),
        ("hb:fast_exit_check", FAST_EXIT_STALE_SECS,
         "🛑 Fast exit checker (1-second SL/target) has not run — open positions are unprotected"),
    ):
        last = cache.get(key)
        if last is None:
            # No heartbeat at all since worker start — only alarm after the
            # market has been open long enough for one to have fired.
            mins_open = (now_ist.hour * 60 + now_ist.minute) - 555
            if mins_open > stale / 60 + 5:
                issues.append(f"{label} (no heartbeat recorded)")
        elif time.time() - float(last) > stale:
            issues.append(f"{label} for {int((time.time() - float(last)) // 60)} min")

    # 5. System cron chain (daily_auto_update intraday mode)
    try:
        mtime = os.path.getmtime(INTRADAY_LOG)
        gap = time.time() - mtime
        mins_open = (now_ist.hour * 60 + now_ist.minute) - 555
        if gap > CRON_STALE_SECS and mins_open > CRON_STALE_SECS / 60:
            issues.append(
                f"⏰ System cron auto-update stalled — intraday.log untouched "
                f"for {int(gap // 60)} min (crontab/machine-sleep issue?)"
            )
    except OSError:
        pass

    return issues


@shared_task(name="marketdata.pipeline_watchdog", bind=True, max_retries=0)
def pipeline_watchdog(self):
    now_ist = datetime.datetime.now(_IST)
    if not _market_hours(now_ist):
        return "outside market hours"

    issues = _check_issues(now_ist)
    if not issues:
        return "all healthy"

    # Throttle per distinct issue signature
    fresh = []
    for issue in issues:
        sig = "wd_alert:" + issue[:60]
        if not cache.get(sig):
            cache.set(sig, 1, ALERT_THROTTLE_SECS)
            fresh.append(issue)

    if fresh:
        owner = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
        if owner:
            try:
                from accounts.telegram_service import send

                send(
                    owner,
                    "🚨 <b>Pipeline Watchdog</b> — "
                    + now_ist.strftime("%H:%M IST")
                    + "\n\n"
                    + "\n\n".join(fresh),
                )
            except Exception as exc:
                logger.error("Watchdog Telegram send failed: %s", exc)
        for issue in fresh:
            logger.warning("[WATCHDOG] %s", issue)

    return f"{len(issues)} issue(s), {len(fresh)} alerted"
