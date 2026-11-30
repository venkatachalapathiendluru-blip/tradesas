"""Redact broker credentials from third-party log output.

The Angel One SmartAPI client logs the full request on every failed call
through the ``logzero`` logger, into ``logs/<date>/app.log`` — including the
client code, PIN (``password``), TOTP and API private key in plain text
(found 2026-10-01: 7 daily files, 39 entries in one day). A filter on the
logger itself covers every handler the library attaches, whichever code
path created the SmartConnect object.
"""

import logging
import re

_SECRET_KEYS = (
    "password", "totp", "pin", "clientcode", "X-PrivateKey", "api_key",
    "jwtToken", "refreshToken", "feedToken", "access_token", "Authorization",
)
_KV = re.compile(
    r"(['\"]?(?:%s)['\"]?\s*[:=]\s*)(['\"])(.*?)\2" % "|".join(map(re.escape, _SECRET_KEYS)),
    re.IGNORECASE,
)
_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE)


def redact(text: str) -> str:
    text = _KV.sub(lambda m: f"{m.group(1)}{m.group(2)}***{m.group(2)}", text)
    return _BEARER.sub(r"\1***", text)


class RedactSecretsFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        clean = redact(msg)
        if clean != msg:
            record.msg, record.args = clean, ()
        return True


def install() -> None:
    """Idempotently attach the filter to the SmartAPI (logzero) logger."""
    for name in ("logzero_default",):
        lg = logging.getLogger(name)
        if not any(isinstance(f, RedactSecretsFilter) for f in lg.filters):
            lg.addFilter(RedactSecretsFilter())
