"""
Who may use the Telegram bot and who receives alerts.

Problem this closes: the bot used to register ANY chat that sent /start (and
overwrote the first superuser's chat id), and the profile page accepted any
typed chat id, so one paid account could feed signals to unlimited people
(friends /start-ing the bot, or a group chat id).

Rules now:
  * An account links Telegram only through a one-time deep link started from
    the logged-in website (token, 10 minutes, single use).
  * Only PRIVATE chats can be linked (never groups / channels).
  * One Telegram chat belongs to exactly one account.
  * Alerts go only to linked chats whose owner currently has an active plan
    (paid or running trial; admins always) and who left Telegram + signal
    alerts on. When the plan lapses, alerts stop on their own.
"""
from __future__ import annotations

import logging
import os
import secrets

from django.core.cache import cache
from django.db import transaction

logger = logging.getLogger(__name__)

TOKEN_TTL = 600
ENTITLED_TTL = 60
BLOCKED_TTL = 24 * 3600
DEFAULT_INDICES = "NIFTY,SENSEX"
_TOKEN_KEY = "tg_link:{}"
_BLOCKED_KEY = "tg_blocked:{}"
_ENTITLED_KEY = "tg_entitled_ids"


def bot_username() -> str:
    name = os.environ.get("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    if name:
        return name
    cached = cache.get("tg_bot_username")
    if cached:
        return cached
    try:
        import requests

        token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        if token:
            r = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=5)
            if r.status_code == 200:
                name = (r.json().get("result") or {}).get("username", "")
                if name:
                    cache.set("tg_bot_username", name, 24 * 3600)
                    return name
    except Exception as exc:
        logger.warning("getMe failed: %s", exc)
    return ""


def create_link_token(user) -> str:
    token = secrets.token_urlsafe(18)
    cache.set(_TOKEN_KEY.format(token), user.pk, TOKEN_TTL)
    return token


def deep_link(token: str) -> str:
    name = bot_username()
    return f"https://t.me/{name}?start={token}" if name else ""


def entitled_ids() -> set:
    ids = cache.get(_ENTITLED_KEY)
    if ids is None:
        from accounts.models import entitled_user_ids

        ids = set(entitled_user_ids())
        cache.set(_ENTITLED_KEY, list(ids), ENTITLED_TTL)
    return set(ids)


def drop_entitlement_cache() -> None:
    """Forget the cached 'who has an active plan' set (called when a subscription or staff flag
    changes). Uses the same cache object as ``entitled_ids`` so the two can never disagree."""
    cache.delete(_ENTITLED_KEY)


def is_entitled(user) -> bool:
    pk = getattr(user, "pk", None)               # anything that is not a saved user is not entitled
    return pk is not None and pk in entitled_ids()


def chat_profile(chat_id):
    """The UserProfile linked to this chat, or None."""
    from accounts.models import UserProfile

    if chat_id in (None, ""):
        return None
    return UserProfile.objects.select_related("user").filter(telegram_chat_id=str(chat_id)).first()


def is_owner_chat(chat_id) -> bool:
    owner = os.environ.get("TELEGRAM_OWNER_CHAT_ID", "").strip()
    return bool(owner) and str(chat_id) == owner


def link_chat(token: str, chat_id, chat_type: str):
    """(ok, code) with code in ok | bad_token | not_private | taken."""
    from accounts.models import UserProfile

    uid = cache.get(_TOKEN_KEY.format(token or ""))
    if not uid:
        return False, "bad_token"
    try:
        private = chat_type == "private" and int(chat_id) > 0
    except (TypeError, ValueError):
        private = False
    if not private:
        return False, "not_private"
    with transaction.atomic():
        prof, _ = UserProfile.objects.select_for_update().get_or_create(user_id=uid)
        other = (
            UserProfile.objects.select_for_update()
            .filter(telegram_chat_id=str(chat_id)).exclude(user_id=uid).first()
        )
        if other:
            return False, "taken"
        prof.telegram_chat_id = str(chat_id)
        if not prof.telegram_indices:
            prof.telegram_indices = DEFAULT_INDICES
        prof.save(update_fields=["telegram_chat_id", "telegram_indices"])
    cache.delete(_TOKEN_KEY.format(token))
    cache.delete(_BLOCKED_KEY.format(chat_id))
    cache.delete("tg_muted_chat_ids")
    return True, "ok"


def unlink_user(user) -> bool:
    from accounts.models import UserProfile

    prof = UserProfile.objects.filter(user=user).first()
    if not prof or not prof.telegram_chat_id:
        return False
    cache.delete(_BLOCKED_KEY.format(prof.telegram_chat_id))
    prof.telegram_chat_id = ""
    prof.save(update_fields=["telegram_chat_id"])
    cache.delete("tg_muted_chat_ids")
    return True


def mark_blocked(chat_id) -> None:
    """Telegram said the user blocked the bot (403): stop retrying for a day."""
    cache.set(_BLOCKED_KEY.format(chat_id), 1, BLOCKED_TTL)


def is_blocked(chat_id) -> bool:
    return cache.get(_BLOCKED_KEY.format(chat_id)) is not None


def user_indices(profile) -> set:
    raw = (profile.telegram_indices or DEFAULT_INDICES).split(",")
    return {i.strip().upper() for i in raw if i.strip()}


def recipients(index: str | None = None, with_users: bool = False) -> list:
    """Chat ids that may receive a broadcast (optionally for one index).
    ``with_users=True`` returns (chat_id, user_id) pairs so each copy can be watermarked."""
    from accounts.models import UserProfile

    ok = entitled_ids()
    out = []
    qs = (
        UserProfile.objects.filter(user_id__in=ok, notify_telegram=True, notify_signals=True)
        .exclude(telegram_chat_id="").exclude(telegram_chat_id__isnull=True)
        .only("telegram_chat_id", "telegram_indices", "user_id")
    )
    for p in qs:
        if is_blocked(p.telegram_chat_id):
            continue
        if index and index.upper() not in user_indices(p):
            continue
        out.append((str(p.telegram_chat_id), p.user_id) if with_users else str(p.telegram_chat_id))
    return out
