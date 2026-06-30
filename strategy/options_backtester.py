"""
Options backtest engine for pre-built algos.
Uses yfinance spot data + Black-Scholes ATM premium for 1Y simulation.
Supports: combo, orb, signal, trend algo types.
"""

import math
import logging
from datetime import date, timedelta
from collections import defaultdict

logger = logging.getLogger(__name__)

def _lot_size_fn(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index.upper())["lot_size"]
    except Exception:
        return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index.upper(), 65)


LOT_SIZES = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}  # kept for backward compat
STRIKE_STEPS = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
YF_SYMBOLS = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
YF_VIX = "^INDIAVIX"


def _atm(spot: float, index: str) -> int:
    step = STRIKE_STEPS.get(index, 50)
    return int(round(spot / step) * step)


def _bs_premium(spot: float, vix: float, dte: int) -> float:
    if dte <= 0:
        dte = 1
    premium = (spot * vix / 100 * math.sqrt(dte / 365)) / 2.5
    return max(premium, 30.0)


def _ema(series: list, period: int) -> float:
    if len(series) < period:
        return series[-1] if series else 0
    k = 2 / (period + 1)
    ema = series[0]
    for v in series[1:]:
        ema = v * k + ema * (1 - k)
    return ema


def _rsi(closes: list, period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, period + 1):
        d = closes[-period - 1 + i] - closes[-period - 1 + i - 1]
        (gains if d > 0 else losses).append(abs(d))
    avg_gain = sum(gains) / period if gains else 0
    avg_loss = sum(losses) / period if losses else 1e-9
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def run_options_backtest(
    index: str, algo_type: str, config: dict, days: int = 365
) -> dict:
    """
    Run 1Y option buying backtest for the given algo type.
    Returns full stats dict ready to save to PreBuiltAlgo model.
    """
    try:
        import yfinance as yf
        import pandas as pd
    except ImportError:
        return {"error": "yfinance/pandas not available"}

    end = date.today()
    start = end - timedelta(days=days + 30)  # extra buffer for indicators

    sym = YF_SYMBOLS.get(index.upper(), "^NSEI")
    logger.info("[BACKTEST] Downloading %s (%s) from %s to %s", index, sym, start, end)

    try:
        df_spot = yf.download(
            sym, start=str(start), end=str(end), progress=False, auto_adjust=True
        )
        df_vix = yf.download(
            YF_VIX, start=str(start), end=str(end), progress=False, auto_adjust=True
        )
    except Exception as e:
        logger.error("[BACKTEST] yfinance download error: %s", e)
        return {"error": str(e)}

    if df_spot.empty or len(df_spot) < 30:
        return {"error": f"Not enough spot data for {index}"}

    # Flatten multi-level columns if present
    if hasattr(df_spot.columns, "levels"):
        df_spot.columns = df_spot.columns.get_level_values(0)
    if hasattr(df_vix.columns, "levels"):
        df_vix.columns = df_vix.columns.get_level_values(0)

    df_spot = df_spot[["Open", "High", "Low", "Close"]].copy()
    df_spot.index = pd.to_datetime(df_spot.index).date

    vix_map = {}
    if not df_vix.empty:
        df_vix.index = pd.to_datetime(df_vix.index).date
        vix_map = df_vix["Close"].to_dict()

    closes = list(df_spot["Close"].values)
    dates = list(df_spot.index)

    # Restrict to last `days` trading days
    cutoff = end - timedelta(days=days)
    trade_start = 0
    for i, d in enumerate(dates):
        if d >= cutoff:
            trade_start = i
            break
    trade_start = max(trade_start, 20)  # need 20 bars for indicators

    sl_pct = config.get("sl_pct", 25) / 100
    tgt_pct = config.get("target_pct", 50) / 100
    lot_size = _lot_size_fn(index)
    lots = 1  # backtest assumes 1 lot

    initial_capital = 100_000.0
    equity = initial_capital
    equity_curve = [{"date": str(dates[trade_start]), "equity": round(equity, 2)}]
    trade_log = []
    monthly_pnl = defaultdict(float)

    win_pnl_total = 0.0
    loss_pnl_total = 0.0

    backtest_from = None
    backtest_to = str(dates[-1])

    for i in range(trade_start, len(dates)):
        d = dates[i]
        row = df_spot.iloc[i]
        spot = float(row["Close"])
        spot_open = float(row["Open"])
        vix = float(vix_map.get(d, 15.0) or 15.0)
        atm = _atm(spot, index)

        # Days to next weekly expiry (approx 3 trading days for intraday)
        dte = 3
        premium = _bs_premium(spot, vix, dte)

        sl = round(premium * (1 - sl_pct), 2)
        target = round(premium * (1 + tgt_pct), 2)

        hist_closes = closes[max(0, i - 50) : i]

        option_type = _get_direction(
            algo_type=algo_type,
            spot=spot,
            spot_open=spot_open,
            prev_close=float(df_spot.iloc[i - 1]["Close"]) if i > 0 else spot,
            hist_closes=hist_closes,
            config=config,
            date_obj=d,
            vix=vix,
        )

        if not option_type:
            continue

        if backtest_from is None:
            backtest_from = str(d)

        # Simulate intraday option premium using ATM delta model (~0.50)
        high = float(row["High"])
        low = float(row["Low"])
        spot_open = float(row["Open"])
        delta = 0.50

        pts_up = max(0.0, high - spot_open)
        pts_down = max(0.0, spot_open - low)

        # Net direction of the day (close vs open = actual intraday result)
        net_move = spot - spot_open  # positive = bullish day

        if option_type == "CE":
            fav_pts = max(0.0, net_move) if net_move > 0 else 0
            adv_pts = max(0.0, -net_move) if net_move < 0 else 0
            fav_high = round(premium + delta * pts_up, 2)
            adv_low = round(premium - delta * pts_down, 2)
        else:
            fav_pts = max(0.0, -net_move) if net_move < 0 else 0
            adv_pts = max(0.0, net_move) if net_move > 0 else 0
            fav_high = round(premium + delta * pts_down, 2)
            adv_low = round(premium - delta * pts_up, 2)

        adv_low = max(adv_low, 5.0)
        fav_high = max(fav_high, adv_low + 1)

        # Assume favorable move comes before adverse move when net day is in our favor
        favorable_day = (net_move > 0 and option_type == "CE") or (
            net_move < 0 and option_type == "PE"
        )

        exit_price = None
        exit_reason = None

        if favorable_day:
            # Check target first (move went our way)
            if fav_high >= target:
                exit_price = target
                exit_reason = "TARGET"
            elif adv_low <= sl:
                # Both target not reached AND SL hit (choppy) → SL
                exit_price = sl
                exit_reason = "SL"
            else:
                # Partial gain day — exit near EOD close
                eod_prem = round(premium + delta * net_move * 0.7, 2)
                exit_price = max(eod_prem, 5.0)
                exit_reason = "EOD"
        else:
            # Unfavorable day — SL first check
            if adv_low <= sl:
                exit_price = sl
                exit_reason = "SL"
            else:
                eod_prem = round(premium + delta * net_move * 0.7, 2)
                exit_price = max(eod_prem, 5.0)
                exit_reason = "EOD"

        pnl = round((exit_price - premium) * lot_size * lots, 2)
        pnl_pct = round((exit_price - premium) / premium * 100, 2)

        equity += pnl
        equity_curve.append({"date": str(d), "equity": round(equity, 2)})

        month_key = d.strftime("%Y-%m")
        monthly_pnl[month_key] = round(monthly_pnl[month_key] + pnl, 2)

        trade_log.append(
            {
                "date": str(d),
                "index": index,
                "strike": atm,
                "option_type": option_type,
                "entry": premium,
                "exit": exit_price,
                "sl": sl,
                "target": target,
                "pnl": pnl,
                "pnl_pct": pnl_pct,
                "exit_reason": exit_reason,
                "lots": lots,
            }
        )

        if pnl > 0:
            win_pnl_total += pnl
        else:
            loss_pnl_total += abs(pnl)

    if not trade_log:
        return {"error": "No trades generated in backtest"}

    wins = sum(1 for t in trade_log if t["pnl"] > 0)
    losses = len(trade_log) - wins
    total_trades = len(trade_log)
    gross_pnl = round(equity - initial_capital, 2)
    win_rate = round(wins / total_trades * 100, 2)
    profit_factor = round(win_pnl_total / loss_pnl_total, 2) if loss_pnl_total else 99.0
    avg_win = round(win_pnl_total / wins, 2) if wins else 0
    avg_loss = round(loss_pnl_total / losses, 2) if losses else 0
    rr_ratio = round(avg_win / avg_loss, 2) if avg_loss else 99.0

    # Max drawdown from equity curve
    peak = initial_capital
    max_dd = 0.0
    for pt in equity_curve:
        eq = pt["equity"]
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak * 100
        if dd > max_dd:
            max_dd = dd
    max_dd = round(max_dd, 2)

    # Returns
    return_1y = round((equity - initial_capital) / initial_capital * 100, 2)

    # 6-month return using midpoint of equity curve
    mid = len(equity_curve) // 2
    eq_mid = equity_curve[mid]["equity"] if equity_curve else initial_capital
    return_6m = round((equity - eq_mid) / eq_mid * 100, 2)

    # Monthly returns as pct
    monthly_returns_pct = {}
    running = initial_capital
    for mk in sorted(monthly_pnl.keys()):
        pct = round(monthly_pnl[mk] / running * 100, 2)
        monthly_returns_pct[mk] = pct
        running = max(running + monthly_pnl[mk], 1)

    avg_monthly_return = (
        round(sum(monthly_returns_pct.values()) / len(monthly_returns_pct), 2)
        if monthly_returns_pct
        else 0
    )

    return {
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "rr_ratio": rr_ratio,
        "max_drawdown_pct": max_dd,
        "return_6m": return_6m,
        "return_1y": return_1y,
        "gross_pnl_1y": gross_pnl,
        "total_trades": total_trades,
        "wins": wins,
        "losses": losses,
        "avg_monthly_return": avg_monthly_return,
        "backtest_from": backtest_from,
        "backtest_to": backtest_to,
        "equity_curve": equity_curve,
        "monthly_returns": monthly_returns_pct,
        "monthly_pnl": dict(monthly_pnl),
        "trade_log": trade_log[-100:],  # last 100 trades for display
    }


def _get_direction(
    algo_type, spot, spot_open, prev_close, hist_closes, config, date_obj, vix
) -> str:
    """Return 'CE', 'PE', or None (no trade today)."""

    pct_chg = (spot - prev_close) / prev_close * 100 if prev_close else 0
    gap_pct = (spot_open - prev_close) / prev_close * 100 if prev_close else 0

    if algo_type == "combo":
        # Multi-directional: use EMA + daily change
        if len(hist_closes) < 20:
            return None
        ema20 = _ema(hist_closes[-20:], 20)
        if spot > ema20 and pct_chg > 0.15:
            return "CE"
        elif spot < ema20 and pct_chg < -0.15:
            return "PE"
        return None

    elif algo_type == "orb":
        # Opening range: gap determines direction, skip flat opens
        threshold = config.get("gap_threshold", 0.3)
        if gap_pct > threshold:
            return "CE"
        elif gap_pct < -threshold:
            return "PE"
        return None

    elif algo_type == "signal":
        # Proxy: strong momentum day (>0.4% move)
        if pct_chg > 0.4:
            return "CE"
        elif pct_chg < -0.4:
            return "PE"
        return None

    elif algo_type == "trend":
        # Trend + RSI filter
        if len(hist_closes) < 15:
            return None
        ema9 = _ema(hist_closes[-9:], 9)
        ema20 = _ema(hist_closes[-20:] if len(hist_closes) >= 20 else hist_closes, 20)
        rsi = _rsi(hist_closes)
        if spot > ema9 > ema20 and rsi < 65:
            return "CE"
        elif spot < ema9 < ema20 and rsi > 35:
            return "PE"
        return None

    return None
