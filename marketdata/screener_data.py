"""
TradeAssist Pro — Sector Screener Data
========================================
NIFTY 50 stock list with sector classification + live price fetcher.
Cached in Redis to avoid hammering yfinance on every page load.
"""

import logging
import math
from datetime import datetime
from typing import Optional

import pytz
from django.core.cache import cache

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")

CACHE_KEY = "screener:stocks_v1"
CACHE_TTL = 60 * 5  # 5 minutes

# NIFTY 50 stocks with sector classification and yfinance symbols (.NS suffix for NSE)
NIFTY_STOCKS = [
    # ── FINANCIAL_SERVICES (35%) ──
    {"symbol": "HDFCBANK", "yf": "HDFCBANK.NS", "name": "HDFC Bank", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "ICICIBANK", "yf": "ICICIBANK.NS", "name": "ICICI Bank", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "SBIN", "yf": "SBIN.NS", "name": "SBI", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "KOTAKBANK", "yf": "KOTAKBANK.NS", "name": "Kotak Mahindra", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "AXISBANK", "yf": "AXISBANK.NS", "name": "Axis Bank", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "BAJFINANCE", "yf": "BAJFINANCE.NS", "name": "Bajaj Finance", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "BAJAJFINSV", "yf": "BAJAJFINSV.NS", "name": "Bajaj Finserv", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "HDFCLIFE", "yf": "HDFCLIFE.NS", "name": "HDFC Life", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "SBILIFE", "yf": "SBILIFE.NS", "name": "SBI Life", "sector": "FINANCIAL_SERVICES"},
    {"symbol": "ICICIPRULI", "yf": "ICICIPRULI.NS", "name": "ICICI Prudential", "sector": "FINANCIAL_SERVICES"},
    # ── IT (15%) ──
    {"symbol": "TCS", "yf": "TCS.NS", "name": "Tata Consultancy", "sector": "IT"},
    {"symbol": "INFY", "yf": "INFY.NS", "name": "Infosys", "sector": "IT"},
    {"symbol": "WIPRO", "yf": "WIPRO.NS", "name": "Wipro", "sector": "IT"},
    {"symbol": "HCLTECH", "yf": "HCLTECH.NS", "name": "HCL Technologies", "sector": "IT"},
    {"symbol": "TECHM", "yf": "TECHM.NS", "name": "Tech Mahindra", "sector": "IT"},
    {"symbol": "LTTS", "yf": "LTTS.NS", "name": "L&T Technology", "sector": "IT"},
    # ── OIL_GAS (14%) ──
    {"symbol": "RELIANCE", "yf": "RELIANCE.NS", "name": "Reliance Industries", "sector": "OIL_GAS"},
    {"symbol": "ONGC", "yf": "ONGC.NS", "name": "Oil & Natural Gas", "sector": "OIL_GAS"},
    {"symbol": "BPCL", "yf": "BPCL.NS", "name": "BPCL", "sector": "OIL_GAS"},
    {"symbol": "HINDPETRO", "yf": "HINDPETRO.NS", "name": "HPCL", "sector": "OIL_GAS"},
    {"symbol": "IOC", "yf": "IOC.NS", "name": "Indian Oil", "sector": "OIL_GAS"},
    {"symbol": "GAIL", "yf": "GAIL.NS", "name": "GAIL (India)", "sector": "OIL_GAS"},
    # ── FMCG (8%) ──
    {"symbol": "HINDUNILVR", "yf": "HINDUNILVR.NS", "name": "Hindustan Unilever", "sector": "FMCG"},
    {"symbol": "ITC", "yf": "ITC.NS", "name": "ITC", "sector": "FMCG"},
    {"symbol": "NESTLEIND", "yf": "NESTLEIND.NS", "name": "Nestlé India", "sector": "FMCG"},
    {"symbol": "BRITANNIA", "yf": "BRITANNIA.NS", "name": "Britannia", "sector": "FMCG"},
    {"symbol": "DABUR", "yf": "DABUR.NS", "name": "Dabur India", "sector": "FMCG"},
    {"symbol": "MARICO", "yf": "MARICO.NS", "name": "Marico", "sector": "FMCG"},
    # ── AUTO (7%) ──
    {"symbol": "MARUTI", "yf": "MARUTI.NS", "name": "Maruti Suzuki", "sector": "AUTO"},
    {"symbol": "TATAMOTORS", "yf": "TATAMOTORS.NS", "name": "Tata Motors", "sector": "AUTO"},
    {"symbol": "M&M", "yf": "M&M.NS", "name": "Mahindra & Mahindra", "sector": "AUTO"},
    {"symbol": "BAJAJ-AUTO", "yf": "BAJAJ-AUTO.NS", "name": "Bajaj Auto", "sector": "AUTO"},
    {"symbol": "HEROMOTOCO", "yf": "HEROMOTOCO.NS", "name": "Hero MotoCorp", "sector": "AUTO"},
    {"symbol": "EICHERMOT", "yf": "EICHERMOT.NS", "name": "Eicher Motors", "sector": "AUTO"},
    {"symbol": "BALKRISIND", "yf": "BALKRISIND.NS", "name": "Balkrishna Ind", "sector": "AUTO"},
    # ── PHARMA (4%) ──
    {"symbol": "SUNPHARMA", "yf": "SUNPHARMA.NS", "name": "Sun Pharma", "sector": "PHARMA"},
    {"symbol": "DRREDDY", "yf": "DRREDDY.NS", "name": "Dr Reddy's", "sector": "PHARMA"},
    {"symbol": "CIPLA", "yf": "CIPLA.NS", "name": "Cipla", "sector": "PHARMA"},
    {"symbol": "DIVISLAB", "yf": "DIVISLAB.NS", "name": "Divi's Lab", "sector": "PHARMA"},
    {"symbol": "LUPIN", "yf": "LUPIN.NS", "name": "Lupin", "sector": "PHARMA"},
    # ── METALS (4%) ──
    {"symbol": "TATASTEEL", "yf": "TATASTEEL.NS", "name": "Tata Steel", "sector": "METALS"},
    {"symbol": "HINDALCO", "yf": "HINDALCO.NS", "name": "Hindalco", "sector": "METALS"},
    {"symbol": "JSWSTEEL", "yf": "JSWSTEEL.NS", "name": "JSW Steel", "sector": "METALS"},
    {"symbol": "COALINDIA", "yf": "COALINDIA.NS", "name": "Coal India", "sector": "METALS"},
    {"symbol": "VEDL", "yf": "VEDL.NS", "name": "Vedanta", "sector": "METALS"},
    # ── POWER (3%) ──
    {"symbol": "NTPC", "yf": "NTPC.NS", "name": "NTPC", "sector": "POWER"},
    {"symbol": "POWERGRID", "yf": "POWERGRID.NS", "name": "Power Grid", "sector": "POWER"},
    {"symbol": "TATAPOWER", "yf": "TATAPOWER.NS", "name": "Tata Power", "sector": "POWER"},
    {"symbol": "ADANIPOWER", "yf": "ADANIPOWER.NS", "name": "Adani Power", "sector": "POWER"},
    # ── TELECOM (2%) ──
    {"symbol": "BHARTIARTL", "yf": "BHARTIARTL.NS", "name": "Bharti Airtel", "sector": "TELECOM"},
    {"symbol": "IDEA", "yf": "IDEA.NS", "name": "Vodafone Idea", "sector": "TELECOM"},
    # ── CONSUMER_DURABLES (2%) ──
    {"symbol": "TITAN", "yf": "TITAN.NS", "name": "Titan Company", "sector": "CONSUMER_DURABLES"},
    {"symbol": "VOLTAS", "yf": "VOLTAS.NS", "name": "Voltas", "sector": "CONSUMER_DURABLES"},
    {"symbol": "HAVELLS", "yf": "HAVELLS.NS", "name": "Havells India", "sector": "CONSUMER_DURABLES"},
    # ── MEDIA (1%) ──
    {"symbol": "ZEEL", "yf": "ZEEL.NS", "name": "Zee Entertainment", "sector": "MEDIA"},
    {"symbol": "PVRINOX", "yf": "PVRINOX.NS", "name": "PVR INOX", "sector": "MEDIA"},
    # ── REALTY (1%) ──
    {"symbol": "DLF", "yf": "DLF.NS", "name": "DLF", "sector": "REALTY"},
    {"symbol": "GODREJPROP", "yf": "GODREJPROP.NS", "name": "Godrej Properties", "sector": "REALTY"},
]

SECTOR_ORDER = [
    "FINANCIAL_SERVICES", "IT", "OIL_GAS", "FMCG", "AUTO", "PHARMA",
    "METALS", "POWER", "TELECOM", "CONSUMER_DURABLES", "MEDIA", "REALTY",
]


def fetch_live_prices() -> list:
    """Fetch live NIFTY 50 stock prices via yfinance with Redis cache."""
    cached = cache.get(CACHE_KEY)
    if cached:
        return cached

    try:
        import yfinance as yf
        import pandas as pd

        symbols = [s["yf"] for s in NIFTY_STOCKS]
        # Note: use "10d" so we always get at least 2 trading days of data
        # (single-day returns only 1 row during market hours)
        df = yf.download(
            tickers=symbols,
            period="10d",
            interval="1d",
            auto_adjust=True,
            progress=False,
        )

        prices = []
        # Determine if MultiIndex (yfinance v0.2+) or flat columns
        is_multi = isinstance(df.columns, pd.MultiIndex)

        for stock in NIFTY_STOCKS:
            yf_sym = stock["yf"]
            prev_close = None
            ltp = None
            try:
                if is_multi:
                    close_vals = df["Close"][yf_sym].dropna()
                elif yf_sym in df.columns:
                    close_vals = df[yf_sym].dropna()
                else:
                    close_vals = pd.Series(dtype=float)

                vals = close_vals.values
                if len(vals) >= 2:
                    prev_close = float(vals[-2])
                    ltp = float(vals[-1])
                elif len(vals) == 1:
                    ltp = float(vals[-1])
            except (KeyError, IndexError, ValueError, TypeError):
                pass

            chg_pct = None
            if ltp and prev_close:
                chg_pct = round((ltp - prev_close) / prev_close * 100, 2)

            prices.append({
                "symbol": stock["symbol"],
                "yf": yf_sym,
                "name": stock["name"],
                "sector": stock["sector"],
                "ltp": round(ltp, 2) if ltp else None,
                "prev_close": round(prev_close, 2) if prev_close else None,
                "chg_pct": chg_pct,
                "updated_at": datetime.now(IST).strftime("%H:%M"),
            })

        cache.set(CACHE_KEY, prices, CACHE_TTL)
        return prices

    except ImportError:
        logger.warning("yfinance not available — returning static data")
        return _static_fallback()
    except Exception as e:
        logger.warning("yfinance fetch failed: %s", e)
        return _static_fallback()


def _static_fallback() -> list:
    """Return stock list with no price data."""
    return [
        {
            "symbol": s["symbol"],
            "yf": s["yf"],
            "name": s["name"],
            "sector": s["sector"],
            "ltp": None,
            "prev_close": None,
            "chg_pct": None,
            "updated_at": "—",
        }
        for s in NIFTY_STOCKS
    ]


def get_stocks_by_sector() -> dict:
    """Returns {sector: [stocks]}."""
    stocks = fetch_live_prices()
    by_sector = {}
    for s in stocks:
        sec = s["sector"]
        if sec not in by_sector:
            by_sector[sec] = []
        by_sector[sec].append(s)
    return by_sector
