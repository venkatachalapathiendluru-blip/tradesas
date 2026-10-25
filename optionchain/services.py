"""
Option chain service — tries NSE live first, falls back to Black-Scholes synthetic.
Gives real premiums from current VIX + spot for actionable same-day trading.
"""

import logging
import math
import datetime
from typing import Tuple, List, Dict, Optional

import requests
from requests.adapters import HTTPAdapter, Retry

logger = logging.getLogger(__name__)

_HAS_SCIPY = False  # scipy.stats disabled — use built-in math approximation

try:
    from curl_cffi import requests as cffi_requests

    _HAS_CFFI = True
except ImportError:
    _HAS_CFFI = False

# ── Constants ──────────────────────────────────────────────────────────────
RISK_FREE_RATE = 0.065  # India 6.5%
NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-IN,en;q=0.9,en-US;q=0.8",
    "Referer": "https://www.nseindia.com/option-chain",
    "Origin": "https://www.nseindia.com",
}
NSE_ALL_INDICES_API = "https://www.nseindia.com/api/allIndices"

STEP_MAP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
NSE_SYMBOL_MAP = {"NIFTY": "NIFTY", "SENSEX": "NIFTY", "BANKNIFTY": "NIFTY"}
NSE_ALL_NAME = {"NIFTY": "NIFTY 50", "SENSEX": "INDIA VIX", "BANKNIFTY": "NIFTY BANK"}


# ── Live spot + VIX from NSE allIndices ────────────────────────────────────
def _fetch_live_spot_and_vix(index: str) -> Tuple[float, float]:
    """Fast spot + VIX from NSE allIndices (no cookie warmup needed).

    Tier 0 is the WS-fed in-memory cache (sub-ms, freshest during hours);
    the network walk below (NSE 5s → 2× yfinance) took ~10s per call when
    sources were down, and this function is called from page views — the
    dashboard ran it twice per load (users reported LOGIN as slow). The
    final answer is memoised 20s so the walk happens at most once per
    window across all callers.
    """
    from django.core.cache import cache as _svc_cache

    _ck = f"spot_vix:{index.upper()}"
    _hit = _svc_cache.get(_ck)
    if _hit:
        return _hit

    try:
        from optionchain import data_cache as _dc_sv
        from optionchain import vix as _vixmod

        _d = _dc_sv.get(index) or {}
        _spot0 = float(_d.get("spot") or 0)
        # Only a VIX whose provenance shows it is current. Returning the
        # cache's own VIX unconditionally made data_cache republish one old
        # value forever (14.4 on 12-13 Oct while NSE closed at 15.25 / 14.04).
        _r0 = _vixmod.from_payload(_d)
        _vix0 = _r0.value if _r0.status() == _vixmod.AVAILABLE else 0.0
        if _spot0 and _vix0:
            _svc_cache.set(_ck, (_spot0, _vix0), 20)
            return _spot0, _vix0
    except Exception:
        pass

    try:
        r = requests.get(NSE_ALL_INDICES_API, headers=NSE_HEADERS, timeout=5)
        rows = r.json().get("data", [])
        spot, vix = 0.0, 0.0
        name_map = {
            "NIFTY": "NIFTY 50",
            "SENSEX": "S&P BSE SENSEX",
            "BANKNIFTY": "NIFTY BANK",
        }
        target = name_map.get(index.upper(), "NIFTY 50")
        for row in rows:
            if row.get("index") == target:
                spot = float(row.get("last") or 0)
            if row.get("index") == "INDIA VIX":
                vix = float(row.get("last") or 0)
        if spot and vix:
            _svc_cache.set(_ck, (spot, vix), 20)
            return spot, vix
    except Exception as e:
        logger.debug("allIndices fetch failed: %s", e)

    # yfinance fallback.  yfinance exposes no per-request timeout, so each
    # lookup is hard-bounded with the platform's existing market-data staleness
    # bar (MARKET_DATA_STALE_TICK_SECONDS), exactly like the producer does for
    # its prev_close lookup — a hung lookup can never block a caller (page view
    # OR producer thread) indefinitely.
    try:
        from django.conf import settings as _s

        _deadline = float(
            getattr(_s, "MARKET_DATA_STALE_TICK_SECONDS", 30) or 30
        )
        from optionchain.data_cache import _run_with_deadline

        import warnings as _w, yfinance as _yf

        sym_map = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
        sym = sym_map.get(index.upper(), "^NSEI")

        def _spot_lookup():
            with _w.catch_warnings():
                _w.simplefilter("ignore")
                _fi = _yf.Ticker(sym).fast_info
                return float(getattr(_fi, "last_price", 0) or 0)

        def _vix_lookup():
            with _w.catch_warnings():
                _w.simplefilter("ignore")
                _fi = _yf.Ticker("^INDIAVIX").fast_info
                # 0.0 = missing (no invented 18.0)
                return float(getattr(_fi, "last_price", 0) or 0.0)

        spot = _run_with_deadline(_spot_lookup, _deadline)
        vix = _run_with_deadline(_vix_lookup, _deadline) or 0.0
        if spot:
            _svc_cache.set(_ck, (spot, vix), 20)
            return spot, vix
    except Exception as e:
        logger.debug("yfinance fallback failed: %s", e)

    # Hardcoded spot defaults (better than 0). Cached briefly too —
    # when every source is down, repeating the 10s walk per caller only
    # multiplies the pain without changing the answer. VIX is 0.0 (missing):
    # an invented 18.0 used to reach snapshots as if it were a reading.
    defaults = {"NIFTY": 23650, "SENSEX": 75300, "BANKNIFTY": 57000}
    _res = (float(defaults.get(index.upper(), 23650)), 0.0)
    _svc_cache.set(_ck, _res, 20)
    return _res



def fetch_fallback_vix_reading():
    """India VIX from NSE allIndices with provenance, or optionchain.vix.NONE.

    NSE stamps the snapshot to the minute ("13-Oct-2026 15:30", IST); the
    observation time is taken as the end of that minute, never later than the
    moment the response arrived. A missing/unparseable stamp means freshness
    cannot be verified → NONE. yfinance is not used: it gives no quote time.
    Never reads the option-chain cache (that was the self-referencing loop).
    """
    import datetime as _dt
    import time as _time

    import pytz

    from django.core.cache import cache as _svc_cache

    from optionchain import vix as _vixmod

    # Memoised 20 s like spot_vix: data_cache refreshes every ~3 s and must not
    # hit NSE on every cycle while Upstox has no VIX.
    _hit = _svc_cache.get("vix_fallback:nse")
    if _hit:
        return _vixmod.reading(*_hit)
    try:
        received = _time.time()
        r = requests.get(NSE_ALL_INDICES_API, headers=NSE_HEADERS, timeout=5)
        body = r.json()
        row = next((x for x in body.get("data", []) if x.get("index") == "INDIA VIX"), None)
        if row is None:
            return _vixmod.NONE
        try:
            stamp = pytz.timezone("Asia/Kolkata").localize(
                _dt.datetime.strptime(str(body.get("timestamp")), "%d-%b-%Y %H:%M")).timestamp()
        except (TypeError, ValueError):
            logger.warning("NSE India VIX has no usable timestamp (%r) — not used", body.get("timestamp"))
            return _vixmod.NONE
        rd = _vixmod.reading(row.get("last"), "nse", min(received, stamp + 60))
        if rd.value is None:
            logger.warning("NSE India VIX rejected: last=%r", row.get("last"))
        else:
            _svc_cache.set("vix_fallback:nse", (rd.value, rd.source, rd.observed_at), 20)
        return rd
    except Exception as e:
        logger.debug("NSE VIX fetch failed: %s", e)
        return _vixmod.NONE


# ── NSE live option chain (curl_cffi with browser impersonation) ───────────
def _try_nse_live(symbol: str, expiry: Optional[str]) -> Optional[dict]:
    """Attempt real NSE option chain with browser-level TLS impersonation."""
    if not _HAS_CFFI:
        return None
    try:
        session = cffi_requests.Session(impersonate="chrome124")
        session.get("https://www.nseindia.com/", timeout=6)
        session.get("https://www.nseindia.com/option-chain", timeout=6)
        url = f"https://www.nseindia.com/api/option-chain-indices?symbol={symbol}"
        r = session.get(url, timeout=10)
        d = r.json()
        rec = d.get("records", {})
        under = rec.get("underlyingValue")
        data = rec.get("data", [])
        if under and data:
            logger.info("NSE live option chain OK for %s", symbol)
            return {"records": rec}
    except Exception as e:
        logger.debug("NSE live option chain failed: %s", e)
    return None


# ── Next expiry date ────────────────────────────────────────────────────────
# NSE/SEBI schedule effective Oct 2024 (verified from Upstox live data Jun 2026):
#   NIFTY 50  : weekly, every TUESDAY   (weekday=1)  — NSE (moved from Thursday)
#   SENSEX    : weekly, every THURSDAY  (weekday=3)  — BSE SENSEX
#   BANKNIFTY : monthly only (SEBI discontinued weekly BankNifty Oct 2024)
EXPIRY_WEEKDAY = {
    "NIFTY": 1,  # Tuesday
    "SENSEX": 3,  # Thursday
    "BANKNIFTY": 1,  # Tuesday (monthly only; fall back to Tuesday for UI calc)
}

# ── NSE 2025/2026 Trading Holidays ───────────────────────────────────────────
# Weekday-only holidays (weekends are already non-trading).
# Canonical copy lives in marketdata.expiry_calendar.NSE_HOLIDAYS — import it
# so the live option-chain expiry path cannot drift from the master calendar.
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


# ── Per-index IV correction vs India VIX ───────────────────────────────────
# Calibrated from real option chain data (May 2026):
#   NIFTY:    real IV/VIX ≈ 0.789  → multiplier 1.00 (base)
#   SENSEX:   real IV/VIX ≈ 0.843  → multiplier 1.09 (BSE options trade at higher IV)
INDEX_IV_MULT = {"NIFTY": 1.0, "SENSEX": 1.09}


def _vix_term_scale(dte: int) -> float:
    """Scale India VIX (30-day vol) to near-expiry option IV.
    Calibrated from real NSE market data May 2026:
      DTE=1: real ATM IV ≈ 18.8% vs VIX=17.0 → scale 1.10
      DTE=2-3: ≈ at par with VIX → scale 1.00
      DTE≤7: post-weekly window → 0.93
    """
    if dte <= 1:
        return 1.10  # expiry day/tomorrow — gamma + pin risk spikes IV well above VIX
    if dte <= 3:
        return 1.00  # weekly expiry window — at par with VIX
    if dte <= 7:
        return 0.93  # post-weekly, pre-monthly
    if dte <= 15:
        return 0.88
    if dte >= 30:
        return 0.84
    return round(0.88 - (dte - 15) / 15.0 * 0.04, 4)


def _last_tuesday_of_month(year: int, month: int) -> datetime.date:
    """Return the last Tuesday of the given month, adjusted for NSE holidays."""
    import calendar

    last_day = calendar.monthrange(year, month)[1]
    d = datetime.date(year, month, last_day)
    # Walk back to the last Tuesday (weekday=1)
    offset = (d.weekday() - 1) % 7
    raw = d - datetime.timedelta(days=offset)
    # If that Tuesday is an NSE holiday, shift to the previous trading day
    return _prev_trading_day(raw)


def _next_expiry(index: str, n: int = 0, from_date: datetime.date = None) -> datetime.date:
    """
    Return the nth-next expiry for the given index.
    n=0 → nearest upcoming expiry (or today if it is expiry day).
    Holiday-adjusted: if the computed expiry falls on a trading holiday,
    returns the previous trading day instead.
    from_date: reference date (default today) — needed when resolving
    backdated signals so DTE is computed as of the signal's day.
    """
    today = from_date or datetime.date.today()
    idx = (index or "NIFTY").upper()

    # BANKNIFTY is monthly-only (SEBI Oct 2024): last Tuesday of the month.
    # Weekly-Tuesday math here undervalued monthly options by weeks of theta
    # (resolution priced them near-worthless → fake losses).
    if idx == "BANKNIFTY":
        found = []
        year, month = today.year, today.month
        while len(found) <= n:
            exp = _last_tuesday_of_month(year, month)
            if exp >= today:
                found.append(exp)
            month += 1
            if month > 12:
                month, year = 1, year + 1
        return found[n]

    # Weekly (NIFTY=Tuesday, SENSEX=Thursday): the canonical calendar, which
    # also skips a holiday expiry weekday's already-expired contract (this
    # copy returned Mon 19 Oct on holiday Tue 20 Oct 2026).
    from marketdata.expiry_calendar import next_expiry

    return next_expiry(idx, n, today=today)


def _expiry_list(index: str, count: int = 4) -> List[str]:
    # BANKNIFTY is monthly-only (SEBI Oct 2024) — last Tuesday of each month
    if index.upper() == "BANKNIFTY":
        today = datetime.date.today()
        results = []
        year, month = today.year, today.month
        while len(results) < count:
            exp = _last_tuesday_of_month(year, month)
            if exp >= today:
                results.append(exp.strftime("%d-%b-%Y").upper())
            month += 1
            if month > 12:
                month = 1
                year += 1
        return results
    return [_next_expiry(index, n).strftime("%d-%b-%Y").upper() for n in range(count)]


# ── Black-Scholes pricing ───────────────────────────────────────────────────
def _norm_cdf(x: float) -> float:
    # Rational approximation (Abramowitz & Stegun 26.2.17) — no scipy needed
    t = 1 / (1 + 0.2316419 * abs(x))
    poly = t * (
        0.319381530
        + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429)))
    )
    p = 1 - (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * x * x) * poly
    return p if x >= 0 else 1 - p


def _bs_price(
    S: float, K: float, T: float, r: float, sigma: float
) -> Tuple[float, float, float]:
    """Returns (CE premium, PE premium, IV used)."""
    if T <= 0:
        T = 1 / 365
    try:
        d1 = (math.log(S / K) + (r + sigma**2 / 2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        ce = S * _norm_cdf(d1) - K * math.exp(-r * T) * _norm_cdf(d2)
        pe = K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)
        return max(0.05, round(ce, 2)), max(0.05, round(pe, 2)), round(sigma * 100, 2)
    except (ZeroDivisionError, ValueError):
        intrinsic_ce = max(0, S - K)
        intrinsic_pe = max(0, K - S)
        return max(0.05, intrinsic_ce), max(0.05, intrinsic_pe), round(sigma * 100, 2)


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def _bs_greeks(S: float, K: float, T: float, r: float, sigma: float) -> Dict:
    """
    Compute Black-Scholes Greeks for both CE and PE at one strike.
    Returns dict with ce_delta, pe_delta, gamma, ce_theta, pe_theta, vega.
    Theta is per-day; Vega is per 1% IV change.
    """
    if T <= 0:
        T = 1 / (365 * 8)  # ~1 hour remaining
    try:
        d1 = (math.log(S / K) + (r + sigma**2 / 2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        phi = _norm_pdf(d1)

        ce_delta = round(_norm_cdf(d1), 4)
        pe_delta = round(_norm_cdf(d1) - 1, 4)  # negative for puts
        gamma = round(phi / (S * sigma * math.sqrt(T)), 6)
        vega = round(S * phi * math.sqrt(T) * 0.01, 2)  # per 1% vol change

        # Theta per calendar day (annualised / 365)
        ce_theta = round(
            (
                -(S * phi * sigma) / (2 * math.sqrt(T))
                - r * K * math.exp(-r * T) * _norm_cdf(d2)
            )
            / 365,
            2,
        )
        pe_theta = round(
            (
                -(S * phi * sigma) / (2 * math.sqrt(T))
                + r * K * math.exp(-r * T) * _norm_cdf(-d2)
            )
            / 365,
            2,
        )
        return {
            "ce_delta": ce_delta,
            "pe_delta": pe_delta,
            "gamma": gamma,
            "ce_theta": ce_theta,
            "pe_theta": pe_theta,
            "vega": vega,
        }
    except Exception:
        return {
            "ce_delta": 0,
            "pe_delta": 0,
            "gamma": 0,
            "ce_theta": 0,
            "pe_theta": 0,
            "vega": 0,
        }


def _oi_model(
    spot: float, strike: float, step: float, atm: float, dte: int = 7
) -> Tuple[int, int]:
    """
    Realistic estimated OI for synthetic chain (NSE data unavailable).
    Scaled to match real NSE near-expiry NIFTY OI ranges (thousands, not millions).
    DTE-based scaling: ≤5 days → ~75k base, 6-14 days → ~400k, 15+ → ~2M.
    """
    dist = int(abs(strike - atm) / step)

    # Knuth multiplicative hash — cheap, reproducible, strike-dependent noise
    r = ((int(strike) * 2_654_435_761) & 0xFFFF_FFFF) / 0xFFFF_FFFF  # 0.0–1.0
    var = 0.75 + r * 0.50  # multiplier 0.75–1.25

    # DTE-based baseline to match real NSE OI ranges
    if dte <= 1:
        BASE = 50_000
    elif dte <= 5:
        BASE = 90_000
    elif dte <= 14:
        BASE = 400_000
    else:
        BASE = 2_000_000

    # OI peaks 1–2 strikes OTM (max-pain zone / write concentration)
    if dist == 0:
        scale = 0.90
    elif dist <= 2:
        scale = 1.25
    elif dist <= 4:
        scale = 0.80
    elif dist <= 6:
        scale = 0.50
    else:
        scale = 0.30

    base_oi = int(BASE * scale * var)

    if strike < atm:  # put wall — more PE OI below ATM
        put_oi = int(base_oi * 1.30)
        call_oi = int(base_oi * 0.60)
    elif strike > atm:  # call wall — more CE OI above ATM
        call_oi = int(base_oi * 1.30)
        put_oi = int(base_oi * 0.60)
    else:  # ATM — balanced with slight put premium
        call_oi = int(base_oi * 0.95)
        put_oi = int(base_oi * 1.05)
    return call_oi, put_oi


# ── Synthetic option chain ─────────────────────────────────────────────────
def _build_synthetic_chain(
    index: str, expiry: str
) -> Tuple[List[Dict], float, List[str], float, float, int, str]:
    spot, vix = _fetch_live_spot_and_vix(index)
    step = STEP_MAP.get(index.upper(), 50)

    # Guard: minimum VIX of 10 to avoid zero/near-zero sigma crashes
    vix = max(vix, 10.0)

    all_expiries = _expiry_list(index)
    if expiry not in all_expiries:
        expiry = all_expiries[0]
    try:
        exp_date = datetime.datetime.strptime(expiry, "%d-%b-%Y").date()
    except ValueError:
        exp_date = _next_expiry(index)

    today = datetime.date.today()

    # On weekends, real market prices reflect the last trading day (Friday).
    # Use Friday as the pricing reference so T matches how real premiums were set.
    wd = today.weekday()  # Mon=0 … Sat=5, Sun=6
    if wd == 5:  # Saturday → back to Friday
        pricing_date = today - datetime.timedelta(days=1)
    elif wd == 6:  # Sunday → back to Friday
        pricing_date = today - datetime.timedelta(days=2)
    else:
        pricing_date = today

    dte = (exp_date - pricing_date).days

    # Guard: negative DTE means this expiry has passed — fall back to next one
    if dte < 0:
        next_expiries = _expiry_list(index, count=6)
        for nxt in next_expiries:
            nxt_date = datetime.datetime.strptime(nxt, "%d-%b-%Y").date()
            if (nxt_date - pricing_date).days >= 0:
                expiry = nxt
                exp_date = nxt_date
                dte = (exp_date - pricing_date).days
                break

    if dte == 0:
        # Expiry day: use actual remaining trading hours for T, calibrated IV multiplier.
        # Market opens 9:15, closes 15:30 IST = 6.25 hrs total.
        # Real IV on expiry day ≈ VIX * 1.25–1.35 (calibrated from May 2026 data).
        import datetime as _dt2

        _ist = _dt2.timezone(_dt2.timedelta(hours=5, minutes=30))
        _now = _dt2.datetime.now(_ist)
        _close = _now.replace(hour=15, minute=30, second=0, microsecond=0)
        _open = _now.replace(hour=9, minute=15, second=0, microsecond=0)
        _remaining_hrs = max((_close - _now).total_seconds() / 3600, 0.25)
        T = _remaining_hrs / 8760
        # IV on expiry day rises intraday as time erodes; 1.30x VIX is reasonable mid-session
        pricing_sigma = (vix / 100) * 1.30
        display_iv_base = round(vix * 1.30, 1)
    else:
        T = max(dte, 0.5) / 365
        vix_scale = _vix_term_scale(dte)
        iv_mult = INDEX_IV_MULT.get(index.upper(), 1.0)
        pricing_sigma = (vix / 100) * vix_scale * iv_mult
        display_iv_base = round(vix * vix_scale * iv_mult, 1)

    atm = round(spot / step) * step
    strikes = [atm + i * step for i in range(-10, 11)]

    option_data = []
    total_call_oi, total_put_oi = 0, 0

    for K in strikes:
        ce_ltp, pe_ltp, _ = _bs_price(spot, K, T, RISK_FREE_RATE, pricing_sigma)

        # Vol skew: OTM puts trade at higher IV (put skew / fear premium)
        moneyness = (K - atm) / step  # negative = OTM put, positive = OTM call
        if moneyness < 0:
            iv = round(display_iv_base + abs(moneyness) * 0.8, 1)
        elif moneyness > 0:
            iv = round(display_iv_base + moneyness * 0.3, 1)
        else:
            iv = round(display_iv_base, 1)

        call_oi, put_oi = _oi_model(spot, K, step, atm, dte)
        total_call_oi += call_oi
        total_put_oi += put_oi

        greeks = _bs_greeks(spot, K, T, RISK_FREE_RATE, pricing_sigma)

        option_data.append(
            {
                "strikePrice": K,
                "call_ltp": ce_ltp,
                "call_oi": call_oi,
                "call_iv": iv,
                "put_ltp": pe_ltp,
                "put_oi": put_oi,
                "put_iv": iv,
                "call_volume": call_oi // 10,
                "put_volume": put_oi // 10,
                "straddle": round(ce_ltp + pe_ltp, 2),
                "ce_delta": greeks["ce_delta"],
                "pe_delta": greeks["pe_delta"],
                "gamma": greeks["gamma"],
                "ce_theta": greeks["ce_theta"],
                "pe_theta": greeks["pe_theta"],
                "vega": greeks["vega"],
                "dte": dte,
            }
        )

    # Max pain: strike that minimises total intrinsic loss to option buyers
    max_pain_strike = atm
    max_pain_val = float("inf")
    for k in strikes:
        total_loss = sum(
            max(0, k - row["strikePrice"]) * row["call_oi"]
            + max(0, row["strikePrice"] - k) * row["put_oi"]
            for row in option_data
        )
        if total_loss < max_pain_val:
            max_pain_val = total_loss
            max_pain_strike = k

    from mbie.pcr import compute_pcr as _canonical_pcr
    pcr = _canonical_pcr(total_put_oi, total_call_oi)
    note = (
        f"Synthetic chain — NSE API unavailable. "
        f"LTP via Black-Scholes (VIX={vix:.1f}%, spot={spot:,.0f}, "
        f"IV={display_iv_base:.1f}%, DTE={dte}). OI is model-estimated."
    )
    return option_data, spot, all_expiries, pcr, max_pain_strike, step, note


# ── Groww live data for SENSEX (BSE options) ───────────────────────────────
def _try_groww_sensex(
    expiry_str: str,
) -> Optional[Tuple[List[Dict], float, List[str], float, float, int, str]]:
    """Fetch real SENSEX option chain (LTP + OI + Greeks) from Groww BSE API."""
    try:
        from accounts.groww_data import fetch_groww_greeks
    except ImportError:
        return None

    try:
        expiry_date = datetime.datetime.strptime(expiry_str, "%d-%b-%Y").date()
    except ValueError:
        return None

    spot, _ = _fetch_live_spot_and_vix("SENSEX")
    if not spot:
        spot = 75300.0

    step = 100
    atm = round(spot / step) * step
    strikes = [atm + i * step for i in range(-10, 11)]

    greeks = fetch_groww_greeks("SENSEX", expiry_date, strikes)
    if not greeks:
        return None

    # Require at least one strike with real LTP to consider this "live"
    has_live_ltp = any(
        greeks.get(K, {}).get("ce", {}).get("ltp", 0) > 0 for K in strikes
    )

    # Groww returns a well-formed greeks dict keyed by every requested strike
    # even when the batch endpoint has no contracts for that expiry — every
    # value is then zero. Returning that chain short-circuited the remaining
    # fallbacks (NSE live → data_cache → synthetic) and every consumer saw
    # call_ltp=0 / call_iv=0 / put_oi=0 for the whole chain. With no real LTP
    # and no real IV there is nothing to price from, so bail out and let the
    # caller try the next source.
    has_real_greeks = any(
        greeks.get(K, {}).get(side, {}).get(field, 0)
        for K in strikes
        for side in ("ce", "pe")
        for field in ("ltp", "iv", "oi")
    )
    if not has_live_ltp and not has_real_greeks:
        logger.warning(
            "Groww returned no contracts for SENSEX %s — skipping to next source",
            expiry_str,
        )
        return None

    today = datetime.date.today()
    wd = today.weekday()
    if wd == 5:
        pricing_date = today - datetime.timedelta(days=1)
    elif wd == 6:
        pricing_date = today - datetime.timedelta(days=2)
    else:
        pricing_date = today
    dte = max((expiry_date - pricing_date).days, 0)

    option_data = []
    total_call_oi = 0
    total_put_oi = 0

    for K in strikes:
        row = greeks.get(K, {})
        ce = row.get("ce", {})
        pe = row.get("pe", {})

        call_ltp = ce.get("ltp", 0)
        put_ltp = pe.get("ltp", 0)
        call_oi = ce.get("oi", 0)
        put_oi = pe.get("oi", 0)
        call_iv = ce.get("iv", 0)
        put_iv = pe.get("iv", 0)

        # If LTP missing but IV available, compute via BS
        if (not call_ltp or not put_ltp) and (call_iv or put_iv):
            T = max(dte, 0.5) / 365
            sigma = ((call_iv or put_iv or 16.0)) / 100
            bs_ce, bs_pe, _ = _bs_price(spot, K, T, RISK_FREE_RATE, sigma)
            if not call_ltp:
                call_ltp = bs_ce
            if not put_ltp:
                put_ltp = bs_pe

        total_call_oi += call_oi
        total_put_oi += put_oi

        option_data.append(
            {
                "strikePrice": float(K),
                "call_ltp": round(float(call_ltp), 2),
                "call_oi": call_oi,
                "call_iv": round(float(call_iv), 2),
                "put_ltp": round(float(put_ltp), 2),
                "put_oi": put_oi,
                "put_iv": round(float(put_iv), 2),
                "call_volume": ce.get("volume", 0),
                "put_volume": pe.get("volume", 0),
                "straddle": round(float(call_ltp) + float(put_ltp), 2),
                "ce_delta": round(ce.get("delta", 0), 4),
                "pe_delta": round(pe.get("delta", 0), 4),
                "gamma": round(ce.get("gamma", 0), 6),
                "ce_theta": round(ce.get("theta", 0), 2),
                "pe_theta": round(pe.get("theta", 0), 2),
                "vega": round(ce.get("vega", 0), 2),
                "dte": dte,
            }
        )

    # Max pain
    max_pain_strike = float(atm)
    max_pain_val = float("inf")
    for k in [r["strikePrice"] for r in option_data]:
        total_loss = sum(
            max(0, k - r["strikePrice"]) * r["call_oi"]
            + max(0, r["strikePrice"] - k) * r["put_oi"]
            for r in option_data
        )
        if total_loss < max_pain_val:
            max_pain_val = total_loss
            max_pain_strike = k

    from mbie.pcr import compute_pcr as _canonical_pcr
    pcr = _canonical_pcr(total_put_oi, total_call_oi)
    all_expiries = _expiry_list("SENSEX", count=6)
    source = (
        "🟢 Live data from Groww BSE"
        if has_live_ltp
        else "🟡 Groww Greeks + BS pricing (BSE)"
    )
    note = f"{source} (spot={spot:,.0f}, DTE={dte})."
    return option_data, spot, all_expiries, pcr, max_pain_strike, step, note


def fetch_option_chain_cached(index: str = "NIFTY", ttl: int = 60):
    """fetch_option_chain with a short shared cache, for summary panels.

    The dashboard fetched NIFTY + SENSEX chains from NSE on every page load
    (~1.4 s per view, also after hours). Panels that only show walls / a few
    strikes can reuse a result up to ``ttl`` seconds old.
    """
    from django.core.cache import cache

    key = f"oc_summary:{(index or 'NIFTY').upper()}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    result = fetch_option_chain(index=index)
    if result and result[0]:
        cache.set(key, result, ttl)
    return result


# ── Main entry point ────────────────────────────────────────────────────────
def fetch_option_chain(
    index: str = "NIFTY",
    expiry: Optional[str] = None,
) -> Tuple[List[Dict], float, List[str], float, float, int, str]:
    """
    Returns (option_data, underlying, all_expiries, pcr, max_pain, step, note).
    Priority: Angel One SmartAPI → NSE live → Groww (SENSEX) → synthetic BS.
    """
    index = (index or "NIFTY").upper()
    if index not in STEP_MAP:
        index = "NIFTY"

    nse_symbol = NSE_SYMBOL_MAP.get(index, "NIFTY")

    all_expiries_default = _expiry_list(index)
    if not expiry:
        expiry = all_expiries_default[0]

    # ── Angel One SmartAPI (NIFTY) — highest priority ──
    if index in ("NIFTY",):
        try:
            from optionchain.angelone import fetch_angelone_option_chain

            ao_result = fetch_angelone_option_chain(index, expiry)
            if ao_result:
                return ao_result
        except Exception as e:
            logger.debug("Angel One fetch skipped: %s", e)

    # ── SENSEX: try Groww BSE data first (NSE has no SENSEX options) ──
    if index == "SENSEX":
        groww_result = _try_groww_sensex(expiry)
        if groww_result:
            return groww_result

    # ── Try NSE live (NIFTY / SENSEX) ──
    live_data = _try_nse_live(nse_symbol, expiry)
    if live_data:
        rec = live_data["records"]
        all_expiries = rec.get("expiryDates") or all_expiries_default
        underlying = float(rec.get("underlyingValue") or 0)
        step = STEP_MAP.get(index, 50)

        if not expiry and all_expiries:
            expiry = all_expiries[0]

        raw_data = [r for r in rec.get("data", []) if r.get("expiryDate") == expiry]

        option_data = []
        total_call_oi, total_put_oi = 0, 0

        for item in raw_data:
            ce = item.get("CE") or {}
            pe = item.get("PE") or {}
            call_oi = ce.get("openInterest", 0)
            put_oi = pe.get("openInterest", 0)
            strike = float(item.get("strikePrice", 0))
            total_call_oi += call_oi
            total_put_oi += put_oi

            option_data.append(
                {
                    "strikePrice": strike,
                    "call_ltp": ce.get("lastPrice", 0),
                    "call_oi": call_oi,
                    "call_iv": ce.get("impliedVolatility", 0),
                    "put_ltp": pe.get("lastPrice", 0),
                    "put_oi": put_oi,
                    "put_iv": pe.get("impliedVolatility", 0),
                    "call_volume": ce.get("totalTradedVolume", 0),
                    "put_volume": pe.get("totalTradedVolume", 0),
                }
            )

        # Max pain
        strikes_list = [r["strikePrice"] for r in option_data]
        max_pain_strike = underlying
        max_pain_val = float("inf")
        for k in strikes_list:
            total_loss = sum(
                max(0, k - r["strikePrice"]) * r["call_oi"]
                + max(0, r["strikePrice"] - k) * r["put_oi"]
                for r in option_data
            )
            if total_loss < max_pain_val:
                max_pain_val = total_loss
                max_pain_strike = k

        pcr = round(total_put_oi / max(total_call_oi, 1), 2)
        return (
            option_data,
            underlying,
            all_expiries,
            pcr,
            max_pain_strike,
            step,
            "🟢 Live data from NSE.",
        )

    # ── data_cache fallback (Angel One background cache — real LTP + OI) ──
    # Used after market close when live API calls fail but cache has today's data.
    try:
        from optionchain.data_cache import get as _dc_get

        _cached = _dc_get(index)
        _chain = _cached.get("chain") if _cached else None
        if _chain and isinstance(_chain, dict) and len(_chain) >= 5:
            step = STEP_MAP.get(index, 50)
            spot = float(_cached.get("spot") or 0)
            pcr_c = float(_cached.get("pcr") or 1.0)
            mp_c = float(_cached.get("max_pain") or 0)
            exp_c = _cached.get("expiry") or expiry
            ts_c = _cached.get("ts", "?")

            option_data = []
            for strike, row in sorted(_chain.items()):
                k = int(strike)
                option_data.append(
                    {
                        "strikePrice": k,
                        "call_ltp": float(row.get("ce") or row.get("call_ltp") or 0),
                        "call_oi": int(row.get("ce_oi") or row.get("call_oi") or 0),
                        "call_iv": float(row.get("ce_iv") or row.get("call_iv") or 0),
                        "put_ltp": float(row.get("pe") or row.get("put_ltp") or 0),
                        "put_oi": int(row.get("pe_oi") or row.get("put_oi") or 0),
                        "put_iv": float(row.get("put_iv") or 0),
                        "ce_delta": float(row.get("ce_delta") or 0),
                        "pe_delta": float(row.get("pe_delta") or 0),
                        "ce_theta": float(row.get("ce_theta") or 0),
                        "vega": float(row.get("vega") or 0),
                        "straddle": float(row.get("straddle") or 0),
                    }
                )
            if option_data and spot:
                all_exp = _expiry_list(index)
                src = _cached.get("source") or "live feed"
                note = (
                    f"🟢 Real OI + LTP from {src}. "
                    f"Last updated {ts_c} IST."
                )
                return option_data, spot, all_exp, pcr_c, mp_c, step, note
    except Exception as _ce:
        logger.debug("data_cache fallback failed: %s", _ce)

    # ── Synthetic fallback (Black-Scholes estimates) ──
    sensex_note = (
        "SENSEX options (BSE) — Groww unavailable. " if index == "SENSEX" else ""
    )
    result = _build_synthetic_chain(index, expiry)
    note = sensex_note + result[6]
    return result[0], result[1], result[2], result[3], result[4], result[5], note


# ── OI 4-Quadrant Pattern Classifier ─────────────────────────────────────────

def classify_oi_patterns(strikes: list) -> list:
    """
    Classify each option strike into one of the 4 OI quadrants using the
    relationship between OI change (chg_in_oi) and price change.

    Quadrant matrix:
      OI ↑  + Price ↑  → Long Build-up    (fresh longs added, bullish)
      OI ↑  + Price ↓  → Short Build-up   (fresh shorts added, bearish)
      OI ↓  + Price ↑  → Short Covering   (shorts exiting, bullish short-term)
      OI ↓  + Price ↓  → Long Unwinding   (longs exiting, bearish)
      OI ~0            → No Change        (negligible OI movement)

    Parameters:
        strikes: list of dicts from fetch_option_chain() — each dict has:
          {strike, ce_oi, ce_chg_oi, ce_ltp, pe_oi, pe_chg_oi, pe_ltp, ...}
          Also accepts raw dicts with keys: oi_change, price_change, side

    Returns:
        Same list with each dict extended by:
          {ce_pattern: str, ce_pattern_css: str,
           pe_pattern: str, pe_pattern_css: str}
    """
    _CSS = {
        "Long Build-up":  "text-green-400",
        "Short Build-up": "text-red-400",
        "Short Covering": "text-blue-400",
        "Long Unwinding": "text-amber-400",
        "No Change":      "text-gray-500",
    }

    def _classify(chg_oi: float, prev_ltp: float, curr_ltp: float) -> str:
        oi_up    = chg_oi > 0
        oi_down  = chg_oi < 0
        price_up = curr_ltp > prev_ltp
        price_dn = curr_ltp < prev_ltp
        # Require at least 0.5% price move to avoid noise
        price_chg_pct = abs(curr_ltp - prev_ltp) / (prev_ltp or 1) * 100
        if price_chg_pct < 0.5 and abs(chg_oi) < 500:
            return "No Change"
        if oi_up and price_up:
            return "Long Build-up"
        if oi_up and price_dn:
            return "Short Build-up"
        if oi_down and price_up:
            return "Short Covering"
        if oi_down and price_dn:
            return "Long Unwinding"
        return "No Change"

    result = []
    for row in strikes:
        row = dict(row)

        # CE side
        ce_chg  = float(row.get("ce_chg_oi") or row.get("ce_chg_in_oi") or 0)
        ce_prev = float(row.get("ce_prev_ltp") or row.get("ce_ltp") or 0)
        ce_curr = float(row.get("ce_ltp") or 0)
        ce_pat  = _classify(ce_chg, ce_prev, ce_curr)
        row["ce_pattern"]     = ce_pat
        row["ce_pattern_css"] = _CSS.get(ce_pat, "")

        # PE side
        pe_chg  = float(row.get("pe_chg_oi") or row.get("pe_chg_in_oi") or 0)
        pe_prev = float(row.get("pe_prev_ltp") or row.get("pe_ltp") or 0)
        pe_curr = float(row.get("pe_ltp") or 0)
        pe_pat  = _classify(pe_chg, pe_prev, pe_curr)
        row["pe_pattern"]     = pe_pat
        row["pe_pattern_css"] = _CSS.get(pe_pat, "")

        result.append(row)

    return result


def summarize_oi_patterns(classified_strikes: list) -> dict:
    """
    Aggregate 4-quadrant counts across all strikes.

    Returns:
        {
          "ce": {"Long Build-up": N, "Short Build-up": N, ...},
          "pe": {"Long Build-up": N, "Short Build-up": N, ...},
          "dominant_ce_pattern": str,
          "dominant_pe_pattern": str,
          "market_bias": "BULLISH" | "BEARISH" | "NEUTRAL",
        }
    """
    from collections import Counter

    ce_counts: Counter = Counter()
    pe_counts: Counter = Counter()
    for row in classified_strikes:
        cp = row.get("ce_pattern", "No Change")
        pp = row.get("pe_pattern", "No Change")
        if cp != "No Change":
            ce_counts[cp] += 1
        if pp != "No Change":
            pe_counts[pp] += 1

    dom_ce = ce_counts.most_common(1)[0][0] if ce_counts else "No Change"
    dom_pe = pe_counts.most_common(1)[0][0] if pe_counts else "No Change"

    _BULLISH = {"Long Build-up", "Short Covering"}
    _BEARISH = {"Short Build-up", "Long Unwinding"}

    ce_bull = sum(ce_counts.get(p, 0) for p in _BULLISH)
    ce_bear = sum(ce_counts.get(p, 0) for p in _BEARISH)
    pe_bull = sum(pe_counts.get(p, 0) for p in _BULLISH)
    pe_bear = sum(pe_counts.get(p, 0) for p in _BEARISH)

    total_bull = ce_bull + pe_bull
    total_bear = ce_bear + pe_bear

    if total_bull > total_bear * 1.5:
        bias = "BULLISH"
    elif total_bear > total_bull * 1.5:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL"

    return {
        "ce": dict(ce_counts),
        "pe": dict(pe_counts),
        "dominant_ce_pattern": dom_ce,
        "dominant_pe_pattern": dom_pe,
        "market_bias": bias,
    }
