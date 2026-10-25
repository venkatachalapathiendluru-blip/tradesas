"""
Position guardian — read-only Telegram warnings for positions held at Upstox
(including trades bought in the Upstox app).

Why this exists (2026-10-22): most retail option buyers lose because a
position sits without a stop-loss. The Open Trades page can now set one
(services/broker_exit.py), but only if the user looks. Owner decision: warn
them on Telegram; never act for them.

Once a minute in market hours (Mon–Fri 09:15–15:30 IST, NSE holidays off),
for every Upstox-connected user whose Telegram chat is linked and allowed
alerts (active plan + Telegram and order alerts left on):
  1. open LONG position with no waiting SELL stop-loss (SL / SL-M) → once
     per position per day;
  2. premium ≥30% and again ≥50% below the average price → once per threshold
     per position per day (a jump straight past 50% sends only the 50% one);
  3. broker day P&L ≤ −AutoTradeProfile.daily_loss_limit → once per day.

Rules:
  * READ-ONLY: never places, modifies or cancels an order;
  * uses the cached fetchers in broker_account (≤ one Upstox call per user
    per endpoint per minute);
  * an unknown order book (fetch failed) never produces a "no stop" alert;
  * never raises out of the task — a failing user is logged and skipped;
  * dedupe keys live until shortly after the close; a failed send releases
    its key so the next minute retries.
"""
from __future__ import annotations

import datetime as _dt
import logging

from celery import shared_task
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

DRAWDOWN_STEPS = (50, 30)          # % below average price, highest first
SESSION_OPEN = _dt.time(9, 15)
SESSION_END = _dt.time(15, 30)
KEY_EXPIRES_AT = _dt.time(15, 45)  # dedupe keys outlive the close
OPEN_TRADES_PATH = "/autotrade/open-trades/"


def _now_ist(now=None):
    import pytz

    return (now or timezone.now()).astimezone(pytz.timezone("Asia/Kolkata"))


def market_open(now=None) -> bool:
    """Mon–Fri 09:15–15:30 IST on an NSE trading day (marketdata.holidays)."""
    from marketdata import holidays

    now = _now_ist(now)
    if now.weekday() >= 5:
        return False
    if not holidays.is_trading_day(now.date()):
        return False
    return SESSION_OPEN <= now.time() <= SESSION_END


def _ttl(now=None) -> int:
    now = _now_ist(now)
    until = now.replace(hour=KEY_EXPIRES_AT.hour, minute=KEY_EXPIRES_AT.minute, second=0, microsecond=0)
    return max(60, int((until - now).total_seconds()))


def _dedupe_key(uid, kind, ref="", now=None):
    return f"pos_guard:{_now_ist(now).date().isoformat()}:{uid}:{kind}:{ref}"


def _open_trades_url() -> str:
    from django.conf import settings

    from accounts.telegram_service import esc_site

    return esc_site(str(getattr(settings, "SITE_URL", "") or "").rstrip("/") + OPEN_TRADES_PATH)


# ── who may be warned ─────────────────────────────────────────────────────
def _alertable_profiles():
    """(AutoTradeProfile, chat_id) for users who are Upstox-connected, have a
    linked, unblocked Telegram chat, an active plan, and Telegram + order
    alerts on. Filtering here first means no Upstox call for anyone else."""
    from accounts import telegram_access as acc
    from accounts.models import UserProfile
    from autotrade.models import AutoTradeProfile
    from autotrade.services.broker_account import is_connected

    chats = dict(
        UserProfile.objects.filter(user_id__in=acc.entitled_ids(), notify_telegram=True,
                                   notify_order_alerts=True)
        .exclude(telegram_chat_id="").exclude(telegram_chat_id__isnull=True)
        .values_list("user_id", "telegram_chat_id")
    )
    if not chats:
        return []
    out = []
    qs = (AutoTradeProfile.objects.select_related("user")
          .filter(user_id__in=list(chats), broker="upstox")
          .exclude(upstox_access_token="").exclude(upstox_access_token__isnull=True))
    for p in qs:
        chat = str(chats[p.user_id])
        if is_connected(p) and not acc.is_blocked(chat):
            out.append((p, chat))
    return out


# ── message texts (plain, short) ──────────────────────────────────────────
def _pos_lines(pos):
    from accounts.signal_pnl import fmt_points, points
    from accounts.telegram_format import esc, signed_inr

    pts = fmt_points(points(pos["avg_price"], pos["ltp"]))
    return (f"{esc(pos['symbol'])} × {pos['qty']}\n"
            f"Avg {pos['avg_price']:g} → LTP {pos['ltp']:g}{f' ({pts})' if pts else ''}\n"
            f"P&amp;L {signed_inr(pos['pnl'])}")


def text_no_stop(pos):
    return ("⚠️ <b>No stop-loss at Upstox</b>\n"
            f"{_pos_lines(pos)}\n"
            f"No stop-loss — set one: {_open_trades_url()}")


def text_drawdown(pos, step, down_pct):
    return (f"🔻 <b>Premium down {down_pct:.0f}% from your average</b> (≥{step}%)\n"
            f"{_pos_lines(pos)}\n"
            f"Review / exit: {_open_trades_url()}")


def text_daily_loss(day_pnl, limit):
    from accounts.telegram_format import inr, signed_inr

    return ("🛑 <b>Daily loss limit reached</b>\n"
            f"Upstox day P&amp;L {signed_inr(day_pnl)} (limit {inr(limit)})\n"
            f"Consider stopping for today: {_open_trades_url()}")


# ── checks ────────────────────────────────────────────────────────────────
def _stop_covered(orders, key):
    """True when a waiting SELL SL / SL-M order exists for this contract.
    Rows come from broker_account.fetch_pending_orders (normalised), mapped
    back to Upstox's shape so broker_exit.pending_sells decides."""
    from autotrade.services import broker_exit as bx

    raw = [{"instrument_token": o.get("instrument_key"), "transaction_type": o.get("side"),
            "status": o.get("status"), "order_type": o.get("order_type")}
           for o in orders.get("rows") or []]
    return any(bx._is_stop(o) for o in bx.pending_sells(raw, key))


def _alert(uid, chat, kind, ref, text, now=None, also=()):
    """Send once per (user, kind, ref) per day. ``also``: (kind, ref) pairs
    to mark as done with this send (e.g. 30% when 50% fires first)."""
    from accounts.telegram_service import send

    key = _dedupe_key(uid, kind, ref, now)
    ttl = _ttl(now)
    if not cache.add(key, 1, ttl):
        return False
    ok = False
    try:
        ok = bool(send(chat, text))
    finally:
        if not ok:
            cache.delete(key)     # retry next minute
    if ok:
        for k, r in also:
            cache.set(_dedupe_key(uid, k, r, now), 1, ttl)
    return ok


def check_profile(profile, chat, now=None) -> int:
    """All three checks for one user. Returns the number of alerts sent."""
    from autotrade.services import broker_account as ba

    positions = ba.fetch_positions(profile)
    if not positions.get("ok"):
        return 0
    uid = profile.user_id
    sent = 0
    longs = [p for p in positions.get("rows") or [] if p.get("qty", 0) > 0 and p.get("instrument_key")]
    orders = ba.fetch_pending_orders(profile) if longs else {"ok": False}

    for pos in longs:
        key = pos["instrument_key"]
        if orders.get("ok") and not _stop_covered(orders, key):
            sent += _alert(uid, chat, "nostop", key, text_no_stop(pos), now)
        avg, ltp = pos.get("avg_price") or 0, pos.get("ltp") or 0
        if avg > 0 and ltp > 0:
            down = (avg - ltp) / avg * 100
            for i, step in enumerate(DRAWDOWN_STEPS):
                if down >= step:
                    # past 50% ⇒ the 30% warning is stale: mark it sent too
                    sent += _alert(uid, chat, f"dd{step}", key, text_drawdown(pos, step, down), now,
                                   also=[(f"dd{s}", key) for s in DRAWDOWN_STEPS[i + 1:]])
                    break

    limit = float(profile.daily_loss_limit or 0)
    day_pnl = positions.get("day_pnl")
    if limit > 0 and day_pnl is not None and float(day_pnl) <= -limit:
        sent += _alert(uid, chat, "dayloss", "", text_daily_loss(day_pnl, limit), now)
    return sent


def run(now=None) -> dict:
    """One guardian pass. Never raises."""
    out = {"users": 0, "alerts": 0, "errors": 0, "skipped": ""}
    try:
        if not market_open(now):
            out["skipped"] = "market closed"
            return out
        targets = _alertable_profiles()
    except Exception as exc:  # noqa: BLE001
        logger.error("position_guardian: setup failed: %s", exc)
        out["errors"] += 1
        return out
    for profile, chat in targets:
        out["users"] += 1
        try:
            out["alerts"] += check_profile(profile, chat, now)
        except Exception as exc:  # noqa: BLE001 - one user never stops the rest
            out["errors"] += 1
            logger.error("position_guardian: user %s failed: %s", profile.user_id, exc)
    if out["alerts"]:
        logger.info("position_guardian: %s", out)
    return out


@shared_task(name="autotrade.position_guardian", ignore_result=True)
def position_guardian():
    """Beat: every minute 09:00–15:59 Mon–Fri; run() checks the exact window."""
    return run()
