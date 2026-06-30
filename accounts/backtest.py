"""
Signal Backtest Engine
Tests the last N trading days to compute win rate, avg return, and accuracy.
Uses yfinance OHLC to simulate option premium moves.
"""

import math
import logging
import warnings
from datetime import date, timedelta, datetime
from typing import Dict, List

logger = logging.getLogger(__name__)

STEP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
LOT = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}
YF_SYM = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
VIX_SYM = "^INDIAVIX"

RISK_FREE = 0.065


def _bs(S, K, T, sigma, opt="CE"):
    """Thin wrapper delegating to the canonical Black-Scholes in marketdata.backtest_engine."""
    try:
        from marketdata.backtest_engine import bs_price
        return max(0.5, bs_price(S, K, T, sigma, opt=opt))
    except Exception:
        # Inline fallback (should never be needed if marketdata app is loaded)
        if T <= 0:
            T = 1 / 365
        try:
            import math
            d1 = (math.log(S / K) + (RISK_FREE + sigma**2 / 2) * T) / (sigma * math.sqrt(T))
            d2 = d1 - sigma * math.sqrt(T)
            t = 1 / (1 + 0.2316419 * abs(d1))
            p = lambda x: (1 - (1 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * x * x) * t * (0.319381530 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))))) if x >= 0 else (1 / (1 + math.exp(x)))  # noqa
            if opt == "CE":
                return max(0.5, S * p(d1) - K * math.exp(-RISK_FREE * T) * p(d2))
            return max(0.5, K * math.exp(-RISK_FREE * T) * p(-d2) - S * p(-d1))
        except Exception:
            return max(0, S - K) if opt == "CE" else max(0, K - S)


def _next_expiry_from(dt: date, index: str) -> date:
    """Get next expiry Thursday (NIFTY) or Tuesday (SENSEX) from given date."""
    exp_wd = 3 if index == "SENSEX" else 3
    d = dt + timedelta(days=1)
    while d.weekday() != exp_wd:
        d += timedelta(days=1)
    return d


def _fetch_ohlc(symbol: str, days: int = 90):
    try:
        import yfinance as yf

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = yf.download(symbol, period=f"{days}d", interval="1d", progress=False)
        if hasattr(df.columns, "get_level_values"):
            df.columns = df.columns.get_level_values(0)
        return df
    except Exception as e:
        logger.warning("yfinance fetch failed for %s: %s", symbol, e)
        return None


def run_backtest(index: str = "NIFTY", days: int = 30) -> Dict:
    """
    Simulate the last `days` trading days:
    - For each day compute sniper bias + PCR direction
    - Compute ATM+1 CE or PE premium at open
    - Check if it hit target or SL by close
    Returns stats dict with win_rate, avg_return, trades list
    """
    sym = YF_SYM.get(index, "^NSEI")
    df = _fetch_ohlc(sym, days=max(days + 20, 60))
    vix_df = _fetch_ohlc(VIX_SYM, days=max(days + 20, 60))

    if df is None or len(df) < 5:
        return {"error": "No historical data", "trades": [], "win_rate": 0}

    df = df.tail(days)
    trades: List[Dict] = []

    for i in range(1, len(df)):
        row = df.iloc[i]
        prev = df.iloc[i - 1]

        trade_date = df.index[i]
        if hasattr(trade_date, "date"):
            trade_date = trade_date.date()

        spot_open = float(row.get("Open", row.get("open", 0)))
        spot_close = float(row.get("Close", row.get("close", 0)))
        spot_high = float(row.get("High", row.get("high", 0)))
        spot_low = float(row.get("Low", row.get("low", 0)))
        prev_close = float(prev.get("Close", prev.get("close", 0)))

        if spot_open <= 0 or spot_close <= 0:
            continue

        step = STEP.get(index, 50)
        atm = round(spot_open / step) * step

        # --- Determine direction from prev-day bias ---
        day_change = spot_close - prev_close
        prev_trend = "Bullish" if day_change > 0 else "Bearish"

        # PCR proxy: high prev-day rise → bearish (short covering done), fall → bullish
        pcr_signal = 1.15 if day_change < -50 else (0.85 if day_change > 50 else 1.0)

        # Determine signal direction
        if prev_trend == "Bullish" and pcr_signal <= 0.90:
            direction = "CE"
        elif prev_trend == "Bearish" and pcr_signal >= 1.10:
            direction = "PE"
        elif prev_trend == "Bullish":
            direction = "CE"
        else:
            direction = "PE"

        # VIX for that day
        vix = 17.0
        if vix_df is not None and len(vix_df) > 0:
            try:
                closest = vix_df[vix_df.index <= df.index[i]]
                if len(closest):
                    vix = float(
                        closest.iloc[-1].get(
                            "Close", closest.iloc[-1].get("close", 17.0)
                        )
                    )
            except Exception:
                pass

        sigma = vix / 100
        expiry = _next_expiry_from(trade_date, index)
        dte = (expiry - trade_date).days
        T = max(dte, 0.5) / 365

        strike = atm + step if direction == "CE" else atm - step

        # Premium at open and at close (Black-Scholes)
        prem_entry = _bs(spot_open, strike, T, sigma, direction)
        prem_close = _bs(
            spot_close, strike, max((dte - 1), 0.5) / 365, sigma, direction
        )

        # Targets and SL
        sl = round(prem_entry * 0.5, 1)
        tgt1 = round(prem_entry * 1.5, 1)
        tgt2 = round(prem_entry * 2.0, 1)

        # Estimate intraday premium at high/low using intraday spot extremes
        spot_fav = spot_high if direction == "CE" else spot_low  # favourable for CE/PE
        spot_adv = spot_low if direction == "CE" else spot_high  # adverse

        prem_fav = _bs(spot_fav, strike, T * 0.7, sigma * 1.1, direction)
        prem_adv = _bs(spot_adv, strike, T * 0.8, sigma * 0.95, direction)

        # Determine result
        if prem_adv <= sl:
            result = "LOSS"
            exit_p = sl
            pnl_pct = round((sl - prem_entry) / prem_entry * 100, 1)
        elif prem_fav >= tgt2:
            result = "WIN_T2"
            exit_p = tgt2
            pnl_pct = round((tgt2 - prem_entry) / prem_entry * 100, 1)
        elif prem_fav >= tgt1:
            result = "WIN_T1"
            exit_p = tgt1
            pnl_pct = round((tgt1 - prem_entry) / prem_entry * 100, 1)
        else:
            result = "NEUTRAL"
            exit_p = prem_close
            pnl_pct = round((prem_close - prem_entry) / prem_entry * 100, 1)

        trades.append(
            {
                "date": str(trade_date),
                "direction": direction,
                "strike": strike,
                "entry": round(prem_entry, 1),
                "exit": round(exit_p, 1),
                "sl": sl,
                "tgt1": tgt1,
                "tgt2": tgt2,
                "result": result,
                "pnl_pct": pnl_pct,
                "spot_open": round(spot_open, 1),
                "spot_close": round(spot_close, 1),
                "vix": round(vix, 1),
            }
        )

    if not trades:
        return {"error": "No trades computed", "trades": [], "win_rate": 0}

    wins = [t for t in trades if t["result"].startswith("WIN")]
    losses = [t for t in trades if t["result"] == "LOSS"]
    neutral = [t for t in trades if t["result"] == "NEUTRAL"]
    total = len(trades)

    win_rate = round(len(wins) / total * 100, 1)
    avg_pnl = round(sum(t["pnl_pct"] for t in trades) / total, 1)
    avg_win = round(sum(t["pnl_pct"] for t in wins) / max(len(wins), 1), 1)
    avg_loss = round(sum(t["pnl_pct"] for t in losses) / max(len(losses), 1), 1)
    expectancy = round((win_rate / 100) * avg_win + (1 - win_rate / 100) * avg_loss, 1)

    # Confidence adjustment for live signal
    if win_rate >= 60:
        live_confidence = "HIGH"
    elif win_rate >= 45:
        live_confidence = "MEDIUM"
    else:
        live_confidence = "LOW"

    return {
        "index": index,
        "days_tested": total,
        "win_rate": win_rate,
        "wins": len(wins),
        "losses": len(losses),
        "neutral": len(neutral),
        "avg_pnl_pct": avg_pnl,
        "avg_win_pct": avg_win,
        "avg_loss_pct": avg_loss,
        "expectancy": expectancy,
        "live_confidence": live_confidence,
        "trades": list(reversed(trades)),  # newest first
    }
