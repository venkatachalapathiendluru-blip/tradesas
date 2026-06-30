"""
Stock F&O Signal Engine — scans top 50 NSE F&O stocks.

Produces signals for:
  • Index options  (NIFTY CE/PE — existing)
  • Stock options  (RELIANCE CE/PE, etc.)
  • Stock futures  (LONG/SHORT)
  • Equity swing   (BUY/SELL for delivery)

Signals are saved to StockSignal model and surfaced on /marketdata/screener/.
Celery task: marketdata.tasks.run_stock_scan — every 15 min, 9:15-15:15.
"""

from __future__ import annotations
import math
import logging
import datetime
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)

# ── Top 50 F&O stocks with metadata ─────────────────────────────────────────
STOCK_UNIVERSE: List[Dict] = [
    # symbol, yf_ticker, lot, step, sector
    {
        "sym": "RELIANCE",
        "yf": "RELIANCE.NS",
        "lot": 250,
        "step": 50,
        "sector": "Energy",
    },
    {
        "sym": "HDFCBANK",
        "yf": "HDFCBANK.NS",
        "lot": 550,
        "step": 50,
        "sector": "Banking",
    },
    {
        "sym": "ICICIBANK",
        "yf": "ICICIBANK.NS",
        "lot": 700,
        "step": 50,
        "sector": "Banking",
    },
    {"sym": "INFY", "yf": "INFY.NS", "lot": 400, "step": 50, "sector": "IT"},
    {"sym": "TCS", "yf": "TCS.NS", "lot": 175, "step": 100, "sector": "IT"},
    {
        "sym": "BHARTIARTL",
        "yf": "BHARTIARTL.NS",
        "lot": 500,
        "step": 50,
        "sector": "Telecom",
    },
    {
        "sym": "KOTAKBANK",
        "yf": "KOTAKBANK.NS",
        "lot": 400,
        "step": 50,
        "sector": "Banking",
    },
    {
        "sym": "AXISBANK",
        "yf": "AXISBANK.NS",
        "lot": 625,
        "step": 50,
        "sector": "Banking",
    },
    {"sym": "SBIN", "yf": "SBIN.NS", "lot": 1500, "step": 10, "sector": "Banking"},
    {"sym": "MARUTI", "yf": "MARUTI.NS", "lot": 100, "step": 100, "sector": "Auto"},
    {
        "sym": "BAJFINANCE",
        "yf": "BAJFINANCE.NS",
        "lot": 125,
        "step": 100,
        "sector": "NBFC",
    },
    {"sym": "WIPRO", "yf": "WIPRO.NS", "lot": 1500, "step": 10, "sector": "IT"},
    {"sym": "ONGC", "yf": "ONGC.NS", "lot": 1925, "step": 5, "sector": "Energy"},
    {
        "sym": "SUNPHARMA",
        "yf": "SUNPHARMA.NS",
        "lot": 350,
        "step": 50,
        "sector": "Pharma",
    },
    {
        "sym": "TATAMOTORS",
        "yf": "TATAMOTORS.NS",
        "lot": 1425,
        "step": 10,
        "sector": "Auto",
    },
    {
        "sym": "HINDUNILVR",
        "yf": "HINDUNILVR.NS",
        "lot": 300,
        "step": 50,
        "sector": "FMCG",
    },
    {"sym": "ITC", "yf": "ITC.NS", "lot": 3200, "step": 5, "sector": "FMCG"},
    {"sym": "M&M", "yf": "M%26M.NS", "lot": 350, "step": 50, "sector": "Auto"},
    {
        "sym": "ULTRACEMCO",
        "yf": "ULTRACEMCO.NS",
        "lot": 100,
        "step": 100,
        "sector": "Cement",
    },
    {"sym": "TECHM", "yf": "TECHM.NS", "lot": 600, "step": 50, "sector": "IT"},
    {"sym": "HCLTECH", "yf": "HCLTECH.NS", "lot": 700, "step": 50, "sector": "IT"},
    {
        "sym": "POWERGRID",
        "yf": "POWERGRID.NS",
        "lot": 2700,
        "step": 5,
        "sector": "Power",
    },
    {"sym": "NTPC", "yf": "NTPC.NS", "lot": 2700, "step": 5, "sector": "Power"},
    {
        "sym": "COALINDIA",
        "yf": "COALINDIA.NS",
        "lot": 1400,
        "step": 10,
        "sector": "Mining",
    },
    {"sym": "BPCL", "yf": "BPCL.NS", "lot": 1800, "step": 10, "sector": "Energy"},
    {"sym": "DRREDDY", "yf": "DRREDDY.NS", "lot": 125, "step": 100, "sector": "Pharma"},
    {"sym": "GRASIM", "yf": "GRASIM.NS", "lot": 250, "step": 50, "sector": "Cement"},
    {
        "sym": "HEROMOTOCO",
        "yf": "HEROMOTOCO.NS",
        "lot": 300,
        "step": 100,
        "sector": "Auto",
    },
    {
        "sym": "ADANIPORTS",
        "yf": "ADANIPORTS.NS",
        "lot": 1250,
        "step": 10,
        "sector": "Infra",
    },
    {
        "sym": "ASIANPAINT",
        "yf": "ASIANPAINT.NS",
        "lot": 200,
        "step": 100,
        "sector": "Paints",
    },
    {
        "sym": "BAJAJFINSV",
        "yf": "BAJAJFINSV.NS",
        "lot": 500,
        "step": 50,
        "sector": "NBFC",
    },
    {"sym": "TITAN", "yf": "TITAN.NS", "lot": 375, "step": 50, "sector": "Consumer"},
    {
        "sym": "NESTLEIND",
        "yf": "NESTLEIND.NS",
        "lot": 40,
        "step": 250,
        "sector": "FMCG",
    },
    {
        "sym": "TATASTEEL",
        "yf": "TATASTEEL.NS",
        "lot": 5500,
        "step": 5,
        "sector": "Metals",
    },
    {
        "sym": "JSWSTEEL",
        "yf": "JSWSTEEL.NS",
        "lot": 750,
        "step": 50,
        "sector": "Metals",
    },
    {
        "sym": "HINDALCO",
        "yf": "HINDALCO.NS",
        "lot": 1075,
        "step": 10,
        "sector": "Metals",
    },
    {"sym": "CIPLA", "yf": "CIPLA.NS", "lot": 650, "step": 50, "sector": "Pharma"},
    {
        "sym": "DIVISLAB",
        "yf": "DIVISLAB.NS",
        "lot": 200,
        "step": 100,
        "sector": "Pharma",
    },
    {
        "sym": "APOLLOHOSP",
        "yf": "APOLLOHOSP.NS",
        "lot": 250,
        "step": 100,
        "sector": "Health",
    },
    {"sym": "LTIM", "yf": "LTIM.NS", "lot": 150, "step": 100, "sector": "IT"},
    {"sym": "LT", "yf": "LT.NS", "lot": 300, "step": 50, "sector": "Infra"},
    {
        "sym": "INDUSINDBK",
        "yf": "INDUSINDBK.NS",
        "lot": 500,
        "step": 50,
        "sector": "Banking",
    },
    {
        "sym": "SHREECEM",
        "yf": "SHREECEM.NS",
        "lot": 25,
        "step": 500,
        "sector": "Cement",
    },
    {
        "sym": "PIDILITIND",
        "yf": "PIDILITIND.NS",
        "lot": 250,
        "step": 100,
        "sector": "Chemicals",
    },
    {
        "sym": "HAVELLS",
        "yf": "HAVELLS.NS",
        "lot": 500,
        "step": 50,
        "sector": "Electricals",
    },
    {
        "sym": "BERGEPAINT",
        "yf": "BERGEPAINT.NS",
        "lot": 1100,
        "step": 10,
        "sector": "Paints",
    },
    {
        "sym": "ZYDUSLIFE",
        "yf": "ZYDUSLIFE.NS",
        "lot": 700,
        "step": 50,
        "sector": "Pharma",
    },
    {"sym": "VEDL", "yf": "VEDL.NS", "lot": 1750, "step": 10, "sector": "Metals"},
    {
        "sym": "SIEMENS",
        "yf": "SIEMENS.NS",
        "lot": 125,
        "step": 100,
        "sector": "Electricals",
    },
    {
        "sym": "TATACONSUM",
        "yf": "TATACONSUM.NS",
        "lot": 900,
        "step": 25,
        "sector": "FMCG",
    },
]

# ── Helpers ─────────────────────────────────────────────────────────────────


def _ema(values: List[float], span: int) -> List[float]:
    if not values or span <= 0:
        return values
    k = 2 / (span + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _rsi(closes: List[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag = sum(gains[-period:]) / period
    al = sum(losses[-period:]) / period
    return round(100 - 100 / (1 + ag / al), 1) if al > 0 else 100.0


def _atr(highs, lows, closes, period=14):
    trs = [
        max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        for i in range(1, len(closes))
    ]
    return round(sum(trs[-period:]) / min(len(trs), period), 2)


def _bs_call(S, K, T, r=0.065, sigma=0.18):
    """Black-Scholes call price."""
    if T <= 0:
        return max(S - K, 0)
    d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    from scipy.stats import norm

    return round(S * norm.cdf(d1) - K * math.exp(-r * T) * norm.cdf(d2), 1)


def _atm_premium(spot: float, vix: float = 15.0, days: int = 7) -> float:
    prem = (spot * vix / 100 * math.sqrt(days / 365)) / 2.5
    return max(prem, spot * 0.005)  # min 0.5% of spot


def _next_expiry(symbol: str) -> datetime.date:
    """Returns nearest monthly expiry (last Thursday of month)."""
    today = datetime.date.today()
    # Stock options are monthly — last Thursday
    year, month = today.year, today.month
    # find last Thursday of current month
    import calendar

    last_day = calendar.monthrange(year, month)[1]
    for d in range(last_day, 0, -1):
        if datetime.date(year, month, d).weekday() == 3:  # Thursday
            expiry = datetime.date(year, month, d)
            break
    else:
        expiry = today + datetime.timedelta(days=30)
    if expiry <= today:
        # move to next month
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
        last_day = __import__("calendar").monthrange(year, month)[1]
        for d in range(last_day, 0, -1):
            if datetime.date(year, month, d).weekday() == 3:
                expiry = datetime.date(year, month, d)
                break
    return expiry


def _score_stock(closes, highs, lows, volumes) -> Dict:
    """Score a stock 0-100 for bull/bear signal quality."""
    rsi = _rsi(closes)
    ema20 = _ema(closes, 20)[-1]
    ema50 = _ema(closes, 50)[-1] if len(closes) >= 50 else _ema(closes, len(closes))[-1]
    ema9 = _ema(closes, 9)[-1]
    spot = closes[-1]
    prev = closes[-2] if len(closes) >= 2 else spot
    chg = (spot - prev) / prev * 100

    # Volume analysis
    avg_vol = sum(volumes[-20:]) / min(len(volumes), 20) if volumes else 1
    cur_vol = volumes[-1] if volumes else 1
    vol_ratio = cur_vol / avg_vol if avg_vol > 0 else 1

    # ATR for volatility
    atr = _atr(highs, lows, closes)
    atr_pct = atr / spot * 100

    # Support/Resistance proximity
    week_high = max(highs[-5:])
    week_low = min(lows[-5:])
    month_high = max(highs[-22:]) if len(highs) >= 22 else max(highs)
    month_low = min(lows[-22:]) if len(lows) >= 22 else min(lows)
    near_support = (spot - month_low) / month_low < 0.03
    near_resistance = (month_high - spot) / month_high < 0.03

    # Trend: EMA alignment
    ema_bull = ema9 > ema20 > ema50
    ema_bear = ema9 < ema20 < ema50

    # Bull scoring
    bull_pts = 0
    if rsi < 40:
        bull_pts += 25
    elif rsi < 50:
        bull_pts += 15
    if ema_bull:
        bull_pts += 20
    if near_support:
        bull_pts += 20
    if vol_ratio > 1.5 and chg > 0:
        bull_pts += 15
    if chg > 0.5:
        bull_pts += 10
    if atr_pct > 1.5:
        bull_pts += 10  # good volatility for options

    # Bear scoring
    bear_pts = 0
    if rsi > 60:
        bear_pts += 25
    elif rsi > 50:
        bear_pts += 15
    if ema_bear:
        bear_pts += 20
    if near_resistance:
        bear_pts += 20
    if vol_ratio > 1.5 and chg < 0:
        bear_pts += 15
    if chg < -0.5:
        bear_pts += 10
    if atr_pct > 1.5:
        bear_pts += 10

    direction = "SIDEWAYS"
    score = 0
    if bull_pts > 50 and bull_pts > bear_pts + 15:
        direction = "BULLISH"
        score = min(bull_pts, 95)
    elif bear_pts > 50 and bear_pts > bull_pts + 15:
        direction = "BEARISH"
        score = min(bear_pts, 95)

    return {
        "direction": direction,
        "score": score,
        "rsi": rsi,
        "ema20": round(ema20, 2),
        "ema50": round(ema50, 2),
        "atr": atr,
        "atr_pct": round(atr_pct, 2),
        "vol_ratio": round(vol_ratio, 2),
        "chg_pct": round(chg, 2),
        "near_support": near_support,
        "near_resistance": near_resistance,
    }


def _grade(score: int) -> str:
    if score >= 85:
        return "A+"
    if score >= 75:
        return "A"
    if score >= 65:
        return "B"
    if score >= 55:
        return "C"
    return "D"


# ── Main scanner ─────────────────────────────────────────────────────────────


def scan_stocks(symbols: Optional[List[str]] = None, vix: float = 15.0) -> List[Dict]:
    """
    Scan stocks and return list of signal dicts, sorted by score descending.
    Pass `symbols=["RELIANCE", "HDFCBANK"]` to scan subset.
    """
    try:
        import yfinance as yf
    except ImportError:
        logger.error("yfinance not installed")
        return []

    universe = STOCK_UNIVERSE
    if symbols:
        sym_set = {s.upper() for s in symbols}
        universe = [s for s in STOCK_UNIVERSE if s["sym"] in sym_set]

    tickers = [s["yf"] for s in universe]

    try:
        data = yf.download(
            tickers,
            period="60d",
            interval="1d",
            auto_adjust=True,
            progress=False,
            threads=True,
            group_by="ticker",
        )
    except Exception as e:
        logger.error("yfinance download error: %s", e)
        return []

    results = []
    for meta in universe:
        sym = meta["sym"]
        yft = meta["yf"]
        lot = meta["lot"]
        step = meta["step"]

        try:
            if len(universe) == 1:
                df = data
            else:
                df = data[yft] if yft in data.columns.get_level_values(0) else None
            if df is None or df.empty:
                continue

            df = df.dropna(subset=["Close"])
            if len(df) < 15:
                continue

            closes = list(df["Close"].astype(float))
            highs = list(df["High"].astype(float))
            lows = list(df["Low"].astype(float))
            volumes = list(df["Volume"].astype(float)) if "Volume" in df.columns else []

            score_data = _score_stock(closes, highs, lows, volumes)
            direction = score_data["direction"]
            score = score_data["score"]

            if direction == "SIDEWAYS" or score < 50:
                continue

            spot = round(closes[-1], 2)
            expiry = _next_expiry(sym)
            dte = (expiry - datetime.date.today()).days
            strike = round(spot / step) * step
            prem = round(_atm_premium(spot, vix, max(dte, 1)), 1)

            sl_mult = 0.75
            entry_lo = round(prem * 0.94, 1)
            entry_hi = round(prem * 1.06, 1)
            sl = round(prem * sl_mult, 1)
            t1 = round(prem * 1.35, 1)
            t2 = round(prem * 1.65, 1)
            side = "CE" if direction == "BULLISH" else "PE"

            # Futures targets (% of spot)
            sl_fut = round(spot * (0.985 if direction == "BEARISH" else 0.985), 1)
            t1_fut = round(spot * (1.015 if direction == "BULLISH" else 0.985), 1)
            t2_fut = round(spot * (1.025 if direction == "BULLISH" else 0.975), 1)

            grade = _grade(score)

            results.append(
                {
                    "symbol": sym,
                    "sector": meta["sector"],
                    "direction": direction,
                    "side": side,
                    "score": score,
                    "grade": grade,
                    "spot": spot,
                    "chg_pct": score_data["chg_pct"],
                    "rsi": score_data["rsi"],
                    "atr_pct": score_data["atr_pct"],
                    "vol_ratio": score_data["vol_ratio"],
                    "ema20": score_data["ema20"],
                    "ema50": score_data["ema50"],
                    # Option signal
                    "strike": strike,
                    "expiry": expiry.strftime("%d %b"),
                    "dte": dte,
                    "lot": lot,
                    "premium": prem,
                    "entry_lo": entry_lo,
                    "entry_hi": entry_hi,
                    "sl": sl,
                    "t1": t1,
                    "t2": t2,
                    "capital_1lot": round(prem * lot),
                    "max_loss_1lot": round((prem - sl) * lot),
                    "t1_profit_1lot": round((t1 - prem) * lot),
                    "t2_profit_1lot": round((t2 - prem) * lot),
                    # Futures signal
                    "futures_side": "LONG" if direction == "BULLISH" else "SHORT",
                    "futures_entry": spot,
                    "futures_sl": sl_fut,
                    "futures_t1": t1_fut,
                    "futures_t2": t2_fut,
                    "futures_lot": lot,
                }
            )

        except Exception as e:
            logger.warning("scan_stocks error for %s: %s", sym, e)
            continue

    results.sort(key=lambda x: x["score"], reverse=True)
    return results


def top_stock_night_picks(n: int = 5) -> List[Dict]:
    """
    Returns top N stocks for night holding plan.
    Filters for high-grade signals with ATR > 1.5%.
    """
    try:
        from marketdata.models_indicators import VIXIndicator

        vix_row = VIXIndicator.objects.order_by("-date").first()
        vix = float(vix_row.vix_value) if vix_row else 15.0
    except Exception:
        vix = 15.0

    signals = scan_stocks(vix=vix)
    # Filter: score >= 65 (grade B+), ATR >= 1.5
    filtered = [s for s in signals if s["score"] >= 65 and s["atr_pct"] >= 1.5]
    return filtered[:n]
