"""
External Data Feed Integrations:
  1. Sensibull Pro — unusual options flow, IV analytics
  2. True Data    — tick-level NSE F&O data + history

Both are "plug in your API key and go" modules.
Each exposes one function that master_signal_engine.py calls.
"""

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

# ── Cache TTLs ────────────────────────────────────────────────────────────────
_SENSIBULL_CACHE: dict = {}  # index → (epoch, signal_dict)
_SENSIBULL_TTL = 5 * 60  # Sensibull updates OI data every ~5 min

_TRUEDATA_CACHE: dict = {}  # index → (epoch, {spot, bid, ask, volume, ...})
_TRUEDATA_TTL = 3  # True Data is tick-level; cache just 3 seconds


# ═════════════════════════════════════════════════════════════════════════════
# 1. SENSIBULL PRO
# ═════════════════════════════════════════════════════════════════════════════
#
# How to set up:
#   1. Go to sensibull.com → subscribe to Pro plan (₹999/month)
#   2. Go to sensibull.com/api → create API token
#   3. Add to .env:  SENSIBULL_API_KEY=your_token_here
#
# What it gives us:
#   - Unusual OI spike detection (institutions taking large positions)
#   - Real-time PCR at individual strike level
#   - IV percentile ranking (is option cheap or expensive vs 1yr history)
#   - Max pain with timeline (when does gravity kick in)


def get_sensibull_signal(index: str) -> Optional[dict]:
    """
    Reads Sensibull's unusual activity + IV percentile for this index.
    Returns a signal dict compatible with master_signal_engine._sig() format.
    Returns None when key not configured or API down.
    """
    now = time.time()
    cached = _SENSIBULL_CACHE.get(index)
    if cached and (now - cached[0]) < _SENSIBULL_TTL:
        return cached[1]

    try:
        import os
        from django.conf import settings

        key = getattr(settings, "SENSIBULL_API_KEY", "") or os.environ.get(
            "SENSIBULL_API_KEY", ""
        )
        if not key:
            return None  # not configured yet

        import requests

        sym_map = {"NIFTY": "NIFTY", "SENSEX": "SENSEX", "BANKNIFTY": "BANKNIFTY"}
        sym = sym_map.get(index, index)

        headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}

        # ── IV Percentile ──────────────────────────────────────────────────
        iv_pct = None
        try:
            r = requests.get(
                f"https://api.sensibull.com/v1/instruments/{sym}/iv-rank",
                headers=headers,
                timeout=5,
            )
            if r.ok:
                iv_pct = r.json().get("iv_percentile")  # 0–100
        except Exception:
            pass

        # ── Unusual OI Activity ────────────────────────────────────────────
        unusual_bias = "NEUTRAL"
        unusual_detail = "No unusual activity"
        try:
            r2 = requests.get(
                f"https://api.sensibull.com/v1/instruments/{sym}/unusual-activity",
                headers=headers,
                timeout=5,
            )
            if r2.ok:
                data = r2.json()
                ce_unusual = data.get("call_unusual", 0)  # score 0–100
                pe_unusual = data.get("put_unusual", 0)
                if pe_unusual > 60 and pe_unusual > ce_unusual * 1.5:
                    unusual_bias = "BULLISH"
                    unusual_detail = (
                        f"Heavy unusual PUT buying ({pe_unusual}). "
                        "Institutions buying protection = floor established."
                    )
                elif ce_unusual > 60 and ce_unusual > pe_unusual * 1.5:
                    unusual_bias = "BEARISH"
                    unusual_detail = (
                        f"Heavy unusual CALL buying ({ce_unusual}). "
                        "Smart money buying calls = breakout expected."
                    )
                else:
                    unusual_detail = f"CE unusual={ce_unusual} PE unusual={pe_unusual}"
        except Exception:
            pass

        # Build combined signal
        from marketdata.master_signal_engine import _sig, _W

        if iv_pct is not None and iv_pct < 20:
            iv_note = f"IV Pctile {iv_pct:.0f}% — OPTIONS CHEAP. "
        elif iv_pct is not None and iv_pct > 75:
            iv_note = f"IV Pctile {iv_pct:.0f}% — OPTIONS EXPENSIVE. "
        else:
            iv_pct_str = f"{iv_pct:.0f}%" if iv_pct is not None else "N/A"
            iv_note = f"IV Pctile {iv_pct_str}. "

        val = f"IV%{iv_pct:.0f}" if iv_pct is not None else "—"
        result = _sig(
            "Sensibull (Flow+IV)",
            "backtest",
            unusual_bias,
            val,
            iv_note + unusual_detail,
            weight_override=_W["backtest"] if unusual_bias != "NEUTRAL" else 0,
        )
        _SENSIBULL_CACHE[index] = (now, result)
        logger.info("Sensibull %s: %s IV%%=%s", index, unusual_bias, iv_pct)
        return result

    except Exception as e:
        logger.debug("Sensibull signal failed for %s: %s", index, e)
        return None


# ═════════════════════════════════════════════════════════════════════════════
# 2. TRUE DATA — Tick-level NSE F&O feed
# ═════════════════════════════════════════════════════════════════════════════
#
# How to set up:
#   1. Go to truedata.in → subscribe (₹1,500–2,500/month)
#   2. Get username + password from True Data dashboard
#   3. Add to .env:
#        TRUEDATA_USERNAME=your_username
#        TRUEDATA_PASSWORD=your_password
#
# What it gives us:
#   - Tick-by-tick data for all NSE F&O instruments
#   - 2+ years of historical tick data (for backtesting)
#   - Real VWAP calculated from actual ticks (vs our estimated VWAP)
#   - Accurate CVD (cumulative volume delta from tick direction)
#   - Level 2 market depth (10 bid/ask levels)
#
# Install SDK: pip install truedata-ws
# Docs: https://truedata.in/api-documentation/

_truedata_conn = None  # singleton connection


def _get_truedata_connection():
    """Lazy connection to True Data WebSocket."""
    global _truedata_conn
    if _truedata_conn is not None:
        return _truedata_conn

    try:
        import os
        from django.conf import settings

        user = getattr(settings, "TRUEDATA_USERNAME", "") or os.environ.get(
            "TRUEDATA_USERNAME", ""
        )
        pwd = getattr(settings, "TRUEDATA_PASSWORD", "") or os.environ.get(
            "TRUEDATA_PASSWORD", ""
        )
        if not user or not pwd:
            return None

        from truedata_ws.websockets.TD import TD

        _truedata_conn = TD(user, pwd, live_port=8082, log_level="ERROR")
        logger.info("True Data connection established")
        return _truedata_conn
    except ImportError:
        logger.debug("truedata-ws not installed. Run: pip install truedata-ws")
        return None
    except Exception as e:
        logger.debug("True Data connection failed: %s", e)
        return None


def get_truedata_tick(index: str) -> Optional[dict]:
    """
    Get latest tick data for ATM option from True Data.
    Returns {spot, bid, ask, ltp, volume, oi, vwap} or None.
    Used to upgrade CVD accuracy when True Data is available.
    """
    now = time.time()
    cached = _TRUEDATA_CACHE.get(index)
    if cached and (now - cached[0]) < _TRUEDATA_TTL:
        return cached[1]

    try:
        td = _get_truedata_connection()
        if not td:
            return None

        sym_map = {
            "NIFTY": "NIFTY-I",  # nearest NIFTY future (for spot)
            "SENSEX": "SENSEX-I",
            "BANKNIFTY": "BANKNIFTY-I",
        }
        sym = sym_map.get(index)
        if not sym:
            return None

        tick = td.get_last_quote(sym)
        if not tick:
            return None

        result = {
            "spot": float(tick.get("LTP", 0) or 0),
            "volume": int(tick.get("Volume", 0) or 0),
            "bid": float(tick.get("BidPrice", 0) or 0),
            "ask": float(tick.get("AskPrice", 0) or 0),
            "vwap": float(tick.get("VWAP", 0) or 0),
            "oi": int(tick.get("OI", 0) or 0),
        }
        _TRUEDATA_CACHE[index] = (now, result)
        return result

    except Exception as e:
        logger.debug("True Data tick failed for %s: %s", index, e)
        return None


def get_truedata_historical(
    index: str, interval: str = "5min", days: int = 5
) -> Optional[object]:
    """
    Fetch historical OHLCV candles from True Data.
    interval: "1min", "5min", "15min", "1day"
    Returns a pandas DataFrame or None.
    """
    try:
        td = _get_truedata_connection()
        if not td:
            return None

        import datetime

        sym_map = {
            "NIFTY": "NIFTY-I",
            "SENSEX": "SENSEX-I",
            "BANKNIFTY": "BANKNIFTY-I",
        }
        sym = sym_map.get(index)
        if not sym:
            return None

        end = datetime.datetime.now()
        start = end - datetime.timedelta(days=days)
        df = td.get_historic_data(
            sym,
            start.strftime("%Y-%m-%d"),
            end.strftime("%Y-%m-%d"),
            bar_size=interval,
        )
        return df
    except Exception as e:
        logger.debug("True Data historical failed for %s: %s", index, e)
        return None
