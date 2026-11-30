"""
Fast2SMS notification service.

Sends concise SMS alerts for NIFTY and SENSEX only.
API docs: https://docs.fast2sms.com/
"""

import logging
import os

import requests as _req

logger = logging.getLogger(__name__)

_API_KEY = os.environ.get("FAST2SMS_API_KEY", "")
_PHONE = os.environ.get("FAST2SMS_PHONE", "").replace("+91", "").strip()
_URL = "https://www.fast2sms.com/dev/bulkV2"

# Only notify for these indices via SMS
SMS_INDICES = {"NIFTY", "SENSEX"}


def sms_configured() -> bool:
    """True when an SMS provider key is present (OTP delivery is possible)."""
    return bool(_API_KEY)


def _mask(number: str) -> str:
    return (number[:2] + "******" + number[-2:]) if len(number) >= 4 else "****"


def send_sms(message: str, phone: str = "") -> bool:
    """Send a single SMS via Fast2SMS Quick route. Returns True on success.

    Never logs the message text (it may hold an OTP) or the full number.
    """
    if not _API_KEY:
        logger.warning("SMS not sent: FAST2SMS_API_KEY is not configured")
        return False

    number = phone or _PHONE
    if not number:
        logger.debug("No phone number configured for SMS")
        return False

    # Fast2SMS limits: 160 chars per segment; they handle long SMS automatically.
    # Keep under 320 chars to stay in 2-segment range.
    msg = message[:320]

    try:
        r = _req.post(
            _URL,
            headers={
                "authorization": _API_KEY,
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={
                "route": "q",  # Quick SMS (no DLT template needed)
                "message": msg,
                "language": "english",
                "flash": 0,
                "numbers": number,
            },
            timeout=10,
        )
        try:
            result = r.json()
        except ValueError:
            result = {}
        if result.get("return") is True:
            logger.info("SMS sent to %s (request_id=%s)", _mask(number), result.get("request_id", "-"))
            return True
        logger.warning(
            "Fast2SMS rejected SMS to %s: http=%s status_code=%s message=%s",
            _mask(number), r.status_code, result.get("status_code"), str(result.get("message", ""))[:200],
        )
        return False
    except Exception as e:
        # Exception type only — request exceptions can embed the URL/headers.
        logger.warning("SMS send failed to %s: %s", _mask(number), type(e).__name__)
        return False


# ── SMS message builders ───────────────────────────────────────────────────────


def sms_morning_setup(index: str, data: dict) -> str:
    """Compact morning setup SMS (≤ 280 chars)."""
    sig = data.get("signal", {})
    bias = sig.get("direction_bias") or sig.get("bias", "NEUTRAL")
    side = sig.get("direction", "WAIT")
    strike = sig.get("strike", 0)
    prem = sig.get("premium", 0)
    sl = sig.get("sl", 0)
    t1 = sig.get("t1", 0)
    conf = sig.get("confidence", 50)
    spot = data.get("spot", 0)
    vix = data.get("vix", 0)
    pcr = data.get("pcr", 0)
    mp = data.get("max_pain", 0)

    arrow = "UP" if side == "CE" else ("DN" if side == "PE" else "--")
    trade = f"BUY {side} {strike} @{prem:.0f}" if side != "WAIT" else "WAIT - no signal"

    return (
        f"{index} MORNING SETUP\n"
        f"Bias:{bias} {conf}%\n"
        f"Spot:{spot:.0f} VIX:{vix:.1f} PCR:{pcr:.2f}\n"
        f"MaxPain:{mp}\n"
        f"Trade:{trade}\n"
        f"SL:{sl:.0f} T1:{t1:.0f}"
    )


def sms_trade_alert(alert) -> str:
    """Compact trade alert SMS (≤ 280 chars)."""
    if hasattr(alert, "__dict__"):
        idx = alert.index
        side = alert.direction
        strike = alert.strike
        elo = float(alert.entry_lo)
        ehi = float(alert.entry_hi)
        t1 = float(alert.target1)
        t2 = float(alert.target2)
        sl = float(alert.stop_loss)
        conf = alert.confidence
        bias = alert.bias
    else:
        idx = alert.get("index", "")
        side = alert.get("direction", "")
        strike = alert.get("strike", 0)
        elo = float(alert.get("entry_lo", 0))
        ehi = float(alert.get("entry_hi", 0))
        t1 = float(alert.get("target1", 0))
        t2 = float(alert.get("target2", 0))
        sl = float(alert.get("stop_loss", 0))
        conf = alert.get("confidence", 0)
        bias = alert.get("bias", "")

    return (
        f"ALERT: {idx} {side} {strike}\n"
        f"Bias:{bias} Conf:{conf}%\n"
        f"Entry:{elo:.0f}-{ehi:.0f}\n"
        f"T1:{t1:.0f} T2:{t2:.0f} SL:{sl:.0f}"
    )


def sms_iv_spike(index: str, iv: float, spot: float) -> str:
    """IV spike warning SMS."""
    return (
        f"CAUTION: {index} IV SPIKE\n"
        f"ATM IV:{iv:.1f}% (danger >22)\n"
        f"Spot:{spot:.0f}\n"
        f"Avoid buying options now!"
    )


# ── Public notify helpers ─────────────────────────────────────────────────────


def notify_sms_morning(index: str, data: dict):
    if index not in SMS_INDICES:
        return
    send_sms(sms_morning_setup(index, data))


def notify_sms_alert(alert):
    idx = getattr(alert, "index", None) or (
        alert.get("index") if isinstance(alert, dict) else ""
    )
    if idx not in SMS_INDICES:
        return
    send_sms(sms_trade_alert(alert))


def notify_sms_iv_spike(index: str, iv: float, spot: float):
    if index not in SMS_INDICES:
        return
    send_sms(sms_iv_spike(index, iv, spot))
