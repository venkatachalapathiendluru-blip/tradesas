"""Dhan scrip-master resolution — Dhan's own numeric security_id for order placement.

Dhan orders require a numeric ``security_id`` from Dhan's scrip master (there is
no Upstox-style ``NSE_FO|46341`` key). The signal/execution layers work with the
platform index/strike/type tuple, so we download Dhan's public detailed master
(no auth), filter the index F&O rows, and cache a compact JSON on disk under
``<BASE_DIR>/data/dhan_master.json``.

No DB schema involved — a disk file plus an in-process parse cache, refreshed
daily by the ``refresh_instruments`` Celery task (8:45 AM) and lazily on first
miss. This keeps migration/schema risk at zero.
"""

import json
import logging
import os
from datetime import date, timedelta

from django.conf import settings

logger = logging.getLogger(__name__)

# Platform index → Dhan master UNDERLYING_SYMBOL
SYMBOL_MAP = {
    "NIFTY": "NIFTY",
    "BANKNIFTY": "BANKNIFTY",
    "SENSEX": "SENSEX",
    "FINNIFTY": "FINNIFTY",
    "MIDCPNIFTY": "MIDCPNIFTY",
}

# Dhan master EXCH_ID → dhanhq exchange_segment constant value
SEGMENT_MAP = {"NSE": "NSE_FNO", "BSE": "BSE_FNO"}

# Public Dhan detailed master (contains F&O rows; the compact one has none)
_DETAILED_CSV_URL = "https://images.dhan.co/api-data/api-scrip-master-detailed.csv"

# Master is only re-downloaded when missing or older than this (seconds)
_STALE_SECONDS = 6 * 3600

_usecols = [
    "EXCH_ID",
    "SEGMENT",
    "SECURITY_ID",
    "INSTRUMENT",
    "UNDERLYING_SYMBOL",
    "SM_EXPIRY_DATE",
    "STRIKE_PRICE",
    "OPTION_TYPE",
    "LOT_SIZE",
]

_cache = {"recs": None, "mtime": None}


def _cache_path() -> str:
    return os.path.join(str(settings.BASE_DIR), "data", "dhan_master.json")


def _filter_records(df) -> list[dict]:
    symbols = set(SYMBOL_MAP.values())
    out = []
    for _, r in df.iterrows():
        exch = str(r.get("EXCH_ID") or "").strip()
        seg = str(r.get("SEGMENT") or "").strip()
        instr = str(r.get("INSTRUMENT") or "").strip()
        symbol = str(r.get("UNDERLYING_SYMBOL") or "").strip()
        seg_code = SEGMENT_MAP.get(exch)
        if not seg_code or seg != "D":
            continue
        if instr not in ("OPTIDX", "FUTIDX"):
            continue
        if symbol not in symbols:
            continue
        expiry = str(r.get("SM_EXPIRY_DATE") or "")[:10]
        strike_raw = r.get("STRIKE_PRICE")
        lot_raw = r.get("LOT_SIZE")
        try:
            strike = float(strike_raw) if strike_raw not in (None, "", "nan") else None
        except (TypeError, ValueError):
            strike = None
        if strike is None:
            continue
        out.append(
            {
                "seg": seg_code,
                "sym": symbol,
                "exp": expiry,
                "strike": strike,
                "opt": (str(r.get("OPTION_TYPE") or "") or "XX").upper(),
                "id": str(r.get("SECURITY_ID") or "").strip(),
                "lot": str(lot_raw or ""),
            }
        )
    return out


def refresh_dhan_master(force: bool = False) -> bool:
    """Download + cache the Dhan detailed master. Skips when fresh unless forced.

    Returns True if a usable master file exists after the call.
    """
    import pandas as pd
    import requests

    try:
        path = _cache_path()
        if not force and os.path.exists(path):
            age = date.today() - date.fromtimestamp(os.path.getmtime(path))
            if age < timedelta(seconds=_STALE_SECONDS):
                _load()
                return _cache["recs"] is not None
        resp = requests.get(_DETAILED_CSV_URL, timeout=120)
        resp.raise_for_status()
        # Read only the columns we need — keeps the 35 MB file parse ~1s.
        df = pd.read_csv(
            __import__("io").BytesIO(resp.content),
            usecols=_usecols,
            dtype=str,
        )
        recs = _filter_records(df)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump(recs, fh)
        _cache["recs"] = recs
        _cache["mtime"] = os.path.getmtime(path)
        logger.info("Dhan master cached: %d index F&O rows (%s)", len(recs), path)
        return True
    except Exception as exc:
        logger.warning("Dhan master refresh failed: %s", exc)
        return _cache["recs"] is not None


def _load():
    if _cache["recs"] is not None:
        return _cache["recs"]
    path = _cache_path()
    try:
        with open(path) as fh:
            _cache["recs"] = json.load(fh)
    except Exception as exc:
        logger.warning("Dhan master cache unreadable (%s): %s", path, exc)
        _cache["recs"] = []
    return _cache["recs"]


def find_dhan_instrument(index: str, strike: float, option_type: str, expiry=None):
    """Return (security_id, exchange_segment, lot_size) for Dhan order placement.

    Callers should treat a (None, None, None) result as "not in master" — in a
    live path that means refresh the master once and retry before giving up.
    """
    recs = _load()
    if not recs:
        return None, None, None
    symbol = SYMBOL_MAP.get(index.upper())
    want_strike = float(strike)
    want_type = (option_type or "CE").upper()
    matches = [
        r
        for r in recs
        if r["sym"] == symbol
        and r["opt"] == want_type
        and abs(r["strike"] - want_strike) < 1e-6
    ]
    if not matches:
        return None, None, None
    today = date.today().isoformat()
    if expiry:
        want_exp = str(expiry)[:10]
        exact = [r for r in matches if r["exp"] == want_exp]
        if exact:
            matches = exact
        else:
            future = [r for r in matches if r["exp"] >= want_exp]
            if future:
                matches = future
    # Auto expiry: prefer contracts that expire strictly AFTER today — a
    # contract expiring later today is not a fresh-order target.
    future = [r for r in matches if r["exp"] > today]
    if not future:
        future = [r for r in matches if r["exp"] >= today]
    if future:
        matches = future
    best = min(matches, key=lambda r: r["exp"])
    return best["id"], best["seg"], best["lot"]