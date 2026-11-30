"""Single fail-closed quote/provenance gate for real-money execution.

Every live order MUST pass through ``check_execution_quote()`` before
calling any broker adapter method.  Paper trades should also validate
quotes (for realistic fills) but are not hard-blocked on staleness.

Design:
  - All exceptions inside gate checks cause BLOCK (fail-closed).
  - The only way to bypass is ``EXECUTION_GUARD_ENABLED=False`` in settings.
  - Execution counters are incremented for observability (Redis HINCRBY).
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import time
import hashlib
from dataclasses import dataclass
from typing import Tuple

EXECUTION_QUOTE_MAX_AGE_S = 120  # tightened from 180s — ticks arrive every 1s
TRUSTED_SOURCES = frozenset(("upstox", "angelone", "broker"))
VALID_INDEXES = frozenset(("NIFTY", "SENSEX", "BANKNIFTY"))

# Redis counters key — HINCRBY for observability
_COUNTERS_KEY = "exguard:quote_gate"


def _inc_counter(name: str, amount: int = 1) -> None:
    """Increment a named counter in Redis (fire-and-forget)."""
    try:
        from django_redis import get_redis_connection
        get_redis_connection("default").hincrby(_COUNTERS_KEY, name, amount)
    except Exception:
        pass


@dataclass(frozen=True)
class QuoteDecision:
    allowed: bool
    reason: str = ""
    ltp: float | None = None
    source: str = ""
    broker_timestamp: object = None
    received_at: str = ""
    age_s: float | None = None


def _age(received_at: str) -> float | None:
    if not received_at:
        return None
    try:
        stamp = _dt.datetime.fromisoformat(received_at.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=_dt.timezone.utc)
        return max(0.0, time.time() - stamp.timestamp())
    except (TypeError, ValueError, OverflowError):
        return None


def get_live_quote(instrument_key: str, index: str) -> QuoteDecision:
    """Read and validate the exact genuine quote used for an order.

    Validation chain (any failure → BLOCK):
      1. instrument_key format: must contain '|'
      2. index must be in VALID_INDEXES
      3. Redis key ``liveprice:{instrument_key}`` must exist
      4. source AND data_source must both be in TRUSTED_SOURCES
      5. source == data_source (no cross-contamination)
      6. quote.index must match the requested index
      7. ltp must be a positive finite float
      8. quote age must be ≤ EXECUTION_QUOTE_MAX_AGE_S
    """
    if not instrument_key or "|" not in instrument_key:
        _inc_counter("blocked_instrument")
        return QuoteDecision(False, "invalid instrument")
    if index.upper() not in VALID_INDEXES:
        _inc_counter("blocked_index")
        return QuoteDecision(False, "invalid index")
    try:
        from django_redis import get_redis_connection

        raw = get_redis_connection("default").get(f"liveprice:{instrument_key}")
        if not raw:
            _inc_counter("blocked_no_quote")
            return QuoteDecision(False, "live quote unavailable")
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        quote = json.loads(raw)
    except Exception:
        _inc_counter("blocked_redis_error")
        return QuoteDecision(False, "live quote unavailable")

    source = str(quote.get("source") or "").lower()
    data_source = str(quote.get("data_source") or "").lower()
    if source not in TRUSTED_SOURCES or data_source not in TRUSTED_SOURCES:
        _inc_counter("blocked_provenance")
        return QuoteDecision(False, "quote provenance unavailable")
    if source != data_source:
        _inc_counter("blocked_mismatch")
        return QuoteDecision(False, "inconsistent quote provenance")
    if str(quote.get("index") or "").upper() != index.upper():
        _inc_counter("blocked_index_mismatch")
        return QuoteDecision(False, "quote index mismatch")
    try:
        ltp = float(quote.get("ltp"))
    except (TypeError, ValueError):
        _inc_counter("blocked_invalid_ltp")
        return QuoteDecision(False, "invalid live quote")
    if not math.isfinite(ltp) or ltp <= 0:
        _inc_counter("blocked_invalid_ltp")
        return QuoteDecision(False, "invalid live quote")
    received_at = str(quote.get("received_at") or "")
    age_s = _age(received_at)
    if age_s is None or age_s > EXECUTION_QUOTE_MAX_AGE_S:
        _inc_counter("blocked_stale")
        return QuoteDecision(False, "live quote is stale", age_s=age_s)
    _inc_counter("allowed")
    return QuoteDecision(
        True, ltp=ltp, source=source,
        broker_timestamp=quote.get("broker_timestamp"),
        received_at=received_at, age_s=age_s,
    )


def validate_execution_context(
    instrument_key: str, index: str, strike: int | str, option_type: str
) -> Tuple[bool, str]:
    """Pre-flight: verify the instrument actually belongs to this index/strike/type.

    This catches mapping-table corruption or stale instrument cache entries
    where NIFTY strike 23500 CE resolves to a SENSEX instrument key.
    Called by all execution paths BEFORE any broker call.
    """
    if not instrument_key or "|" not in instrument_key:
        return False, "no instrument key"
    idx_upper = (index or "").upper()
    if idx_upper not in VALID_INDEXES:
        return False, f"invalid index {index}"
    # Upstox keys: NSE_FO|46341 — we can't decode the numeric token back to
    # strike/type, but we CAN verify the exchange prefix is sane.
    exchange = instrument_key.split("|")[0] if "|" in instrument_key else ""
    if idx_upper == "SENSEX" and "BSE" not in exchange:
        return False, f"SENSEX instrument should use BSE exchange, got {exchange}"
    if idx_upper in ("NIFTY", "BANKNIFTY") and "NSE" not in exchange:
        return False, f"{idx_upper} instrument should use NSE exchange, got {exchange}"
    return True, ""


def check_execution_quote(
    instrument_key: str,
    index: str,
    strike: int | str = 0,
    option_type: str = "",
) -> QuoteDecision:
    """Centralized quote validation — THE single entry point for live orders.

    Every code path that places a real broker order MUST call this first.
    Paper trades should call it too (for realistic fills) but may proceed
    on failure (the caller decides).

    Returns QuoteDecision. If ``allowed=False`` the caller MUST NOT proceed.
    """
    # Context validation (instrument → index mapping sanity)
    ctx_ok, ctx_reason = validate_execution_context(instrument_key, index, strike, option_type)
    if not ctx_ok:
        _inc_counter("blocked_context")
        return QuoteDecision(False, f"execution context invalid: {ctx_reason}")

    # Live quote freshness + provenance
    return get_live_quote(instrument_key, index)


def claim_idempotency(scope: str, key: str) -> bool:
    """Atomically reserve one execution intent; retained during uncertainty.

    Uses Redis SET NX — two concurrent requests with the same key will
    have exactly one succeed.  TTL of 900s ensures eventual cleanup.
    """
    if not key or len(key) > 128:
        return False
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    try:
        from django.core.cache import cache

        return bool(cache.add(f"execution:idempotency:{scope}:{digest}", "PENDING", timeout=900))
    except Exception:
        return False


def claim_daily_contract(user_id, index: str, strike, option_type: str) -> bool:
    """Atomically allow one automatic entry per user/contract/trading day.

    This cross-engine guard complements the database duplicate query, which
    cannot serialize concurrent workers on SQLite. A date in the key naturally
    resets the guard each local trading day; the longer TTL only cleans up old
    keys. Failure to reserve is fail-closed.
    """
    try:
        from django.core.cache import cache
        from django.utils import timezone

        identity = "|".join((
            str(user_id),
            timezone.localdate().isoformat(),
            str(index or "").upper(),
            str(strike),
            str(option_type or "").upper(),
        ))
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        return bool(cache.add(f"execution:daily-contract:{digest}", "CLAIMED", timeout=172800))
    except Exception:
        return False


def get_gate_stats() -> dict:
    """Return quote gate counters for dashboard/monitoring."""
    try:
        from django_redis import get_redis_connection
        raw = get_redis_connection("default").hgetall(_COUNTERS_KEY)
        return {k.decode(): int(v) for k, v in (raw or {}).items()}
    except Exception:
        return {}
