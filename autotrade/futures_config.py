"""
autotrade/futures_config.py — Single source of truth for futures instrument metadata.

Covers four categories:
  1. Index futures   — NIFTY, BANKNIFTY, SENSEX, FINNIFTY, MIDCPNIFTY
  2. Stock futures   — top 20 NSE F&O stocks (Phase 2)
  3. MCX commodities — Gold, Silver, Crude Oil, Copper (Phase 2)
  4. Currency futures — USDINR, EURINR, GBPINR (Phase 2)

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
# 1. Index Futures
# ---------------------------------------------------------------------------
# margin_pct: approximate SPAN initial margin as % of contract value
# tick_size: minimum price movement
# exchange: Upstox segment prefix (NSE_FO / BSE_FO / MCX_FO / CDS_FO)

FUTURES_CONFIG: dict[str, dict] = {
    "NIFTY_FUT": {
        "index": "NIFTY",
        "lot_size": 65,
        "tick_size": 0.05,
        "margin_pct": 0.10,
        "exchange": "NSE_FO",
        "expiry_cycle": "weekly",
        "expiry_day": "Tuesday",
        "currency": "INR",
        "category": "index",
        "display_name": "Nifty 50",
        "yf_ticker": "^NSEI",
    },
    "BANKNIFTY_FUT": {
        "index": "BANKNIFTY",
        "lot_size": 30,
        "tick_size": 0.05,
        "margin_pct": 0.12,
        "exchange": "NSE_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Thursday",
        "currency": "INR",
        "category": "index",
        "display_name": "Bank Nifty",
        "yf_ticker": "^NSEBANK",
    },
    "SENSEX_FUT": {
        "index": "SENSEX",
        "lot_size": 20,
        "tick_size": 0.05,
        "margin_pct": 0.10,
        "exchange": "BSE_FO",
        "expiry_cycle": "weekly",
        "expiry_day": "Thursday",
        "currency": "INR",
        "category": "index",
        "display_name": "Sensex",
        "yf_ticker": "^BSESN",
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
        "category": "index",
        "display_name": "Fin Nifty",
        "yf_ticker": "NIFTY_FIN_SERVICE.NS",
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
        "category": "index",
        "display_name": "MidCap Nifty",
        "yf_ticker": "NIFTY_MIDCAP_SELECT.NS",
    },
}

# ---------------------------------------------------------------------------
# 2. Stock Futures — top 20 NSE F&O stocks (2026 lot sizes)
# ---------------------------------------------------------------------------
# Lot sizes from NSE F&O bhavcopy; verify at nseindia.com before live trading.
STOCK_FUTURES_CONFIG: dict[str, dict] = {
    "RELIANCE_FUT":   {"sym": "RELIANCE",   "lot_size": 250,  "margin_pct": 0.15, "sector": "Energy",    "yf_ticker": "RELIANCE.NS"},
    "HDFCBANK_FUT":   {"sym": "HDFCBANK",   "lot_size": 550,  "margin_pct": 0.15, "sector": "Banking",   "yf_ticker": "HDFCBANK.NS"},
    "ICICIBANK_FUT":  {"sym": "ICICIBANK",  "lot_size": 700,  "margin_pct": 0.15, "sector": "Banking",   "yf_ticker": "ICICIBANK.NS"},
    "INFY_FUT":       {"sym": "INFY",       "lot_size": 400,  "margin_pct": 0.15, "sector": "IT",        "yf_ticker": "INFY.NS"},
    "TCS_FUT":        {"sym": "TCS",        "lot_size": 175,  "margin_pct": 0.15, "sector": "IT",        "yf_ticker": "TCS.NS"},
    "BHARTIARTL_FUT": {"sym": "BHARTIARTL", "lot_size": 500,  "margin_pct": 0.15, "sector": "Telecom",   "yf_ticker": "BHARTIARTL.NS"},
    "KOTAKBANK_FUT":  {"sym": "KOTAKBANK",  "lot_size": 400,  "margin_pct": 0.15, "sector": "Banking",   "yf_ticker": "KOTAKBANK.NS"},
    "AXISBANK_FUT":   {"sym": "AXISBANK",   "lot_size": 625,  "margin_pct": 0.15, "sector": "Banking",   "yf_ticker": "AXISBANK.NS"},
    "SBIN_FUT":       {"sym": "SBIN",       "lot_size": 1500, "margin_pct": 0.14, "sector": "Banking",   "yf_ticker": "SBIN.NS"},
    "MARUTI_FUT":     {"sym": "MARUTI",     "lot_size": 100,  "margin_pct": 0.15, "sector": "Auto",      "yf_ticker": "MARUTI.NS"},
    "BAJFINANCE_FUT": {"sym": "BAJFINANCE", "lot_size": 125,  "margin_pct": 0.15, "sector": "NBFC",      "yf_ticker": "BAJFINANCE.NS"},
    "WIPRO_FUT":      {"sym": "WIPRO",      "lot_size": 1500, "margin_pct": 0.15, "sector": "IT",        "yf_ticker": "WIPRO.NS"},
    "TATAMOTORS_FUT": {"sym": "TATAMOTORS", "lot_size": 1425, "margin_pct": 0.15, "sector": "Auto",      "yf_ticker": "TATAMOTORS.NS"},
    "SUNPHARMA_FUT":  {"sym": "SUNPHARMA",  "lot_size": 350,  "margin_pct": 0.15, "sector": "Pharma",    "yf_ticker": "SUNPHARMA.NS"},
    "TATASTEEL_FUT":  {"sym": "TATASTEEL",  "lot_size": 5500, "margin_pct": 0.14, "sector": "Metals",    "yf_ticker": "TATASTEEL.NS"},
    "HINDUNILVR_FUT": {"sym": "HINDUNILVR", "lot_size": 300,  "margin_pct": 0.15, "sector": "FMCG",      "yf_ticker": "HINDUNILVR.NS"},
    "ONGC_FUT":       {"sym": "ONGC",       "lot_size": 1925, "margin_pct": 0.14, "sector": "Energy",    "yf_ticker": "ONGC.NS"},
    "ADANIENT_FUT":   {"sym": "ADANIENT",   "lot_size": 625,  "margin_pct": 0.18, "sector": "Infra",     "yf_ticker": "ADANIENT.NS"},
    "LT_FUT":         {"sym": "LT",         "lot_size": 375,  "margin_pct": 0.15, "sector": "Infra",     "yf_ticker": "LT.NS"},
    "NTPC_FUT":       {"sym": "NTPC",       "lot_size": 3750, "margin_pct": 0.14, "sector": "Power",     "yf_ticker": "NTPC.NS"},
}
# Enrich stock futures with common fields
for _k, _v in STOCK_FUTURES_CONFIG.items():
    _v.setdefault("tick_size", 0.05)
    _v.setdefault("exchange", "NSE_FO")
    _v.setdefault("expiry_cycle", "monthly")
    _v.setdefault("expiry_day", "Thursday")
    _v.setdefault("currency", "INR")
    _v.setdefault("category", "stock")
    _v.setdefault("display_name", _v["sym"])
    _v.setdefault("index", _v["sym"])

# ---------------------------------------------------------------------------
# 3. MCX Commodity Futures
# ---------------------------------------------------------------------------
# MCX market hours: 9:00 AM – 11:30 PM IST (extended; night session ends 11:30 PM)
# Lot sizes and units from MCX website (2026)
MCX_CONFIG: dict[str, dict] = {
    "GOLD_MCX": {
        "sym": "GOLD",
        "lot_size": 100,        # 100 grams per lot
        "tick_size": 1.0,
        "margin_pct": 0.04,    # ~4% SPAN
        "exchange": "MCX_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",
        "currency": "INR",
        "category": "commodity",
        "display_name": "Gold (MCX)",
        "unit": "grams",
        "yf_ticker": "GC=F",   # COMEX proxy; MCX price differs by ₹/g
    },
    "GOLDM_MCX": {
        "sym": "GOLDM",
        "lot_size": 10,         # 10 grams (mini contract)
        "tick_size": 1.0,
        "margin_pct": 0.04,
        "exchange": "MCX_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",
        "currency": "INR",
        "category": "commodity",
        "display_name": "Gold Mini (MCX)",
        "unit": "grams",
        "yf_ticker": "GC=F",
    },
    "SILVER_MCX": {
        "sym": "SILVER",
        "lot_size": 30000,      # 30 kg per lot
        "tick_size": 1.0,
        "margin_pct": 0.05,
        "exchange": "MCX_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",
        "currency": "INR",
        "category": "commodity",
        "display_name": "Silver (MCX)",
        "unit": "grams",
        "yf_ticker": "SI=F",
    },
    "SILVERM_MCX": {
        "sym": "SILVERM",
        "lot_size": 5000,       # 5 kg (mini)
        "tick_size": 1.0,
        "margin_pct": 0.05,
        "exchange": "MCX_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",
        "currency": "INR",
        "category": "commodity",
        "display_name": "Silver Mini (MCX)",
        "unit": "grams",
        "yf_ticker": "SI=F",
    },
    "CRUDEOIL_MCX": {
        "sym": "CRUDEOIL",
        "lot_size": 100,        # 100 barrels per lot
        "tick_size": 1.0,
        "margin_pct": 0.07,
        "exchange": "MCX_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Monday",  # 3rd Monday (or prev business day)
        "currency": "INR",
        "category": "commodity",
        "display_name": "Crude Oil (MCX)",
        "unit": "barrels",
        "yf_ticker": "CL=F",
    },
    "COPPER_MCX": {
        "sym": "COPPER",
        "lot_size": 2500,       # 2.5 MT per lot (price per kg)
        "tick_size": 0.05,
        "margin_pct": 0.05,
        "exchange": "MCX_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",
        "currency": "INR",
        "category": "commodity",
        "display_name": "Copper (MCX)",
        "unit": "kg",
        "yf_ticker": "HG=F",
    },
    "NATURALGAS_MCX": {
        "sym": "NATURALGAS",
        "lot_size": 1250,       # 1,250 mmBtu per lot
        "tick_size": 0.10,
        "margin_pct": 0.08,
        "exchange": "MCX_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Monday",
        "currency": "INR",
        "category": "commodity",
        "display_name": "Natural Gas (MCX)",
        "unit": "mmBtu",
        "yf_ticker": "NG=F",
    },
}

# ---------------------------------------------------------------------------
# 4. Currency Futures (NSE CDS segment)
# ---------------------------------------------------------------------------
# Market hours: 9:00 AM – 5:00 PM IST (no night session for currencies on NSE)
CURRENCY_CONFIG: dict[str, dict] = {
    "USDINR_FUT": {
        "sym": "USDINR",
        "lot_size": 1000,       # 1,000 USD per lot; P&L in INR
        "tick_size": 0.0025,
        "margin_pct": 0.02,    # ~2% for currency
        "exchange": "CDS_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",  # Last Friday of the month
        "currency": "INR",
        "category": "currency",
        "display_name": "USD/INR",
        "yf_ticker": "USDINR=X",
    },
    "EURINR_FUT": {
        "sym": "EURINR",
        "lot_size": 1000,       # 1,000 EUR per lot
        "tick_size": 0.0025,
        "margin_pct": 0.02,
        "exchange": "CDS_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",
        "currency": "INR",
        "category": "currency",
        "display_name": "EUR/INR",
        "yf_ticker": "EURINR=X",
    },
    "GBPINR_FUT": {
        "sym": "GBPINR",
        "lot_size": 1000,       # 1,000 GBP per lot
        "tick_size": 0.0025,
        "margin_pct": 0.02,
        "exchange": "CDS_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",
        "currency": "INR",
        "category": "currency",
        "display_name": "GBP/INR",
        "yf_ticker": "GBPINR=X",
    },
    "JPYINR_FUT": {
        "sym": "JPYINR",
        "lot_size": 100000,     # 100,000 JPY per lot (price quoted per 100 JPY)
        "tick_size": 0.0025,
        "margin_pct": 0.02,
        "exchange": "CDS_FO",
        "expiry_cycle": "monthly",
        "expiry_day": "Friday",
        "currency": "INR",
        "category": "currency",
        "display_name": "JPY/INR",
        "yf_ticker": "JPYINR=X",
    },
}

# ---------------------------------------------------------------------------
# Unified registry — all instruments across all categories
# ---------------------------------------------------------------------------
ALL_INSTRUMENTS: dict[str, dict] = {
    **FUTURES_CONFIG,
    **STOCK_FUTURES_CONFIG,
    **MCX_CONFIG,
    **CURRENCY_CONFIG,
}

# Backward-compat alias — old code imported FUTURES_META (index futures only)
FUTURES_META: dict[str, dict] = {k: v for k, v in FUTURES_CONFIG.items()}

# All valid instrument names (all categories)
ALL_FUTURES = list(ALL_INSTRUMENTS.keys())

# Market session hours per category
_MCX_HOURS = {"start": (9, 0), "end": (23, 30)}   # 9:00 AM – 11:30 PM
_CDS_HOURS = {"start": (9, 0), "end": (17, 0)}     # 9:00 AM – 5:00 PM
_NSE_HOURS = {"start": (9, 15), "end": (15, 30)}   # 9:15 AM – 3:30 PM


def get_futures_config(instrument: str) -> dict:
    """
    Return metadata for any futures instrument (index, stock, MCX, currency).

    Tries IndexConfig DB model first for index instruments (admin-editable).
    Falls back to hardcoded defaults for all instruments.
    """
    cfg = ALL_INSTRUMENTS.get(instrument)
    if not cfg:
        logger.warning("Unknown instrument: %s — using NIFTY_FUT defaults", instrument)
        cfg = FUTURES_CONFIG["NIFTY_FUT"]

    # DB override for lot_size on index instruments
    if cfg.get("category") == "index":
        try:
            index_name = cfg.get("index", instrument.replace("_FUT", ""))
            from marketdata.models import get_index_config
            db_cfg = get_index_config(index_name)
            if db_cfg and db_cfg.get("lot_size"):
                cfg = dict(cfg)
                cfg["lot_size"] = db_cfg["lot_size"]
        except Exception:
            pass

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


def is_instrument_trading_now(instrument: str) -> bool:
    """
    Return True if the given instrument is currently within its market trading window.

    - Index/Stock futures: NSE hours (9:15 AM – 3:30 PM)
    - MCX commodities: MCX hours (9:00 AM – 11:30 PM)
    - Currency futures: CDS hours (9:00 AM – 5:00 PM)
    Weekends always return False.
    """
    import datetime
    import pytz

    now = datetime.datetime.now(tz=pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False

    cfg = get_futures_config(instrument)
    category = cfg.get("category", "index")

    if category == "commodity":
        hours = _MCX_HOURS
    elif category == "currency":
        hours = _CDS_HOURS
    else:
        hours = _NSE_HOURS

    h, m = now.hour, now.minute
    sh, sm = hours["start"]
    eh, em = hours["end"]

    after_start = (h > sh) or (h == sh and m >= sm)
    before_end = (h < eh) or (h == eh and m <= em)
    return after_start and before_end


def get_all_instruments() -> dict:
    """
    Return all instruments grouped by category.
    Used by the War Room UI to populate the deploy form.
    """
    categories: dict = {
        "index": [],
        "stock": [],
        "commodity": [],
        "currency": [],
    }
    for key, cfg in ALL_INSTRUMENTS.items():
        cat = cfg.get("category", "index")
        categories[cat].append({
            "key": key,
            "display_name": cfg.get("display_name", key),
            "lot_size": cfg["lot_size"],
            "margin_pct": cfg["margin_pct"],
            "exchange": cfg.get("exchange", "NSE_FO"),
            "sector": cfg.get("sector", ""),
        })
    return categories
