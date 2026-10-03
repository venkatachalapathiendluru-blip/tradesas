"""
autotrade/encryption.py — Symmetric Fernet encryption for broker tokens.

Key derivation: SHA-256(SECRET_KEY) → 32-byte key → Fernet key.
No extra env var needed. If SECRET_KEY rotates, tokens must be re-encrypted
(use: python manage.py shell -c "from autotrade.encryption import reencrypt_all; reencrypt_all()")

Ciphertext prefix: "gAAAA" (Fernet base64 token). Used to detect already-encrypted
values so repeated save() calls are idempotent.
"""
from __future__ import annotations

import base64
import hashlib
import logging

logger = logging.getLogger(__name__)

_FERNET_CIPHER = None


def _get_fernet():
    global _FERNET_CIPHER
    if _FERNET_CIPHER is None:
        from cryptography.fernet import Fernet
        from django.conf import settings

        key_material = settings.SECRET_KEY.encode("utf-8")
        digest = hashlib.sha256(key_material).digest()  # 32 bytes
        fernet_key = base64.urlsafe_b64encode(digest)
        _FERNET_CIPHER = Fernet(fernet_key)
    return _FERNET_CIPHER


def encrypt_token(plaintext: str) -> str:
    """Encrypt a broker token. Idempotent — already-encrypted values pass through."""
    if not plaintext:
        return plaintext
    if plaintext.startswith("gAAAA"):
        return plaintext  # already encrypted
    try:
        return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    except Exception as exc:
        # FAIL CLOSED: a broker secret must never reach the database in plain
        # text. (It used to "return plaintext" here.) The save fails loudly and
        # the user simply reconnects.
        logger.error("Token encryption failed — refusing to store plaintext: %s", exc)
        raise RuntimeError("Broker credential encryption failed; not saved.") from exc


def decrypt_token(ciphertext: str) -> str:
    """Decrypt a broker token. Falls back to plaintext for legacy unencrypted values."""
    if not ciphertext:
        return ciphertext
    if not ciphertext.startswith("gAAAA"):
        return ciphertext  # legacy plaintext — return as-is
    try:
        return _get_fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except Exception as exc:
        logger.warning("Token decryption failed (bad key or corrupt): %s", exc)
        return ""


def reencrypt_all():
    """
    Re-encrypt all tokens with the current SECRET_KEY.
    Run this after SECRET_KEY rotation.
    """
    from autotrade.models import AutoTradeProfile

    count = 0
    token_fields = [
        "upstox_access_token", "kite_access_token", "dhan_access_token",
        "fyers_access_token", "angel_one_access_token", "icici_access_token",
    ]
    for profile in AutoTradeProfile.objects.all():
        changed = False
        for field in token_fields:
            raw = getattr(profile, f"_{field}_raw", None) or getattr(profile, field, "")
            if raw and not raw.startswith("gAAAA"):
                setattr(profile, field, encrypt_token(raw))
                changed = True
        if changed:
            profile.save(update_fields=token_fields)
            count += 1
    print(f"Re-encrypted {count} profiles.")
