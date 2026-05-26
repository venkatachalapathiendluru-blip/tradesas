"""Free live market data providers (NSE primary, Yahoo fallback)."""

from __future__ import annotations

import logging
import os
from typing import Dict, Iterable, Optional

import requests
from requests.adapters import HTTPAdapter, Retry
try:
    import yfinance as yf
except Exception:
    yf = None

logger = logging.getLogger(__name__)

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}

NSE_ALL_INDICES_API = "https://www.nseindia.com/api/allIndices"
NSE_INDEX_API = "https://www.nseindia.com/api/equity-stockIndices?index={index}"
NSE_OPTION_CHAIN_PAGE = "https://www.nseindia.com/option-chain"

# allIndices name → INDEX key mapping
NSE_ALL_INDICES_NAME = {
    "NIFTY": "NIFTY 50",
    "BANKNIFTY": "NIFTY BANK",
    "SENSEX": "S&P BSE SENSEX",
}

INDEX_TO_NSE = {
    "NIFTY": "NIFTY%2050",
    "SENSEX": "S%26P%20BSE%20SENSEX",
    "BANKNIFTY": "NIFTY%20BANK",
}

INDEX_TO_YAHOO = {
    "NIFTY": "^NSEI",
    "SENSEX": "^BSESN",
    "BANKNIFTY": "^NSEBANK",
}

DEMO_QUOTES = {
    "NIFTY": {"price": 22485.75, "change": 142.3, "change_pct": 0.64},
    "SENSEX": {"price": 73984.15, "change": 468.25, "change_pct": 0.64},
    "BANKNIFTY": {"price": 48672.8, "change": 355.4, "change_pct": 0.74},
}


def _nse_session() -> requests.Session:
    session = requests.Session()
    retries = Retry(total=2, backoff_factor=0.4, status_forcelist=[429, 500, 502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retries))
    session.headers.update(NSE_HEADERS)
    try:
        # Warm-up for cookies required by NSE edge protections.
        session.get("https://www.nseindia.com", timeout=1.5)
    except Exception:
        pass
    return session


def _normalize_quote(last: float, change: float, change_pct: float, source: str,
                     open_=None, high=None, low=None, prev_close=None) -> Dict:
    direction = "up" if change > 0 else "down" if change < 0 else "neutral"
    return {
        "price": round(float(last), 2),
        "change": round(float(change), 2),
        "change_pct": round(float(change_pct), 2),
        "direction": direction,
        "source": source,
        "open": round(float(open_), 2) if open_ is not None else None,
        "high": round(float(high), 2) if high is not None else None,
        "low": round(float(low), 2) if low is not None else None,
        "prev_close": round(float(prev_close), 2) if prev_close is not None else None,
    }


def get_index_quote(index: str) -> Dict:
    """Return index quote from free sources with NSE primary."""
    idx = (index or "NIFTY").upper()

    if os.getenv("USE_DEMO_QUOTES", "").lower() in {"1", "true", "yes"}:
        demo_quote = DEMO_QUOTES.get(idx)
        if demo_quote:
            return _normalize_quote(
                demo_quote["price"],
                demo_quote["change"],
                demo_quote["change_pct"],
                "demo",
            )

    # SENSEX Primary: BSE India API (real-time, no delay)
    if idx == "SENSEX":
        try:
            bse_url = "https://api.bseindia.com/BseIndiaAPI/api/getScripHeaderData/w?Debtflag=&scripcode=1&seriesid="
            bse_headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://www.bseindia.com/",
                "Origin": "https://www.bseindia.com",
            }
            resp = requests.get(bse_url, headers=bse_headers, timeout=5)
            resp.raise_for_status()
            d = resp.json()
            ltp_data = d.get("CurrRate", {})
            ltp = ltp_data.get("LTP", "")
            chg = ltp_data.get("Chg", "0")
            pchg = ltp_data.get("PcChg", "0")
            if ltp:
                price_f = float(str(ltp).replace(",", ""))
                chg_f   = float(str(chg).replace(",", ""))
                pct_f   = float(str(pchg).replace(",", ""))
                prev_close = round(price_f - chg_f, 2)
                return _normalize_quote(price_f, chg_f, pct_f, "bse_api",
                                        prev_close=prev_close)
        except Exception as exc:
            logger.debug("BSE API fetch failed for SENSEX: %s", exc)

    # Primary: NSE allIndices (no cookie warmup needed, fast and reliable)
    all_idx_name = NSE_ALL_INDICES_NAME.get(idx)
    if all_idx_name and idx != "SENSEX":
        try:
            session = requests.Session()
            session.headers.update(NSE_HEADERS)
            resp = session.get(NSE_ALL_INDICES_API, timeout=4)
            resp.raise_for_status()
            rows = resp.json().get("data") or []
            row = next((r for r in rows if r.get("index") == all_idx_name), None)
            if row:
                last = row.get("last")
                change = row.get("variation") or row.get("change")
                change_pct = row.get("percentChange") or row.get("pChange")
                if last:
                    return _normalize_quote(
                        last, change or 0, change_pct or 0, "nse_all",
                        open_=row.get("open"), high=row.get("high"),
                        low=row.get("low"), prev_close=row.get("previousClose"),
                    )
        except Exception as exc:
            logger.debug("NSE allIndices fetch failed for %s: %s", idx, exc)

    y_symbol = INDEX_TO_YAHOO.get(idx)
    if y_symbol and yf is not None:
        try:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                fi = yf.Ticker(y_symbol).fast_info
                last = getattr(fi, "last_price", None)
                prev = getattr(fi, "previous_close", None)
                if last:
                    change = (last - prev) if prev else 0
                    change_pct = (change / prev * 100) if prev else 0
                    return _normalize_quote(
                        last, change, change_pct, "yfinance",
                        open_=getattr(fi, "open", None),
                        high=getattr(fi, "day_high", None),
                        low=getattr(fi, "day_low", None),
                        prev_close=prev,
                    )
        except Exception as exc:
            logger.debug("Yahoo fast_info failed for %s: %s", idx, exc)

    demo_quote = DEMO_QUOTES.get(idx)
    if demo_quote:
        logger.info("Falling back to demo quote for %s", idx)
        return _normalize_quote(
            demo_quote["price"],
            demo_quote["change"],
            demo_quote["change_pct"],
            "demo",
        )

    return {
        "price": 0.0,
        "change": 0.0,
        "change_pct": 0.0,
        "direction": "neutral",
        "source": "none",
    }


def get_last_price(index: str = "NIFTY") -> Optional[float]:
    quote = get_index_quote(index)
    price = quote.get("price", 0.0)
    return float(price) if price else None


def get_multi_quotes(indices: Iterable[str]) -> Dict[str, Dict]:
    out: Dict[str, Dict] = {}
    for idx in indices:
        out[idx] = get_index_quote(idx)
    return out
