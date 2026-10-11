"""
Angel One SmartAPI — live option chain data for NIFTY.
Data pipeline:
  1. Download instruments master → build strike→token map (cached 6h)
  2. getMarketData(FULL) for each strike → real LTP + OI + bid/ask
  3. optionGreek → real IV + Greeks
  4. Merge into standard option_data format
"""

import json
import logging
import os
import threading
import re
import time
import datetime
import requests
from typing import Any, Optional, Dict, List, Tuple

logger = logging.getLogger(__name__)

# SmartApi previously caused a segfault (libstdc++ 6.0.30 wchar_t bug).
# Fixed — libstdc++ 12.3 is installed, import verified clean.
_SMARTAPI_AVAILABLE = True

# ── Session + instruments cache ───────────────────────────────────────────────
_session_cache: Dict = {}  # {"obj": SmartConnect, "expires": float}
_instruments_cache: Dict = {}  # {"data": [...], "expires": float}
_SESSION_TTL = 25 * 60  # 25 min (tokens last 30 min)
_INSTRUMENTS_TTL = 6 * 3600  # 6 hours

INSTRUMENTS_URL = (
    "https://margincalculator.angelbroking.com"
    "/OpenAPI_File/files/OpenAPIScripMaster.json"
)
_INSTRUMENTS_FILE = os.path.join(
    os.path.dirname(__file__), "..", ".cache", "OpenAPIScripMaster.json"
)

INDEX_NAME_MAP = {
    "NIFTY": "NIFTY",
}
EXPIRY_FMT_SHORT = {
    "JAN": "JAN",
    "FEB": "FEB",
    "MAR": "MAR",
    "APR": "APR",
    "MAY": "MAY",
    "JUN": "JUN",
    "JUL": "JUL",
    "AUG": "AUG",
    "SEP": "SEP",
    "OCT": "OCT",
    "NOV": "NOV",
    "DEC": "DEC",
}


# ── Credentials ───────────────────────────────────────────────────────────────
def _get_credentials() -> Optional[Dict]:
    api_key = os.environ.get("ANGELONE_API_KEY", "").strip()
    client_id = os.environ.get("ANGELONE_CLIENT_ID", "").strip()
    mpin = os.environ.get("ANGELONE_MPIN", "").strip()
    totp_sec = os.environ.get("ANGELONE_TOTP_SECRET", "").strip()
    if not all([api_key, client_id, mpin]):
        return None
    return {
        "api_key": api_key,
        "client_id": client_id,
        "mpin": mpin,
        "totp_secret": totp_sec,
    }


# ── Session login (cached) ────────────────────────────────────────────────────
# `import SmartApi` runs a network call at module level (api.ipify.org, no
# timeout) and a failed import is retried from scratch on every attempt.
# Without these guards, one dead network path serializes every caller on the
# import lock and wedged Daphne's shared sync-view thread (2026-07-09 outage).
_login_lock = threading.Lock()  # single-flight: never queue behind another login
_login_failed_at = 0.0  # last failed attempt (epoch)
_LOGIN_BACKOFF = 120  # seconds to skip attempts after a failure
_AUTH_FAIL_BACKOFF = 30 * 60  # rejected credentials won't fix themselves in 2 min
_LOGIN_FAIL_KEY = "angelone:login_failed"


def _mark_login_failed(seconds):
    try:
        from django.core.cache import cache as _dj_cache

        _dj_cache.set(_LOGIN_FAIL_KEY, 1, seconds)
    except Exception:
        pass


def _login() -> Optional[object]:
    global _session_cache, _login_failed_at
    now = time.time()
    if _session_cache.get("obj") and now < _session_cache.get("expires", 0):
        return _session_cache["obj"]

    creds = _get_credentials()
    if not creds:
        logger.debug("Angel One credentials not configured.")
        return None

    if not _SMARTAPI_AVAILABLE:
        logger.debug("SmartApi unavailable on this system — skipping Angel One login.")
        return None

    if now - _login_failed_at < _LOGIN_BACKOFF:
        return None  # recent failure — don't hammer a broken path
    # Shared across processes: with ~11 Daphne/Celery processes each keeping its
    # own 120 s back-off, rejected credentials were retried several times a
    # minute (account-lock risk). A credentials rejection backs off for 30 min.
    try:
        from django.core.cache import cache as _dj_cache

        if _dj_cache.get(_LOGIN_FAIL_KEY):
            return None
    except Exception:
        pass

    if not _login_lock.acquire(blocking=False):
        return None  # another thread is importing/logging in — don't wait for it

    try:
        from SmartApi import SmartConnect
        import pyotp

        obj = SmartConnect(api_key=creds["api_key"])
        totp = pyotp.TOTP(creds["totp_secret"]).now() if creds["totp_secret"] else ""

        resp = obj.generateSession(creds["client_id"], creds["mpin"], totp)
        if resp.get("status") and resp.get("data", {}).get("jwtToken"):
            _session_cache = {"obj": obj, "expires": now + _SESSION_TTL}
            logger.info("Angel One SmartAPI session established.")
            return obj
        _login_failed_at = time.time()
        _msg = str(resp.get("message") or "")
        _mark_login_failed(_AUTH_FAIL_BACKOFF if re.search(r"invalid|totp|password|credential", _msg, re.I) else _LOGIN_BACKOFF)
        logger.warning("Angel One login failed: %s", _msg)
    except Exception as e:
        _login_failed_at = time.time()
        _mark_login_failed(_LOGIN_BACKOFF)
        logger.debug("Angel One login error: %s", e)
    finally:
        _login_lock.release()
    return None


def angelone_health() -> Dict[str, Any]:
    """Passive (non-network) session snapshot for the provider layer."""
    global _session_cache, _login_failed_at
    now = time.time()
    obj = _session_cache.get("obj")
    expires = _session_cache.get("expires", 0)
    logged_in = bool(obj) and now < expires
    return {
        "logged_in": logged_in,
        "session_expires_in_s": (
            max(0, round(expires - now, 1)) if obj else None
        ),
        "login_failed_ago_s": (
            max(0, round(now - _login_failed_at, 1)) if _login_failed_at else None
        ),
        "credentials_configured": bool(_get_credentials()),
        "smartapi_available": bool(_SMARTAPI_AVAILABLE),
        "ttl_seconds": _SESSION_TTL,
    }


# ── Instruments master (cached) ───────────────────────────────────────────────
def _get_instruments() -> List[Dict]:
    global _instruments_cache
    now = time.time()
    if _instruments_cache.get("data") and now < _instruments_cache.get("expires", 0):
        return _instruments_cache["data"]

    # Try local cache first (survives restarts)
    local_path = os.path.abspath(_INSTRUMENTS_FILE)
    if (
        os.path.exists(local_path)
        and (now - os.path.getmtime(local_path)) < _INSTRUMENTS_TTL
    ):
        try:
            with open(local_path) as f:
                data = json.load(f)
            _instruments_cache = {"data": data, "expires": now + _INSTRUMENTS_TTL}
            logger.info(
                "Angel One instruments loaded from local cache: %d records", len(data)
            )
            return data
        except Exception:
            pass

    try:
        r = requests.get(INSTRUMENTS_URL, timeout=30)
        data = r.json()
        _instruments_cache = {"data": data, "expires": now + _INSTRUMENTS_TTL}
        # Write to local cache
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "w") as f:
            json.dump(data, f)
        logger.info("Angel One instruments master loaded: %d records", len(data))
        return data
    except Exception as e:
        logger.warning("Failed to load instruments master: %s", e)
        return []


def _expiry_to_angelone(expiry_str: str) -> str:
    """'26-MAY-2026' → '26MAY2026'"""
    return expiry_str.replace("-", "")


def _build_token_map(index: str, expiry_str: str) -> Dict[Tuple[float, str], str]:
    """
    Returns {(strike, 'CE'): token, (strike, 'PE'): token, ...}
    Strike stored as float (raw, e.g. 24000.0).
    """
    ao_expiry = _expiry_to_angelone(expiry_str)  # '26MAY2026'
    # Instruments file stores expiry as '26MAY2026' in 'expiry' field
    name = INDEX_NAME_MAP.get(index.upper())
    if not name:
        return {}

    instruments = _get_instruments()
    token_map: Dict[Tuple[float, str], str] = {}

    for item in instruments:
        if (
            item.get("name") == name
            and item.get("expiry") == ao_expiry
            and item.get("instrumenttype") == "OPTIDX"
        ):
            sym = item.get("symbol", "")
            opt_type = sym[-2:]  # 'CE' or 'PE'
            raw_strike = float(item.get("strike", 0)) / 100  # stored as *100
            token_map[(raw_strike, opt_type)] = item["token"]

    logger.debug("Token map for %s %s: %d entries", index, expiry_str, len(token_map))
    return token_map


# ── Main live fetch ────────────────────────────────────────────────────────────
def fetch_angelone_option_chain(
    index: str,
    expiry: str,
) -> Optional[Tuple[List[Dict], float, List[str], float, float, int, str]]:
    """
    Returns same tuple as services.fetch_option_chain or None on failure.
    LTP + OI from getMarketData(FULL); IV + Greeks from optionGreek.
    """
    # Angel One token map only covers indices in INDEX_NAME_MAP (NIFTY).
    # Bail out before login/spot/expiry network calls for anything else —
    # otherwise the 3s refresh loop burns network round-trips and spams
    # "no tokens found" for SENSEX/BANKNIFTY on every cycle.
    if index.upper() not in INDEX_NAME_MAP:
        return None

    obj = _login()
    if not obj:
        return None

    try:
        from optionchain.services import (
            _expiry_list,
            STEP_MAP,
            _fetch_live_spot_and_vix,
            _bs_greeks,
            _bs_price,
            RISK_FREE_RATE,
        )

        step = STEP_MAP.get(index.upper(), 50)
        spot, vix = _fetch_live_spot_and_vix(index)
        if not spot:
            return None

        # ── Expiry dates ──────────────────────────────────────────────────────
        all_exp = _expiry_list(index)
        if expiry not in all_exp:
            expiry = all_exp[0]

        today = datetime.date.today()
        wd = today.weekday()
        pricing_date = today - datetime.timedelta(
            days=(1 if wd == 5 else (2 if wd == 6 else 0))
        )
        try:
            exp_date = datetime.datetime.strptime(expiry, "%d-%b-%Y").date()
        except ValueError:
            exp_date = today + datetime.timedelta(days=1)
        dte = max((exp_date - pricing_date).days, 0)

        # ── Build strike → token map ──────────────────────────────────────────
        token_map = _build_token_map(index, expiry)
        if not token_map:
            logger.warning("Angel One: no tokens found for %s %s", index, expiry)
            return None

        # Determine ATM ± 10 strikes to fetch (max ~42 tokens per API call)
        atm = round(spot / step) * step
        strikes = [atm + i * step for i in range(-10, 11)]

        # Collect all NFO tokens for these strikes
        nfo_tokens = []
        for K in strikes:
            for opt in ("CE", "PE"):
                tok = token_map.get((float(K), opt))
                if tok:
                    nfo_tokens.append(tok)

        if not nfo_tokens:
            logger.warning("Angel One: no matching tokens for strikes")
            return None

        # ── getMarketData(FULL) for LTP + OI ──────────────────────────────────
        market_resp = obj.getMarketData("FULL", {"NFO": nfo_tokens})
        if not market_resp or not market_resp.get("status"):
            logger.warning(
                "Angel One getMarketData failed: %s",
                market_resp.get("message") if market_resp else "None",
            )
            return None

        fetched = market_resp.get("data", {}).get("fetched", [])
        # Build token → market data lookup
        token_data: Dict[str, Dict] = {item["symbolToken"]: item for item in fetched}

        # ── optionGreek for IV + Greeks (rate-limited, cached 30s) ───────────
        import time as _time

        _gk = f"_greek_cache_{index}"
        greek_map: Dict[Tuple[float, str], Dict] = {}
        greek_cache = getattr(fetch_angelone_option_chain, _gk, None)
        if greek_cache and (_time.time() - greek_cache["ts"] < 30):
            greek_map = greek_cache["data"]
        else:
            try:
                ao_expiry_fmt = _expiry_to_angelone(expiry)
                greek_resp = obj.optionGreek(
                    {
                        "name": INDEX_NAME_MAP.get(index.upper(), index),
                        "expirydate": ao_expiry_fmt,
                    }
                )
                if greek_resp and greek_resp.get("status"):
                    for row in greek_resp.get("data") or []:
                        try:
                            k = float(row["strikePrice"])
                            ot = row["optionType"].upper()
                            greek_map[(k, ot)] = row
                        except (KeyError, ValueError):
                            pass
                    setattr(
                        fetch_angelone_option_chain,
                        _gk,
                        {"ts": _time.time(), "data": greek_map},
                    )
            except Exception:
                pass  # rate-limited or unavailable — use cached or BS fallback

        # ── Merge into option_data ────────────────────────────────────────────
        option_data: List[Dict] = []
        total_call_oi = 0
        total_put_oi = 0
        T = max(dte, 0.5) / 365

        for K in strikes:
            ce_tok = token_map.get((float(K), "CE"))
            pe_tok = token_map.get((float(K), "PE"))

            ce_mkt = token_data.get(ce_tok, {}) if ce_tok else {}
            pe_mkt = token_data.get(pe_tok, {}) if pe_tok else {}

            call_ltp = float(ce_mkt.get("ltp", 0) or 0)
            put_ltp = float(pe_mkt.get("ltp", 0) or 0)
            call_oi = int(ce_mkt.get("opnInterest", 0) or 0)
            put_oi = int(pe_mkt.get("opnInterest", 0) or 0)
            call_vol = int(ce_mkt.get("tradeVolume", 0) or 0)
            put_vol = int(pe_mkt.get("tradeVolume", 0) or 0)

            # Greeks from optionGreek endpoint
            ce_grk = greek_map.get((float(K), "CE"), {})
            pe_grk = greek_map.get((float(K), "PE"), {})
            call_iv = float(ce_grk.get("impliedVolatility", 0) or 0)
            put_iv = float(pe_grk.get("impliedVolatility", 0) or 0)

            # Fall back to BS greeks if optionGreek missing
            sigma = (call_iv or put_iv or vix) / 100
            bsg = _bs_greeks(spot, K, T, RISK_FREE_RATE, sigma)

            ce_delta = float(ce_grk.get("delta", bsg["ce_delta"]) or bsg["ce_delta"])
            pe_delta = float(pe_grk.get("delta", bsg["pe_delta"]) or bsg["pe_delta"])
            gamma = float(ce_grk.get("gamma", bsg["gamma"]) or bsg["gamma"])
            ce_theta = float(ce_grk.get("theta", bsg["ce_theta"]) or bsg["ce_theta"])
            pe_theta = float(pe_grk.get("theta", bsg["pe_theta"]) or bsg["pe_theta"])
            vega_val = float(ce_grk.get("vega", bsg["vega"]) or bsg["vega"])

            # If LTP is zero (illiquid strike) compute via BS with real IV
            if not call_ltp and call_iv:
                call_ltp, _, _ = _bs_price(spot, K, T, RISK_FREE_RATE, call_iv / 100)
            if not put_ltp and put_iv:
                _, put_ltp, _ = _bs_price(spot, K, T, RISK_FREE_RATE, put_iv / 100)

            total_call_oi += call_oi
            total_put_oi += put_oi

            option_data.append(
                {
                    "strikePrice": float(K),
                    "call_ltp": round(call_ltp, 2),
                    "call_oi": call_oi,
                    "call_iv": round(call_iv, 2),
                    "put_ltp": round(put_ltp, 2),
                    "put_oi": put_oi,
                    "put_iv": round(put_iv, 2),
                    "call_volume": call_vol,
                    "put_volume": put_vol,
                    "straddle": round(call_ltp + put_ltp, 2),
                    "ce_delta": round(ce_delta, 4),
                    "pe_delta": round(pe_delta, 4),
                    "gamma": round(gamma, 6),
                    "ce_theta": round(ce_theta, 2),
                    "pe_theta": round(pe_theta, 2),
                    "vega": round(vega_val, 2),
                    "dte": dte,
                }
            )

        if not option_data:
            return None

        # ── Max pain ──────────────────────────────────────────────────────────
        max_pain_strike = float(atm)
        max_pain_val = float("inf")
        for k in [r["strikePrice"] for r in option_data]:
            loss = sum(
                max(0, k - r["strikePrice"]) * r["call_oi"]
                + max(0, r["strikePrice"] - k) * r["put_oi"]
                for r in option_data
            )
            if loss < max_pain_val:
                max_pain_val = loss
                max_pain_strike = k

        from mbie.pcr import compute_pcr as _canonical_pcr
        pcr = _canonical_pcr(total_put_oi, total_call_oi)
        note = (
            f"🟢 Live data from Angel One SmartAPI "
            f"(spot={spot:,.0f}, VIX={vix:.1f}%, DTE={dte})."
        )
        return option_data, spot, all_exp, pcr, max_pain_strike, step, note

    except Exception as e:
        logger.warning("Angel One option chain error: %s", e, exc_info=True)
        return None


def fetch_angelone_historical_data(
    index: str, days: int = 30, interval: str = "ONE_DAY"
) -> Optional[List[Dict]]:
    """
    Fetch index OHLC historical candles using Angel One’s official getCandleData API.
    Returns standard list of dicts:
    [{'date': datetime.date, 'open': float, 'high': float, 'low': float, 'close': float, 'volume': int}]
    """
    obj = _login()
    if not obj:
        logger.debug("Angel One: historical fetch skipped (not logged in)")
        return None

    # Map index names to Angel One tokens
    token_map = {
        "NIFTY": ("NSE", "99926000"),
        "SENSEX": ("BSE", "99919000"),
    }

    key = index.upper().replace(" ", "").replace("_", "")
    if key not in token_map:
        logger.warning("Angel One: unknown index key %s", index)
        return None

    exchange, token = token_map[key]

    # Calculate fromdate and todate in Asia/Kolkata timezone
    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    now_dt = datetime.datetime.now(ist)
    from_dt = now_dt - datetime.timedelta(days=days)

    fromdate_str = from_dt.strftime("%Y-%m-%d %H:%M")
    todate_str = now_dt.strftime("%Y-%m-%d %H:%M")

    try:
        resp = obj.getCandleData(
            {
                "exchange": exchange,
                "symboltoken": token,
                "interval": interval,
                "fromdate": fromdate_str,
                "todate": todate_str,
            }
        )

        if resp and resp.get("status") and resp.get("data"):
            raw_candles = resp.get("data") or []
            parsed_candles = []
            for row in raw_candles:
                # Format: ["2023-11-20T09:15:00+05:30", open, high, low, close, volume]
                if len(row) >= 5:
                    dt_str = row[0]
                    try:
                        dt_obj = datetime.datetime.fromisoformat(dt_str)
                        d_part = dt_obj.date()
                        t_part = dt_obj.time()
                    except Exception:
                        try:
                            dt_obj = datetime.datetime.strptime(
                                dt_str[:16], "%Y-%m-%d %H:%M"
                            )
                            d_part = dt_obj.date()
                            t_part = dt_obj.time()
                        except Exception:
                            d_part = datetime.datetime.strptime(
                                dt_str.split("T")[0], "%Y-%m-%d"
                            ).date()
                            t_part = None

                    o = float(row[1])
                    h = float(row[2])
                    l = float(row[3])
                    c = float(row[4])
                    v = int(row[5]) if len(row) > 5 else 0

                    parsed_candles.append(
                        {
                            "date": d_part,
                            "time": t_part,
                            "open": o,
                            "high": h,
                            "low": l,
                            "close": c,
                            "volume": v,
                        }
                    )
            return parsed_candles
    except Exception as e:
        logger.warning("Angel One getCandleData failed for %s: %s", index, e)
    return None


def fetch_angelone_index_quotes(indices: List[str]) -> Dict[str, Dict]:
    """
    Fetch high-frequency index spot rates and India VIX (99926017) using getMarketData(FULL).
    Returns dict: {INDEX_NAME: {"price": float, "change": float, "change_pct": float}}
    """
    obj = _login()
    if not obj:
        return {}

    token_map = {
        "NIFTY": ("NSE", "99926000"),
        "SENSEX": ("BSE", "99919000"),
        "INDIAVIX": ("NSE", "99926017"),
    }

    req_payload = {}
    for name in indices:
        key = name.upper().replace(" ", "").replace("_", "")
        if key in token_map:
            exch, tok = token_map[key]
            req_payload.setdefault(exch, []).append(tok)

    if not req_payload:
        return {}

    try:
        resp = obj.getMarketData("FULL", req_payload)
        if resp and resp.get("status") and resp.get("data"):
            fetched = resp.get("data", {}).get("fetched", [])
            result = {}
            for item in fetched:
                sym_token = item.get("symbolToken")
                for name, (exch, tok) in token_map.items():
                    if tok == sym_token:
                        result[name] = {
                            "price": float(item.get("ltp", 0) or 0),
                            "change": float(item.get("netChange", 0) or 0),
                            "change_pct": float(item.get("percentChange", 0) or 0),
                            "open": float(item.get("open", 0) or 0),
                            "high": float(item.get("high", 0) or 0),
                            "low": float(item.get("low", 0) or 0),
                            "close": float(item.get("close", 0) or 0),
                        }
            return result
    except Exception as e:
        logger.warning("fetch_angelone_index_quotes error: %s", e)
    return {}


# ── Historical OHLCV candles ──────────────────────────────────────────────────
# NSE index tokens for getCandleData
_INDEX_TOKENS = {
    "NIFTY": ("NSE", "26000"),
    "SENSEX": ("BSE", "1"),
    "VIX": ("NSE", "26017"),
}

_hist_cache: Dict = {}  # {key: {"data": [...], "expires": float}}
_HIST_TTL = 15 * 60  # 15-minute cache (candles don't change intraday)


def fetch_historical_candles(
    index: str,
    interval: str = "ONE_DAY",
    days: int = 60,
) -> List[Dict]:
    """
    Fetch OHLCV candles from Angel One getCandleData API.
    Returns list of dicts: {date, open, high, low, close, volume}
    Falls back to yfinance if Angel One unavailable.

    interval options: ONE_MINUTE, FIVE_MINUTE, FIFTEEN_MINUTE,
                      THIRTY_MINUTE, ONE_HOUR, ONE_DAY
    """
    cache_key = f"{index}_{interval}_{days}"
    now_ts = time.time()
    cached = _hist_cache.get(cache_key)
    if cached and now_ts < cached.get("expires", 0):
        return cached["data"]

    candles = _fetch_from_angelone(index, interval, days)
    if not candles:
        candles = _fetch_from_yfinance(index, interval, days)

    if candles:
        _hist_cache[cache_key] = {"data": candles, "expires": now_ts + _HIST_TTL}
    return candles


def _fetch_from_angelone(index: str, interval: str, days: int) -> List[Dict]:
    obj = _login()
    if not obj:
        return []

    exch, token = _INDEX_TOKENS.get(index.upper(), (None, None))
    if not token:
        return []

    try:
        import datetime as _dt

        today = _dt.date.today()
        from_dt = today - _dt.timedelta(days=days + 10)  # extra buffer for weekends
        to_dt = today

        params = {
            "exchange": exch,
            "symboltoken": token,
            "interval": interval,
            "fromdate": f"{from_dt} 09:15",
            "todate": f"{to_dt} 15:30",
        }
        resp = obj.getCandleData(params)
        if not resp or not resp.get("status"):
            logger.debug("AO getCandleData failed for %s: %s", index, resp)
            return []

        rows = resp.get("data") or []
        result = []
        for r in rows:
            # format: [timestamp, open, high, low, close, volume]
            try:
                ts_str = str(r[0])[:10]  # '2026-05-25'
                result.append(
                    {
                        "date": ts_str,
                        "open": round(float(r[1]), 2),
                        "high": round(float(r[2]), 2),
                        "low": round(float(r[3]), 2),
                        "close": round(float(r[4]), 2),
                        "volume": int(r[5]) if len(r) > 5 else 0,
                    }
                )
            except (IndexError, ValueError, TypeError):
                continue
        logger.info("AO historical %s %s: %d candles", index, interval, len(result))
        return result[-days:]  # trim to requested count
    except Exception as e:
        logger.warning("AO getCandleData error [%s]: %s", index, e)
        return []


def _fetch_from_yfinance(index: str, interval: str, days: int) -> List[Dict]:
    """yfinance fallback for daily candles."""
    try:
        import yfinance as yf
        import datetime as _dt

        ticker_map = {
            "NIFTY": "^NSEI",
            "SENSEX": "^BSESN",
            "VIX": "^INDIAVIX",
        }
        ticker = ticker_map.get(index.upper())
        if not ticker:
            return []

        # Map interval
        yf_interval_map = {
            "ONE_DAY": "1d",
            "ONE_HOUR": "1h",
            "THIRTY_MINUTE": "30m",
            "FIFTEEN_MINUTE": "15m",
            "FIVE_MINUTE": "5m",
            "ONE_MINUTE": "1m",
        }
        yf_interval = yf_interval_map.get(interval, "1d")
        period = f"{days}d" if days <= 60 else "3mo"

        df = yf.download(
            ticker,
            period=period,
            interval=yf_interval,
            progress=False,
            auto_adjust=True,
        )
        if df.empty:
            return []

        # Flatten MultiIndex columns (yfinance ≥0.2 returns MultiIndex)
        if hasattr(df.columns, "levels"):
            df.columns = [col[0] for col in df.columns]

        result = []
        for idx, row in df.iterrows():
            try:
                result.append(
                    {
                        "date": str(idx)[:10],
                        "open": round(float(row["Open"]), 2),
                        "high": round(float(row["High"]), 2),
                        "low": round(float(row["Low"]), 2),
                        "close": round(float(row["Close"]), 2),
                        "volume": int(row.get("Volume", 0) or 0),
                    }
                )
            except Exception:
                continue
        logger.info("yfinance fallback %s: %d candles", index, len(result))
        return result
    except Exception as e:
        logger.warning("yfinance fallback error [%s]: %s", index, e)
        return []
