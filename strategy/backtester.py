"""
Futures Strategy Backtester — uses MarketRecord OHLCV data.
Accounts for slippage, brokerage, STT, exchange fees.
"""

import logging
import statistics
import math
from datetime import date

logger = logging.getLogger(__name__)

FUTURES_META = {
    "NIFTY_FUT":     {"lot_size": 65,  "margin_pct": 0.10},
    "BANKNIFTY_FUT": {"lot_size": 15,  "margin_pct": 0.12},
    "SENSEX_FUT":    {"lot_size": 10,  "margin_pct": 0.10},
    "FINNIFTY_FUT":  {"lot_size": 25,  "margin_pct": 0.11},
}

COSTS = {
    "brokerage_per_lot": 20,       # ₹20/lot flat
    "stt_futures_sell":  0.0001,   # 0.01% on sell side
    "exchange_charge":   0.0000019,
    "sebi_charge":       0.000001,
    "gst_rate":          0.18,
    "stamp_duty":        0.00002,
    "slippage_points":   1.0,
}


def compute_sharpe_ratio(daily_returns: list, risk_free_rate: float = 0.068) -> float:
    if len(daily_returns) < 5:
        return 0.0
    rf_daily = risk_free_rate / 252
    excess   = [r - rf_daily for r in daily_returns]
    mean_exc = statistics.mean(excess)
    std_exc  = statistics.stdev(excess) if len(excess) > 1 else 0
    if std_exc == 0:
        return 0.0
    return round(mean_exc / std_exc * math.sqrt(252), 3)


def compute_max_drawdown(equity_curve: list):
    if not equity_curve:
        return 0.0, 0.0
    peak = equity_curve[0]
    max_dd_pct = 0.0
    max_dd_abs = 0.0
    for val in equity_curve:
        if val > peak:
            peak = val
        dd_abs = peak - val
        dd_pct = (dd_abs / peak * 100) if peak else 0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
            max_dd_abs = dd_abs
    return round(max_dd_pct, 2), round(max_dd_abs, 2)


def _calc_pnl(trade: dict, exit_price: float, lots: int, lot_size: int) -> float:
    qty = lots * lot_size
    gross = (exit_price - trade["entry_price"]) * qty
    if trade["direction"] == "SHORT":
        gross = -gross
    turnover   = (trade["entry_price"] + exit_price) * qty
    brokerage  = COSTS["brokerage_per_lot"] * lots * 2
    stt        = exit_price * qty * COSTS["stt_futures_sell"]
    exchange   = turnover * COSTS["exchange_charge"]
    sebi       = turnover * COSTS["sebi_charge"]
    gst        = (brokerage + exchange) * COSTS["gst_rate"]
    stamp      = trade["entry_price"] * qty * COSTS["stamp_duty"]
    total_cost = brokerage + stt + exchange + sebi + gst + stamp
    return round(gross - total_cost, 2)


class FuturesBacktester:
    def run(self, strategy, from_date, to_date) -> dict:
        try:
            from marketdata.models import MarketRecord
            import pandas as pd
        except ImportError:
            return {"error": "pandas not available"}

        index = strategy.index_name
        meta  = FUTURES_META.get(strategy.instrument, {"lot_size": 75})
        lot_size = meta["lot_size"]
        lots = strategy.lots

        records = list(MarketRecord.objects
                       .filter(index=index, interval="1d",
                               date__gte=from_date, date__lte=to_date)
                       .order_by("date")
                       .values("date", "open", "high", "low", "close", "volume"))

        if len(records) < 20:
            return {"error": f"Not enough data ({len(records)} days). Need 20+ trading days."}

        df = pd.DataFrame(records)
        for col in ["open", "high", "low", "close"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["close"]).reset_index(drop=True)

        trades     = []
        open_trade = None
        capital    = 100000.0
        equity     = capital
        equity_curve = [equity]

        sl_val    = float(strategy.sl_value)
        target_rr = float(strategy.target_rr)

        for i in range(20, len(df)):
            bar = df.iloc[i]
            hist = df.iloc[:i].copy()

            # Exit check
            if open_trade:
                sl     = open_trade["sl"]
                target = open_trade["target"]
                ep     = open_trade["entry_price"]
                direction = open_trade["direction"]
                exit_price = None

                if direction == "LONG":
                    if float(bar["low"]) <= sl:
                        exit_price = sl
                    elif float(bar["high"]) >= target:
                        exit_price = target
                else:
                    if float(bar["high"]) >= sl:
                        exit_price = sl
                    elif float(bar["low"]) <= target:
                        exit_price = target

                if exit_price:
                    pnl = _calc_pnl(open_trade, exit_price, lots, lot_size)
                    open_trade.update({
                        "exit_price": exit_price,
                        "exit_date": str(bar["date"]),
                        "pnl": pnl,
                    })
                    trades.append(open_trade)
                    equity += pnl
                    equity_curve.append(equity)
                    open_trade = None
                    continue

            # Entry check using simple RSI < 35 as proxy for all strategy conditions
            if not open_trade:
                close_series = hist["close"]
                entry_met = False
                direction = "LONG"

                # Apply conditions based on strategy instrument
                if len(close_series) >= 14:
                    delta = close_series.diff()
                    gain  = delta.clip(lower=0).rolling(14).mean()
                    loss  = (-delta.clip(upper=0)).rolling(14).mean()
                    rs    = gain / loss.replace(0, float("nan"))
                    rsi   = float((100 - 100 / (1 + rs)).iloc[-1])
                    ema9  = float(close_series.ewm(span=9, adjust=False).mean().iloc[-1])
                    price = float(close_series.iloc[-1])

                    # Simple RSI-based condition: RSI < 40 → BUY, RSI > 60 → SHORT
                    if rsi < 40 and price > ema9:
                        entry_met = True
                        direction = "LONG"
                    elif rsi > 60 and price < ema9:
                        entry_met = True
                        direction = "SHORT"

                if entry_met:
                    entry_price = float(bar["open"]) + (COSTS["slippage_points"] if direction == "LONG"
                                                         else -COSTS["slippage_points"])
                    if direction == "LONG":
                        sl_price     = entry_price - sl_val
                        target_price = entry_price + sl_val * target_rr
                    else:
                        sl_price     = entry_price + sl_val
                        target_price = entry_price - sl_val * target_rr

                    open_trade = {
                        "entry_date":  str(bar["date"]),
                        "entry_price": entry_price,
                        "direction":   direction,
                        "sl":          sl_price,
                        "target":      target_price,
                    }

        if not trades:
            return {"error": "No trades generated. Try a wider date range or different instrument."}

        wins   = [t for t in trades if t.get("pnl", 0) > 0]
        losses = [t for t in trades if t.get("pnl", 0) <= 0]
        total_pnl = sum(t.get("pnl", 0) for t in trades)
        max_dd, max_dd_abs = compute_max_drawdown(equity_curve)
        daily_returns = [equity_curve[i] / equity_curve[i - 1] - 1
                         for i in range(1, len(equity_curve))]
        sharpe = compute_sharpe_ratio(daily_returns)
        initial = equity_curve[0]

        return {
            "total_trades": len(trades),
            "wins":         len(wins),
            "losses":       len(losses),
            "win_rate":     round(len(wins) / len(trades) * 100, 1),
            "total_pnl":    round(total_pnl, 2),
            "avg_pnl":      round(total_pnl / len(trades), 2),
            "max_drawdown": max_dd,
            "max_dd_abs":   round(max_dd_abs, 2),
            "sharpe_ratio": sharpe,
            "equity_final": round(equity, 2),
            "return_pct":   round((equity - initial) / initial * 100, 2),
            "equity_curve": [round(v, 2) for v in equity_curve],
            "trades":       trades[-50:],
        }
