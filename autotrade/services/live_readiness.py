"""
autotrade/services/live_readiness.py

The product promise: subscribe → deposit with broker → connect broker →
turn LIVE on → trades execute automatically. This module is the single
source of truth for whether a user is actually ABLE to trade live, checked
at three moments:

  1. When they flip the LIVE switch (go_live endpoint) — block with the
     exact reason and which onboarding step fixes it.
  2. Every morning at 8:50 (check_live_readiness task) — Upstox tokens die
     at midnight IST, so a live user who doesn't reconnect would otherwise
     silently trade nothing all day.
  3. At execution time (per live order) — subscriptions lapse mid-month;
     without this a churned user's bot keeps executing real trades on a
     platform they no longer pay for.

Failures notify the USER (Telegram if linked, plus a cached banner flag the
UI can read), throttled to once per day per user. Paper trading is never
gated by any of this — it's the free tier and the safety net.
"""

from __future__ import annotations

import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

_NOTIFY_TTL = 20 * 3600  # once per day per user


def live_readiness(user, profile) -> tuple[bool, list[dict]]:
    """
    Returns (ready, issues). Each issue: {"code", "step", "msg"}.
    Fail-open ONLY on internal errors of a single check — a missing
    subscription row counts as not subscribed, not as an error.
    """
    issues = []

    # 1. Active subscription (paid or trial — trial users may go live with
    # their own money; a lapsed subscription may not).
    try:
        from accounts.models import Subscription

        sub = Subscription.objects.filter(user=user).first()
        # Admins have full access even without a Subscription row.
        _admin = bool(getattr(user, "is_superuser", False) or getattr(user, "is_staff", False))
        if not _admin and not (sub and sub.is_active):
            issues.append({
                "code": "subscription",
                "step": "subscribe",
                "msg": "Subscription inactive — renew to keep live trading enabled.",
            })
    except Exception as exc:
        logger.debug("live_readiness subscription check errored: %s", exc)

    # 2. Risk agreement accepted
    try:
        prof = getattr(user, "profile", None)
        if prof is not None and not prof.risk_agreed_at:
            issues.append({
                "code": "risk_agreement",
                "step": "risk",
                "msg": "Risk disclosure not accepted — accept it in Settings before live trading.",
            })
    except Exception:
        pass

    # 3. Broker token for the user's ACTIVE broker (any of the six — the
    # token field per broker lives in broker_accounts.BROKERS). This is the
    # CONNECTION state only; whether that broker can take live orders is a
    # separate check (live_switch_readiness / live_policy.broker_live_block).
    from .broker_accounts import BROKERS, label

    broker = (profile.broker or "upstox").lower()
    cfg = BROKERS.get(broker)
    if not (cfg and getattr(profile, cfg["token"], "")):
        issues.append({
            "code": "broker_token",
            "step": "broker",
            "msg": f"{label(broker)} not connected (tokens expire nightly) — reconnect in Broker Setup.",
        })

    # 4. Kill switch
    if getattr(profile, "kill_switch", False):
        issues.append({
            "code": "kill_switch",
            "step": "settings",
            "msg": "Kill switch is active — clear it in Settings to resume trading.",
        })

    return (len(issues) == 0), issues


def live_switch_readiness(user, profile) -> tuple[bool, list[dict]]:
    """live_readiness + live-order capability of the connected broker, for
    every Paper → Live switch. A connected Dhan / Angel One / Kite / Fyers /
    ICICI account is NOT live-capable: live orders refuse every broker except
    Upstox (live_policy.LIVE_BROKERS), so switching would leave the account
    trading nothing — neither paper nor live."""
    from .broker_accounts import label
    from .live_policy import LIVE_BROKERS, broker_live_block

    ready, issues = live_readiness(user, profile)
    if broker_live_block(profile):
        broker = (profile.broker or "upstox").lower()
        issues.append({
            "code": "broker_live_unsupported",
            "step": "broker",
            "msg": f"Live orders currently support {', '.join(label(b) for b in LIVE_BROKERS)} only — "
                   f"your {label(broker)} connection stays, but the account must stay in Paper mode.",
        })
    return (len(issues) == 0), issues


def notify_not_ready(user, issues, context="execution"):
    """Tell the user WHY live trading is blocked — once per day, not spam."""
    if not issues:
        return
    throttle_key = f"live_block_notified:{user.id}"
    # Always (re)set the UI banner flag — cheap, read by dashboards
    cache.set(
        f"live_block:{user.id}",
        {"issues": issues, "context": context},
        _NOTIFY_TTL,
    )
    if cache.get(throttle_key):
        return
    cache.set(throttle_key, 1, _NOTIFY_TTL)

    lines = "\n".join("• " + i["msg"] for i in issues)
    text = (
        "⚠️ <b>Live trading is paused on your account</b>\n\n"
        f"{lines}\n\n"
        "Your algo will not place real orders until this is fixed. "
        "Paper trading continues normally."
    )
    try:
        prof = getattr(user, "profile", None)
        chat_id = getattr(prof, "telegram_chat_id", None)
        if chat_id:
            from accounts.telegram_service import send

            send(str(chat_id), text)
            logger.info("[LIVE-READY] notified %s via Telegram (%d issues)", user.username, len(issues))
            return
    except Exception as exc:
        logger.debug("live-readiness Telegram notify failed: %s", exc)
    logger.warning(
        "[LIVE-READY] %s blocked from live trading (%s) — no Telegram linked: %s",
        user.username, context, "; ".join(i["code"] for i in issues),
    )
