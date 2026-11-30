"""Strip identifiers from any payload before it is shown or sent to a model."""
from __future__ import annotations

SENSITIVE_KEYS = frozenset({
    "tm_id", "trade_id", "signal_id", "user", "user_id", "username", "email",
    "broker_order_id", "order_id", "buy_order_id", "sl_order_id", "exit_order_id",
    "execution_id", "source_trade_pk", "instrument_token", "instrument_key",
    "access_token", "refresh_token", "upstox_access_token", "api_key", "token",
    "password", "secret", "account_id", "client_id", "chat_id", "telegram_chat_id",
})


def sanitize(obj):
    """Recursively drop sensitive keys.  Masked ``EP-``/``PAT-``/``CAND-`` refs stay."""
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items() if str(k).lower() not in SENSITIVE_KEYS}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v) for v in obj]
    return obj
