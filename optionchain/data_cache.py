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
from typing import Optional

logger = logging.getLogger(__name__)

# ── NSE 2025/2026 Trading Holidays ───────────────────────────────────────────
# Weekday holidays only (weekends are already non-trading by default).
# Source: NSE official circular for 2026 + NSE calendar for 2025.
_NSE_HOLIDAYS: frozenset = frozenset(
    {
        # 2025 holidays
        datetime.date(2025, 2, 26),  # Mahashivratri
        datetime.date(2025, 3, 14),  # Holi
        datetime.date(2025, 3, 31),  # Id-Ul-Fitr (Ramadan Eid)
        datetime.date(2025, 4, 10),  # Shri Ram Navami
        datetime.date(2025, 4, 14),  # Dr. Baba Saheb Ambedkar Jayanti
        datetime.date(2025, 4, 18),  # Good Friday
        datetime.date(2025, 5, 1),  # Maharashtra Day
        datetime.date(2025, 8, 15),  # Independence Day
        datetime.date(2025, 8, 27),  # Ganesh Chaturthi
        datetime.date(2025, 10, 2),  # Gandhi Jayanti
        datetime.date(2025, 10, 2),  # Gandhi Jayanti / Dussehra
        datetime.date(2025, 10, 24),  # Diwali Laxmi Pujan (Muhurat trading)
        datetime.date(2025, 10, 25),  # Diwali Balipratipada
        datetime.date(2025, 11, 5),  # Prakash Gurpurb / Guru Nanak Jayanti
        datetime.date(2025, 12, 25),  # Christmas
        # 2026 holidays (NSE official)
        datetime.date(2026, 1, 15),  # Maharashtra Municipal Election
        datetime.date(2026, 1, 26),  # Republic Day
        datetime.date(2026, 3, 3),  # Holi
        datetime.date(2026, 3, 26),  # Ram Navami
        datetime.date(2026, 3, 31),  # Mahavir Jayanti
        datetime.date(2026, 4, 3),  # Good Friday
        datetime.date(2026, 4, 14),  # Ambedkar Jayanti
        datetime.date(2026, 5, 1),  # Maharashtra Day
        datetime.date(2026, 5, 28),  # Bakri Id
        datetime.date(2026, 6, 26),  # Muharram
        datetime.date(2026, 9, 14),  # Ganesh Chaturthi
        datetime.date(2026, 10, 2),  # Gandhi Jayanti
        datetime.date(2026, 10, 20),  # Dussehra
        datetime.date(2026, 11, 8),  # Diwali Laxmi Pujan (Muhurat trading)
        datetime.date(2026, 11, 10),  # Diwali Balipratipada
        datetime.date(2026, 11, 24),  # Guru Nanak Jayanti
        datetime.date(2026, 12, 25),  # Christmas
    }
)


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
    t = _last_refresh.get(key, 0)
    if t:
        return time.time() - t
    try:
        from django.core.cache import cache as _rc

        ts = _rc.get(_REDIS_PREFIX + key + ":ts")
        if ts:
            return time.time() - float(ts)
    except Exception:
        pass
    return 999.0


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
            "sl": round(prem * 0.80, 2),  # 20% SL → R:R 2.0
            "t1": round(prem * 1.40, 2),  # +40%
            "t2": round(prem * 1.80, 2),  # +80%
            "breakeven": round(atm + prem if side == "CE" else atm - prem, 1),
        }
    )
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
def _refresh_one(index: str) -> None:
    """Fetch one index: Upstox (primary) → Angel One → synthetic."""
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
        spot = 0.0
        pcr = 1.0
        max_pain = 0
        vix = 0.0
        spot_change = 0.0
        spot_change_pct = 0.0
        day_open = day_high = day_low = prev_close = None
        source = "synthetic"

        # ── 1. Try Upstox (fast, accurate, real OI + Greeks) ─────────────
        if _ut.is_authenticated():
            _chain = _ut.fetch_option_chain(index, expiry)
            if _chain:
                option_data, spot, pcr, max_pain = _chain
                source = "upstox"

            # Market quotes: OHLCV + VIX (single call, replaces NSE scraping)
            _mq = _ut.fetch_market_quotes(index)
            if _mq:
                spot = _mq.get("spot") or spot
                vix = _mq.get("vix", 0.0)
                spot_change = _mq.get("change", 0.0)
                spot_change_pct = _mq.get("change_pct", 0.0)
                day_open = _mq.get("open")
                day_high = _mq.get("high")
                day_low = _mq.get("low")
                prev_close = _mq.get("prev_close")

        # ── 2. Fall back: Angel One for option chain ──────────────────────
        if option_data is None:
            try:
                from optionchain.angelone import fetch_angelone_option_chain

                _ao = fetch_angelone_option_chain(index, expiry)
                if _ao:
                    _ao_data, spot2, _, pcr, max_pain, _, _ = _ao
                    option_data = _ao_data
                    spot = spot or spot2
                    source = "angelone"
            except Exception:
                pass

        # ── 3. Fall back: synthetic chain ─────────────────────────────────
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

        # ── Spot + VIX fallback (NSE allIndices if not got from Upstox) ──
        if not spot or not vix:
            try:
                spot2, vix2 = _fetch_live_spot_and_vix(index)
                spot = spot or spot2
                vix = vix or vix2
            except Exception:
                pass

        if not spot:
            return

        # ── prev_close + change fallback via yfinance (when Upstox not auth'd)
        if prev_close is None:
            try:
                import yfinance as _yf, warnings as _w

                _w.filterwarnings("ignore")
                _yt = {
                    "NIFTY": "^NSEI",
                    "SENSEX": "^BSESN",
                    "BANKNIFTY": "^NSEBANK",
                }.get(index)
                if _yt:
                    _info = _yf.Ticker(_yt).fast_info
                    prev_close = float(_info.previous_close or 0) or None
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
            "status": _market_status(),
            "spot": _s,
            "change": _chg,
            "change_pct": _pct,
            "prev_close": _pc,
            "atm": atm,
            "vix": round(vix, 1),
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


def _refresh_loop():
    """Background daemon: refreshes each index in round-robin."""
    indices = ["NIFTY", "SENSEX", "BANKNIFTY"]
    i = 0
    _rate_limit_backoff = 0  # extra sleep when 429 hits
    # Stagger startup so all 3 don't hit simultaneously
    time.sleep(2)
    while True:
        try:
            idx = indices[i % len(indices)]
            _refresh_one(idx)
            i += 1
            _rate_limit_backoff = max(0, _rate_limit_backoff - 5)  # cool down
            # After each full round, sleep REFRESH_INTERVAL
            if i % len(indices) == 0:
                time.sleep(REFRESH_INTERVAL + _rate_limit_backoff)
            else:
                time.sleep(3)  # gap between indices (avoid burst)
        except Exception as _e:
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


def start_background_feed():
    """Start the background refresh thread. Safe to call multiple times."""
    global _feed_started
    with _lock:
        if _feed_started:
            return
        _feed_started = True

    t = threading.Thread(target=_refresh_loop, name="ao-cache-feed", daemon=True)
    t.start()
    logger.info("Angel One real-time cache feed started.")
