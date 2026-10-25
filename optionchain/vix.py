"""India VIX readings with provenance: value, source, observation time, status.

Why (2026-10-14): every snapshot and signal on 12–13 Oct carried VIX 14.4,
while NSE's own close was 15.25 (12 Oct) and 14.04 (13 Oct). The Upstox quote
request used the key "NSE_INDEX|India Vix"; the instrument master spells it
"NSE_INDEX|India VIX", so no VIX came back. data_cache then fell back to
_fetch_live_spot_and_vix, whose first tier returned the option-chain cache's
own previous VIX: one old value republished on every 3-second refresh, with no
timestamp to show its age.

A reading is only *available* (current) when it is a finite positive number
from a named provider, observed no longer ago than the platform's existing
market-data staleness bar (settings.MARKET_DATA_STALE_TICK_SECONDS, default 30 s).
Otherwise it is *stale* (a genuine value, too old) or *unavailable* (none).

The payload field ``vix`` carries the value only while it is available and 0.0
otherwise — 0 is the codebase's existing "VIX missing" convention
(data_cache initialises vix = 0.0; _current_vix_or_none and _get_vix_zone treat
0 as missing). The last genuine value stays visible as ``vix_last`` with its
own timestamp, so it is never re-presented as current.
"""
from __future__ import annotations

import datetime as _dt
import math
import time
from dataclasses import dataclass

AVAILABLE, STALE, UNAVAILABLE = "available", "stale", "unavailable"

_clock = time.time      # single clock for VIX freshness (tests replace it)


def now() -> float:
    return _clock()


def freshness_bar_s() -> float:
    try:
        from django.conf import settings

        return float(getattr(settings, "MARKET_DATA_STALE_TICK_SECONDS", 30) or 30)
    except Exception:
        return 30.0


def validate(raw) -> float | None:
    """A usable VIX number, or None: finite and > 0. Booleans and non-numeric
    strings are rejected. No upper bound is invented."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    return v


@dataclass(frozen=True)
class VixReading:
    value: float | None = None
    source: str = ""
    observed_at: float | None = None      # epoch seconds: provider time when given, else receipt time

    def age_s(self, now: float | None = None) -> float | None:
        if self.observed_at is None:
            return None
        return max(0.0, (_clock() if now is None else now) - self.observed_at)

    def status(self, now: float | None = None, max_age_s: float | None = None) -> str:
        if self.value is None or not self.source or self.observed_at is None:
            return UNAVAILABLE
        bar = freshness_bar_s() if max_age_s is None else max_age_s
        return AVAILABLE if self.age_s(now) <= bar else STALE


NONE = VixReading()


def reading(raw, source: str, observed_at: float | None) -> VixReading:
    v = validate(raw)
    if v is None or not source or observed_at is None:
        return NONE
    return VixReading(v, source, float(observed_at))


def epoch_from_provider_ts(ts) -> float | None:
    """Upstox quote timestamps: epoch milliseconds (``last_trade_time``) or an
    ISO-8601 string (``timestamp``). None when absent or unparseable."""
    if ts in (None, ""):
        return None
    try:
        f = float(ts)
        if math.isfinite(f) and f > 0:
            return f / 1000.0 if f > 1e11 else f
    except (TypeError, ValueError):
        pass
    try:
        d = _dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if d.tzinfo is None:
            import pytz

            d = pytz.timezone("Asia/Kolkata").localize(d)
        return d.timestamp()
    except (TypeError, ValueError):
        return None


def payload_fields(r: VixReading, now: float | None = None) -> dict:
    """Fields written into the option-chain payload for one reading."""
    now = _clock() if now is None else now
    st = r.status(now)
    age = r.age_s(now)
    return {
        "vix": round(r.value, 2) if st == AVAILABLE else 0.0,
        "vix_status": st,
        "vix_source": r.source or None,
        "vix_observed_at": r.observed_at,
        "vix_age_s": round(age, 1) if age is not None else None,
        "vix_last": round(r.value, 2) if r.value is not None else None,
    }


def from_payload(payload: dict | None) -> VixReading:
    """The reading stored in a payload. A payload without provenance (written
    before this fix, or by a path that never recorded it) yields NONE — its
    age cannot be verified, so it is never treated as current."""
    p = payload or {}
    return reading(p.get("vix_last"), p.get("vix_source") or "", p.get("vix_observed_at"))


def status_of(payload: dict | None, now: float | None = None) -> str:
    return from_payload(payload).status(now)


def for_decision(payload: dict | None, existing_default: float, now: float | None = None):
    """(value_to_use, status) for a consumer whose behaviour on missing VIX is
    already its own ``existing_default``. The default is NOT a reading: callers
    must label the decision when status != AVAILABLE (see vix_note)."""
    r = from_payload(payload)
    st = r.status(now)
    return (r.value if st == AVAILABLE else float(existing_default)), st


def vix_note(status: str) -> str:
    """Reason-text tag for a decision made without a current VIX reading."""
    return "" if status == AVAILABLE else f"[VIX {status}: VIX-based checks used the engine default]"


# ── Display helpers (2026-10-14 observability) ───────────────────────────────
# Every screen/API that shows VIX uses these, so an unavailable or stale VIX is
# shown as "N/A" with its status — never as 0.00 and never coloured "low".

def best_reading(payload: dict | None = None, allow_fallback: bool = True) -> VixReading:
    """The payload's reading when current; otherwise the newer of it and the
    NSE fallback reading (optionchain.services.fetch_fallback_vix_reading,
    memoised 20 s). Never invents a value."""
    r = from_payload(payload)
    if r.status() == AVAILABLE or not allow_fallback:
        return r
    try:
        from optionchain.services import fetch_fallback_vix_reading

        fb = fetch_fallback_vix_reading()
    except Exception:
        fb = NONE
    cands = [c for c in (r, fb) if c.value is not None]
    return max(cands, key=lambda c: c.observed_at) if cands else NONE


def observed_ist(r: VixReading) -> str | None:
    if r.observed_at is None:
        return None
    import pytz

    return _dt.datetime.fromtimestamp(r.observed_at, pytz.timezone("Asia/Kolkata")).strftime("%d %b %H:%M:%S")


def format_value(value, status: str, decimals: int = 2) -> str:
    """'15.25' only for an available reading; 'N/A' otherwise (0 is never a VIX)."""
    v = validate(value)
    if status != AVAILABLE or v is None:
        return "N/A"
    return f"{v:.{decimals}f}"


def tone(value, status: str, low_below: float, high_above: float) -> str:
    """'low' | 'normal' | 'high' for an available reading, else 'unavailable'.
    The bands are the caller's existing display bands (not new rules)."""
    v = validate(value)
    if status != AVAILABLE or v is None:
        return "unavailable"
    return "low" if v < low_below else "high" if v > high_above else "normal"


def display_fields(r: VixReading, now: float | None = None) -> dict:
    """payload_fields plus vix_display ('15.25' | 'N/A') and vix_observed_ist."""
    f = payload_fields(r, now)
    f["vix_display"] = format_value(f["vix"], f["vix_status"])
    f["vix_observed_ist"] = observed_ist(r)
    # Outside the session a stale reading is simply the last close: tiles show
    # it labelled "close" (never as today's live VIX). In the session: N/A.
    f["vix_close_display"] = None
    f["vix_close_label"] = None
    if f["vix_status"] == STALE and r.value is not None and not _session_open(now):
        f["vix_close_display"] = f"{r.value:.2f}"
        f["vix_close_label"] = close_label(r)
    return f


def _session_open(now: float | None = None) -> bool:
    """True on a trading day between 09:15 and 15:30 IST."""
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    d = _dt.datetime.fromtimestamp(_clock() if now is None else now, ist)
    if d.weekday() >= 5:
        return False
    try:
        from marketdata.holidays import is_market_holiday

        if is_market_holiday(d.date()):
            return False
    except Exception:
        pass
    return _dt.time(9, 15) <= d.time() <= _dt.time(15, 30)


def close_label(r: VixReading) -> str:
    """'Fri close' for the last reading of a session (sub-label on VIX tiles)."""
    if r.observed_at is None:
        return "close"
    import pytz

    d = _dt.datetime.fromtimestamp(r.observed_at, pytz.timezone("Asia/Kolkata"))
    return d.strftime("%a close")


def status_label(f: dict) -> str:
    """One-line description for tooltips: 'upstox · 13 Oct 15:30:05 · 2 s old'
    or 'stale — last 15.25 at 13 Oct 15:30:05 (nse)' or 'unavailable'."""
    st = f.get("vix_status")
    if st == AVAILABLE:
        return f"{f.get('vix_source')} · {f.get('vix_observed_ist')} · {int(f.get('vix_age_s') or 0)} s old"
    if st == STALE:
        return f"stale — last {f.get('vix_last')} at {f.get('vix_observed_ist')} ({f.get('vix_source')})"
    return "unavailable — no current India VIX reading"


API_FIELDS = ("vix", "vix_status", "vix_display", "vix_source", "vix_observed_at", "vix_age_s")


def api_fields(payload: dict | None, now: float | None = None) -> dict:
    """The VIX fields an API response carries for a cache payload (no fallback
    fetch — API handlers must stay fast)."""
    f = display_fields(from_payload(payload), now)
    return {k: f[k] for k in API_FIELDS}
