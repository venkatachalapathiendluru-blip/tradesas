"""
autotrade/futures_config.py — Single source of truth for futures instrument metadata.

All files that previously defined their own FUTURES_META dict import from here.
Correct values as of 2026 (SEBI Oct-2024 circular lot-size revisions):

    NIFTY 50     : 65 lots  (revised from 75)
    BANKNIFTY    : 30 lots  (weekly discontinued, monthly only)
    SENSEX       : 20 lots
    FINNIFTY     : 40 lots  (revised; weekly discontinued)
    MIDCPNIFTY   : 75 lots

Admin overrides are read from IndexConfig DB model when available.
Call get_futures_config(instrument) for runtime-safe access.
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Canonical instrument metadata
# ---------------------------------------------------------------------------
# Keys match the internal instrument name convention: "<INDEX>_FUT"
# margin_pct: approximate SPAN initial margin as % of contract value (varies by exchange)
# tick_size: minimum price movement
# exchange: "NSE_FO" for NSE, "BSE_FO" for BSE

FUTURES_CONFIG: dict[str, dict] = {
    "NIFTY_FUT": {
        "index": "NIFTY",
        "lot_size": 65,
        "tick_size": 0.05,
        "margin_pct": 0.10,
        "exchange": "NSE_FO",
        "expiry_cycle": "weekly",   # NIFTY: Tuesday weekly
        "expiry_day": "Tuesday",
        "currency": "INR",
    },
    "BANKNIFTY_FUT": {
        "index": "BANKNIFTY",
        "lot_size": 30,
        "tick_size": 0.05,
        "margin_pct": 0.12,
        "exchange": "NSE_FO",
        "expiry_cycle": "monthly",  # BANKNIFTY: last Thursday monthly (SEBI Oct-2024)
        "expiry_day": "Thursday",
        "currency": "INR",
    },
    "SENSEX_FUT": {
        "index": "SENSEX",
        "lot_size": 20,
        "tick_size": 0.05,
        "margin_pct": 0.10,
        "exchange": "BSE_FO",
        "expiry_cycle": "weekly",   # SENSEX: Thursday weekly
        "expiry_day": "Thursday",
        "currency": "INR",
    },
    "FINNIFTY_FUT": {
        "index": "FINNIFTY",
        "lot_size": 40,
        "tick_size": 0.05,
        "margin_pct": 0.11,
        "exchange": "NSE_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Tuesday",
        "currency": "INR",
    },
    "MIDCPNIFTY_FUT": {
        "index": "MIDCPNIFTY",
        "lot_size": 75,
        "tick_size": 0.05,
        "margin_pct": 0.12,
        "exchange": "NSE_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Monday",
        "currency": "INR",
    },
}

# Backward-compat alias — old code imported FUTURES_META
FUTURES_META: dict[str, dict] = {k: v for k, v in FUTURES_CONFIG.items()}

# All valid instrument names
ALL_FUTURES = list(FUTURES_CONFIG.keys())


def get_futures_config(instrument: str) -> dict:
    """
    Return metadata for a futures instrument.

    Tries IndexConfig DB model first (admin-editable, immediate effect).
    Falls back to FUTURES_CONFIG defaults.

    Args:
        instrument: e.g. "NIFTY_FUT", "BANKNIFTY_FUT"

    Returns:
        dict with lot_size, tick_size, margin_pct, exchange, expiry_cycle, etc.
    """
    cfg = FUTURES_CONFIG.get(instrument)
    if not cfg:
        logger.warning("Unknown futures instrument: %s — using NIFTY_FUT defaults", instrument)
        cfg = FUTURES_CONFIG["NIFTY_FUT"]

    # Try DB override for lot_size (IndexConfig stores options lot size; reuse for futures)
    try:
        index_name = cfg.get("index", instrument.replace("_FUT", ""))
        from marketdata.models import get_index_config
        db_cfg = get_index_config(index_name)
        if db_cfg and db_cfg.get("lot_size"):
            cfg = dict(cfg)
            cfg["lot_size"] = db_cfg["lot_size"]
    except Exception:
        pass  # DB not available — use hardcoded defaults

    return cfg


def lot_size(instrument: str) -> int:
    """Convenience: return lot size for an instrument."""
    return get_futures_config(instrument)["lot_size"]


def margin_pct(instrument: str) -> float:
    """Convenience: return margin % for an instrument."""
    return get_futures_config(instrument)["margin_pct"]


def compute_required_margin(instrument: str, lots: int, price: float) -> float:
    """
    Estimate SPAN + Exposure margin for a futures position.
    Uses margin_pct × contract_value × 1.15 safety buffer.

    Args:
        instrument: e.g. "NIFTY_FUT"
        lots: number of lots
        price: entry price (futures LTP)

    Returns:
        Estimated margin in INR (rounded to 2 decimal places)
    """
    cfg = get_futures_config(instrument)
    ls = cfg["lot_size"]
    m_pct = cfg["margin_pct"]
    contract_value = price * lots * ls
    return round(contract_value * m_pct * 1.15, 2)


def instrument_from_index(index: str) -> Optional[str]:
    """
    Return the futures instrument key for a given index name.
    e.g. "NIFTY" → "NIFTY_FUT", "BANKNIFTY" → "BANKNIFTY_FUT"
    """
    key = f"{index.upper()}_FUT"
    return key if key in FUTURES_CONFIG else None
