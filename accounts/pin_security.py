"""Brute-force protection for the quick-PIN login.

/auth/pin/ takes a 4-8 character PIN and returns a full session cookie, but it
had no attempt counter, no lockout and no rate limit — unlike the password form,
which django-ratelimit caps at 10/min. Against a known email address that made
every 4-digit PIN guessable in a few thousand requests.

Two independent layers, because they stop different attacks:

  * :func:`lock_remaining` / :func:`register_failure` — per-ACCOUNT lockout after
    5 failures. This is what stops a patient, low-and-slow attacker who rotates
    IPs to stay under any per-IP limit.
  * :func:`cooldown_remaining` — a 30s per-account pause between attempts, which
    turns a 4-digit space from minutes into days.

State lives in the shared cache, not the database, on purpose: these are
throwaway counters, a brute-force attempt should not write a row, and a cache
flush resets a counter rather than locking a real customer out permanently. A
lockout that outlives the cache is a self-inflicted denial of service.
"""
import logging
import time

from django.core.cache import cache

logger = logging.getLogger(__name__)

# 5 guesses on a 4-8 character secret is generous for a human and useless for
# an attacker: 10^4 PINs / 5 per lockout x 15 min = ~41 days per account.
PIN_MAX_FAILURES = 5
PIN_LOCK_SECONDS = 15 * 60
PIN_COOLDOWN_SECONDS = 30

_FAIL_KEY = "pinlogin:fail:{uid}"
_LOCK_KEY = "pinlogin:lock:{uid}"
_COOL_KEY = "pinlogin:cool:{uid}"

# Counters must outlive the lock they create, or a long lockout would erase the
# failure count that caused it and the next 5 guesses would lock again anyway.
_TTL = PIN_LOCK_SECONDS * 4


def lock_remaining(user_id) -> int:
    """Seconds left on the account lockout, 0 when not locked.

    A stale lock (cache outlived it) is cleared here rather than trusted.
    """
    until = cache.get(_LOCK_KEY.format(uid=user_id))
    if not until:
        return 0
    left = int(float(until) - time.time())
    if left <= 0:
        cache.delete(_LOCK_KEY.format(uid=user_id))
        cache.delete(_FAIL_KEY.format(uid=user_id))
        return 0
    return left


def cooldown_remaining(user_id) -> int:
    """Seconds the user must wait before their next attempt, 0 when ready."""
    last = cache.get(_COOL_KEY.format(uid=user_id))
    if not last:
        return 0
    return max(0, int(PIN_COOLDOWN_SECONDS - (time.time() - float(last))))


def register_failure(user_id) -> int:
    """Count one bad PIN. Returns the failure count, and locks at the threshold."""
    cache.set(_COOL_KEY.format(uid=user_id), time.time(), _TTL)
    try:
        count = cache.incr(_FAIL_KEY.format(uid=user_id))
    except ValueError:
        # incr() raises when the key is absent or expired — start the count.
        cache.set(_FAIL_KEY.format(uid=user_id), 1, _TTL)
        count = 1

    if count >= PIN_MAX_FAILURES:
        cache.set(
            _LOCK_KEY.format(uid=user_id),
            time.time() + PIN_LOCK_SECONDS,
            _TTL,
        )
        cache.delete(_FAIL_KEY.format(uid=user_id))
        logger.warning(
            "[PIN] account %s locked for %ss after %s failed attempts",
            user_id, PIN_LOCK_SECONDS, count,
        )
    return count


def register_success(user_id) -> None:
    """Clear every counter after a good PIN — the user proved they know it."""
    for key in (_FAIL_KEY, _LOCK_KEY, _COOL_KEY):
        cache.delete(key.format(uid=user_id))
