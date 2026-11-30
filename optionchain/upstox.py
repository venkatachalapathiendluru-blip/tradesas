"""
Upstox v2 API — primary live data source for option chain + index quotes.

Auth: OAuth2, once per day via browser.
  1. Visit /upstox/auth/ → redirects to Upstox login
  2. After login, callback stores access_token in cache until midnight IST
  3. All data calls use Bearer token automatically

Data functions:
  - fetch_market_quotes(index)         → spot, OHLCV, VIX, change%
  - fetch_option_chain(index, expiry)  → full chain with OI, LTP, IV, Greeks
  - is_authenticated()                 → bool

Instrument keys (Upstox format):
  NSE_INDEX|Nifty 50 / NSE_INDEX|Nifty Bank / BSE_INDEX|SENSEX / NSE_INDEX|India VIX
"""

from __future__ import annotations

import os
import time
import math
import logging
import datetime
from typing import Optional
from urllib.parse import urlencode

import requests
from requests.adapters import HTTPAdapter, Retry

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────
BASE_URL = "https://api.upstox.com/v2"
AUTH_URL = "https://api.upstox.com/v2/login/authorization/dialog"
TOKEN_URL = "https://api.upstox.com/v2/login/authorization/token"
CACHE_KEY = "upstox_access_token"

INDEX_KEY = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
}
# Exact key from the Upstox instrument master (NSE.json.gz: segment NSE_INDEX,
# trading_symbol "INDIA VIX"). It was "India Vix", which never returned a
# quote — VIX then came from a self-referencing cache fallback (2026-10-14).
VIX_KEY = "NSE_INDEX|India VIX"

STEP_MAP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


def _lot_size(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index.upper())["lot_size"]
    except Exception:
        return {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}.get(index.upper(), 65)


# Keep LOT_MAP as a backward-compat alias (some callers import it directly)
LOT_MAP = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}


# ── Credentials ───────────────────────────────────────────────────────────────
_DEV_REDIRECT_URI = "http://127.0.0.1:8002/marketdata/upstox/callback/"


def _creds() -> dict:
    # The localhost callback is a development default only: in production a
    # missing UPSTOX_REDIRECT_URI stays "" so login refuses with a clear
    # configuration error instead of sending Upstox a localhost redirect.
    try:
        from django.conf import settings

        _prod = bool(getattr(settings, "IS_PRODUCTION", True))
    except Exception:
        _prod = True
    return {
        "api_key": os.environ.get("UPSTOX_API_KEY", "").strip(),
        "api_secret": os.environ.get("UPSTOX_API_SECRET", "").strip(),
        "redirect_uri": os.environ.get(
            "UPSTOX_REDIRECT_URI",
            "" if _prod else _DEV_REDIRECT_URI,
        ).strip(),
    }


# ── Token management (Django cache → midnight expiry) ─────────────────────────
def get_access_token() -> Optional[str]:
    try:
        from django.core.cache import cache

        return cache.get(CACHE_KEY) or None
    except Exception:
        return None


def store_access_token(token: str) -> None:
    try:
        import pytz

        ist = pytz.timezone("Asia/Kolkata")
        now = datetime.datetime.now(ist)
        midnight = (now + datetime.timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        ttl = max(60, int((midnight - now).total_seconds()))
        from django.core.cache import cache

        cache.set(CACHE_KEY, token, timeout=ttl)
        # Reset stale validation verdict so a fresh re-auth is recognised
        # immediately instead of after the old verdict's TTL.
        cache.delete(_TOKEN_VALID_KEY)
        logger.info(
            "Upstox token stored, TTL=%ds (%s)", ttl, midnight.strftime("%H:%M IST")
        )
    except Exception as e:
        logger.warning("Could not store Upstox token: %s", e)


_TOKEN_VALID_KEY = "upstox_token_valid_v1"
_TOKEN_VALID_TTL = 180       # re-validate at most every 3 min
_TOKEN_INVALID_TTL = 60      # re-check a rejected token sooner (fresh re-auth)


def _is_definitive_auth_rejection(r) -> bool:
    """True only when the probe response PROVES the credentials are dead.

    401 from /user/profile is a definitive credential rejection. A 403 only
    counts when the body explicitly names an invalid credential/token —
    otherwise it is treated as a transient service-side gate and the token is
    kept (Phase 3 rule: HEALTH_PROBE_FAILURE != AUTHENTICATION_FAILURE).
    """
    if r.status_code == 401:
        return True
    if r.status_code != 403:
        return False
    low = (r.text or "").lower()
    return any(k in low for k in ("invalid", "credential", "token", "unauthor", "auth"))


def is_authenticated(validate: bool = True) -> bool:
    """
    True only if a token exists AND Upstox still accepts it.

    The old implementation just checked that the cache key existed — but
    Upstox invalidates tokens server-side nightly, and the cached copy can
    outlive that. On 2026-07-03 the WS feed was getting 403s while this
    function (and therefore the pipeline watchdog, the 9 AM auth check and
    every UI banner) reported "connected". Validation hits the cheap
    /user/profile endpoint, cached 3 minutes per token.

    Fail-open on network errors: a timeout is not a dead token, and this
    must never flap the whole platform to "disconnected" on a blip. Only an
    explicit 401/403 marks the token dead — and then also CLEARS it so
    every re-auth flow and banner fires immediately.
    """
    token = get_access_token()
    if not token:
        return False
    if not validate:
        return True

    from django.core.cache import cache

    tail = token[-10:]
    cached = cache.get(_TOKEN_VALID_KEY)
    if cached and cached.get("tail") == tail:
        return bool(cached.get("ok"))

    ok = True
    try:
        r = requests.get(
            f"{BASE_URL}/user/profile",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=6,
        )
        if _is_definitive_auth_rejection(r):
            ok = False
            logger.warning(
                "Upstox token REJECTED by API (HTTP %s) — clearing stale token",
                r.status_code,
            )
            clear_access_token()
        elif r.status_code in (401, 403):
            # 403 without an explicit invalid-credential payload is a
            # service-side gate (rate-limit / geo / IP rule), NOT a dead token.
            # Fail-open and keep the still-valid token; only a definitive
            # credential rejection is allowed to force a re-auth cycle.
            ok = True
            logger.warning(
                "Upstox probe returned HTTP %s without an explicit credential "
                "rejection — keeping token (probable service-side gate)",
                r.status_code,
            )
        # 5xx / 429 / anything else: fail-open — Upstox hiccup, not our token
    except Exception as exc:
        logger.debug("Upstox token validation skipped (network): %s", exc)

    cache.set(
        _TOKEN_VALID_KEY,
        {"tail": tail, "ok": ok},
        _TOKEN_VALID_TTL if ok else _TOKEN_INVALID_TTL,
    )
    return ok


def clear_access_token() -> None:
    """Clear a stale/invalid token so re-auth is forced."""
    try:
        from django.core.cache import cache

        cache.delete(CACHE_KEY)
        logger.info("Upstox token cleared — re-auth required")
    except Exception:
        pass


def _check_for_invalid_token(response_json: dict) -> bool:
    """Return True if the response contains an invalid-credentials error and clear the token."""
    errors = response_json.get("errors", [])
    for err in errors:
        if err.get("errorCode") == "UDAPI100016" or "Invalid Credentials" in str(
            err.get("message", "")
        ):
            logger.warning("Upstox token invalid (UDAPI100016) — clearing cached token")
            clear_access_token()
            return True
    return False


# ── Auth URL + code exchange ──────────────────────────────────────────────────
def auth_redirect_url(state: Optional[str] = None) -> str:
    c = _creds()
    params = {
        "response_type": "code",
        "client_id": c["api_key"],
        "redirect_uri": c["redirect_uri"],
    }
    if state:
        params["state"] = state  # Upstox returns it unchanged to the callback
    return f"{AUTH_URL}?" + urlencode(params)


def exchange_code(code: str) -> Optional[str]:
    c = _creds()
    if not c["api_key"]:
        logger.error("UPSTOX_API_KEY not configured")
        return None
    if not c["redirect_uri"]:
        logger.error("UPSTOX_REDIRECT_URI not configured")
        return None
    try:
        r = requests.post(
            TOKEN_URL,
            data={
                "code": code,
                "client_id": c["api_key"],
                "client_secret": c["api_secret"],
                "redirect_uri": c["redirect_uri"],
                "grant_type": "authorization_code",
            },
            timeout=10,
        )
        data = r.json()
        token = data.get("access_token")
        if token:
            store_access_token(token)
            return token
        err_msg = (
            data.get("error_description")
            or data.get("error_message")
            or data.get("error")
            or "invalid_grant"
        )
        logger.error("Upstox token exchange failed (%s): %s", r.status_code, err_msg)
        return None
    except Exception as e:
        logger.error("Upstox exchange_code error: %s", e)
        return None


# ── HTTP helper ───────────────────────────────────────────────────────────────
def _session() -> requests.Session:
    s = requests.Session()
    retry = Retry(total=2, backoff_factor=0.3, status_forcelist=[429, 500, 502, 503])
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


def _headers() -> Optional[dict]:
    token = get_access_token()
    if not token:
        return None
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


# ── Market quotes (spot + OHLCV + VIX) ───────────────────────────────────────
def fetch_market_quotes(index: str) -> Optional[dict]:
    """
    Returns dict:
      {"spot", "change", "change_pct", "open", "high", "low", "prev_close",
       "vix", "vix_observed_at"}
    "vix" is present only when Upstox returned a finite positive VIX quote;
    "vix_observed_at" is the quote's own time (last_trade_time / timestamp)
    in epoch seconds, else the time the response was received.
    """
    hdrs = _headers()
    if not hdrs:
        return None

    idx_key = INDEX_KEY.get(index.upper(), INDEX_KEY["NIFTY"])
    try:
        s = _session()
        r = s.get(
            f"{BASE_URL}/market-quote/quotes",
            params=[("symbol", idx_key), ("symbol", VIX_KEY)],
            headers=hdrs,
            timeout=5,
        )
        raw = r.json()
        if raw.get("status") != "success":
            _check_for_invalid_token(raw)
            logger.debug("Upstox quotes error: %s", raw)
            return None

        received_at = time.time()
        data = raw.get("data", {})
        result: dict = {}
        for key, val in data.items():
            if "VIX" in str(key).upper() or str(val.get("instrument_token") or "") == VIX_KEY:
                from optionchain.vix import epoch_from_provider_ts, validate

                _v = validate(val.get("last_price"))
                if _v is None:
                    logger.warning("Upstox VIX quote rejected: last_price=%r", val.get("last_price"))
                    continue
                result["vix"] = _v
                result["vix_observed_at"] = (
                    epoch_from_provider_ts(val.get("last_trade_time"))
                    or epoch_from_provider_ts(val.get("timestamp"))
                    or received_at
                )
                continue
            ohlc = val.get("ohlc", {})
            ltp = float(val.get("last_price") or 0)
            if not ltp:
                continue
            else:
                # Upstox ohlc.close may equal last_price (their API quirk).
                # Prefer net_change field directly when available.
                net_change = float(val.get("net_change") or 0)
                ohlc_close = float(ohlc.get("close") or 0)
                if net_change and ltp:
                    prev_close = round(ltp - net_change, 2)
                    change = net_change
                elif ohlc_close and ohlc_close != ltp:
                    prev_close = ohlc_close
                    change = round(ltp - prev_close, 2)
                else:
                    prev_close = ltp
                    change = 0.0
                change_pct = round(change / prev_close * 100, 2) if prev_close else 0.0
                result.update(
                    {
                        "spot": ltp,
                        "change": change,
                        "change_pct": change_pct,
                        "open": float(ohlc.get("open") or 0) or None,
                        "high": float(ohlc.get("high") or 0) or None,
                        "low": float(ohlc.get("low") or 0) or None,
                        "prev_close": prev_close,
                    }
                )

        return result if result.get("spot") else None

    except Exception as e:
        logger.debug("Upstox fetch_market_quotes error: %s", e)
        return None


# ── Sector performance (NIFTY sectoral indices) ───────────────────────────────
# Symbols verified live on the Upstox v2 quotes endpoint; indices Upstox does
# not carry (Private Bank, Financial Services, Consumer Durables, India
# Defence) are deliberately absent rather than rendered as dead tiles.
SECTOR_INDICES = (
    ("Nifty Bank", "Bank"),
    ("Nifty IT", "IT"),
    ("Nifty Auto", "Auto"),
    ("Nifty Pharma", "Pharma"),
    ("Nifty FMCG", "FMCG"),
    ("Nifty Metal", "Metal"),
    ("Nifty Energy", "Energy"),
    ("Nifty PSU Bank", "PSU Bank"),
    ("Nifty Realty", "Realty"),
    ("Nifty Media", "Media"),
)


def fetch_sector_performance() -> list:
    """
    Live % change for every NIFTY sectoral index we can quote.

    One batched ``/market-quote/quotes`` call. Returns a list of
    ``{"key", "label", "symbol", "ltp", "change", "change_pct"}`` sorted by
    ``change_pct`` (best first) so the caller can render a heatmap in strength
    order. ``[]`` when the provider is unreachable or not authorised — callers
    must treat that as "no data", never as "flat".
    """
    hdrs = _headers()
    if not hdrs:
        return []

    try:
        s = _session()
        r = s.get(
            f"{BASE_URL}/market-quote/quotes",
            params=[("symbol", f"NSE_INDEX|{sym}") for sym, _ in SECTOR_INDICES],
            headers=hdrs,
            timeout=5,
        )
        raw = r.json()
        if raw.get("status") != "success":
            _check_for_invalid_token(raw)
            logger.debug("Upstox sector quotes error: %s", raw)
            return []

        rows = []
        for symbol, label in SECTOR_INDICES:
            val = (raw.get("data") or {}).get(f"NSE_INDEX:{symbol}")
            if not val:
                continue
            ltp = float(val.get("last_price") or 0)
            if not ltp:
                continue
            # Same Upstox quirk fetch_market_quotes handles: ohlc.close can
            # equal last_price, so net_change is the reliable percentage base.
            net_change = float(val.get("net_change") or 0)
            prev_close = round(ltp - net_change, 2)
            if not prev_close:
                ohlc_close = float((val.get("ohlc") or {}).get("close") or 0)
                prev_close = ohlc_close if ohlc_close and ohlc_close != ltp else ltp
                net_change = round(ltp - prev_close, 2)
            rows.append(
                {
                    "key": symbol.replace("Nifty ", "").replace(" ", "_").upper(),
                    "label": label,
                    "symbol": symbol,
                    "ltp": round(ltp, 2),
                    "change": round(net_change, 2),
                    "change_pct": round(net_change / prev_close * 100, 2)
                    if prev_close
                    else 0.0,
                }
            )

        rows.sort(key=lambda x: x["change_pct"], reverse=True)
        return rows

    except Exception as e:
        logger.debug("Upstox fetch_sector_performance error: %s", e)
        return []


# ── Option chain ──────────────────────────────────────────────────────────────
def fetch_option_chain(index: str, expiry: str) -> Optional[tuple]:
    """
    Returns (option_data, spot, pcr, max_pain) or None.

    option_data: list of dicts with standard keys:
      strikePrice, call_ltp, put_ltp, call_oi, put_oi,
      call_iv, put_iv, ce_delta, pe_delta, vega, theta, straddle,
      call_volume, put_volume, call_bid, call_ask, put_bid, put_ask
    """
    hdrs = _headers()
    if not hdrs:
        return None

    # Normalise expiry → YYYY-MM-DD
    exp_str = _normalise_expiry(expiry)
    if not exp_str:
        return None

    idx_key = INDEX_KEY.get(index.upper(), INDEX_KEY["NIFTY"])

    try:
        s = _session()
        r = s.get(
            f"{BASE_URL}/option/chain",
            params={"instrument_key": idx_key, "expiry_date": exp_str},
            headers=hdrs,
            timeout=8,
        )
        if r.status_code != 200:
            logger.debug("Upstox chain HTTP %d: %s", r.status_code, r.text[:200])
            return None

        raw = r.json()
        if raw.get("status") != "success":
            logger.debug("Upstox chain error: %s", raw)
            return None

        rows = []
        spot = 0.0
        total_ce_oi = 0
        total_pe_oi = 0
        pain_map: dict = {}

        for item in raw.get("data", []):
            strike = float(item.get("strike_price") or 0)
            if not strike:
                continue

            # Grab spot from underlying_spot_price (saves a separate call)
            sp = float(item.get("underlying_spot_price") or 0)
            if sp and not spot:
                spot = sp

            ce = item.get("call_options") or {}
            pe = item.get("put_options") or {}
            ce_md = ce.get("market_data") or {}
            pe_md = pe.get("market_data") or {}
            ce_g = ce.get("option_greeks") or {}
            pe_g = pe.get("option_greeks") or {}

            ce_ltp = round(float(ce_md.get("ltp") or 0), 2)
            pe_ltp = round(float(pe_md.get("ltp") or 0), 2)
            ce_oi = int(ce_md.get("oi") or 0)
            pe_oi = int(pe_md.get("oi") or 0)

            total_ce_oi += ce_oi
            total_pe_oi += pe_oi

            # Max pain: sum of (OI × |strike - S|) for each strike S
            pain_map[strike] = (ce_oi, pe_oi)

            rows.append(
                {
                    "strikePrice": strike,
                    "expiry": exp_str,
                    "call_instrument_key": ce.get("instrument_key"),
                    "put_instrument_key": pe.get("instrument_key"),
                    "call_ltp": ce_ltp,
                    "put_ltp": pe_ltp,
                    "call_oi": ce_oi,
                    "put_oi": pe_oi,
                    "call_iv": round(float(ce_g.get("iv") or 0), 2),
                    "put_iv": round(float(pe_g.get("iv") or 0), 2),
                    "ce_delta": round(float(ce_g.get("delta") or 0), 4),
                    "pe_delta": round(float(pe_g.get("delta") or 0), 4),
                    "vega": round(float(ce_g.get("vega") or 0), 4),
                    "theta": round(float(ce_g.get("theta") or 0), 4),
                    # Keys the option-chain template reads (theta/gamma columns
                    # were blank: only "theta" was set). "theta" kept for callers.
                    "ce_theta": round(float(ce_g.get("theta") or 0), 2),
                    "pe_theta": round(float(pe_g.get("theta") or 0), 2),
                    "gamma": round(float(ce_g.get("gamma") or 0), 6),
                    "straddle": round(ce_ltp + pe_ltp, 2),
                    "call_volume": int(ce_md.get("volume") or 0),
                    "put_volume": int(pe_md.get("volume") or 0),
                    "call_bid": round(float(ce_md.get("bid_price") or 0), 2),
                    "call_ask": round(float(ce_md.get("ask_price") or 0), 2),
                    "put_bid": round(float(pe_md.get("bid_price") or 0), 2),
                    "put_ask": round(float(pe_md.get("ask_price") or 0), 2),
                }
            )

        if not rows:
            return None

        rows.sort(key=lambda x: x["strikePrice"])

        # PCR — canonical formula from mbie.pcr (2dp, call_oi=0 → put_oi)
        from mbie.pcr import compute_pcr as _canonical_pcr
        pcr = _canonical_pcr(total_pe_oi, total_ce_oi)

        # Max pain
        from marketdata.max_pain import compute_max_pain as _canonical_max_pain
        max_pain = _canonical_max_pain(pain_map) if pain_map else 0

        logger.debug(
            "Upstox chain OK: %s %s → %d strikes, spot=%.1f PCR=%.2f",
            index,
            exp_str,
            len(rows),
            spot,
            pcr,
        )
        return rows, spot, pcr, max_pain

    except Exception as e:
        logger.debug("Upstox fetch_option_chain error: %s", e)
        return None


# ── Helpers ───────────────────────────────────────────────────────────────────
def _normalise_expiry(expiry: str) -> Optional[str]:
    """Convert any expiry string to YYYY-MM-DD."""
    fmts = ["%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%b-%d-%Y"]
    for f in fmts:
        try:
            return datetime.datetime.strptime(expiry.strip(), f).strftime("%Y-%m-%d")
        except ValueError:
            continue
    logger.warning("Cannot parse expiry: %r", expiry)
    return None


def _compute_max_pain(pain_map: dict) -> float:
    """Find strike where total OI loss for option writers is minimum."""
    strikes = sorted(pain_map)
    if not strikes:
        return 0
    best_strike = strikes[0]
    best_pain = float("inf")
    for s in strikes:
        total = 0.0
        for k, (ce_oi, pe_oi) in pain_map.items():
            total += ce_oi * max(0, s - k)  # CE writers lose when S > strike
            total += pe_oi * max(0, k - s)  # PE writers lose when S < strike
        if total < best_pain:
            best_pain = total
            best_strike = s
    return best_strike
