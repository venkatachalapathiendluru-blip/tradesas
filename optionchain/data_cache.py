"""
Real-time in-memory data cache.

A background daemon thread refreshes Angel One data every REFRESH_INTERVAL
seconds. All Django views read from this module-level dict — no network I/O
on the hot path, so API responses are < 5ms.

Start: called from optionchain/apps.py AppConfig.ready()
"""

import threading
import time
import datetime
import logging
import os
import sys
import traceback
from typing import Optional

logger = logging.getLogger(__name__)

# ── NSE 2025/2026 Trading Holidays ───────────────────────────────────────────
# Weekday holidays only (weekends are already non-trading by default).
# Source: NSE official circular for 2026 + NSE calendar for 2025.
# Canonical copy lives in marketdata.expiry_calendar.NSE_HOLIDAYS — import it
# so the background refresh calendar cannot drift from the master calendar.
from marketdata.expiry_calendar import NSE_HOLIDAYS as _NSE_HOLIDAYS


def _is_trading_holiday(d: datetime.date) -> bool:
    """Return True if *d* is a weekend or NSE trading holiday."""
    return d.weekday() >= 5 or d in _NSE_HOLIDAYS


def _prev_trading_day(d: datetime.date) -> datetime.date:
    """
    If *d* is a holiday or weekend, walk backwards until a trading day is found.
    Max lookback: 5 days (covers long holiday bridges).
    Returns *d* unchanged if it is already a trading day.
    """
    for _ in range(5):
        if not _is_trading_holiday(d):
            return d
        d -= datetime.timedelta(days=1)
    return d  # fallback (should never be reached for realistic calendars)


REFRESH_INTERVAL = 15  # seconds between fetches (Upstox rate limit: ~60 req/min)

# ── Market hours helper ───────────────────────────────────────────────────────
_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _get_spot_from_cache(index: str) -> Optional[float]:
    """Helper: get current spot from cache for outcome tracking."""
    data = get(index.upper())
    if data:
        return data.get("spot")
    return None


def _market_status() -> str:
    """Return 'live' during NSE market hours (9:15–15:30 IST, Mon–Fri, non-holiday), else 'closed'."""
    now = datetime.datetime.now(_IST)
    if _is_trading_holiday(now.date()):
        return "closed"
    t = now.time()
    if datetime.time(9, 15) <= t <= datetime.time(15, 30):
        return "live"
    return "closed"


# ── SafeFloat: avoids _Py_dg_dtoa crash on specific bit patterns ──────────────
# Python's _Py_dg_dtoa (used by repr/str) is broken for certain float values
# on this system. format(f, 'g') uses system sprintf and is safe. We use this
# subclass for all floats stored in the cache so template/logging access works.
class _SF(float):
    """Float subclass whose __repr__/__str__ use sprintf (not _Py_dg_dtoa)."""

    __slots__ = ()

    def __repr__(self):
        return format(float.__float__(self), "g")

    def __str__(self):
        return format(float.__float__(self), "g")

    def __format__(self, spec):
        return (
            float.__format__(self, spec) if spec else format(float.__float__(self), "g")
        )


def _sf(x) -> float:
    """Convert x to a SafeFloat, or return 0.0 on any error."""
    try:
        if x is None:
            return _SF(0.0)
        v = float(x)
        return _SF(v)
    except Exception:
        return _SF(0.0)


def _safe_payload(data: dict) -> dict:
    """Recursively replace all float values with SafeFloat instances."""
    if not isinstance(data, dict):
        return data
    out = {}
    for k, v in data.items():
        if isinstance(v, float):
            out[k] = _SF(v)
        elif isinstance(v, dict):
            out[k] = _safe_payload(v)
        elif isinstance(v, list):
            out[k] = [
                (
                    _safe_payload(i)
                    if isinstance(i, dict)
                    else (_SF(i) if isinstance(i, float) else i)
                )
                for i in v
            ]
        else:
            out[k] = v
    return out


# ── Shared state (GIL makes dict reads atomic in CPython) ─────────────────────
_cache: dict = {
    "NIFTY": None,
    "SENSEX": None,
}
_last_refresh: dict = {}  # index → epoch float
_feed_started = False
_feed_generation = 0  # bumped each time the feed loop is (re)started
_feed_thread: Optional[threading.Thread] = None  # current round-robin loop thread
_restart_count = 0  # total watchdog restarts this process lifetime
_last_restart_ts = 0.0  # epoch of last watchdog restart (cooldown base)
_last_escalation_ts = 0.0  # epoch of last STALLED escalation (log throttle)
# Monotonic watermark of the *loop* itself (epoch seconds from time.monotonic,
# written only by the round-robin loop thread, at the start of every real
# iteration).  Distinct from the wall-clock ``_last_refresh`` stamps (written
# per-index when a payload is actually stored).  This separates:
#   * "loop alive and iterating"  → progress_fresh, even if it can't store data
#   * "data delivered recently"   → data_fresh, the per-index wall-clock stamps
# So a watchdog decision never depends on a jumpy wall clock, and a loop that
# iterates but stores nothing is STALE, not STALLED (see _health_state).
_last_progress_mono = 0.0
_lock = threading.Lock()
_signal_switch_state: dict = {}

SIGNAL_SWITCH_CONFIRMATIONS = 3
SIGNAL_STRONG_FLIP_CONF = 65
SIGNAL_STRONG_FLIP_DELTA = 15


_REDIS_PREFIX = "optchain:"  # Redis keys: optchain:NIFTY, optchain:SENSEX, …


def get(index: str) -> dict | None:
    """
    L1 (in-process dict) → L2 (Redis) two-level cache read.
    L1 is always current during market hours (refresh thread writes every 3 s).
    L2 warms L1 on cold start / after a server restart.

    The refresh thread lives in Daphne only — in Celery workers L1 is a
    one-time warm that goes permanently stale (2026-07-03: signals priced
    all day off a pre-open snapshot where spot = previous close). If THIS
    process hasn't refreshed the key recently, prefer the Redis copy
    (60 s TTL) and only fall back to the stale L1 when Redis has nothing.
    """
    key = index.upper()
    data = _cache.get(key)
    local_age = time.time() - _last_refresh.get(key, 0)
    if data is not None and local_age <= 30:
        return data
    try:
        from django.core.cache import cache as _rc

        fresh = _rc.get(_REDIS_PREFIX + key)
        if fresh:
            with _lock:
                _cache[key] = fresh
            return fresh
    except Exception:
        pass
    return data


def _store(index: str, data: dict) -> None:
    """Write to L1 (in-process) AND L2 (Redis, 60 s TTL)."""
    key = index.upper()
    # Wrap all floats in _SF so repr/str use sprintf (avoiding _Py_dg_dtoa crash)
    safe = _safe_payload(data)
    with _lock:
        _old = _cache.get(key) or {}
        _cache[key] = safe

    # ── Browser tick fan-out ────────────────────────────────────────────
    # Every refresh pushes CHANGED prices to the Channels group
    # trade_<INDEX> so open pages update broker-app style (pushed, not
    # polled). The WS-feed tick funnel also publishes when per-strike
    # subscriptions are live; this covers the REST-refresh path that
    # actually feeds the chain today.
    try:
        from optionchain.upstox_ws import _publish_tick

        _diffs = 0
        _new_spot = float(safe.get("spot") or 0)
        if _new_spot and _new_spot != float(_old.get("spot") or 0):
            _publish_tick(key, spot=_new_spot)
            _diffs += 1
        _oldc = _old.get("chain") or {}
        for _k, _row in (safe.get("chain") or {}).items():
            _orow = _oldc.get(_k) or {}
            for _side in ("ce", "pe"):
                _v = _row.get(_side)
                if _v and _v != _orow.get(_side):
                    try:
                        _publish_tick(key, strike=int(float(_k)), side=_side, ltp=float(_v))
                        _diffs += 1
                    except (TypeError, ValueError):
                        pass
        try:
            from django.core.cache import cache as _dbgc
            import os as _os

            _dbgc.set(
                f"dbg:pub:{key}",
                {"diffs": _diffs, "pid": _os.getpid(), "ts": time.time()},
                300,
            )
        except Exception:
            pass
    except Exception as _pub_exc:
        logger.warning("tick publish block failed: %s", _pub_exc)
    try:
        from django.core.cache import cache as _rc

        _rc.set(_REDIS_PREFIX + key, safe, timeout=60)
        _rc.set(_REDIS_PREFIX + key + ":ts", time.time(), timeout=70)
    except Exception:
        pass
    # NOTE: json.dumps on this payload causes SIGSEGV when the C encoder calls
    # _Py_dg_dtoa internally (which is broken on this system for certain bit
    # patterns). FastAPI reads from Django cache (L2) instead.


def get_age(index: str) -> float:
    """Seconds since last successful refresh for index.
    Checks process-local _last_refresh first, then falls back to
    Redis-stamped timestamp so Celery workers see the same age as Daphne.
    """
    key = index.upper()
    from optionchain.quote_provenance import payload_age

    t = _last_refresh.get(key, 0)
    if t:
        age = payload_age(_cache.get(key), time.time() - t)
        return age if age is not None else 999.0
    try:
        from django.core.cache import cache as _rc

        ts = _rc.get(_REDIS_PREFIX + key + ":ts")
        if ts:
            payload = _rc.get(_REDIS_PREFIX + key) or _cache.get(key)
            age = payload_age(payload, time.time() - float(ts))
            return age if age is not None else 999.0
    except Exception:
        pass
    return 999.0


def cache_expiry_date(value) -> Optional[datetime.date]:
    """Convert the canonical cache expiry value to a ``datetime.date``.

    Tape-capture producers (``traps.cvd_engine`` / ``traps.oi_flow``) use this
    to persist the exact expiry the canonical cache provides. It reuses the
    existing upstox ``_normalise_expiry`` (%d-%b-%Y / %Y-%m-%d / %d-%m-%Y /
    %b-%d-%Y) so the conversion is identical to the producer that built the
    chain. Returns ``None`` when the cache does not supply a parseable expiry —
    capture then preserves NULL rather than deriving/fabricating an identity.
    """
    if not value:
        return None
    from optionchain.upstox import _normalise_expiry

    norm = _normalise_expiry(str(value))
    if not norm:
        return None
    try:
        return datetime.date.fromisoformat(norm)
    except ValueError:
        return None


def _signal_side(signal: dict | None) -> str:
    """Return CE/PE/WAIT from a signal-like dict."""
    if not signal:
        return "WAIT"
    direction = (signal.get("direction") or "WAIT").upper()
    if direction in ("CE", "PE"):
        return direction
    permission = (signal.get("trade_permission") or "").upper()
    if permission == "BUY_CE":
        return "CE"
    if permission == "BUY_PE":
        return "PE"
    return "WAIT"


def _refresh_signal_prices(
    signal: dict, side: str, atm: float, atm_ce: float, atm_pe: float
) -> dict:
    """
    Keep a held signal's direction stable while updating current executable levels.
    This prevents stale premiums when hysteresis blocks a noisy direction flip.
    """
    out = dict(signal)
    if side not in ("CE", "PE"):
        return out

    prem = round(float(atm_ce if side == "CE" else atm_pe) or 0, 2)
    if prem <= 0:
        return out

    out.update(
        {
            "direction": side,
            "trade_permission": f"BUY_{side}",
            "action_code": f"BUY_{side}",
            "strike": atm,
            "premium": prem,
            "breakeven": round(atm + prem if side == "CE" else atm - prem, 1),
        }
    )
    from optionchain.signal_engine_v2 import signal_levels

    out.update(signal_levels(prem))
    return out


def _stabilize_signal(
    index: str, signal: dict, atm: float, atm_ce: float, atm_pe: float
) -> dict:
    """
    Apply hysteresis to the 3-second signal refresh.

    Prices, chain, and premiums still update every refresh. A displayed trade
    direction only changes when the new side is clearly stronger or repeats
    for several consecutive refreshes.
    """
    key = index.upper()
    new_side = _signal_side(signal)
    prev = (_cache.get(key) or {}).get("signal")
    prev_side = _signal_side(prev)

    if not prev or prev_side == "WAIT" or new_side == prev_side:
        _signal_switch_state.pop(key, None)
        accepted = dict(signal)
        accepted["stable_direction"] = new_side
        accepted["signal_locked"] = False
        accepted["switch_confirmations"] = SIGNAL_SWITCH_CONFIRMATIONS
        return accepted

    new_conf = float(signal.get("confidence") or 0)
    prev_conf = float(prev.get("confidence") or 0)
    strong_flip = (
        new_side in ("CE", "PE")
        and new_conf >= SIGNAL_STRONG_FLIP_CONF
        and new_conf >= prev_conf + SIGNAL_STRONG_FLIP_DELTA
    )

    state = _signal_switch_state.get(key, {"candidate": None, "count": 0})
    if state.get("candidate") == new_side:
        state["count"] = int(state.get("count") or 0) + 1
    else:
        state = {"candidate": new_side, "count": 1}
    _signal_switch_state[key] = state

    if strong_flip or state["count"] >= SIGNAL_SWITCH_CONFIRMATIONS:
        _signal_switch_state.pop(key, None)
        accepted = dict(signal)
        accepted["stable_direction"] = new_side
        accepted["signal_locked"] = False
        accepted["switch_confirmations"] = state["count"]
        return accepted

    held = _refresh_signal_prices(prev, prev_side, atm, atm_ce, atm_pe)
    held["stable_direction"] = prev_side
    held["raw_direction"] = new_side
    held["raw_confidence"] = new_conf
    held["signal_locked"] = True
    held["switch_confirmations"] = state["count"]
    held["switch_required"] = SIGNAL_SWITCH_CONFIRMATIONS
    held["wait_reason"] = held.get("wait_reason") or "signal_stabilizing"
    return held


# ── Background refresh ────────────────────────────────────────────────────────
def _refresh_one(index: str, gen: Optional[int] = None) -> None:
    """Fetch one index: Upstox (primary) → Angel One → synthetic.

    ``gen`` is the feed generation this iteration belongs to.  A stale
    generation (one superseded by a watchdog restart) is refused up-front AND
    again immediately before any write, so a superseded thread that was stuck
    inside a fetch can never publish stale data after the new generation has
    taken over.
    """
    if gen is not None and gen != _feed_generation:
        return
    try:
        from optionchain.services import (
            _expiry_list,
            STEP_MAP,
            _fetch_live_spot_and_vix,
        )
        from optionchain import upstox as _ut

        step = STEP_MAP.get(index, 50)
        import datetime as _dt2

        _expiries = _expiry_list(index)
        expiry = _expiries[0]
        # On expiry day, AFTER market close, roll the cache to next week's
        # expiry — today's contracts are dead and near-zero premiums are
        # useless for the next session's preview. Must NOT roll during live
        # market hours: this cache is also read live by quick-execute fills
        # and the paper-trade monitor's exit LTP, keyed only by
        # (index, strike, option_type) with no expiry attached to the trade.
        # Rolling mid-session made a trade's entry price come from today's
        # real expiring contract and its exit check moments later come from
        # next week's (far higher time value) — a false TARGET hit at the
        # same strike. Confirmed 2026-07-14: NIFTY 24050 PE bought at ~26.70
        # showed a "TARGET" exit at ~185 sixteen seconds later.
        try:
            _exp_dt = _dt2.datetime.strptime(expiry, "%d-%b-%Y").date()
            if (
                (_exp_dt - _dt2.date.today()).days == 0
                and len(_expiries) > 1
                and _market_status() != "live"
            ):
                expiry = _expiries[1]
                logger.debug(
                    "Expiry day (post-close) — auto-advanced to %s for %s chain",
                    expiry, index,
                )
        except Exception:
            pass

        option_data = None
        quote_observed_at = None
        spot = 0.0
        pcr = 1.0
        max_pain = 0
        vix = 0.0
        from optionchain import vix as _vixmod

        _vix_upstox = _vixmod.NONE
        spot_change = 0.0
        spot_change_pct = 0.0
        day_open = day_high = day_low = None
        prev_close = None
        source = "synthetic"

        # Seed prev_close from the last-known payload instead of the network:
        # prev_close is constant within a session, so re-using the cached value
        # avoids a (potentially unbounded) yfinance call on every refresh where
        # Upstox quotes happen to fail. Only filled by the yfinance fallback
        # below when there is genuinely nothing cached AND quotes failed.
        try:
            prev_close = (_cache.get(index.upper()) or {}).get("prev_close")
        except Exception:
            prev_close = None

        # ── Broker chain, provider-manager order (primary → fallback) ────
        # The ProviderManager owns primary/secondary failover (infra config:
        # MARKET_DATA_PRIMARY/SECONDARY). Order is health-driven; a provider
        # only leaves the front slot after repeated consecutive failures, and
        # returns only after a cooldown + RECOVERING trial. This never touches
        # signal/execution logic.
        from optionchain import provider as _provider

        _pm = _provider.get_manager()
        for _pname in _pm.order():
            if option_data is not None:
                break
            if _pname == _provider.UPSTOX:
                # ── Upstox (fast, accurate, real OI + Greeks) ─────────────
                _ok = False
                if _ut.is_authenticated():
                    _chain = _ut.fetch_option_chain(index, expiry)
                    if _chain:
                        option_data, spot, pcr, max_pain = _chain
                        quote_observed_at = _dt2.datetime.now(_dt2.timezone.utc).isoformat()
                        source = "upstox"
                        _ok = True

                    # Market quotes: OHLCV + VIX (single call, replaces NSE scraping)
                    _mq = _ut.fetch_market_quotes(index)
                    if _mq:
                        spot = _mq.get("spot") or spot
                        _vix_upstox = _vixmod.reading(
                            _mq.get("vix"), "upstox", _mq.get("vix_observed_at")
                        )
                        spot_change = _mq.get("change", 0.0)
                        spot_change_pct = _mq.get("change_pct", 0.0)
                        day_open = _mq.get("open")
                        day_high = _mq.get("high")
                        day_low = _mq.get("low")
                        prev_close = _mq.get("prev_close")
                _pm.report_fetch(_provider.UPSTOX, _ok)
            elif _pname == _provider.ANGEL:
                # ── Angel One fallback for option chain ─────────────────────
                _ok = False
                try:
                    from optionchain.angelone import fetch_angelone_option_chain

                    _ao = fetch_angelone_option_chain(index, expiry)
                    if _ao:
                        _ao_data, spot2, _, pcr, max_pain, _, _ = _ao
                        option_data = _ao_data
                        quote_observed_at = _dt2.datetime.now(_dt2.timezone.utc).isoformat()
                        spot = spot or spot2
                        source = "angelone"
                        _ok = True
                except Exception:
                    pass
                _pm.report_fetch(_provider.ANGEL, _ok)

        # ── Fall back: synthetic chain ─────────────────────────────────────
        if option_data is None:
            try:
                from optionchain.services import _build_synthetic_chain

                _sc = _build_synthetic_chain(index, expiry)
                if _sc:
                    option_data, spot2, _, pcr, max_pain, _, _ = _sc
                    spot = spot or spot2
                    source = "synthetic"
            except Exception:
                pass

        if option_data is None:
            return

        # ── Spot fallback (NSE allIndices / yfinance if not got from Upstox) ──
        if not spot:
            try:
                spot2, _unused_vix = _fetch_live_spot_and_vix(index)
                spot = spot or spot2
            except Exception:
                pass

        # ── VIX with provenance (optionchain/vix.py) ─────────────────────────
        # Newest valid reading among: this refresh's Upstox quote, the NSE
        # fallback (only consulted when Upstox gave no current VIX), and the
        # previous payload's reading carried with its ORIGINAL time — so a
        # failed refresh ages it to "stale" instead of re-stamping it current.
        _vix_cands = [_vix_upstox]
        if _vix_upstox.status() != _vixmod.AVAILABLE:
            try:
                from optionchain.services import fetch_fallback_vix_reading

                _vix_cands.append(fetch_fallback_vix_reading())
            except Exception:
                pass
        _vix_cands.append(_vixmod.from_payload(_cache.get(index.upper())))
        _vix_reading = max(
            (c for c in _vix_cands if c.value is not None),
            key=lambda c: c.observed_at, default=_vixmod.NONE,
        )
        _vix_fields = _vixmod.payload_fields(_vix_reading)
        vix = _vix_fields["vix"]          # 0.0 unless available (existing "missing" convention)

        if not spot:
            return

        # ── prev_close + change fallback via yfinance (when Upstox not auth'd)
        if prev_close is None:
            try:
                import warnings as _w

                _w.filterwarnings("ignore")
                _yt = {
                    "NIFTY": "^NSEI",
                    "SENSEX": "^BSESN",
                    "BANKNIFTY": "^NSEBANK",
                }.get(index)
                if _yt:
                    # yfinance exposes no per-request timeout, so the lookup is
                    # hard-bounded with the platform's existing market-data
                    # staleness bar (MARKET_DATA_STALE_TICK_SECONDS). A lookup
                    # that takes longer than "stale" never gets to block the
                    # producer thread indefinitely.
                    from django.conf import settings as _s

                    _deadline = float(
                        getattr(_s, "MARKET_DATA_STALE_TICK_SECONDS", 30) or 30
                    )

                    def _prev_close():
                        import yfinance as _yf

                        return float(
                            _yf.Ticker(_yt).fast_info.previous_close or 0
                        ) or None

                    prev_close = _run_with_deadline(_prev_close, _deadline)
                    if prev_close:
                        spot_change = round(spot - prev_close, 2)
                        spot_change_pct = round(
                            (spot - prev_close) / prev_close * 100, 2
                        )
            except Exception:
                pass

        atm = round(spot / step) * step

        # ── Build chain_map ───────────────────────────────────────────────
        chain_map: dict = {}
        total_call_oi = 0
        total_put_oi = 0
        for row in option_data:
            k = int(float(row.get("strikePrice") or 0))
            if not k:
                continue
            chain_map[k] = {
                "expiry": row.get("expiry") or expiry,
                "call_instrument_key": row.get("call_instrument_key"),
                "put_instrument_key": row.get("put_instrument_key"),
                "ce": round(float(row.get("call_ltp") or 0), 2),
                "pe": round(float(row.get("put_ltp") or 0), 2),
                "ce_oi": int(row.get("call_oi") or 0),
                "pe_oi": int(row.get("put_oi") or 0),
                "ce_iv": round(float(row.get("call_iv") or 0), 1),
                "put_iv": round(float(row.get("put_iv") or 0), 1),
                "straddle": round(float(row.get("straddle") or 0), 2),
                "ce_delta": round(float(row.get("ce_delta") or 0), 3),
                "pe_delta": round(float(row.get("pe_delta") or 0), 3),
                "ce_theta": round(
                    float(row.get("theta") or row.get("ce_theta") or 0), 2
                ),
                "vega": round(float(row.get("vega") or 0), 2),
                # Upstox extras
                "call_vol": int(row.get("call_volume") or 0),
                "put_vol": int(row.get("put_volume") or 0),
                "call_bid": round(float(row.get("call_bid") or 0), 2),
                "call_ask": round(float(row.get("call_ask") or 0), 2),
                "put_bid": round(float(row.get("put_bid") or 0), 2),
                "put_ask": round(float(row.get("put_ask") or 0), 2),
            }
            total_call_oi += row.get("call_oi") or 0
            total_put_oi += row.get("put_oi") or 0

        # ATM premiums
        atm_row = chain_map.get(atm, {})
        atm_ce = atm_row.get("ce", 0)
        atm_pe = atm_row.get("pe", 0)

        # OI walls
        ce_wall = max(
            (chain_map[k] | {"strike": k} for k in chain_map if k > atm),
            key=lambda x: x.get("ce_oi", 0),
            default={},
        )
        pe_wall = max(
            (chain_map[k] | {"strike": k} for k in chain_map if k < atm),
            key=lambda x: x.get("pe_oi", 0),
            default={},
        )

        atm_iv = atm_row.get("ce_iv") or atm_row.get("put_iv") or vix
        now_ts = datetime.datetime.now().strftime("%H:%M:%S")

        # Compute signal with day range data for accurate closing pattern
        now_dt = datetime.datetime.now()
        entry = _compute_signal(
            spot,
            atm,
            pcr,
            vix,
            step,
            chain_map,
            max_pain=int(max_pain or 0),
            expiry=expiry,
            index=index,
            day_open=day_open,
            day_high=day_high,
            day_low=day_low,
            prev_close=prev_close,
            hour=now_dt.hour,
            minute=now_dt.minute,
        )
        entry = _stabilize_signal(index, entry, atm, atm_ce, atm_pe)

        # ── Log prediction snapshot (fire-and-forget, never blocks) ──────
        try:
            _dte = 7
            if expiry:
                try:
                    _ed = datetime.datetime.strptime(expiry, "%d-%b-%Y").date()
                    _dte = max((_ed - datetime.date.today()).days, 0)
                except Exception:
                    pass
            from optionchain.prediction_service import (
                log_prediction_snapshot,
                check_outcomes,
                update_signal_state,
            )

            prem = entry.get("premium", 0)
            dir_ = entry.get("direction", "WAIT")
            conf = entry.get("confidence", 0)
            scenario = entry.get("scenario", {})
            regime_transitions = entry.get("regime_transitions", [])
            log_prediction_snapshot(
                index=index,
                signal=dir_,
                bias=entry.get("direction_bias", "NEUTRAL"),
                confidence=conf,
                confidence_label=entry.get("confidence_label", "LOW"),
                bull_score=max(0, entry.get("direction_score", 0)),
                bear_score=max(0, -entry.get("direction_score", 0)),
                spot=spot,
                atm=atm,
                atm_ce=atm_ce,
                atm_pe=atm_pe,
                straddle=round(atm_ce + atm_pe, 2),
                vix=vix,
                pcr=pcr,
                max_pain=float(max_pain or 0),
                ce_wall=ce_wall.get("strike", 0),
                pe_wall=pe_wall.get("strike", 0),
                total_call_oi=total_call_oi,
                total_put_oi=total_put_oi,
                iv=atm_iv,
                dte=_dte,
                trend_strength=entry.get("trend_strength", 0),
                market_regime=entry.get("market_regime") or entry.get("regime", ""),
                trade_permission=entry.get("trade_permission", ""),
                wait_reason=entry.get("wait_reason", ""),
                closing_pattern=entry.get("closing_pattern", ""),
                scenario_bullish=scenario.get("bullish_prob", 0),
                scenario_bearish=scenario.get("bearish_prob", 0),
                scenario_sideways=scenario.get("sideways_prob", 0),
                regime_transitions=regime_transitions,
                entry_low=round(max(0, prem * 0.9), 2) if prem else 0,
                entry_high=round(prem * 1.1, 2) if prem else 0,
                sl=entry.get("sl", 0),
                t1=entry.get("t1", 0),
                t2=entry.get("t2", 0),
            )
            update_signal_state(
                index, f"BUY_{dir_}" if dir_ != "WAIT" else "WAIT", conf, spot
            )
            check_outcomes(spot_getter=lambda idx: _get_spot_from_cache(idx))
        except Exception:
            pass

        # ── Unified signal engine (alongside v2 for migration) ──
        unified_entry = None
        try:
            from marketdata.signal_engine import compute_signal as unified_compute
            from marketdata.narrative_engine import full_report as unified_report
            from marketdata.regime_learning import log_regime

            cs = ce_wall.get("strike", 0)
            ps = pe_wall.get("strike", 0)
            cwo = chain_map.get(cs, {}).get("ce_oi", 0) if cs else 0
            pwo = chain_map.get(ps, {}).get("pe_oi", 0) if ps else 0
            cwd = abs(spot - cs) if cs else 999
            pwd = abs(spot - ps) if ps else 999
            _udte = 7
            if expiry:
                try:
                    _ue = datetime.datetime.strptime(expiry, "%d-%b-%Y").date()
                    _udte = max((_ue - datetime.date.today()).days, 0)
                except Exception:
                    pass
            unified = unified_compute(
                spot=spot,
                vix=float(vix or 15),
                vix_available=bool(vix),
                pcr=float(pcr or 1),
                max_pain=int(max_pain or 0),
                ce_wall_oi=cwo,
                pe_wall_oi=pwo,
                ce_wall_dist=cwd,
                pe_wall_dist=pwd,
                change_pct=spot_change_pct,
                dte=_udte,
                atm=atm,
                step=step,
            )
            # Persist regime snapshot for historical learning
            try:
                log_regime(
                    index=index,
                    vix=float(vix or 15),
                    pcr=float(pcr or 1),
                    change_pct=spot_change_pct,
                    dte=_udte,
                )
            except Exception:
                pass
            unified_entry = {
                "direction": unified.direction,
                "trade_action": unified.trade_action,
                "confidence": unified.confidence,
                "confidence_score": unified.confidence_score,
                "quality_grade": unified.quality_grade,
                "quality_label": unified.quality_label,
                "market_regime": unified.market_regime,
                "stability": unified.stability,
                "entry_zone": list(unified.entry_zone) if unified.entry_zone else None,
                "stop_loss": unified.stop_loss,
                "targets": unified.targets,
                "rr_ratio": unified.rr_ratio,
                "ai_coach": unified.ai_coach,
                "blocked": unified.blocked,
                "blockers": unified.blockers,
                "reason": unified.reason,
            }
            try:
                unified_entry["narrative"] = unified_report(unified)
            except Exception:
                pass
        except Exception:
            pass

        # Recompute spot_change / change_pct from the still-valid spot and
        # prev_close locals rather than using the float objects computed
        # earlier (which may have been corrupted by subsequent C-extension
        # allocations in the chain_map / signal computation above).
        _s = round(spot, 2)
        _pc = round(prev_close, 2) if prev_close else None
        _chg = round(_s - _pc, 2) if _pc else 0.0
        _pct = round((_s - _pc) / _pc * 100, 4) if _pc else 0.0

        payload = {
            "ts": now_ts,
            "observed_at": quote_observed_at,
            "day_open": day_open,
            "day_high": day_high,
            "day_low": day_low,
            "status": _market_status(),
            "spot": _s,
            "change": _chg,
            "change_pct": _pct,
            "prev_close": _pc,
            "atm": atm,
            **_vix_fields,                 # vix, vix_status, vix_source, vix_observed_at, vix_age_s, vix_last
            "pcr": round(pcr, 2),
            "max_pain": int(max_pain),
            "expiry": expiry,
            "chain": chain_map,  # {strike: {ce, pe, ce_oi, pe_oi, ...}}
            "atm_ce": atm_ce,
            "atm_pe": atm_pe,
            "atm_iv": round(atm_iv, 1),
            "straddle": round(atm_ce + atm_pe, 2),
            "ce_wall": ce_wall.get("strike", 0),
            "pe_wall": pe_wall.get("strike", 0),
            "total_call_oi": total_call_oi,
            "total_put_oi": total_put_oi,
            "signal": entry,
            "signal_unified": unified_entry,
            "source": source,
            "data_source": source,  # explicit field for UI display
        }
        # A watchdog restart during the (long) fetch must not let a superseded
        # thread publish stale data on top of the new generation's output.
        if gen is not None and gen != _feed_generation:
            return

        _store(index, payload)  # writes L1 (in-process) + L2 (Redis)
        _last_refresh[index] = time.time()
        logger.debug("Cache refreshed %s @ ₹%s", index, spot)

        # ── Telegram triggers ──────────────────────────────────────────────────
        _check_telegram_triggers(index, round(atm_iv, 1), round(spot, 2))

    except Exception as e:
        logger.warning("Cache refresh error [%s]: %s", index, e, exc_info=False)


# ── Telegram notification triggers ────────────────────────────────────────────
_morning_sent: set = set()  # tracks {(date, index)} to avoid re-sending
_iv_spike_sent: dict = {}  # {index: float} last IV when spike was notified


def _check_telegram_triggers(index: str, atm_iv: float, spot: float):
    """Fire Telegram + SMS notifications for NIFTY and SENSEX only."""
    try:
        import os

        # Need at least one notification channel active
        has_tg = bool(os.environ.get("TELEGRAM_BOT_TOKEN"))
        has_sms = bool(os.environ.get("FAST2SMS_API_KEY"))
        if not has_tg and not has_sms:
            return

        now = datetime.datetime.now()
        if now.weekday() >= 5:  # weekend — no notifications
            return

        # Only NIFTY and SENSEX get notifications
        if index not in ("NIFTY", "SENSEX"):
            return

        from accounts.telegram_service import notify_morning_setup, notify_iv_spike

        # Morning setup: 9:15–9:25 AM, once per (date, index) pair
        morning_key = (now.date(), index)
        if (
            morning_key not in _morning_sent
            and now.hour == 9
            and 15 <= now.minute <= 25
        ):
            _morning_sent.add(morning_key)
            notify_morning_setup(index)

        # IV spike: once per session when IV crosses 22
        IV_THRESHOLD = 22.0
        prev_iv = _iv_spike_sent.get(index, 0)
        if atm_iv >= IV_THRESHOLD and prev_iv < IV_THRESHOLD:
            _iv_spike_sent[index] = atm_iv
            notify_iv_spike(index, atm_iv, spot)
        elif atm_iv < IV_THRESHOLD - 1:
            _iv_spike_sent[index] = 0

    except Exception:
        pass


def _compute_signal(
    spot,
    atm,
    pcr,
    vix,
    step,
    chain_map,
    max_pain=0,
    expiry=None,
    index="",
    day_open=None,
    day_high=None,
    day_low=None,
    prev_close=None,
    hour=12,
    minute=0,
) -> dict:
    """
    Unified signal computation — delegates to signal_engine_v2.

    v2 features:
      - Separated direction, trend strength, scenario, and execution permission
      - Separated direction_bias vs trade_permission
      - WAIT state variants
      - Closing pattern detection
      - Scenario probabilities
      - Regime detection
    Backward-compatible with v1 consumers.
    """
    # Extract walls from chain_map
    ce_wall_k = atm + step * 5
    pe_wall_k = atm - step * 5
    cw = pw = 0
    if chain_map:
        _cw = max(
            (k for k in chain_map if k > atm),
            key=lambda k: chain_map[k].get("ce_oi", 0),
            default=None,
        )
        _pw = max(
            (k for k in chain_map if k < atm),
            key=lambda k: chain_map[k].get("pe_oi", 0),
            default=None,
        )
        if _cw:
            ce_wall_k = cw = _cw
        if _pw:
            pe_wall_k = pw = _pw

    atm_row = chain_map.get(atm, {}) if chain_map else {}
    atm_ce = atm_row.get("ce", 0)
    atm_pe = atm_row.get("pe", 0)
    iv = atm_row.get("ce_iv") or atm_row.get("put_iv") or float(vix or 15)

    from optionchain.signal_engine_v2 import compute_signal_v2

    result = compute_signal_v2(
        spot=spot,
        atm=atm,
        pcr=float(pcr or 0),
        vix=float(vix or 15),
        vix_available=bool(vix),  # 0.0 = stale/unavailable → no VIX vote
        step=step,
        chain_map=chain_map or {},
        max_pain=max_pain or 0,
        expiry=expiry or "",
        index=index,
        atm_ce=atm_ce,
        atm_pe=atm_pe,
        ce_wall=ce_wall_k,
        pe_wall=pe_wall_k,
        total_call_oi=0,
        total_put_oi=0,
        atm_iv=iv,
        day_open=day_open,
        day_high=day_high,
        day_low=day_low,
        prev_close=prev_close,
        hour=hour,
        minute=minute,
    )
    return result


# Seconds without ANY index refresh after which the round-robin feed is
# considered stalled.  A full round (3 indices) can take up to ~85 s when
# Upstox is rate-limited, so a higher bar avoids false restarts.
FEED_STALL_THRESHOLD = 120.0

# For the first few generations, use a tighter stall threshold so a
# wedged first fetch (the 09:56 class of failure) is detected and
# restarted quickly.  After 2 successful restarts we relax to the
# standard threshold.
INITIAL_STALL_THRESHOLD = 45.0
INITIAL_STALL_GENERATIONS = 2

# Watchdog poll cadence (unchanged from the original hardcoded sleep).
WATCHDOG_POLL_SECONDS = 30.0

# The producer must not be restarted faster than one full stall window —
# reusing FEED_STALL_THRESHOLD as the cooldown means a restarted generation
# always gets a full chance to produce before the next attempt.
RESTART_COOLDOWN_SECONDS = FEED_STALL_THRESHOLD

# Machine-readable producer health, published under the EXISTING optchain:
# Redis namespace (optchain:health) reusing the platform's default cache —
# no new namespace. TTL oversized vs the L2 ts stamps (70 s) so an external
# observer can distinguish "loop running but nothing fresh" (state present)
# from "producer completely stalled" (heartbeat expired).
HEALTH_KEY = _REDIS_PREFIX + "health"
HEALTH_TTL = 90


def _health_state(payload: dict) -> str:
    """Map a health snapshot to one of HEALTHY/STALE/STALLED/RECOVERING/FAILED.

      FAILED    — feed never started, or the round-robin loop thread is dead.
      HEALTHY   — at least one index refreshed within the current stall threshold.
      STALLED   — loop thread alive but has NOT iterated within the stall
                  window AND no index is fresh: a genuine freeze inside
                  ``_refresh_one`` (the exact 09:56 class of failure).
      STALE     — loop alive AND iterating, but no usable payload stored
                  recently (providers returning nothing on a warm-up loop).

    RECOVERING is emitted only by the watchdog immediately after a restart and
    overrides the computed state.  An external observer maps *expiry* of
    optchain:health (no heartbeat for HEALTH_TTL = 90 s) to STALLED/FAILED —
    a process-wide wedge cannot write its own heartbeat.
    """
    if not _feed_started:
        return "FAILED"
    if _feed_thread is None or not _feed_thread.is_alive():
        return "FAILED"
    threshold = _current_stall_threshold()
    if payload.get("data_fresh"):
        return "HEALTHY"
    if payload.get("progress_fresh"):
        return "STALE"
    return "STALLED" if payload.get("last_refresh") else "FAILED"


def _health_payload() -> dict:
    """Snapshot of producer state, written verbatim to optchain:health."""
    now = time.time()
    now_mono = time.monotonic()
    last_refresh = dict(_last_refresh)
    ages = {
        k: round(now - float(t), 1) for k, t in last_refresh.items() if t
    }
    last_progress = _last_progress_mono
    threshold = _current_stall_threshold()
    payload = {
        "key": HEALTH_KEY,
        "gen": _feed_generation,
        "pid": os.getpid(),
        "started": bool(_feed_started),
        "thread_alive": bool(_feed_thread and _feed_thread.is_alive()),
        "thread_id": (_feed_thread.ident if _feed_thread else None),
        "last_refresh": last_refresh,  # index → epoch (wall clock, IST-naive)
        "age_max": max(ages.values()) if ages else None,
        "progress_ago": round(now_mono - last_progress, 1) if last_progress else None,
        "data_fresh": any(
            now - float(t) <= threshold
            for t in last_refresh.values() if t
        ),
        "progress_fresh": bool(
            last_progress and now_mono - last_progress <= threshold
        ),
        "restart_count": _restart_count,
        "last_restart_ts": _last_restart_ts or None,
        "ts": now,
        "threshold": threshold,
    }
    payload["state"] = _health_state(payload)
    return payload


def _publish_health(state: Optional[str] = None):
    """Write the producer health heartbeat to Redis (fire-and-forget).

    Called on every loop iteration and on watchdog transitions so the key
    exists as long as the loop runs.  Never raises; a blocking/idle loop
    stops writing it and the key expires after HEALTH_TTL, which is itself
    the external STALLED signal.
    """
    try:
        from django.core.cache import cache as _rc

        p = _health_payload()
        if state:
            p["state"] = state
        _rc.set(HEALTH_KEY, p, timeout=HEALTH_TTL)
        return p
    except Exception:
        return None


def producer_health() -> dict:
    """Read ``optchain:health`` and normalise it for ANY consumer (out-of-process).

    This is the external-observability contract: a thread-level freeze is
    detected in-process by the watchdog, but a *process-wide* wedge (the
    09:56 failure class) is invisible in-process — its only observable
    symptom is the Redis heartbeat key going silent.  Status mapping:

      status        condition
      ──────        ─────────
      HEALTHY       heartbeat present, state HEALTHY
      STALE         heartbeat present, state STALE (loop alive, no fresh data)
      STALLED       heartbeat present, state STALLED (loop in-place frozen)
      RECOVERING    heartbeat present, state RECOVERING (post-restart warm-up)
      FAILED        heartbeat present but expired beyond HEALTH_TTL,
                    *or* key absent entirely (never started / wedged process)

    Uses only the existing key and its existing TTL — no new threshold.
    """
    try:
        from django.core.cache import cache as _rc

        payload = _rc.get(HEALTH_KEY)
    except Exception:
        payload = None
    if not payload:
        return {"status": "FAILED", "state": None, "reason": "no_heartbeat"}
    try:
        ts = float(payload.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    age = round(time.time() - ts, 1) if ts else None
    state = payload.get("state") or "FAILED"
    if ts and age is not None and age > HEALTH_TTL:
        return {
            "status": "FAILED",
            "state": state,
            "reason": "heartbeat_expired",
            "age": age,
        }
    return {"status": state, "state": state, "age": age, "payload": payload}


def _run_with_deadline(fn, seconds: float, on_timeout=None):
    """Run *fn* in a short-lived daemon thread; abandon it after *seconds*.

    Used ONLY for calls that expose no usable request-level timeout (e.g.
    yfinance ``fast_info``) so that no call inside the producer thread can
    block the round-robin loop indefinitely.  An abandoned thread is left to
    finish on its own (Python cannot kill it); it cannot publish because the
    generation guard above refuses superseded writers, and such hangs are
    themselves surfaced by the watchdog.
    """
    box: dict = {}

    def _target():
        try:
            box["v"] = fn()
        except BaseException as _e:  # noqa: BLE001 — must capture everything
            box["e"] = _e

    _t = threading.Thread(target=_target, name="bounded-call", daemon=True)
    _t.start()
    _t.join(seconds)
    if _t.is_alive():
        logger.warning("Bounded producer call exceeded %.1fs — abandoned", seconds)
        return on_timeout
    if "e" in box:
        raise box["e"]
    return box.get("v")


def _current_stall_threshold() -> float:
    """Return the effective stall threshold based on generation count."""
    if _feed_generation <= INITIAL_STALL_GENERATIONS:
        return INITIAL_STALL_THRESHOLD
    return FEED_STALL_THRESHOLD


def _feed_alive() -> bool:
    """True if the loop has iterated (monotonic) OR stored data recently.

    Loop-progress liveness is monotonic-clock based so a wall-clock step cannot
    cause a false "data stale → kill the loop" decision.
    """
    threshold = _current_stall_threshold()
    if _last_progress_mono and (time.monotonic() - _last_progress_mono) <= threshold:
        return True
    now = time.time()
    for _t in list(_last_refresh.values()):
        if now - _t <= threshold:
            return True
    return False


def _refresh_loop(gen: int) -> None:
    """Background daemon: refreshes each index in round-robin.

    ``gen`` is the feed generation.  If the watchdog restarts the feed, the
    superseded old loop is handed a newer generation and exits at its next
    iteration so we never pile up duplicate round-robin threads.
    """
    global _feed_generation, _last_progress_mono
    indices = ["NIFTY", "SENSEX", "BANKNIFTY"]
    i = 0
    _rate_limit_backoff = 0  # extra sleep when 429 hits
    # Stagger startup so all 3 don't hit simultaneously
    time.sleep(2)
    # Per-refresh deadline: a single index fetch must not block the round-robin
    # indefinitely.  Upstox timeouts (8s + 2 retries) + fallbacks fit well within
    # 30s.  If exceeded, we abandon that index for this round and continue.
    _REFRESH_DEADLINE = 30.0

    while True:
        try:
            if gen != _feed_generation:
                logger.info(
                    "Cache feed loop gen %d superseded by gen %d — exiting",
                    gen, _feed_generation,
                )
                _publish_health()
                return  # superseded by a watchdog restart
            idx = indices[i % len(indices)]
            # Monotonic liveness watermark: written BEFORE the fetch so a loop
            # stuck inside `_refresh_one` stops advancing it, and the watchdog
            # escalates.  Written only by the loop thread (never the watchdog).
            _last_progress_mono = time.monotonic()
            # Hard-bound the refresh so one wedged index cannot stall the loop.
            _run_with_deadline(
                lambda: _refresh_one(idx, gen),
                _REFRESH_DEADLINE,
                on_timeout=lambda: logger.warning(
                    "Refresh timed out after %.1fs for %s — skipping this round",
                    _REFRESH_DEADLINE, idx,
                ),
            )
            i += 1
            _rate_limit_backoff = max(0, _rate_limit_backoff - 5)  # cool down
            # Heartbeat after every iteration — the key expires if a later
            # iteration blocks, which is the external STALLED signal.
            _publish_health()
            # After each full round, sleep REFRESH_INTERVAL
            if i % len(indices) == 0:
                time.sleep(REFRESH_INTERVAL + _rate_limit_backoff)
            else:
                time.sleep(3)  # gap between indices (avoid burst)
        except Exception as _e:
            if gen != _feed_generation:
                logger.info(
                    "Cache feed loop gen %d superseded by gen %d after error — exiting",
                    gen, _feed_generation,
                )
                _publish_health()
                return
            _emsg = str(_e)
            if "429" in _emsg or "rate" in _emsg.lower():
                _rate_limit_backoff = min(60, _rate_limit_backoff + 15)
                logger.warning("Rate limit 429 — backing off %ds", _rate_limit_backoff)
                time.sleep(_rate_limit_backoff)
            else:
                logger.error(
                    "Cache refresh loop error [%s]: %s", idx, _e, exc_info=True
                )
                time.sleep(5)
            _publish_health()


def _feed_watchdog():
    """Restart the round-robin feed if it stops refreshing for too long.

    A blocking network/library call inside ``_refresh_one`` would otherwise
    freeze the only producer of the option-chain cache — leaving the war-room,
    option chain, and autotrade stuck on STALE_CACHE until Daphne is manually
    restarted.  Python cannot kill a stuck daemon thread, so we abandon it and
    start a fresh one under a new generation; the old generation exits at its
    next loop iteration (and is refused as a writer by the generation guard in
    ``_refresh_one``).

    Detection uses BOTH data freshness AND loop-thread liveness: a loop thread
    that died (e.g. an error escaped the loop) is restarted even while the last
    data is still inside the stall window.  Recovery is audited (restart
    counter, cooldown, STALLED escalation) and every transition is published
    to ``optchain:health`` so external observers see exactly what happened.
    """
    while True:
        time.sleep(WATCHDOG_POLL_SECONDS)
        try:
            _watchdog_tick()
        except Exception as _e:
            logger.warning("Cache feed watchdog error: %s", _e)


def _dump_thread_stacks(label: str) -> str:
    """Snapshot all live thread stacks (bounded) for freeze diagnosis.

    The fatal 09:56 freeze silenced the producer's own logs, so the next
    occurrence must capture the exact blocking frame — this is the single
    best observability hook for converting INFERRED → VERIFIED root cause.
    Stacks are captured (not just logged) so a test can assert the dump.
    """
    _frs = sys._current_frames()
    _names = {t.ident: t.name for t in threading.enumerate()}
    _lines = []
    for _ident, _frame in sorted(_frs.items()):
        _name = _names.get(_ident, "?")
        _stack = "".join(traceback.format_stack(_frame))
        _lines.append(f"--- {_name} (tid={_ident}) ---\n{_stack}")
    _txt = "\n".join(_lines)
    if len(_txt) > 8000:
        _txt = _txt[:8000] + "\n…(dump truncated)"
    logger.warning("%s — thread stacks:\n%s", label, _txt)
    return _txt


def _watchdog_tick() -> Optional[dict]:
    """Single watchdog detection-and-response pass (testable, no sleeps).

    Returns a decision dict for observability/tests:
      {"action": "ok" | "restart" | "escalate" | "not_started", ...}
    """
    global _feed_generation, _feed_thread, _restart_count, _last_restart_ts, _last_escalation_ts, _last_progress_mono
    if not _feed_started:
        return {"action": "not_started"}
    now = time.time()
    now_mono = time.monotonic()
    threshold = _current_stall_threshold()
    with _lock:
        if not _feed_started:
            return {"action": "not_started"}
        thread_alive = bool(_feed_thread and _feed_thread.is_alive())
        ages = {k: round(now - float(t), 1) for k, t in _last_refresh.items() if t}
        fresh = any(now - float(t) <= threshold for t in _last_refresh.values() if t)
        progress_fresh = bool(
            _last_progress_mono
            and now_mono - _last_progress_mono <= threshold
        )
        # No restart while the loop is alive AND either delivering data or at
        # least iterating.  A loop that iterates but can't store anything yet
        # is STALE (warm-up / providers returning nothing) — restarting it
        # would merely cause a restart storm, which is the opposite of recovery.
        if thread_alive and (fresh or progress_fresh):
            return {
                "action": "ok",
                "ages": ages,
                "progress_fresh": progress_fresh,
                "data_fresh": fresh,
                "threshold": threshold,
            }

        reason = "loop-thread-dead" if not thread_alive else "data-stale"
        seen = dict(ages)
        since_restart = now - _last_restart_ts if _last_restart_ts else None

        # Already restarted within the cooldown window and STILL not producing
        # → escalate to STALLED (throttled to once per window).  The health
        # heartbeat itself also expires on an external observer if the loop is
        # fully blocked.
        if since_restart is not None and since_restart < RESTART_COOLDOWN_SECONDS:
            if now - _last_escalation_ts >= RESTART_COOLDOWN_SECONDS:
                _last_escalation_ts = now
                _publish_health("STALLED")
                logger.error(
                    "Cache feed STALLED (reason=%s, gen=%d, ages=%s, "
                    "restart %ds ago) — self-heal did not restore production",
                    reason, _feed_generation, seen, int(since_restart),
                )
                _dump_thread_stacks("STALLED")
            return {"action": "escalate", "reason": reason, "ages": seen,
                    "gen": _feed_generation, "threshold": threshold}

        _restart_count += 1
        _last_restart_ts = now
        _feed_generation += 1
        _gen = _feed_generation
        # A brand-new generation owns the progress watermark from its first
        # iteration; clear the old (possibly wedged) loop's watermark so
        # progress_ago reads None during RECOVERING until the new loop ticks.
        _last_progress_mono = 0.0
        _t = threading.Thread(
            target=_refresh_loop,
            args=(_gen,),
            name=f"ao-cache-feed-gen{_gen}",
            daemon=True,
        )
        _feed_thread = _t
        _t.start()
        _publish_health("RECOVERING")
        logger.warning(
            "Cache feed stalled (reason=%s, ages=%s) — restarted as gen %d "
            "(restart_count=%d)",
            reason, seen, _gen, _restart_count,
        )
        _dump_thread_stacks("restart")
        return {"action": "restart", "gen": _gen, "reason": reason, "ages": seen,
                "restart_count": _restart_count}


def start_background_feed():
    """Start the background refresh + watchdog threads. Safe to call multiple times."""
    global _feed_started, _feed_generation, _feed_thread
    with _lock:
        if _feed_started:
            return
        _feed_started = True
        _feed_generation += 1

    t = threading.Thread(
        target=_refresh_loop,
        args=(_feed_generation,),
        name=f"ao-cache-feed-gen{_feed_generation}",
        daemon=True,
    )
    with _lock:
        _feed_thread = t
    t.start()
    w = threading.Thread(
        target=_feed_watchdog, name="ao-cache-feed-watchdog", daemon=True
    )
    w.start()
    _publish_health("RECOVERING")
    logger.info("Angel One real-time cache feed started.")
