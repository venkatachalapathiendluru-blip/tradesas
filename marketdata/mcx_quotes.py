"""Live MCX crude oil (₹/barrel) from Upstox — display only.

The nearest CRUDEOIL futures contract is looked up in Upstox's public MCX
instrument file (the same assets host instrument_lookup uses for NSE/BSE) and
quoted with the platform data token. Returns None when Upstox is not logged in
or unreachable; callers treat that as "no data".
"""
from __future__ import annotations

import datetime as _dt
import gzip
import json
import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

MCX_URL = "https://assets.upstox.com/market-quote/instruments/exchange/MCX.json.gz"
_KEY_CACHE = "mcx:crude_fut_key:v1"
_QUOTE_CACHE = "mcx:crude_quote:v1"


def _nearest_crude_key():
    hit = cache.get(_KEY_CACHE)
    if hit:
        return hit
    try:
        import requests

        rows = json.loads(gzip.decompress(requests.get(MCX_URL, timeout=30).content))
    except Exception as exc:
        logger.warning("MCX instruments download failed: %s", exc)
        return None
    today = _dt.date.today()
    futs = sorted(
        (r for r in rows if r.get("instrument_type") == "FUT" and r.get("underlying_symbol") == "CRUDEOIL"
         and r.get("expiry") and _dt.date.fromtimestamp(r["expiry"] / 1000) >= today),
        key=lambda r: r["expiry"],
    )
    if not futs:
        return None
    f = futs[0]
    # Roll a day before expiry — the expiring contract goes illiquid
    if _dt.date.fromtimestamp(f["expiry"] / 1000) <= today + _dt.timedelta(days=1) and len(futs) > 1:
        f = futs[1]
    out = {"key": f["instrument_key"], "symbol": f.get("trading_symbol", "CRUDEOIL FUT")}
    cache.set(_KEY_CACHE, out, 12 * 3600)
    return out


def crude_quote():
    """{price, chg, pct, symbol, at} for MCX crude (₹/bbl), or None."""
    hit = cache.get(_QUOTE_CACHE)
    if hit:
        return hit
    inst = _nearest_crude_key()
    if not inst:
        return None
    try:
        from optionchain.upstox import BASE_URL, _headers, _session

        hdrs = _headers()
        if not hdrs:
            return None
        raw = _session().get(f"{BASE_URL}/market-quote/quotes",
                             params=[("instrument_key", inst["key"])], headers=hdrs, timeout=6).json()
        if raw.get("status") != "success" or not raw.get("data"):
            return None
        q = next(iter(raw["data"].values()))
        ltp = float(q.get("last_price") or 0)
        if not ltp:
            return None
        chg = float(q.get("net_change") or 0)
        prev = ltp - chg
        ts = str(q.get("timestamp") or "")
        out = {
            "price": round(ltp, 1), "chg": round(chg, 1),
            "pct": round(chg / prev * 100, 2) if prev else 0.0,
            "symbol": inst["symbol"], "at": ts[11:16] if len(ts) >= 16 else "",
        }
        cache.set(_QUOTE_CACHE, out, 120)
        return out
    except Exception as exc:
        logger.debug("MCX crude quote failed: %s", exc)
        return None
