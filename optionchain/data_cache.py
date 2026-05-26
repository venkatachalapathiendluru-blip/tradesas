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

logger = logging.getLogger(__name__)

# ── NSE 2025/2026 Trading Holidays ───────────────────────────────────────────
# Weekday holidays only (weekends are already non-trading by default).
# Source: NSE official circular for 2026 + NSE calendar for 2025.
_NSE_HOLIDAYS: frozenset = frozenset({
    # 2025 holidays
    datetime.date(2025, 2, 26),   # Mahashivratri
    datetime.date(2025, 3, 14),   # Holi
    datetime.date(2025, 3, 31),   # Id-Ul-Fitr (Ramadan Eid)
    datetime.date(2025, 4, 10),   # Shri Ram Navami
    datetime.date(2025, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
    datetime.date(2025, 4, 18),   # Good Friday
    datetime.date(2025, 5,  1),   # Maharashtra Day
    datetime.date(2025, 8, 15),   # Independence Day
    datetime.date(2025, 8, 27),   # Ganesh Chaturthi
    datetime.date(2025, 10,  2),  # Gandhi Jayanti
    datetime.date(2025, 10,  2),  # Gandhi Jayanti / Dussehra
    datetime.date(2025, 10, 24),  # Diwali Laxmi Pujan (Muhurat trading)
    datetime.date(2025, 10, 25),  # Diwali Balipratipada
    datetime.date(2025, 11,  5),  # Prakash Gurpurb / Guru Nanak Jayanti
    datetime.date(2025, 12, 25),  # Christmas
    # 2026 holidays (NSE official)
    datetime.date(2026,  1, 15),  # Maharashtra Municipal Election
    datetime.date(2026,  1, 26),  # Republic Day
    datetime.date(2026,  3,  3),  # Holi
    datetime.date(2026,  3, 26),  # Ram Navami
    datetime.date(2026,  3, 31),  # Mahavir Jayanti
    datetime.date(2026,  4,  3),  # Good Friday
    datetime.date(2026,  4, 14),  # Ambedkar Jayanti
    datetime.date(2026,  5,  1),  # Maharashtra Day
    datetime.date(2026,  5, 28),  # Bakri Id
    datetime.date(2026,  6, 26),  # Muharram
    datetime.date(2026,  9, 14),  # Ganesh Chaturthi
    datetime.date(2026, 10,  2),  # Gandhi Jayanti
    datetime.date(2026, 10, 20),  # Dussehra
    datetime.date(2026, 11,  8),  # Diwali Laxmi Pujan (Muhurat trading)
    datetime.date(2026, 11, 10),  # Diwali Balipratipada
    datetime.date(2026, 11, 24),  # Guru Nanak Jayanti
    datetime.date(2026, 12, 25),  # Christmas
})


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
    return d   # fallback (should never be reached for realistic calendars)

REFRESH_INTERVAL = 3   # seconds between Angel One fetches

# ── Market hours helper ───────────────────────────────────────────────────────
_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

def _market_status() -> str:
    """Return 'live' during NSE market hours (9:15–15:30 IST, Mon–Fri, non-holiday), else 'closed'."""
    now = datetime.datetime.now(_IST)
    if _is_trading_holiday(now.date()):
        return "closed"
    t = now.time()
    if datetime.time(9, 15) <= t <= datetime.time(15, 30):
        return "live"
    return "closed"

# ── Shared state (GIL makes dict reads atomic in CPython) ─────────────────────
_cache: dict = {
    "NIFTY":     None,
    "BANKNIFTY": None,
    "SENSEX":    None,
}
_last_refresh: dict = {}    # index → epoch float
_feed_started = False
_lock = threading.Lock()


_REDIS_PREFIX = "optchain:"   # Redis keys: optchain:NIFTY, optchain:BANKNIFTY, …


def get(index: str) -> dict | None:
    """
    L1 (in-process dict) → L2 (Redis) two-level cache read.
    L1 is always current during market hours (refresh thread writes every 3 s).
    L2 warms L1 on cold start / after a server restart.
    """
    key = index.upper()
    data = _cache.get(key)
    if data is None:
        # Try Redis L2 — warm L1 so next call is instant
        try:
            from django.core.cache import cache as _rc
            data = _rc.get(_REDIS_PREFIX + key)
            if data:
                _cache[key] = data
        except Exception:
            pass
    return data


def _store(index: str, data: dict) -> None:
    """Write to L1 (in-process) AND L2 (Redis, 60 s TTL)."""
    key = index.upper()
    with _lock:
        _cache[key] = data
    try:
        from django.core.cache import cache as _rc
        _rc.set(_REDIS_PREFIX + key, data, timeout=60)
    except Exception:
        pass
    # Write plain JSON for FastAPI + publish to WebSocket subscribers
    try:
        import json as _j, redis as _rraw
        _r = _rraw.Redis(host='localhost', port=6379, db=2)
        payload_json = _j.dumps(data, default=str)
        _r.set(f"raw:{key}", payload_json, ex=65)
        # Phase 3: push to any connected WS clients (ta:stream:{INDEX})
        _r.publish(f"ta:stream:{key}", payload_json)
    except Exception:
        pass


def get_age(index: str) -> float:
    """Seconds since last successful refresh for index."""
    t = _last_refresh.get(index.upper(), 0)
    return time.time() - t if t else 999.0


# ── Background refresh ────────────────────────────────────────────────────────
def _refresh_one(index: str) -> None:
    """Fetch one index from Angel One and update cache."""
    try:
        from optionchain.services import (
            fetch_option_chain, _fetch_live_spot_and_vix,
            _expiry_list, STEP_MAP,
        )
        from optionchain.angelone import fetch_angelone_option_chain

        step = STEP_MAP.get(index, 50)
        expiry = _expiry_list(index)[0]

        # Try Angel One first; fall back to services.fetch_option_chain
        result = fetch_angelone_option_chain(index, expiry)
        if not result:
            result = fetch_option_chain(index, expiry)
        if not result:
            return

        option_data, spot, all_expiries, pcr, max_pain, _, note = result
        spot2, vix = _fetch_live_spot_and_vix(index)
        spot = spot or spot2

        atm = round(spot / step) * step if spot else 0

        # Build strike → {ce_ltp, pe_ltp, ce_oi, pe_oi, call_iv, put_iv} lookup
        chain_map: dict = {}
        total_call_oi = 0
        total_put_oi  = 0
        for row in option_data:
            k = int(row["strikePrice"])
            chain_map[k] = {
                "ce":     round(float(row.get("call_ltp") or 0), 2),
                "pe":     round(float(row.get("put_ltp")  or 0), 2),
                "ce_oi":  int(row.get("call_oi") or 0),
                "pe_oi":  int(row.get("put_oi")  or 0),
                "ce_iv":  round(float(row.get("call_iv") or 0), 1),
                "put_iv": round(float(row.get("put_iv")  or 0), 1),
                "straddle": round(float(row.get("straddle") or 0), 2),
                "ce_delta": round(float(row.get("ce_delta") or 0), 3),
                "pe_delta": round(float(row.get("pe_delta") or 0), 3),
                "ce_theta": round(float(row.get("ce_theta") or 0), 2),
                "vega":     round(float(row.get("vega") or 0), 2),
            }
            total_call_oi += row.get("call_oi") or 0
            total_put_oi  += row.get("put_oi")  or 0

        # ATM premiums for quick access
        atm_row = chain_map.get(atm, {})
        atm_ce  = atm_row.get("ce", 0)
        atm_pe  = atm_row.get("pe", 0)

        # OI walls (biggest CE OI above ATM = resistance; biggest PE OI below ATM = support)
        ce_wall = max(
            (chain_map[k] | {"strike": k} for k in chain_map if k > atm),
            key=lambda x: x.get("ce_oi", 0), default={}
        )
        pe_wall = max(
            (chain_map[k] | {"strike": k} for k in chain_map if k < atm),
            key=lambda x: x.get("pe_oi", 0), default={}
        )

        # ATM IV (use CE IV as primary)
        atm_iv = atm_row.get("ce_iv") or atm_row.get("put_iv") or vix

        entry = _compute_signal(spot, atm, pcr, vix, step, chain_map,
                               max_pain=int(max_pain or 0), expiry=expiry)

        now_ts = datetime.datetime.now().strftime("%H:%M:%S")

        # Try to get day's change from NSE allIndices (best-effort, non-blocking)
        spot_change = 0.0
        spot_change_pct = 0.0
        try:
            import requests as _req
            _NSE_HDR = {"User-Agent": "Mozilla/5.0", "Accept": "application/json",
                        "Referer": "https://www.nseindia.com/"}
            _rows = _req.get("https://www.nseindia.com/api/allIndices",
                             headers=_NSE_HDR, timeout=3).json().get("data", [])
            _name = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}.get(index.upper())
            for _r in _rows:
                if _r.get("index") == _name:
                    spot_change = round(float(_r.get("variation") or _r.get("change") or 0), 2)
                    spot_change_pct = round(float(_r.get("percentChange") or 0), 2)
                    break
        except Exception:
            pass

        payload = {
            "ts":       now_ts,
            "status":   _market_status(),
            "spot":     round(spot, 2),
            "change":   spot_change,
            "change_pct": spot_change_pct,
            "atm":      atm,
            "vix":      round(vix, 1),
            "pcr":      round(pcr, 2),
            "max_pain": int(max_pain),
            "expiry":   expiry,
            "chain":    chain_map,     # {strike: {ce, pe, ce_oi, pe_oi, ...}}
            "atm_ce":   atm_ce,
            "atm_pe":   atm_pe,
            "atm_iv":   round(atm_iv, 1),
            "straddle": round(atm_ce + atm_pe, 2),
            "ce_wall":  ce_wall.get("strike", 0),
            "pe_wall":  pe_wall.get("strike", 0),
            "total_call_oi": total_call_oi,
            "total_put_oi":  total_put_oi,
            "signal":   entry,
            "source":   note,
        }
        _store(index, payload)          # writes L1 (in-process) + L2 (Redis)
        _last_refresh[index] = time.time()
        logger.debug("Cache refreshed %s @ ₹%s", index, spot)

        # ── Telegram triggers ──────────────────────────────────────────────────
        _check_telegram_triggers(index, round(atm_iv, 1), round(spot, 2))

    except Exception as e:
        logger.warning("Cache refresh error [%s]: %s", index, e, exc_info=False)


# ── Telegram notification triggers ────────────────────────────────────────────
_morning_sent: set = set()          # tracks {(date, index)} to avoid re-sending
_iv_spike_sent: dict = {}           # {index: float} last IV when spike was notified

def _check_telegram_triggers(index: str, atm_iv: float, spot: float):
    """Fire Telegram + SMS notifications for NIFTY and SENSEX only."""
    try:
        import os
        # Need at least one notification channel active
        has_tg  = bool(os.environ.get("TELEGRAM_BOT_TOKEN"))
        has_sms = bool(os.environ.get("FAST2SMS_API_KEY"))
        if not has_tg and not has_sms:
            return

        now = datetime.datetime.now()
        if now.weekday() >= 5:   # weekend — no notifications
            return

        # Only NIFTY and SENSEX get notifications
        if index not in ("NIFTY", "SENSEX"):
            return

        from accounts.telegram_service import notify_morning_setup, notify_iv_spike

        # Morning setup: 9:15–9:25 AM, once per (date, index) pair
        morning_key = (now.date(), index)
        if (morning_key not in _morning_sent
                and now.hour == 9 and 15 <= now.minute <= 25):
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


def _compute_signal(spot, atm, pcr, vix, step, chain_map, max_pain=0, expiry=None) -> dict:
    """
    Unified signal computation — uses same 5-signal weighted scoring as the
    trade_decision view (VIX + PCR + max pain + OI walls + DTE).
    All 4 pages read from this cache → same direction everywhere.
    """
    import datetime as _dt

    sigs = []   # {"bias": "BULLISH"/"BEARISH"/"NEUTRAL", "weight": int}

    # ── Signal 1: VIX level ──────────────────────────────────────────
    vix_eff = float(vix or 15.0)
    if vix_eff > 22:
        sigs.append({"bias": "BEARISH", "weight": 2})
    elif vix_eff > 18:
        sigs.append({"bias": "NEUTRAL", "weight": 1})
    elif vix_eff < 13:
        sigs.append({"bias": "BULLISH", "weight": 2})
    elif vix_eff < 16:
        sigs.append({"bias": "BULLISH", "weight": 1})
    else:
        sigs.append({"bias": "NEUTRAL", "weight": 1})

    # ── Signal 2: PCR ────────────────────────────────────────────────
    pcr_f = float(pcr or 0)
    if pcr_f >= 1.3:
        sigs.append({"bias": "BULLISH", "weight": 2})
    elif pcr_f >= 1.0:
        sigs.append({"bias": "BULLISH", "weight": 1})
    elif 0 < pcr_f <= 0.7:
        sigs.append({"bias": "BEARISH", "weight": 2})
    elif 0 < pcr_f <= 0.9:
        sigs.append({"bias": "BEARISH", "weight": 1})
    elif pcr_f > 0:
        sigs.append({"bias": "NEUTRAL", "weight": 1})

    # ── Signal 3: Max pain gravity ───────────────────────────────────
    mp = float(max_pain or 0)
    if mp and spot:
        gap_pct = (spot - mp) / spot * 100
        if gap_pct > 1.5:
            sigs.append({"bias": "BEARISH", "weight": 1})
        elif gap_pct < -1.5:
            sigs.append({"bias": "BULLISH", "weight": 1})
        else:
            sigs.append({"bias": "NEUTRAL", "weight": 1})

    # ── Signal 4: OI walls (CE wall vs PE wall distance) ────────────
    ce_wall_k = atm + step * 5
    pe_wall_k = atm - step * 5
    if chain_map:
        cw = max((k for k in chain_map if k > atm),
                 key=lambda k: chain_map[k].get("ce_oi", 0), default=None)
        pw = max((k for k in chain_map if k < atm),
                 key=lambda k: chain_map[k].get("pe_oi", 0), default=None)
        if cw: ce_wall_k = cw
        if pw: pe_wall_k = pw
        if cw and pw and spot:
            ce_dist = cw - spot
            pe_dist = spot - pw
            if ce_dist > 0 and pe_dist > 0:
                if ce_dist < pe_dist * 0.7:
                    sigs.append({"bias": "BEARISH", "weight": 1})
                elif pe_dist < ce_dist * 0.7:
                    sigs.append({"bias": "BULLISH", "weight": 1})
                else:
                    sigs.append({"bias": "NEUTRAL", "weight": 1})

    # ── Signal 5: DTE ────────────────────────────────────────────────
    dte = 7   # safe default
    if expiry:
        try:
            expiry_date = _dt.datetime.strptime(expiry, "%d-%b-%Y").date()
            # Shift expiry to previous trading day if it falls on a holiday
            expiry_date = _prev_trading_day(expiry_date)
            dte = max((expiry_date - _dt.date.today()).days, 0)
        except Exception:
            pass
    if dte <= 1:
        sigs.append({"bias": "BEARISH", "weight": 1})
    elif dte <= 3:
        sigs.append({"bias": "NEUTRAL", "weight": 1})
    else:
        sigs.append({"bias": "BULLISH", "weight": 1})

    # ── Weighted score aggregation (same formula as _compute_trade_decision) ──
    bull_score = sum(s["weight"] for s in sigs if s["bias"] == "BULLISH")
    bear_score = sum(s["weight"] for s in sigs if s["bias"] == "BEARISH")
    score_diff = bull_score - bear_score

    if score_diff >= 3:
        direction_bias = "BULLISH"; conf_pct = min(90, 55 + score_diff * 5)
    elif score_diff >= 1:
        direction_bias = "BULLISH"; conf_pct = min(70, 50 + score_diff * 4)
    elif score_diff <= -3:
        direction_bias = "BEARISH"; conf_pct = min(90, 55 + abs(score_diff) * 5)
    elif score_diff <= -1:
        direction_bias = "BEARISH"; conf_pct = min(70, 50 + abs(score_diff) * 4)
    else:
        direction_bias = "NEUTRAL"; conf_pct = 50

    if abs(score_diff) >= 4:
        confidence_label = "HIGH"
    elif abs(score_diff) >= 2:
        confidence_label = "MEDIUM"
    else:
        confidence_label = "LOW"

    # ── Map to option side ───────────────────────────────────────────
    direction = "CE" if direction_bias == "BULLISH" else ("PE" if direction_bias == "BEARISH" else "WAIT")
    bias = direction_bias
    bias_color = "green" if bias == "BULLISH" else ("red" if bias == "BEARISH" else "yellow")

    # ── ATM premiums ─────────────────────────────────────────────────
    atm_row = chain_map.get(atm, {})
    atm_ce = atm_row.get("ce", 0)
    atm_pe = atm_row.get("pe", 0)
    straddle = atm_ce + atm_pe
    iv = atm_row.get("ce_iv") or atm_row.get("put_iv") or vix_eff
    if iv > 20:
        iv_state, iv_color = "HIGH — sell premium", "red"
    elif iv < 12:
        iv_state, iv_color = "LOW — buy premium", "green"
    else:
        iv_state, iv_color = "NORMAL", "yellow"

    prem = atm_ce if direction == "CE" else atm_pe

    return {
        "bias":             bias,
        "bias_color":       bias_color,
        "direction":        direction,           # CE / PE / WAIT
        "direction_bias":   direction_bias,      # BULLISH / BEARISH / NEUTRAL
        "strike":           atm,
        "premium":          round(prem, 2),
        "straddle":         round(straddle, 2),
        "confidence":       conf_pct,            # 0-100 int
        "confidence_label": confidence_label,    # HIGH / MEDIUM / LOW
        "bull_score":       bull_score,
        "bear_score":       bear_score,
        "iv":               round(iv, 1),
        "iv_state":         iv_state,
        "iv_color":         iv_color,
        "sl":               round(prem * 0.60, 2) if prem else 0,
        "t1":               round(prem * 1.50, 2) if prem else 0,
        "t2":               round(prem * 2.00, 2) if prem else 0,
        "breakeven":        round(atm + prem if direction == "CE" else atm - prem, 1) if prem else atm,
        "ce_wall":          ce_wall_k,
        "pe_wall":          pe_wall_k,
    }


def _refresh_loop():
    """Background daemon: refreshes each index in round-robin."""
    indices = ["NIFTY", "BANKNIFTY", "SENSEX"]
    i = 0
    # Stagger startup so all 3 don't hit simultaneously
    time.sleep(0.5)
    while True:
        try:
            idx = indices[i % len(indices)]
            _refresh_one(idx)
            i += 1
            # After each full round, sleep REFRESH_INTERVAL
            if i % len(indices) == 0:
                time.sleep(REFRESH_INTERVAL)
            else:
                time.sleep(0.4)   # small gap between indices
        except Exception:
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
