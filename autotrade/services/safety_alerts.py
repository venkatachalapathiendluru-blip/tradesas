"""
Live execution safety alerts — one place for every "a person must look now"
event: a position that may be without a working stop, an order whose broker
outcome is unknown, a kill switch that could not be fully applied.

Why (24 Oct 2026 readiness review): these events were only ``logger.critical``
lines; nobody reads a log during the session. Each alert goes to the owner
chat (TELEGRAM_OWNER_CHAT_ID) and, for user positions, to that user's linked
chat as a critical notice, with the recovery steps in the text.

Rules:
  * never raises — an alert failure must not change the trading decision;
  * the log line is always written, whatever happens to delivery;
  * throttled per key (10 min) so a stuck state doesn't flood the chat;
  * if the cache can't be reached the throttle is skipped (the alert is sent),
    never the other way round.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

THROTTLE_S = 600

RECOVERY_STOP = (
    "Recovery: open the Upstox app → Orders. If a SELL with tag {tag} is listed, it is the "
    "missing order — check whether it filled. If no such order is listed and Positions still "
    "shows the quantity, place a stop-loss in the Upstox app yourself. New live entries stay "
    "blocked until the trade is settled (manage.py settle_live_trade)."
)


def safety_alert(key: str, text: str, user=None) -> bool:
    """Log + owner + (optionally) user alert. Returns True if any chat got it."""
    logger.critical("SAFETY ALERT [%s] %s", key, text)
    try:
        from django.core.cache import cache

        claimed = cache.add(f"safety_alert:{key}", 1, THROTTLE_S)
        if claimed is False:          # None = cache unreachable → send anyway
            return False
    except Exception:  # noqa: BLE001
        pass
    delivered = False
    body = f"⚠️ TradeAssist safety alert\n{text}"
    try:
        from accounts import telegram_service

        owner = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
        if owner:
            delivered = bool(telegram_service.send(owner, body, parse_mode=None)) or delivered
        if user is not None:
            delivered = bool(telegram_service.notify_user(user, body, kind="critical", parse_mode=None)) or delivered
    except Exception as exc:  # noqa: BLE001
        logger.error("safety alert delivery failed [%s]: %s", key, exc)
    if not delivered:
        logger.critical("SAFETY ALERT NOT DELIVERED [%s] — no reachable chat", key)
    return delivered
