"""Advanced Strategy Backtester — evaluates user-defined Entry Conditions against historical OHLCV data.

Uses the same marketdata.indicators library as the live ConditionEngine.
Supports: indicator (94+ types) and price conditions.
"""

import logging
import statistics
import math
from datetime import date

import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)

COSTS = {
    "brokerage_per_lot": 20,
    "stt_futures_sell": 0.0001,
    "exchange_charge": 0.0000019,
    "sebi_charge": 0.000001,
    "gst_rate": 0.18,
    "stamp_duty": 0.00002,
    "slippage_points": 1.0,
}

FUTURES_META = {
    "NIFTY_FUT": {"lot_size": 65, "margin_pct": 0.10},
    "BANKNIFTY_FUT": {"lot_size": 30, "margin_pct": 0.12},
    "SENSEX_FUT": {"lot_size": 20, "margin_pct": 0.10},
    "FINNIFTY_FUT": {"lot_size": 25, "margin_pct": 0.11},
}


def compute_sharpe(daily_returns: list, rf: float = 0.068) -> float:
    if len(daily_returns) < 5:
        return 0.0
    rf_d = rf / 252
    excess = [r - rf_d for r in daily_returns]
    mean_e = statistics.mean(excess)
    std_e = statistics.stdev(excess) if len(excess) > 1 else 1
    if std_e == 0:
        return 0.0
    return round(mean_e / std_e * math.sqrt(252), 3)


def compute_max_dd(equity_curve: list):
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


class StrategyBacktester:
    """Backtests a Strategy by replaying its entry conditions against historical daily OHLCV data."""

    def run(self, strategy, from_date, to_date, capital=100000, lots=None,
            sl_value=None, target_rr=None):
        try:
            from marketdata.models import MarketRecord
        except ImportError:
            return {"error": "MarketRecord model not available"}

        index = strategy.index_name
        meta = FUTURES_META.get(strategy.instrument, {"lot_size": 65})
        lot_size = meta["lot_size"]
        lots = lots or strategy.lots
        sl_pts = sl_value if sl_value is not None else float(strategy.sl_value)
        rr = target_rr if target_rr is not None else float(strategy.target_rr)

        records = list(
            MarketRecord.objects.filter(
                index=index, interval="1d",
                date__gte=from_date, date__lte=to_date,
            )
            .order_by("date")
            .values("date", "open", "high", "low", "close", "volume")
        )

        if len(records) < 30:
            return {"error": f"Not enough data ({len(records)} days). Need 30+ trading days."}

        df = pd.DataFrame(records)
        for col in ["open", "high", "low", "close"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
        df = df.dropna(subset=["close"]).reset_index(drop=True)

        conditions = strategy.entry_conditions
        if not conditions:
            return {"error": "No entry conditions defined in strategy."}

        # Pre-compute needed indicators for the full dataset
        indicators = self._precompute_indicators(df, conditions)
        if "error" in indicators:
            return indicators

        # Iterate bars
        trades = []
        open_trade = None
        equity = float(capital)
        equity_curve = [equity]
        max_warmup = self._max_warmup(conditions)

        for i in range(max_warmup, len(df)):
            bar = df.iloc[i]

            # ── Exit check ──
            if open_trade:
                sl = open_trade["sl"]
                target = open_trade["target"]
                ep = open_trade["entry_price"]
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
                    qty = lots * lot_size
                    gross = (exit_price - ep) * qty
                    if direction == "SHORT":
                        gross = -gross
                    turnover = (ep + exit_price) * qty
                    brokerage = COSTS["brokerage_per_lot"] * lots * 2
                    stt = exit_price * qty * COSTS["stt_futures_sell"]
                    exchange = turnover * COSTS["exchange_charge"]
                    sebi = turnover * COSTS["sebi_charge"]
                    gst = (brokerage + exchange) * COSTS["gst_rate"]
                    stamp = ep * qty * COSTS["stamp_duty"]
                    total_cost = brokerage + stt + exchange + sebi + gst + stamp
                    pnl = round(gross - total_cost, 2)

                    open_trade.update({
                        "exit_price": round(exit_price, 2),
                        "exit_date": str(bar["date"]),
                        "pnl": pnl,
                        "pnl_pct": round(pnl / capital * 100, 2),
                    })
                    trades.append(open_trade)
                    equity += pnl
                    equity_curve.append(round(equity, 2))
                    open_trade = None
                    continue

            # ── Entry check ──
            if not open_trade:
                entry_signal, direction = self._evaluate_conditions(
                    conditions, indicators, df, i
                )
                if entry_signal:
                    entry_price = float(bar["open"]) + (
                        COSTS["slippage_points"] if direction == "LONG"
                        else -COSTS["slippage_points"]
                    )
                    if direction == "LONG":
                        sl_price = entry_price - sl_pts
                        target_price = entry_price + sl_pts * rr
                    else:
                        sl_price = entry_price + sl_pts
                        target_price = entry_price - sl_pts * rr

                    open_trade = {
                        "entry_date": str(bar["date"]),
                        "entry_price": round(entry_price, 2),
                        "direction": direction,
                        "sl": round(sl_price, 2),
                        "target": round(target_price, 2),
                        "lots": lots,
                        "lot_size": lot_size,
                        "instrument": strategy.instrument,
                    }

        if not trades:
            return {"error": "No trades generated. Check conditions, date range, or instrument."}

        # ── Compute stats ──
        wins = [t for t in trades if t.get("pnl", 0) > 0]
        losses = [t for t in trades if t.get("pnl", 0) <= 0]
        total_pnl = sum(t.get("pnl", 0) for t in trades)
        max_dd, max_dd_abs = compute_max_dd(equity_curve)

        # Profit Factor
        gross_win = sum(t["pnl"] for t in wins)
        gross_loss = abs(sum(t["pnl"] for t in losses))
        pf = round(gross_win / gross_loss, 2) if gross_loss else 999.0

        # Daily returns for Sharpe
        daily_returns = [
            equity_curve[i] / equity_curve[i - 1] - 1
            for i in range(1, len(equity_curve))
        ]
        sharpe = compute_sharpe(daily_returns)

        initial_equity = equity_curve[0]
        return_pct = round((equity - initial_equity) / initial_equity * 100, 2)

        # Avg trade duration
        durations = []
        for t in trades:
            try:
                ed = date.fromisoformat(t["entry_date"])
                xd = date.fromisoformat(t["exit_date"])
                durations.append((xd - ed).days)
            except Exception:
                pass
        avg_hold = round(statistics.mean(durations), 1) if durations else 0

        # Recovery factor
        rf = round(total_pnl / max_dd_abs, 2) if max_dd_abs else 999.0

        return {
            "total_trades": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(trades) * 100, 1),
            "total_pnl": round(total_pnl, 2),
            "avg_pnl": round(total_pnl / len(trades), 2),
            "max_drawdown": max_dd,
            "max_dd_abs": round(max_dd_abs, 2),
            "sharpe_ratio": sharpe,
            "profit_factor": pf,
            "recovery_factor": rf,
            "avg_hold_days": avg_hold,
            "equity_final": round(equity, 2),
            "return_pct": return_pct,
            "capital": capital,
            "lots": lots,
            "sl_value": sl_pts,
            "target_rr": rr,
            "equity_curve": [round(v, 2) for v in equity_curve],
            "trades": trades[-200:],
            "instrument": strategy.instrument,
            "index": index,
            "from_date": str(from_date),
            "to_date": str(to_date),
        }

    # ── Condition evaluation ────────────────────────────────────────

    def _evaluate_conditions(self, conditions, indicators, df, idx):
        """Returns (entry_triggered, direction). direction is always 'LONG' for now."""
        passed_all = True
        for cond in conditions:
            ctype = cond.get("type", "")
            ok, _ = self._eval_one(cond, indicators, df, idx, ctype)
            if not ok:
                passed_all = False
                break
        if passed_all:
            return True, "LONG"
        return False, None

    def _eval_one(self, cond, indicators, df, idx, ctype):
        if ctype == "indicator":
            return self._eval_indicator(cond, indicators, df, idx)
        if ctype == "price":
            return self._eval_price(cond, df, idx)
        if ctype in ("time", "signal", "vix", "pcr", "oi"):
            # These are live-only; skip in backtest with a pass
            return True, None
        return False, f"Unknown: {ctype}"

    def _eval_indicator(self, cond, indicators, df, idx):
        ind = cond.get("indicator", "").upper()
        comp = cond.get("comparison", ">")
        value = float(cond.get("value", 0))
        period = int(cond.get("period", 14))
        key = f"{ind}:{period}"

        series = indicators.get(key)
        if series is None or idx >= len(series):
            return False, f"{key} unavailable"

        current = float(series.iloc[idx])
        if pd.isna(current):
            return False, f"{key} NaN"

        passed = self._compare(current, comp, value, df, idx)
        return passed, f"{ind}({period})={current:.2f} {comp} {value}"

    def _eval_price(self, cond, df, idx):
        comp = cond.get("comparison", ">")
        value = float(cond.get("value", 0))
        spot = float(df.iloc[idx]["close"])
        passed = self._compare(spot, comp, value, df, idx)
        return passed, f"Spot={spot:.0f} {comp} {value}"

    def _compare(self, current, comp, value, df, idx):
        operations = {
            ">": lambda c, v: c > v,
            "<": lambda c, v: c < v,
            ">=": lambda c, v: c >= v,
            "<=": lambda c, v: c <= v,
            "==": lambda c, v: abs(c - v) < 0.01,
            "crosses_above": lambda c, v: c > v,
            "breaks_above": lambda c, v: c > v,
            "crosses_below": lambda c, v: c < v,
            "breaks_below": lambda c, v: c < v,
            "bullish": lambda c, v: c > 0,
            "bearish": lambda c, v: c < 0,
        }
        op = operations.get(comp)
        if op:
            return op(current, value)
        # price_above / price_below compare indicator value to spot
        if comp == "price_above":
            spot = float(df.iloc[idx]["close"])
            return spot > current
        if comp == "price_below":
            spot = float(df.iloc[idx]["close"])
            return spot < current
        return False

    # ── Pre-computation ─────────────────────────────────────────────

    def _precompute_indicators(self, df, conditions):
        """Compute all needed indicator series for the full dataset."""
        from marketdata import indicators as ind

        needed = {}
        for cond in conditions:
            if cond.get("type") == "indicator":
                key = f"{cond.get('indicator','').upper()}:{int(cond.get('period',14))}"
                if key not in needed:
                    needed[key] = (cond.get("indicator", "").upper(), int(cond.get("period", 14)))

        if not needed:
            return {}

        close = df["close"]
        high = df["high"]
        low = df["low"]
        volume = df["volume"]
        result = {}

        for key, (ind_name, period) in needed.items():
            try:
                series = self._compute_one(ind_name, period, close, high, low, volume)
                if series is not None:
                    result[key] = series
            except Exception as e:
                logger.warning(f"Pre-compute error {ind_name}: {e}")

        return result

    def _compute_one(self, ind_name, period, close, high, low, volume):
        from marketdata import indicators as ind

        # Moving Averages
        ma_map = {
            "SMA": lambda: ind.sma(close, period), "EMA": lambda: ind.ema(close, period),
            "WMA": lambda: ind.wma(close, period), "HMA": lambda: ind.hma(close, period),
            "ALMA": lambda: ind.alma(close, period), "KAMA": lambda: ind.kama(close, period),
            "TEMA": lambda: ind.tema(close, period), "DEMA": lambda: ind.dema(close, period),
            "T3": lambda: ind.t3(close, period), "VIDYA": lambda: ind.vidya(close, period),
            "VWMA": lambda: ind.vwma(close, volume, period),
            "LINREG": lambda: ind.linreg(close, period),
            "MIDPOINT": lambda: ind.midpoint(high, low, period),
            "HT_TRENDLINE": lambda: ind.ht_trendline(close),
        }
        fn = ma_map.get(ind_name)
        if fn:
            s = fn()
            return s if isinstance(s, pd.Series) and len(s) > 0 else None

        # Momentum
        if ind_name == "RSI":
            s = ind.rsi(close, period)
            return s if isinstance(s, pd.Series) and len(s) > 0 else None
        if ind_name in ("STOCH_K", "STOCH_D"):
            s = ind.stoch(high, low, close, period)
            col = "stoch_k" if ind_name == "STOCH_K" else "stoch_d"
            return s[col] if len(s) > 0 else None
        if ind_name in ("STOCH_RSI_K", "STOCH_RSI_D"):
            s = ind.stoch_rsi(close, period)
            col = "stoch_rsi_k" if ind_name == "STOCH_RSI_K" else "stoch_rsi_d"
            return s[col] if len(s) > 0 else None
        if ind_name == "WILLIAMS_R":
            s = ind.williams_r(high, low, close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name in ("MACD", "MACD_SIGNAL", "MACD_HIST"):
            s = ind.macd(close)
            col = {"MACD": "macd", "MACD_SIGNAL": "signal", "MACD_HIST": "histogram"}[ind_name]
            return s[col] if len(s) > 0 else None
        if ind_name == "CCI":
            s = ind.cci(high, low, close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name in ("ADX", "DI_PLUS", "DI_MINUS"):
            s = ind.adx(high, low, close, period)
            col = {"ADX": "adx", "DI_PLUS": "plus_di", "DI_MINUS": "minus_di"}[ind_name]
            return s[col] if len(s) > 0 else None
        if ind_name == "MFI":
            s = ind.mfi(high, low, close, volume, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "ROC":
            s = ind.roc(close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "MOM":
            s = ind.mom(close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "TSI":
            s = ind.tsi(close)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "UO":
            s = ind.uo(high, low, close)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "APO":
            s = ind.apo(close)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "PPO":
            s = ind.ppo(close)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "CMO":
            s = ind.cmo(close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "TRIX":
            s = ind.trix(close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name in ("AROON_UP", "AROON_DOWN", "AROON_OSC"):
            s = ind.aroon(high, low, period)
            col = {"AROON_UP": "aroon_up", "AROON_DOWN": "aroon_down", "AROON_OSC": "aroon_osc"}[ind_name]
            return s[col] if len(s) > 0 else None
        if ind_name == "KVO":
            s = ind.kvo(high, low, close, volume)
            return s if isinstance(s, pd.Series) else None

        # Volatility
        if ind_name == "ATR":
            s = ind.atr(high, low, close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name in ("BB_UPPER", "BB_LOWER", "BB_MIDDLE", "BB_WIDTH", "BB_PCT"):
            s = ind.bb(close, period)
            col = {"BB_UPPER": "bb_upper", "BB_LOWER": "bb_lower", "BB_MIDDLE": "bb_middle",
                   "BB_WIDTH": "bb_width", "BB_PCT": "bb_pct"}[ind_name]
            return s[col] if len(s) > 0 else None
        if ind_name in ("KC_UPPER", "KC_LOWER"):
            s = ind.kc(high, low, close, period)
            col = {"KC_UPPER": "kc_upper", "KC_LOWER": "kc_lower"}[ind_name]
            return s[col] if len(s) > 0 else None
        if ind_name in ("DC_UPPER", "DC_LOWER"):
            s = ind.donchian(high, low, period)
            col = {"DC_UPPER": "dc_upper", "DC_LOWER": "dc_lower"}[ind_name]
            return s[col] if len(s) > 0 else None
        if ind_name == "ATRP":
            s = ind.atrp(high, low, close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "MASS_INDEX":
            s = ind.mass_index(high, low, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "HV":
            s = ind.hw_volatility(close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "UI":
            s = ind.ui(close, period)
            return s if isinstance(s, pd.Series) else None

        # Volume
        vol_map = {
            "OBV": lambda: ind.obv(close, volume),
            "VWAP": lambda: ind.vwap(high, low, close, volume),
            "AD": lambda: ind.ad(high, low, close, volume),
            "ADOSC": lambda: ind.adosc(high, low, close, volume),
            "CMF": lambda: ind.cmf(high, low, close, volume, period),
            "FORCE_IDX": lambda: ind.force_index(close, volume, period),
            "EOM": lambda: ind.eom(high, low, volume, period),
            "NVI": lambda: ind.nvi(close, volume),
            "PVI": lambda: ind.pvi(close, volume),
            "VPT": lambda: ind.vpt(close, volume),
            "VT": lambda: ind.vt(close, volume, period),
            "FI": lambda: ind.fi(close, volume),
        }
        fn = vol_map.get(ind_name)
        if fn:
            s = fn()
            return s if isinstance(s, pd.Series) else None

        # Statistical
        stat_map = {
            "ZSCORE": lambda: ind.zscore(close, period),
            "MAD": lambda: ind.mad(close, period),
            "KURTOSIS": lambda: ind.kurtosis(close, period),
            "SKEW": lambda: ind.skew(close, period),
            "ENTROPY": lambda: ind.entropy(close, period),
            "PCT_CHANGE": lambda: ind.pct_change_s(close, period),
            "LN_RETURN": lambda: ind.ln_return(close),
            "STDDEV": lambda: ind.stddev(close, period),
            "VARIANCE": lambda: ind.var(close, period),
        }
        fn = stat_map.get(ind_name)
        if fn:
            s = fn()
            return s if isinstance(s, pd.Series) else None

        # Composite
        if ind_name == "SUPERTREND":
            s = ind.supertrend(high, low, close, period)
            return s["supertrend_dir"] if len(s) > 0 else None
        if ind_name == "PSAR":
            s = ind.psar(high, low)
            return s if isinstance(s, pd.Series) else None
        if ind_name in ("TENKAN_SEN", "KIJUN_SEN", "SENKOU_A", "SENKOU_B"):
            s = ind.ichimoku(high, low, close)
            col = {"TENKAN_SEN": "tenkan_sen", "KIJUN_SEN": "kijun_sen",
                   "SENKOU_A": "senkou_a", "SENKOU_B": "senkou_b"}[ind_name]
            return s[col] if len(s) > 0 else None
        if ind_name in ("VORTEX_PLUS", "VORTEX_MINUS"):
            s = ind.vortex(high, low, close, period)
            col = {"VORTEX_PLUS": "vortex_plus", "VORTEX_MINUS": "vortex_minus"}[ind_name]
            return s[col] if len(s) > 0 else None
        if ind_name == "RVI":
            s = ind.rvi(high, low, close, period)
            return s if isinstance(s, pd.Series) else None
        if ind_name == "COPPOCK":
            s = ind.coppock(close)
            return s if isinstance(s, pd.Series) else None

        logger.warning(f"Unknown indicator: {ind_name}")
        return None

    def _max_warmup(self, conditions):
        warmup = 30
        for cond in conditions:
            if cond.get("type") == "indicator":
                period = int(cond.get("period", 14))
                warmup = max(warmup, period * 3)
        return warmup
