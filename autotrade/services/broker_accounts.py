"""
Broker account rules — one connected broker per user.

Why one: orders, SL updates and exits all go to the single ACTIVE broker
(profile.broker → get_broker_adapter). Keeping live credentials for several
brokers buys nothing — only one is ever used — but multiplies the secrets an
attacker can steal, and switching/disconnecting while a live position is open
sends that position's SL/exit to a DIFFERENT account than the one holding it
(disconnect_* reset profile.broker to "upstox"; connect_* silently made the
new broker active).

Rules enforced by the connect / disconnect / switch views:
  * at most one broker connected; connecting another means disconnecting first
  * no connect / disconnect / switch while a LIVE position is open
  * a broker client ID / API app can belong to only one platform user
    (stops account sharing: repeat free trials, one subscription resold to
    many people, one login running other people's accounts)
"""
from __future__ import annotations

from typing import Dict, List

BROKERS: Dict[str, Dict] = {
    "upstox":   {"label": "Upstox",        "token": "upstox_access_token",    "since": "upstox_connected_at",    "account": None,                   "unique": []},
    "kite":     {"label": "Zerodha Kite",  "token": "kite_access_token",      "since": "kite_connected_at",      "account": "kite_api_key",         "unique": ["kite_api_key"]},
    "dhan":     {"label": "Dhan",          "token": "dhan_access_token",      "since": "dhan_connected_at",      "account": "dhan_client_id",       "unique": ["dhan_client_id"]},
    "fyers":    {"label": "Fyers",         "token": "fyers_access_token",     "since": "fyers_connected_at",     "account": "fyers_app_id",         "unique": ["fyers_app_id"]},
    "angelone": {"label": "Angel One",     "token": "angel_one_access_token", "since": "angel_one_connected_at", "account": "angel_one_client_id",  "unique": ["angel_one_client_id", "angel_one_api_key"]},
    "icici":    {"label": "ICICI Direct",  "token": "icici_access_token",     "since": "icici_connected_at",     "account": "icici_api_key",        "unique": ["icici_api_key"]},
}

LOGOS = {"icici": "icic"}  # static/accounts/<logo>.webp


def logo(broker: str) -> str:
    return f"accounts/{LOGOS.get(broker, broker)}.webp"


# Daily-expiring session tokens (re-login every trading morning)
DAILY_LOGIN = {"upstox", "kite", "fyers", "icici", "angelone"}


def label(broker: str) -> str:
    return BROKERS.get(broker, {}).get("label", broker.title())


# What each connection lets TradeAssist do — shown before the user authorises.
PERMISSIONS = {
    "upstox": "Read funds and positions; place, change and exit orders only while AutoTrade is on in Live mode.",
    "kite": "Read funds and positions; place, change and exit orders only while AutoTrade is on in Live mode.",
    "dhan": "Read funds and positions; place, change and exit orders only while AutoTrade is on in Live mode.",
    "fyers": "Read funds and positions; place, change and exit orders only while AutoTrade is on in Live mode.",
    "angelone": "Log in to your account each day (MPIN + TOTP) to read funds and place orders while AutoTrade is on in Live mode.",
    "icici": "Read funds and positions; place, change and exit orders only while AutoTrade is on in Live mode.",
}

# Python SDK each broker's connect/session code imports on this server.
_SDKS = {"kite": ["kiteconnect"], "dhan": ["dhanhq"], "fyers": ["fyers_apiv3"],
         "angelone": ["SmartApi", "pyotp"], "icici": ["breeze_connect"]}


def unavailable_reason(broker: str) -> str:
    """Why this server cannot connect ``broker`` now ('' = it can).

    A tile that leads to a crash or a config error is worse than an honest
    "not available yet": Upstox needs the platform app keys (the user logs in
    through TradeAssist's registered app), the others need their SDK
    installed, and ICICI's login step was never finished (the Breeze SDK has
    no ``customer_detail`` login URL)."""
    import importlib.util
    import os

    if broker not in BROKERS:
        return "Unknown broker."
    if broker == "icici":
        return "ICICI Direct login is not finished in TradeAssist yet."
    if broker == "upstox":
        missing = [k for k in ("UPSTOX_API_KEY", "UPSTOX_API_SECRET", "UPSTOX_REDIRECT_URI")
                   if not os.environ.get(k)]
        if missing:
            return "Upstox login is not set up on this server yet — the administrator must add the TradeAssist Upstox app."
        return ""
    for mod in _SDKS.get(broker, []):
        if importlib.util.find_spec(mod) is None:
            return f"{label(broker)} is not available on this server yet."
    return ""


def session_expired(broker: str, since) -> bool:
    """Daily-login brokers: a session from an earlier IST day has ended
    (the page has always said tokens end at midnight)."""
    if broker not in DAILY_LOGIN or since is None:
        return False
    import pytz
    from django.utils import timezone

    ist = pytz.timezone("Asia/Kolkata")
    return since.astimezone(ist).date() < timezone.now().astimezone(ist).date()


def is_connected(profile, broker: str) -> bool:
    cfg = BROKERS.get(broker)
    return bool(cfg and getattr(profile, cfg["token"], ""))


def connected_brokers(profile) -> List[str]:
    return [b for b in BROKERS if is_connected(profile, b)]


def open_live_positions(user) -> int:
    """Live (real-money) option trades + futures positions still open."""
    from autotrade.models import AutoTrade, FuturesPosition

    return (
        AutoTrade.objects.filter(user=user, status="OPEN", paper_trade=False).count()
        + FuturesPosition.objects.filter(user=user, status="OPEN", paper_trade=False).count()
    )


def change_block_reason(user) -> str:
    """Why the broker connection must not change right now ('' = allowed)."""
    n = open_live_positions(user)
    if n:
        return (
            f"You have {n} open live position{'s' if n != 1 else ''}. Close "
            f"{'them' if n != 1 else 'it'} first — its stop-loss and exit are "
            "managed through the broker that is connected now."
        )
    return ""


def connect_block_reason(profile, broker: str, values: Dict[str, str] | None = None) -> str:
    """Why ``profile`` may not connect ``broker`` with ``values`` ('' = allowed).
    Re-authorising the broker that is already connected is always allowed
    (daily token refresh) — unless a live position is open on a DIFFERENT one."""
    others = [b for b in connected_brokers(profile) if b != broker]
    if others:
        return (
            f"{label(others[0])} is already connected. One broker account per "
            f"user — disconnect {label(others[0])} first."
        )
    if not is_connected(profile, broker):
        why = change_block_reason(profile.user)
        if why:
            return why
    taken = account_taken_by_other(profile, broker, values or {})
    if taken:
        return taken
    return ""


def account_taken_by_other(profile, broker: str, values: Dict[str, str]) -> str:
    """A broker client ID / API app already linked to ANOTHER platform user."""
    from autotrade.models import AutoTradeProfile

    for field in BROKERS.get(broker, {}).get("unique", []):
        value = (values.get(field) or "").strip()
        if not value:
            continue
        if AutoTradeProfile.objects.filter(**{field: value}).exclude(user=profile.user).exists():
            return (
                f"This {label(broker)} account is already linked to another "
                "TradeAssist user. Each broker account can be linked to one user "
                "only — contact support if this is your account."
            )
    return ""


def account_summary(profile) -> Dict:
    """What the broker-setup page needs about the connected account."""
    connected = connected_brokers(profile)
    broker = connected[0] if connected else ""
    cfg = BROKERS.get(broker, {})
    since = getattr(profile, cfg["since"], None) if cfg else None
    account = getattr(profile, cfg["account"], "") if cfg and cfg.get("account") else ""
    masked = ""
    if account:
        masked = account if len(account) <= 6 else f"{account[:2]}••••{account[-3:]}"
    return {
        "broker": broker,
        "label": label(broker) if broker else "",
        "logo": logo(broker) if broker else "",
        "connected": bool(broker),
        "since": since,
        "account_masked": masked,
        "daily_login": broker in DAILY_LOGIN,
        "expired": bool(broker) and session_expired(broker, since),
        "active_mismatch": bool(broker) and profile.broker != broker,
        "extra_connected": connected[1:],
        # Available brokers first; the rest stay listed with the reason.
        "brokers": sorted(
            ({"key": k, "label": v["label"], "logo": logo(k), "why": unavailable_reason(k),
              "permissions": PERMISSIONS.get(k, "")} for k, v in BROKERS.items()),
            key=lambda b: bool(b["why"]),
        ),
    }


def upstox_account_taken(user, token: str) -> str:
    """The Upstox account behind ``token`` already linked to ANOTHER user."""
    try:
        from autotrade.models import AutoTradeProfile
        from marketdata.views import _upstox_account_id

        sub = _upstox_account_id(token)
        if not sub:
            return ""
        for prof in AutoTradeProfile.objects.exclude(upstox_access_token="").exclude(user=user):
            if _upstox_account_id(prof.upstox_access_token) == sub:
                return (
                    "This Upstox account is already linked to another TradeAssist "
                    "user. Each broker account can be linked to one user only."
                )
    except Exception:
        return ""
    return ""
