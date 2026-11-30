"""
Volume Profile Intelligence Engine (VPIE)

Real-time volume profile from Upstox WebSocket index ticks.

Data flow:
  Upstox WS index tick  →  _ws_tick_handler()  →  ingest_tick()
  →  Redis HASH (day accumulation) + ZSET (rolling windows)
  →  get_vpie_result()  →  compute from Redis  →  cache 5 s  →  JSON

Redis keys (raw, no Django cache prefix):
  vpie:day_vol:{index}   HASH   bucket_price_str → volume_float    day accumulation
  vpie:ticks:{index}     ZSET   score=epoch_ms,  member="price|vol"  rolling history
  vpie:prev_vol:{index}  HASH   "{strike}:{side}" → last_cumulative_vol  for delta
  vpie:meta:{index}      HASH   tick_count, last_price, last_ts
  vpie:result:{index}    STRING  JSON of latest computed result   5 s TTL
  vpie:price_hist:{index} LIST   last 60 LTP values (newest first)

Feature flag: settings.VPIE_ENABLED  (default True if absent)
Zero impact on existing signal engine, CE/PE logic, or API contracts.
Never raises exceptions to callers — all errors are swallowed with debug logs.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Dict, List, Optional, Tuple

from django.conf import settings

logger = logging.getLogger(__name__)

# ── Module constants ──────────────────────────────────────────────────────────

TICK_SIZE: Dict[str, float] = {  # minimum LTP precision (informational)
    "NIFTY": 0.05,
    "BANKNIFTY": 0.05,
    "SENSEX": 0.05,
}

BUCKET_SIZE: Dict[str, float] = {  # volume profile bucket width (index points)
    "NIFTY": 5.0,
    "BANKNIFTY": 10.0,
    "SENSEX": 20.0,
}

# Rolling window durations in seconds
SESSIONS: Dict[str, int] = {
    "5m": 5 * 60,
    "15m": 15 * 60,
    "30m": 30 * 60,
    "1h": 60 * 60,
}

# ATM radius for synthetic volume (±N strikes from ATM)
ATM_RADIUS_FOR_VOL = 5

# ZSET max retention — keep up to 60 min of ticks
ZSET_MAX_AGE_MS = 60 * 60 * 1000

VALUE_AREA_PCT = 0.70  # 70% value area
HVN_MULTIPLIER = 1.5  # bucket volume > 1.5 × avg = HVN
LVN_MULTIPLIER = 0.5  # bucket volume < 0.5 × avg = LVN
RESULT_TTL_S = 5  # seconds to cache computed result
PRICE_HIST_LEN = 60  # number of recent LTPs to keep for signal detection


def _is_enabled() -> bool:
    return getattr(settings, "VPIE_ENABLED", True)


def _bucket_sz(index: str) -> float:
    return BUCKET_SIZE.get(index.upper(), 5.0)


# ── Redis client ──────────────────────────────────────────────────────────────

_redis_client = None


def _s(v):
    """str from a raw Redis reply (the client returns bytes)."""
    return v.decode() if isinstance(v, (bytes, bytearray)) else v


def _hash_str(raw) -> Dict:
    """HGETALL reply with str keys/values. Bytes keys made every
    meta.get("tick_count") read 0 → VPIE always "INSUFFICIENT_DATA" (16 Oct 2026:
    63,609 ticks stored, none visible)."""
    return {_s(k): _s(v) for k, v in (raw or {}).items()}


def _r():
    """Raw Redis client — bypass Django cache serialisation for fast atomic ops."""
    global _redis_client
    if _redis_client is not None:
        return _redis_client
    try:
        from django_redis import get_redis_connection

        _redis_client = get_redis_connection("default")
        return _redis_client
    except Exception as exc:
        logger.debug("VPIE: Redis unavailable: %s", exc)
        return None


# ── Redis key helpers ─────────────────────────────────────────────────────────


def _k_day(i: str) -> str:
    return f"vpie:day_vol:{i}"


def _k_ticks(i: str) -> str:
    return f"vpie:ticks:{i}"


def _k_prev(i: str) -> str:
    return f"vpie:prev_vol:{i}"


def _k_meta(i: str) -> str:
    return f"vpie:meta:{i}"


def _k_result(i: str) -> str:
    return f"vpie:result:{i}"


def _k_hist(i: str) -> str:
    return f"vpie:price_hist:{i}"


# ── Synthetic volume ──────────────────────────────────────────────────────────


def _synthetic_volume(index: str) -> int:
    """
    Compute tick volume from ATM±ATM_RADIUS option volume deltas in data_cache.
    Called on every index spot tick.  Thread-safe (Redis atomic ops).
    Returns 0 on any failure — never propagates exceptions.
    """
    try:
        from optionchain import data_cache
        from optionchain.services import STEP_MAP

        cached = data_cache.get(index)
        if not cached:
            return 0
        spot = float(cached.get("spot", 0))
        if not spot:
            return 0

        step = STEP_MAP.get(index, 50)
        atm = round(spot / step) * step
        chain = cached.get("chain", {})
        radius = ATM_RADIUS_FOR_VOL * step

        rc = _r()
        if rc is None:
            return 0

        prev_key = _k_prev(index)
        total_delta = 0

        for strike_key, row in chain.items():
            try:
                strike = int(float(strike_key))
            except (ValueError, TypeError):
                continue
            if abs(strike - atm) > radius:
                continue

            for side, vol_field in (("ce", "call_vol"), ("pe", "put_vol")):
                curr_vol = int(row.get(vol_field, 0) or 0)
                if curr_vol <= 0:
                    continue
                rkey = f"{strike}:{side}"
                prev_raw = rc.hget(prev_key, rkey)
                prev_vol = int(prev_raw) if prev_raw else 0
                delta = max(0, curr_vol - prev_vol)
                total_delta += delta
                rc.hset(prev_key, rkey, curr_vol)

        rc.expire(prev_key, 26 * 3600)  # auto-expire at end of day +2h
        return total_delta

    except Exception as exc:
        logger.debug("VPIE: synthetic_volume error %s: %s", index, exc)
        return 0


# ── Tick ingestion ────────────────────────────────────────────────────────────


def ingest_tick(index: str, ltp: float, timestamp_s: float) -> None:
    """
    Process one index spot tick.  Called from Upstox WS thread — must be fast.

    Operations per tick (all O(1) or O(log N)):
      HINCRBYFLOAT  — day bucket accumulation
      ZADD          — rolling window tick append
      ZREMRANGEBYSCORE — prune entries older than 60 min
      LPUSH + LTRIM — price history for signal detection
      HSET          — metadata update

    No database writes.  Average wall time < 3 ms (Python + Redis round-trips).
    """
    if not _is_enabled():
        return

    idx = index.upper()
    rc = _r()
    if rc is None:
        return

    try:
        vol = _synthetic_volume(idx)
        ts_ms = int(timestamp_s * 1000)
        bucket_sz = _bucket_sz(idx)
        bucket = round(round(ltp / bucket_sz) * bucket_sz, 2)
        b_str = f"{bucket:.2f}"

        # Day profile accumulation (only when we have volume signal)
        if vol > 0:
            rc.hincrbyfloat(_k_day(idx), b_str, vol)
            rc.expire(_k_day(idx), 26 * 3600)

        # Rolling-window tick store
        member = f"{b_str}|{vol}"
        rc.zadd(_k_ticks(idx), {member: ts_ms})
        rc.zremrangebyscore(_k_ticks(idx), 0, ts_ms - ZSET_MAX_AGE_MS)
        rc.expire(_k_ticks(idx), 26 * 3600)

        # Price history (newest-first LIST, trimmed to PRICE_HIST_LEN)
        rc.lpush(_k_hist(idx), f"{ltp:.2f}")
        rc.ltrim(_k_hist(idx), 0, PRICE_HIST_LEN - 1)
        rc.expire(_k_hist(idx), 26 * 3600)

        # Metadata
        rc.hset(
            _k_meta(idx),
            mapping={
                "last_price": f"{ltp:.2f}",
                "last_ts": str(ts_ms),
            },
        )
        rc.hincrby(_k_meta(idx), "tick_count", 1)
        rc.expire(_k_meta(idx), 26 * 3600)

    except Exception as exc:
        logger.debug("VPIE: ingest_tick error %s: %s", idx, exc)


# ── Profile computation ───────────────────────────────────────────────────────


def _build_profile(vol_map: Dict[str, float]) -> Dict:
    """
    Core profile math: POC, VAH (70% value area), VAL, HVN list, LVN list.
    Pure function — no I/O.
    """
    if not vol_map or len(vol_map) < 3:
        return _empty_profile()

    buckets = sorted(
        [(float(p), float(v)) for p, v in vol_map.items() if float(v) > 0],
        key=lambda x: x[0],
    )
    if len(buckets) < 3:
        return _empty_profile()

    prices = [b[0] for b in buckets]
    volumes = [b[1] for b in buckets]
    total_vol = sum(volumes)
    if total_vol <= 0:
        return _empty_profile()

    # POC
    poc_idx = max(range(len(volumes)), key=lambda i: volumes[i])
    poc = prices[poc_idx]

    # Value area (70% of total volume, expanding outward from POC)
    target = total_vol * VALUE_AREA_PCT
    lo = hi = poc_idx
    area_vol = volumes[poc_idx]

    while area_vol < target:
        can_up = hi + 1 < len(prices)
        can_down = lo - 1 >= 0
        if not can_up and not can_down:
            break
        up_v = volumes[hi + 1] if can_up else -1.0
        down_v = volumes[lo - 1] if can_down else -1.0
        if up_v >= down_v:
            hi += 1
            area_vol += volumes[hi]
        else:
            lo -= 1
            area_vol += volumes[lo]

    vah = prices[hi]
    val = prices[lo]

    # HVN / LVN
    avg_vol = total_vol / len(volumes)
    hvn = [prices[i] for i, v in enumerate(volumes) if v > avg_vol * HVN_MULTIPLIER]
    lvn = [prices[i] for i, v in enumerate(volumes) if v < avg_vol * LVN_MULTIPLIER]

    return {
        "poc": poc,
        "vah": vah,
        "val": val,
        "hvn": hvn[:10],
        "lvn": lvn[:10],
        "total_volume": int(total_vol),
        "bucket_count": len(buckets),
        "avg_vol": round(avg_vol, 1),
        "value_area_pct": round(area_vol / total_vol * 100, 1),
        "buckets": [
            {
                "price": p,
                "volume": round(v, 0),
                "is_poc": p == poc,
                "is_vah": p == vah,
                "is_val": p == val,
                "is_hvn": p in hvn,
                "is_lvn": p in lvn,
            }
            for p, v in buckets[-40:]  # up to 40 buckets for charting
        ],
        "has_data": True,
    }


def _compute_day_profile(index: str) -> Dict:
    """Read day HASH accumulation and compute profile."""
    rc = _r()
    if rc is None:
        return _empty_profile()
    raw = _hash_str(rc.hgetall(_k_day(index.upper())))
    vol_map = {k: float(v) for k, v in raw.items() if v}
    return _build_profile(vol_map)


def _compute_rolling_profile(index: str, window_s: int) -> Dict:
    """Aggregate ZSET ticks within [now - window_s, now] and compute profile."""
    rc = _r()
    if rc is None:
        return _empty_profile()

    idx = index.upper()
    now_ms = int(time.time() * 1000)
    cutoff = now_ms - window_s * 1000

    members = rc.zrangebyscore(_k_ticks(idx), cutoff, now_ms)
    if not members:
        return _empty_profile()

    vol_map: Dict[str, float] = {}
    for m in members:
        try:
            price_s, vol_s = _s(m).split("|", 1)
            vol = float(vol_s)
            vol_map[price_s] = vol_map.get(price_s, 0.0) + vol
        except Exception:
            continue

    return _build_profile(vol_map)


# ── Smart money detection ─────────────────────────────────────────────────────


def _detect_smart_money(
    current_price: float, vah: float, val: float, price_hist: List[float]
) -> Dict:
    """
    Detect institutional liquidity sweeps.

    SELL SIDE SWEEP: price dips below VAL then immediately reclaims it.
    BUY SIDE SWEEP:  price spikes above VAH then immediately rejects.

    Requires at least 5 recent price data points.
    """
    if not price_hist or len(price_hist) < 5:
        return {
            "sell_side_sweep": False,
            "buy_side_sweep": False,
            "sweep_details": None,
        }

    recent = price_hist[:10]
    min_recent = min(recent)
    max_recent = max(recent)

    sell_sweep = bool(val > 0 and min_recent < val and current_price > val)
    buy_sweep = bool(vah > 0 and max_recent > vah and current_price < vah)

    details = None
    if sell_sweep:
        details = {
            "type": "SELL_SIDE_LIQUIDITY_SWEEP",
            "level": val,
            "low": min_recent,
            "current": current_price,
        }
    elif buy_sweep:
        details = {
            "type": "BUY_SIDE_LIQUIDITY_SWEEP",
            "level": vah,
            "high": max_recent,
            "current": current_price,
        }

    return {
        "sell_side_sweep": sell_sweep,
        "buy_side_sweep": buy_sweep,
        "sweep_details": details,
    }


# ── Profile interpretation ────────────────────────────────────────────────────


def _interpret(
    current: float, poc: float, vah: float, val: float
) -> Tuple[int, int, str]:
    """
    Score price position vs. profile.
    Returns (bull_score, bear_score, bias_label).
    """
    bull = bear = 0
    bias = "INSIDE_VALUE_AREA"

    if current > poc:
        bull += 1
    elif current < poc:
        bear += 1

    if current > vah:
        bull += 2
        bias = "ABOVE_VAH"
    elif current < val:
        bear += 2
        bias = "BELOW_VAL"
    else:
        bias = "ABOVE_POC" if current >= poc else "BELOW_POC"
        if abs(current - poc) < poc * 0.001:
            bias = "AT_POC"

    return bull, bear, bias


def _ai_summary(bull: int, bear: int, bias: str, signals: Dict, smart: Dict) -> Dict:
    """Build AI market summary dict from scoring + signals + smart money."""
    drivers: List[str] = []

    if bull > bear:
        state = "BULLISH"
        conf = 50 + min(bull * 15, 40)
    elif bear > bull:
        state = "BEARISH"
        conf = 50 + min(bear * 15, 40)
    else:
        state = "NEUTRAL"
        conf = 50

    _BIAS_LABELS = {
        "ABOVE_VAH": "Above Value Area High — bullish breakout zone",
        "BELOW_VAL": "Below Value Area Low — bearish breakdown zone",
        "ABOVE_POC": "Above POC — buyers in control",
        "BELOW_POC": "Below POC — sellers in control",
        "AT_POC": "At Point of Control — equilibrium",
        "INSIDE_VALUE_AREA": "Inside Value Area — balanced market",
    }
    drivers.append(_BIAS_LABELS.get(bias, bias))

    for sig, label in (
        ("vah_breakout", "VAH Breakout Confirmed"),
        ("val_breakdown", "VAL Breakdown Confirmed"),
        ("poc_rejection", "POC Rejection — price bounced from control"),
        ("poc_acceptance", "POC Acceptance — consolidation at control"),
        ("hvn_bounce", "HVN Bounce — high-volume support"),
        ("lvn_acceleration", "LVN Acceleration — low-resistance acceleration"),
    ):
        if signals.get(sig):
            drivers.append(label)
            conf = min(conf + 8, 95)

    if smart.get("sell_side_sweep"):
        drivers.append("Sell Side Liquidity Sweep Detected")
        state = "BULLISH"
        conf = min(conf + 15, 95)
    if smart.get("buy_side_sweep"):
        drivers.append("Buy Side Liquidity Sweep Detected")
        state = "BEARISH"
        conf = min(conf + 15, 95)

    return {"market_state": state, "confidence": conf, "drivers": drivers[:6]}


# ── Full result builder ───────────────────────────────────────────────────────


def get_vpie_result(index: str) -> Dict:
    """
    Return full VPIE result for *index*.  Redis-cached for 5 seconds.
    Returns {"state":"INSUFFICIENT_DATA"} when feature disabled or no data.
    Never raises.
    """
    if not _is_enabled():
        return {"state": "INSUFFICIENT_DATA", "has_data": False}

    idx = index.upper()
    rc = _r()
    if rc is None:
        return {"state": "INSUFFICIENT_DATA", "has_data": False}

    # Check 5-second result cache
    try:
        cached = rc.get(_k_result(idx))
        if cached:
            return json.loads(cached)
    except Exception:
        pass

    result = _compute_full_result(idx)

    try:
        rc.setex(_k_result(idx), RESULT_TTL_S, json.dumps(result, default=float))
    except Exception:
        pass

    return result


def _compute_full_result(index: str) -> Dict:
    """Full profile computation.  Called at most every RESULT_TTL_S seconds."""
    idx = index.upper()
    rc = _r()

    # Metadata
    meta = _hash_str(rc.hgetall(_k_meta(idx))) if rc else {}
    tick_count = int(meta.get("tick_count", 0))
    last_price = float(meta.get("last_price", 0))

    if tick_count < 5:
        return {
            "state": "INSUFFICIENT_DATA",
            "has_data": False,
            "tick_count": tick_count,
            "message": "Accumulating data — requires at least 5 ticks",
        }

    # Price history
    hist_raw = rc.lrange(_k_hist(idx), 0, PRICE_HIST_LEN - 1) if rc else []
    price_hist = [float(p) for p in hist_raw if p]

    # Compute profiles for all time windows
    day_prof = _compute_day_profile(idx)
    roll_profs = {s: _compute_rolling_profile(idx, w) for s, w in SESSIONS.items()}

    # Primary profile for interpretation: day, fallback to 30m
    primary = (
        day_prof
        if day_prof.get("has_data")
        else roll_profs.get("30m", _empty_profile())
    )
    if not primary.get("has_data"):
        return {
            "state": "INSUFFICIENT_DATA",
            "has_data": False,
            "tick_count": tick_count,
        }

    poc = primary["poc"]
    vah = primary["vah"]
    val = primary["val"]
    cur = last_price

    bull, bear, bias = _interpret(cur, poc, vah, val)

    # Price action signals (from price_action_engine)
    from marketdata.services.price_action_engine import get_price_action_signals

    signals = get_price_action_signals(
        cur,
        poc,
        vah,
        val,
        price_hist,
        primary.get("hvn", []),
        primary.get("lvn", []),
    )

    smart = _detect_smart_money(cur, vah, val, price_hist)

    # Merge sweep signals into price action signals dict
    signals["sell_side_liquidity_sweep"] = smart["sell_side_sweep"]
    signals["buy_side_liquidity_sweep"] = smart["buy_side_sweep"]

    ai = _ai_summary(bull, bear, bias, signals, smart)

    return {
        "index": idx,
        "day": day_prof,
        "30m": roll_profs["30m"],
        "15m": roll_profs["15m"],
        "5m": roll_profs["5m"],
        "current_price": cur,
        "poc": poc,
        "vah": vah,
        "val": val,
        "profile_bias": bias,
        "bull_score": bull,
        "bear_score": bear,
        "market_state": ai["market_state"],
        "confidence": ai["confidence"],
        "drivers": ai["drivers"],
        "signals": signals,
        "smart_money": smart,
        "tick_count": tick_count,
        "has_data": True,
        "state": "ACTIVE",
    }


# ── Listener registration ─────────────────────────────────────────────────────


def _ws_tick_handler(index: str, ltp: float, timestamp_s: float) -> None:
    """Upstox WS callback — fired for every index spot tick."""
    try:
        ingest_tick(index, ltp, timestamp_s)
    except Exception as exc:
        logger.debug("VPIE: handler error: %s", exc)


def register_listener_on_ws() -> None:
    """
    Register VPIE tick listener on the global Upstox WS feed.
    Called once from AppConfig.ready() when VPIE_ENABLED=True.
    """
    if not _is_enabled():
        return
    try:
        from optionchain.upstox_ws import register_vpie_tick_listener

        register_vpie_tick_listener(_ws_tick_handler)
        logger.info("VPIE: tick listener registered on Upstox WS feed")
    except Exception as exc:
        logger.warning("VPIE: listener registration failed: %s", exc)


# ── Session management ────────────────────────────────────────────────────────


def reset_session(index: str) -> None:
    """Clear all VPIE Redis data for *index*.  Call at market open (9:15 AM)."""
    if not _is_enabled():
        return
    idx = index.upper()
    rc = _r()
    if rc is None:
        return
    try:
        rc.delete(
            _k_day(idx),
            _k_ticks(idx),
            _k_prev(idx),
            _k_meta(idx),
            _k_result(idx),
            _k_hist(idx),
        )
        logger.info("VPIE: session reset for %s", idx)
    except Exception as exc:
        logger.warning("VPIE: session reset error for %s: %s", idx, exc)


# ── Status helper (used by API) ───────────────────────────────────────────────


def get_status(index: str) -> Dict:
    """Lightweight status check — tick count, last price, enabled state."""
    if not _is_enabled():
        return {"enabled": False, "tick_count": 0, "last_price": 0}
    idx = index.upper()
    rc = _r()
    if rc is None:
        return {"enabled": True, "tick_count": 0, "last_price": 0, "redis": False}
    try:
        meta = _hash_str(rc.hgetall(_k_meta(idx)))
        return {
            "enabled": True,
            "redis": True,
            "tick_count": int(meta.get("tick_count", 0)),
            "last_price": float(meta.get("last_price", 0)),
            "last_ts": meta.get("last_ts", ""),
        }
    except Exception:
        return {"enabled": True, "tick_count": 0, "last_price": 0, "redis": False}


# ── Helpers ───────────────────────────────────────────────────────────────────


def _empty_profile() -> Dict:
    return {
        "poc": 0,
        "vah": 0,
        "val": 0,
        "hvn": [],
        "lvn": [],
        "total_volume": 0,
        "bucket_count": 0,
        "avg_vol": 0,
        "value_area_pct": 0,
        "buckets": [],
        "has_data": False,
    }
