"""
Trial abuse prevention — three independent layers:

  Layer 1 — Disposable email blocklist (instant, no DB)
  Layer 2 — IP history (max 2 trials per IP per 90 days)
  Layer 3 — Device fingerprint (one fingerprint = one trial ever)
  Layer 4 — Phone OTP (one Indian mobile = one trial ever)

All identity signals are SHA-256 hashed before touching the DB.
The TrialGuard row is written AFTER the trial is granted, so the
check→write sequence is: check all 4 layers → if clean, start trial
→ write TrialGuard.
"""

import hashlib
import logging
import re
from datetime import timedelta

from django.utils import timezone

logger = logging.getLogger(__name__)

# ── Disposable / throwaway email domains ──────────────────────────────────────
_DISPOSABLE = frozenset("""
mailinator.com guerrillamail.com tempmail.com throwam.com yopmail.com
sharklasers.com guerrillamailblock.com grr.la guerrillamail.info
spam4.me trashmail.com trashmail.net trashmail.me trashmail.at
trashmail.io mailnull.com spamgourmet.com spamgourmet.net
maildrop.cc dispostable.com mailboxy.fun getnada.com mohmal.com
10minutemail.com 10minutemail.net tempr.email discard.email
spamevader.net fakeinbox.com meltmail.com tempemail.net incognitomail.org
throwaway.email getairmail.com filzmail.com emkei.cz getonemail.com
harakirimail.com mt2015.com mt2016.com pokemail.net safetymail.info
spamfree24.org tempalias.com tempinbox.com filzmail.de spamgrap.de
e4ward.com tempr.email mytemp.email trbvm.com spamwc.de
""".split())

_MAX_TRIALS_PER_IP = 2        # allow 2 per IP (household / office)
_IP_WINDOW_DAYS   = 90        # in this rolling window


def _sha256(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()


def _get_client_ip(request) -> str:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")


# ── Public API ────────────────────────────────────────────────────────────────

class TrialDenied(Exception):
    """Raised when a trial start is blocked by the guard."""
    def __init__(self, reason: str, layer: str):
        self.reason = reason
        self.layer = layer
        super().__init__(reason)


def check_email(email: str):
    """Layer 1 — block disposable email domains."""
    domain = email.strip().lower().split("@")[-1]
    if domain in _DISPOSABLE:
        raise TrialDenied(
            "Temporary email addresses are not allowed for free trials. "
            "Please sign up with a real email address.",
            layer="email",
        )


def check_ip(request) -> str:
    """
    Layer 2 — IP history.
    Returns the IP hash (for recording later).
    Raises TrialDenied if this IP has already started too many trials.
    """
    from accounts.models import TrialGuard

    ip = _get_client_ip(request)
    if not ip:
        return ""

    ip_hash = _sha256(ip)
    cutoff = timezone.now() - timedelta(days=_IP_WINDOW_DAYS)

    count = TrialGuard.objects.filter(
        ip_hash=ip_hash, trial_started_at__gte=cutoff
    ).count()

    if count >= _MAX_TRIALS_PER_IP:
        logger.warning("Trial denied (IP limit): ip_hash=%s count=%d", ip_hash[:8], count)
        raise TrialDenied(
            "A free trial has already been used from this network. "
            "Please subscribe to continue.",
            layer="ip",
        )
    return ip_hash


def check_device(fp_hash: str):
    """
    Layer 3 — Device fingerprint (sent from browser JS).
    Raises TrialDenied if this device has started a trial before.
    """
    if not fp_hash or len(fp_hash) < 8:
        return  # no fingerprint sent — skip (don't block, just don't record)

    from accounts.models import TrialGuard

    exists = TrialGuard.objects.filter(device_fp=fp_hash).exists()
    if exists:
        logger.warning("Trial denied (device FP): fp=%s", fp_hash[:8])
        raise TrialDenied(
            "A free trial has already been used on this device. "
            "Please subscribe to continue.",
            layer="device",
        )


def check_phone(phone_hash: str):
    """
    Layer 4 — Phone number (hashed before this call).
    Raises TrialDenied if this phone has been used for a trial.
    """
    if not phone_hash:
        return

    from accounts.models import TrialGuard

    exists = TrialGuard.objects.filter(phone_hash=phone_hash).exists()
    if exists:
        logger.warning("Trial denied (phone): ph=%s", phone_hash[:8])
        raise TrialDenied(
            "A free trial has already been used with this phone number. "
            "Please subscribe to continue.",
            layer="phone",
        )


def record_trial(user, request, device_fp: str = "", phone_hash: str = ""):
    """
    Write the TrialGuard row after a trial is successfully granted.
    Safe to call multiple times — updates existing row if present.
    """
    from accounts.models import TrialGuard

    ip = _get_client_ip(request)
    ip_hash = _sha256(ip) if ip else ""
    email_domain = user.email.strip().lower().split("@")[-1]

    TrialGuard.objects.update_or_create(
        user=user,
        defaults={
            "ip_hash": ip_hash,
            "device_fp": device_fp[:64] if device_fp else "",
            "phone_hash": phone_hash[:64] if phone_hash else "",
            "email_domain": email_domain[:120],
        },
    )
    logger.info("TrialGuard recorded: user=%s ip=%s device=%s",
                user.username, ip_hash[:8], device_fp[:8] if device_fp else "—")


def run_all_checks(user, request, device_fp: str = "", phone_hash: str = "") -> str:
    """
    Run all layers in order. Returns the ip_hash on success.
    Raises TrialDenied on first failure.
    Staff and superusers bypass all checks.
    """
    if user.is_staff or user.is_superuser:
        return ""

    # Check if manually flagged
    from accounts.models import TrialGuard as TG
    guard = TG.objects.filter(user=user, flagged=True).first()
    if guard:
        raise TrialDenied("Your account has been flagged. Contact support.", layer="flag")

    check_email(user.email)
    ip_hash = check_ip(request)
    check_device(device_fp)
    check_phone(phone_hash)
    return ip_hash


# ── OTP helpers ───────────────────────────────────────────────────────────────

def _otp_cache_key(phone: str) -> str:
    return f"trial_otp:{_sha256(phone)}"


OTP_TTL = 600            # seconds an OTP stays valid
OTP_MAX_ATTEMPTS = 5     # wrong guesses before the OTP is discarded


def _otp_fail_key(phone: str) -> str:
    return f"trial_otp_fail:{_sha256(phone)}"


def send_phone_otp(phone: str) -> bool:
    """
    Sends a 6-digit OTP to the given Indian mobile number.
    The OTP is stored (Redis, 10 min) only after the provider accepts the SMS,
    so a failed send never leaves a usable code behind.
    Returns True if sent successfully.
    """
    import secrets
    from django.core.cache import cache

    # Normalise: strip spaces, +91, leading 0
    clean = re.sub(r"[^\d]", "", phone)
    if clean.startswith("91") and len(clean) == 12:
        clean = clean[2:]
    if clean.startswith("0"):
        clean = clean[1:]

    if not re.match(r"^[6-9]\d{9}$", clean):
        return False  # not a valid Indian mobile number

    otp = f"{secrets.randbelow(900000) + 100000}"

    # Send via Fast2SMS
    try:
        from accounts.sms_service import send_sms
        msg = f"Your TradeAssist Pro verification code is {otp}. Valid for 10 minutes. Do not share."
        sent = send_sms(msg, phone=clean)
    except Exception as e:
        logger.warning("OTP SMS send failed for phone=%s: %s", clean[:2] + "******", type(e).__name__)
        sent = False
    if sent:
        cache.set(_otp_cache_key(clean), otp, timeout=OTP_TTL)
        cache.delete(_otp_fail_key(clean))
    return sent


def verify_phone_otp(phone: str, otp: str) -> bool:
    """Returns True if the OTP matches. Deletes the cache entry on success."""
    import re
    import secrets
    from django.core.cache import cache

    clean = re.sub(r"[^\d]", "", phone)
    if clean.startswith("91") and len(clean) == 12:
        clean = clean[2:]
    if clean.startswith("0"):
        clean = clean[1:]

    stored = cache.get(_otp_cache_key(clean))
    if not stored:
        return False
    if secrets.compare_digest(stored, otp.strip()):
        cache.delete(_otp_cache_key(clean))
        cache.delete(_otp_fail_key(clean))
        return True
    # Cap guesses: after OTP_MAX_ATTEMPTS wrong tries the code is discarded and
    # the user must request a new one (6 digits are otherwise brute-forceable).
    fk = _otp_fail_key(clean)
    cache.add(fk, 0, timeout=OTP_TTL)
    if cache.incr(fk) >= OTP_MAX_ATTEMPTS:
        cache.delete(_otp_cache_key(clean))
        cache.delete(fk)
        logger.warning("OTP discarded after %d wrong attempts", OTP_MAX_ATTEMPTS)
    return False


def phone_to_hash(phone: str) -> str:
    """Returns a consistent SHA-256 hash of the normalised phone number."""
    clean = re.sub(r"[^\d]", "", phone)
    if clean.startswith("91") and len(clean) == 12:
        clean = clean[2:]
    return _sha256(clean) if clean else ""
