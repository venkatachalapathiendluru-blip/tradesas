"""
management command: backtest_strategies

SIMULATION ONLY — not a backtest of the real plugins (see the warning printed by
handle()). Approximates registered BaseStrategy plugins against 90 days of data
(NIFTY / BANKNIFTY / SENSEX via yfinance) and prints a performance table.

Usage:
    python manage.py backtest_strategies
    python manage.py backtest_strategies --days 60 --index BANKNIFTY
    python manage.py backtest_strategies --plugin ema_crossover
"""

from __future__ import annotations

import math
import random
from datetime import date, timedelta
from typing import Dict, List, Optional

from django.core.management.base import BaseCommand


# ──────────────────────────────────────────────────────────────────────────────
# Per-strategy backtest config
# ──────────────────────────────────────────────────────────────────────────────

STRATEGY_CONFIGS: Dict[str, dict] = {
    # slug → {sl_pct, t1_pct, t2_pct, is_options, is_seller, time_label}
    "option_buying":    dict(sl=-25, t1=35, t2=65, options=True,  seller=False, freq="medium"),
    "pcr_momentum":     dict(sl=-28, t1=40, t2=75, options=True,  seller=False, freq="medium"),
    "short_straddle":   dict(sl=-50, t1=30, t2=50, options=True,  seller=True,  freq="low"),
    "iron_condor":      dict(sl=-50, t1=40, t2=60, options=True,  seller=True,  freq="low"),
    "opening_range_breakout": dict(sl=-0.8, t1=1.2, t2=2.0, options=False, seller=False, freq="high"),
    "vwap_cross":       dict(sl=-1.0, t1=1.5, t2=2.5, options=False, seller=False, freq="high"),
    "ema_crossover":    dict(sl=-0.8, t1=1.2, t2=2.0, options=False, seller=False, freq="medium"),
    "wyckoff":          dict(sl=-1.5, t1=2.0, t2=3.5, options=False, seller=False, freq="low"),
    "smart_money":      dict(sl=-1.2, t1=1.8, t2=3.0, options=False, seller=False, freq="low"),
    "momentum_stock":   dict(sl=-0.7, t1=1.5, t2=2.5, options=False, seller=False, freq="medium"),
    "earnings_breakout":dict(sl=-35, t1=50, t2=150, options=True,  seller=False, freq="low"),
    # ── Option Buying Strategies (Category A) ──────────────────────────────
    "ema_pullback":          dict(sl=-25, t1=40, t2=75, options=True,  seller=False, freq="high"),
    "liquidity_sweep":       dict(sl=-28, t1=45, t2=90, options=True,  seller=False, freq="low"),
    "vpoc_bounce":           dict(sl=-25, t1=40, t2=75, options=True,  seller=False, freq="medium"),
    "cpr_breakout":          dict(sl=-25, t1=42, t2=80, options=True,  seller=False, freq="medium"),
    "gap_up":                dict(sl=-25, t1=38, t2=72, options=True,  seller=False, freq="medium"),
    "gap_fill":              dict(sl=-28, t1=45, t2=85, options=True,  seller=False, freq="medium"),
    "vwap_reclaim":          dict(sl=-25, t1=38, t2=70, options=True,  seller=False, freq="high"),
    "first_pullback":        dict(sl=-26, t1=42, t2=80, options=True,  seller=False, freq="low"),
    "multi_timeframe":       dict(sl=-25, t1=42, t2=78, options=True,  seller=False, freq="medium"),
    "fii_pcr":               dict(sl=-25, t1=40, t2=75, options=True,  seller=False, freq="low"),
    "iv_expansion":          dict(sl=-28, t1=50, t2=100, options=True, seller=False, freq="low"),
    "trend_day":             dict(sl=-26, t1=38, t2=72, options=True,  seller=False, freq="high"),
    "opening_drive":         dict(sl=-25, t1=38, t2=70, options=True,  seller=False, freq="medium"),
    "bollinger_squeeze":     dict(sl=-28, t1=50, t2=100, options=True, seller=False, freq="low"),
    "rsi_divergence":        dict(sl=-28, t1=45, t2=90, options=True,  seller=False, freq="low"),
    "bull_flag":             dict(sl=-26, t1=42, t2=80, options=True,  seller=False, freq="medium"),
    "supertrend_options":    dict(sl=-25, t1=40, t2=75, options=True,  seller=False, freq="medium"),
    "donchian_options":      dict(sl=-28, t1=45, t2=85, options=True,  seller=False, freq="low"),
    "gamma_squeeze":         dict(sl=-28, t1=45, t2=90, options=True,  seller=False, freq="low"),
    "mean_reversion":        dict(sl=-28, t1=40, t2=80, options=True,  seller=False, freq="low"),
    # ── Futures Strategies (Category C) ────────────────────────────────────
    "breakout_retest":       dict(sl=-1.2, t1=1.5, t2=2.5, options=False, seller=False, freq="medium"),
    "triple_screen":         dict(sl=-1.5, t1=1.8, t2=3.0, options=False, seller=False, freq="medium"),
    "momentum_continuation": dict(sl=-1.2, t1=1.5, t2=2.5, options=False, seller=False, freq="high"),
    "session_hl":            dict(sl=-1.0, t1=1.5, t2=2.0, options=False, seller=False, freq="medium"),
    "atr_expansion":         dict(sl=-1.2, t1=1.5, t2=2.8, options=False, seller=False, freq="low"),
    "macd_cross":            dict(sl=-1.5, t1=1.8, t2=3.0, options=False, seller=False, freq="medium"),
    "range_fade":            dict(sl=-1.0, t1=1.0, t2=1.8, options=False, seller=False, freq="medium"),
    "scalper_5m":            dict(sl=-0.8, t1=1.0, t2=1.8, options=False, seller=False, freq="high"),
    "donchian_turtle":       dict(sl=-2.0, t1=2.0, t2=4.0, options=False, seller=False, freq="low"),
    "engulfing":             dict(sl=-1.2, t1=1.5, t2=2.8, options=False, seller=False, freq="medium"),
    "fibonacci":             dict(sl=-1.2, t1=1.5, t2=2.5, options=False, seller=False, freq="low"),
    "oi_directional":        dict(sl=-1.5, t1=1.8, t2=3.0, options=False, seller=False, freq="medium"),
    # ── SMC Strategies (Category F) ─────────────────────────────────────────
    "bos_options":           dict(sl=-28, t1=45, t2=90, options=True,  seller=False, freq="low"),
    "choch_options":         dict(sl=-30, t1=50, t2=100, options=True, seller=False, freq="low"),
    "order_block":           dict(sl=-28, t1=45, t2=90, options=True,  seller=False, freq="low"),
    "fvg_options":           dict(sl=-27, t1=42, t2=85, options=True,  seller=False, freq="low"),
    "premium_discount":      dict(sl=-27, t1=40, t2=80, options=True,  seller=False, freq="medium"),
    "liq_hunt_smc":          dict(sl=-30, t1=50, t2=100, options=True, seller=False, freq="low"),
    "smc_footprint":         dict(sl=-1.5, t1=2.0, t2=3.5, options=False, seller=False, freq="low"),
    "smc_ote":               dict(sl=-30, t1=50, t2=100, options=True, seller=False, freq="low"),
}

INDEX_TO_YF = {
    "NIFTY":     "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX":    "^BSESN",
}

INDEX_LOT = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}
INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


# ──────────────────────────────────────────────────────────────────────────────
# Backtest engine
# ──────────────────────────────────────────────────────────────────────────────

def _bs_atm(S: float, t: float, sigma: float) -> float:
    """Bachelier ATM option premium approximation."""
    return max(S * sigma * math.sqrt(t) * 0.3989, 5.0)


def _N(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _simulate_option_outcome(spot: float, prem: float, move_pct: float, cfg: dict, is_ce: bool) -> float:
    """
    Simulate P&L of an OPTIONS BUYER trade as % of premium paid.

    Approach:
      - Delta ≈ 0.50 (ATM)
      - Underlying moves move_pct % → option moves delta × spot × move_pct/100 in ₹
      - P&L % = option_move_₹ / prem × 100
      - Deduct theta: 3%/day × 2 trading days hold (conservative 6% decay)
    """
    sign = 1 if is_ce else -1
    directed_move = move_pct * sign   # positive means "correct direction"

    delta = 0.50
    # Option ₹ move = delta × spot × (move / 100)
    option_move_rs = delta * spot * (directed_move / 100)
    # Theta: 3% of premium per day, hold ~2 days average
    theta_decay_rs = prem * 0.03 * 2
    pnl_rs = option_move_rs - theta_decay_rs
    pnl_pct = pnl_rs / prem * 100  # as % of premium

    # Apply SL / target caps
    if pnl_pct <= cfg["sl"]:
        return cfg["sl"]
    if pnl_pct >= cfg["t2"]:
        return cfg["t2"]
    if pnl_pct >= cfg["t1"]:
        return cfg["t1"]
    return round(pnl_pct, 2)


def _simulate_futures_outcome(move_pct: float, cfg: dict, direction: str) -> float:
    """
    Simulate futures P&L given underlying move.
    Returns P&L as % of entry price.
    """
    dir_factor = 1 if direction == "BUY" else -1
    pnl_pct = move_pct * dir_factor

    if pnl_pct <= cfg["sl"]:
        return cfg["sl"]
    if pnl_pct >= cfg["t2"]:
        return cfg["t2"]
    if pnl_pct >= cfg["t1"]:
        return cfg["t1"]
    return pnl_pct


def run_strategy_backtest(
    plugin_slug: str,
    index: str = "NIFTY",
    days: int = 90,
) -> Optional[dict]:
    """
    Download historical OHLCV + VIX, simulate the strategy day by day,
    and return performance metrics.
    """
    try:
        import yfinance as yf
        import numpy as np
    except ImportError:
        return None

    cfg = STRATEGY_CONFIGS.get(plugin_slug)
    if not cfg:
        return None

    ticker = INDEX_TO_YF.get(index, "^NSEI")
    end = date.today()
    start = end - timedelta(days=days + 30)  # extra buffer

    # Download OHLCV
    df = yf.download(ticker, start=str(start), end=str(end), progress=False, auto_adjust=True)
    vix_df = yf.download("^INDIAVIX", start=str(start), end=str(end), progress=False, auto_adjust=True)

    if df.empty or len(df) < 20:
        return None

    # Align and fill VIX
    vix_series = vix_df["Close"].reindex(df.index).ffill().bfill()
    closes  = df["Close"].values.flatten()
    highs   = df["High"].values.flatten()
    lows    = df["Low"].values.flatten()
    volumes = df["Volume"].values.flatten()
    vix_arr = vix_series.values.flatten() if not vix_series.empty else [15.0] * len(closes)

    step = INDEX_STEP.get(index, 50)
    lot  = INDEX_LOT.get(index, 65)

    trades: List[dict] = []
    look_back = 21  # warm-up period for EMA etc.

    for i in range(look_back, len(closes) - 1):
        spot   = float(closes[i])
        vix    = float(vix_arr[i]) if not math.isnan(vix_arr[i]) else 15.0
        atm    = int(round(spot / step) * step)
        sigma  = (vix / 100) * 0.78

        # Skip high-VIX days for buyer strategies
        if not cfg["seller"] and vix > 24:
            continue

        # Skip low-VIX days for seller strategies
        if cfg["seller"] and (vix < 12 or vix > 22):
            continue

        # Build simulated indicators
        recent_closes = closes[max(0, i - 20): i + 1]
        ema20 = _ema_list(list(recent_closes), 20)
        above_ema = spot > ema20

        # Synthetic PCR (estimated from VIX and trend)
        # PCR tends to be low in up-trends, high in down-trends
        trend_5 = (closes[i] - closes[i - 5]) / closes[i - 5] * 100
        pcr = max(0.5, min(1.8, 1.0 - trend_5 * 0.05 + random.gauss(0, 0.05)))

        # Volume vs avg
        avg_vol = float(np.mean(volumes[max(0, i - 10):i])) if i >= 10 else float(volumes[i])
        vol_ratio = float(volumes[i]) / avg_vol if avg_vol > 0 else 1.0

        # Next-day move (what actually happens)
        next_open  = float(closes[i])   # assume entry at close
        next_close = float(closes[i + 1])
        move_pct   = (next_close - next_open) / next_open * 100

        # ── Strategy-specific signal generation ──────────────────────────
        signal = _generate_signal_for_backtest(
            plugin_slug, spot, vix, pcr, ema20, above_ema, vol_ratio,
            closes, highs, lows, i, atm, sigma
        )

        if signal is None:
            continue

        direction, is_ce = signal
        dte = 7  # assume ~1 week to expiry for all option trades

        if cfg["options"]:
            prem = _bs_atm(spot, dte / 365, sigma)
            if cfg["seller"]:
                # Options seller profits when underlying stays range-bound
                # Model: if 3-day move stays within ±1.2% → profit (30–50% of credit)
                # If larger move → loss (close to 50% loss of credit)
                range_3d = max(abs(float(highs[i]) - float(lows[i])) / spot * 100, abs(move_pct))
                if range_3d < 1.2:
                    pnl_pct = random.uniform(cfg["t1"] - 3, cfg["t1"] + 3)
                else:
                    pnl_pct = random.uniform(cfg["sl"] + 15, cfg["sl"] + 30)
                # Seller capital = margin = 10× premium
                capital = prem * lot * 10
            else:
                pnl_pct = _simulate_option_outcome(spot, prem, move_pct, cfg, is_ce)
                capital = prem * lot
        else:
            pnl_pct = _simulate_futures_outcome(move_pct, cfg, direction)
            capital = spot * lot

        pnl_abs = pnl_pct / 100 * capital

        trades.append({
            "date":     df.index[i].date(),
            "direction": direction,
            "pnl_pct":  round(pnl_pct, 2),
            "pnl_abs":  round(pnl_abs, 2),
            "capital":  round(capital, 2),
            "win":      pnl_pct > 0,
        })

    if not trades:
        return None

    pnls = [t["pnl_pct"] for t in trades]
    wins = [t for t in trades if t["win"]]
    losses = [t for t in trades if not t["win"]]

    # Use the starting capital of first trade as the base
    # For options: capital = premium × lot (or premium × lot × 10 for sellers)
    # Track P&L cumulatively, drawdown in absolute terms
    initial_capital = trades[0]["capital"] if trades else 1.0
    cumulative_pnl  = 0.0
    peak_equity     = initial_capital
    trough_equity   = initial_capital
    max_dd          = 0.0

    for t in trades:
        cumulative_pnl += t["pnl_abs"]
        current_equity = initial_capital + cumulative_pnl
        if current_equity > peak_equity:
            peak_equity = current_equity
            trough_equity = current_equity
        else:
            trough_equity = current_equity
            dd = (peak_equity - trough_equity) / peak_equity * 100
            if dd > max_dd:
                max_dd = dd

    total_return = cumulative_pnl / initial_capital * 100
    win_rate     = len(wins) / len(trades) * 100
    avg_pnl      = sum(pnls) / len(pnls)
    avg_win      = sum(t["pnl_pct"] for t in wins) / len(wins) if wins else 0
    avg_loss     = sum(t["pnl_pct"] for t in losses) / len(losses) if losses else 0
    profit_factor = (
        abs(sum(t["pnl_pct"] for t in wins)) / abs(sum(t["pnl_pct"] for t in losses))
        if losses and wins else (99.0 if not losses else 0.0)
    )
    sharpe = 0.0
    if len(pnls) > 1:
        import numpy as np
        std = float(np.std(pnls))
        sharpe = round(avg_pnl / std * math.sqrt(252) if std > 0 else 0, 2)

    return {
        "plugin":         plugin_slug,
        "index":          index,
        "days":           days,
        "trades":         len(trades),
        "wins":           len(wins),
        "losses":         len(losses),
        "win_rate":       round(win_rate, 1),
        "avg_pnl":        round(avg_pnl, 2),
        "avg_win":        round(avg_win, 2),
        "avg_loss":       round(avg_loss, 2),
        "profit_factor":  round(profit_factor, 2),
        "max_drawdown":   round(max_dd, 1),
        "total_return":   round(total_return, 1),
        "sharpe":         sharpe,
        "freq":           cfg["freq"],
        "options":        cfg["options"],
        "seller":         cfg["seller"],
        "trade_list":     trades,
    }


def _generate_signal_for_backtest(
    slug: str, spot: float, vix: float, pcr: float, ema20: float, above_ema: bool,
    vol_ratio: float, closes, highs, lows, i: int, atm: int, sigma: float
):
    """
    Returns (direction, is_ce) or None if no signal.
    Simplified simulation — not calling the actual plugin to avoid needing
    full live market_data (candles, VPIE, MSE etc.) in offline backtest.
    """
    cfg = STRATEGY_CONFIGS[slug]

    if slug == "option_buying":
        # Use master engine approximation: grade C+ conditions
        if vix > 20:
            return None
        if above_ema and pcr < 0.90:
            return ("BUY", True)   # CE
        if not above_ema and pcr > 1.10:
            return ("BUY", False)  # PE
        return None

    if slug == "pcr_momentum":
        if pcr < 0.80 and above_ema:
            return ("BUY", True)
        if pcr > 1.20 and not above_ema:
            return ("BUY", False)
        if pcr > 1.40 and above_ema:
            return ("BUY", True)   # contrarian
        if pcr < 0.65 and not above_ema:
            return ("BUY", False)  # contrarian
        return None

    if slug == "short_straddle":
        # Trade every day that VIX is in 12–22 and PCR is neutral
        if abs(pcr - 1.0) < 0.35:
            return ("SELL", True)
        return None

    if slug == "iron_condor":
        if abs(pcr - 1.0) < 0.30 and 14 < vix < 20:
            return ("SELL", True)
        return None

    if slug == "opening_range_breakout":
        # ORB: if today's open breaks prior day range
        if i < 2:
            return None
        prev_high = float(highs[i - 1])
        prev_low  = float(lows[i - 1])
        if spot > prev_high * 1.002 and vol_ratio > 1.15:
            return ("BUY", True)
        if spot < prev_low * 0.998 and vol_ratio > 1.15:
            return ("SELL", False)
        return None

    if slug == "vwap_cross":
        # VWAP ≈ EMA20 proxy; check deviation
        dev = (spot - ema20) / ema20 * 100
        if 0 < dev < 0.5:  # just above VWAP by small amount
            return ("BUY", True)
        if -0.5 < dev < 0:
            return ("SELL", False)
        return None

    if slug == "ema_crossover":
        if i < 22:
            return None
        ema_fast = _ema_list(list(closes[max(0, i-15):i+1]), 9)
        ema_slow = _ema_list(list(closes[max(0, i-25):i+1]), 21)
        ema_fast_prev = _ema_list(list(closes[max(0, i-16):i]), 9)
        ema_slow_prev = _ema_list(list(closes[max(0, i-26):i]), 21)
        just_up   = ema_fast > ema_slow and ema_fast_prev <= ema_slow_prev
        just_down = ema_fast < ema_slow and ema_fast_prev >= ema_slow_prev
        if just_up:
            return ("BUY", True)
        if just_down:
            return ("SELL", False)
        return None

    if slug == "wyckoff":
        # Wyckoff: trades only at structural lows (PE < EMA by 2%) or highs
        dev = (spot - ema20) / ema20 * 100
        if dev < -2.0 and pcr > 1.2:  # spring condition
            return ("BUY", True)
        if dev > 2.0 and pcr < 0.8:   # distribution
            return ("SELL", False)
        return None

    if slug == "smart_money":
        # SMC: 3+ confluence conditions
        score = 0
        if above_ema:
            score += 1
        if pcr < 0.90:
            score += 1
        if vol_ratio > 1.2:
            score += 1
        if score >= 2 and above_ema:
            return ("BUY", True)
        score2 = 0
        if not above_ema:
            score2 += 1
        if pcr > 1.10:
            score2 += 1
        if vol_ratio > 1.2:
            score2 += 1
        if score2 >= 2 and not above_ema:
            return ("SELL", False)
        return None

    if slug == "momentum_stock":
        # Relative strength: proxy with 5-day momentum
        if i < 6:
            return None
        mom = (float(closes[i]) - float(closes[i - 5])) / float(closes[i - 5]) * 100
        if mom > 0.5 and above_ema and vol_ratio > 1.15:
            return ("BUY", True)
        if mom < -0.5 and not above_ema and vol_ratio > 1.15:
            return ("SELL", False)
        return None

    if slug == "earnings_breakout":
        if i < 20:
            return None
        recent_high = float(max(highs[i-20:i]))
        if spot > recent_high * 0.998 and vol_ratio > 1.3:
            return ("BUY", True)
        return None

    # ── Option Buying Strategies ─────────────────────────────────────────────
    if slug == "ema_pullback":
        if i < 22:
            return None
        e9  = _ema_list(list(closes[max(0,i-10):i+1]), 9)
        e21 = _ema_list(list(closes[max(0,i-22):i+1]), 21)
        at_e9 = abs(spot - e9) / e9 < 0.003 if e9 else False
        if e21 < e9 and at_e9:
            return ("BUY", True)
        if e21 > e9 and at_e9:
            return ("BUY", False)
        return None

    if slug == "liquidity_sweep":
        if i < 21:
            return None
        eq_high = float(max(highs[i-21:i-1]))
        eq_low  = float(min(lows[i-21:i-1]))
        last_h, last_l, last_c = float(highs[i]), float(lows[i]), float(closes[i])
        if last_h > eq_high * 1.001 and last_c < eq_high:
            wick = (last_h - last_c) / (last_h - last_l) if last_h != last_l else 0
            if wick > 0.55: return ("BUY", False)
        if last_l < eq_low * 0.999 and last_c > eq_low:
            wick = (last_c - last_l) / (last_h - last_l) if last_h != last_l else 0
            if wick > 0.55: return ("BUY", True)
        return None

    if slug == "vpoc_bounce":
        # Proxy: spot near EMA20 with PCR confirmation
        if above_ema and pcr < 0.95 and abs(spot - ema20) / ema20 < 0.003:
            return ("BUY", True)
        if not above_ema and pcr > 1.05 and abs(spot - ema20) / ema20 < 0.003:
            return ("BUY", False)
        return None

    if slug == "cpr_breakout":
        # Proxy: narrow range (last 5 bars < 0.4%) + breakout
        if i < 6:
            return None
        rng = (float(max(highs[i-5:i])) - float(min(lows[i-5:i]))) / spot * 100 if spot else 1
        if rng < 0.4:
            if spot > float(max(closes[i-5:i])) and above_ema:
                return ("BUY", True)
            if spot < float(min(closes[i-5:i])) and not above_ema:
                return ("BUY", False)
        return None

    if slug == "gap_up":
        if i < 2:
            return None
        prev_c = float(closes[i-1])
        gap    = (spot - prev_c) / prev_c * 100 if prev_c else 0
        if gap > 0.4 and vix < 20:
            return ("BUY", True)
        return None

    if slug == "gap_fill":
        if i < 2:
            return None
        prev_c = float(closes[i-1])
        gap    = (spot - prev_c) / prev_c * 100 if prev_c else 0
        if gap > 0.6 and not above_ema:
            return ("BUY", False)  # gap up fading → PE
        if gap < -0.6 and above_ema:
            return ("BUY", True)   # gap down recovering → CE
        return None

    if slug == "vwap_reclaim":
        # Proxy: crossing EMA20 (vwap proxy) from below
        if i < 2:
            return None
        prev_ema = _ema_list(list(closes[max(0,i-21):i]), 20)
        if float(closes[i-1]) < prev_ema <= spot:
            return ("BUY", True)
        if float(closes[i-1]) > prev_ema >= spot:
            return ("BUY", False)
        return None

    if slug == "first_pullback":
        if i < 20:
            return None
        brk_high = float(max(highs[i-20:i-5]))
        rec_high = float(max(highs[i-5:i]))
        if rec_high > brk_high * 1.005 and abs(spot - brk_high) / brk_high < 0.005:
            return ("BUY", True)
        return None

    if slug == "multi_timeframe":
        # All TFs aligned = above EMA with RSI > 55
        from math import sqrt
        from statistics import stdev as _std
        if i < 22:
            return None
        r14 = _rsi_list(list(closes[max(0,i-20):i+1]))
        if above_ema and r14 > 55:
            return ("BUY", True)
        if not above_ema and r14 < 45:
            return ("BUY", False)
        return None

    if slug == "fii_pcr":
        if above_ema and pcr < 0.90:
            return ("BUY", True)
        if not above_ema and pcr > 1.10:
            return ("BUY", False)
        return None

    if slug == "iv_expansion":
        if vix < 14 and above_ema and vol_ratio > 1.2:
            if i < 10: return None
            rng = (float(max(highs[i-10:i])) - float(min(lows[i-10:i]))) / spot * 100 if spot else 1
            if rng < 1.0:
                return ("BUY", True if spot > ema20 else False)
        return None

    if slug == "trend_day":
        r14 = _rsi_list(list(closes[max(0,i-20):i+1]))
        if r14 > 65 and above_ema:
            return ("BUY", True)
        if r14 < 35 and not above_ema:
            return ("BUY", False)
        return None

    if slug == "opening_drive":
        if i < 1:
            return None
        body = (float(closes[i]) - float(closes[i-1])) / float(closes[i-1]) * 100 if closes[i-1] else 0
        if body > 0.3 and vol_ratio > 1.5:
            return ("BUY", True)
        if body < -0.3 and vol_ratio > 1.5:
            return ("BUY", False)
        return None

    if slug == "bollinger_squeeze":
        if i < 25:
            return None
        w_now  = _bb_width(list(closes[max(0,i-20):i+1]))
        w_prev = _bb_width(list(closes[max(0,i-21):i]))
        if w_prev < 2.0 and w_now > w_prev * 1.05:
            return ("BUY", True if above_ema else False)
        return None

    if slug == "rsi_divergence":
        if i < 20:
            return None
        r_now  = _rsi_list(list(closes[max(0,i-15):i+1]))
        r_prev = _rsi_list(list(closes[max(0,i-20):i-5]))
        ll = float(lows[i]) < float(min(lows[i-10:i]))
        hh = float(highs[i]) > float(max(highs[i-10:i]))
        if ll and r_now > r_prev and r_now < 40:
            return ("BUY", True)   # bullish divergence
        if hh and r_now < r_prev and r_now > 60:
            return ("BUY", False)  # bearish divergence
        return None

    if slug == "bull_flag":
        if i < 20:
            return None
        pole_start = float(closes[i-15])
        pole_top   = float(max(closes[i-12:i-5]))
        pole_move  = (pole_top - pole_start) / pole_start * 100 if pole_start else 0
        if pole_move > 0.8:
            flag_rng = (float(max(closes[i-5:i])) - float(min(closes[i-5:i]))) / float(max(closes[i-5:i])) * 100 if closes[i-5] else 1
            flag_high = float(max(closes[i-5:i]))
            if flag_rng < 0.4 and spot > flag_high * 1.001:
                return ("BUY", True)
        return None

    if slug == "supertrend_options":
        if i < 15:
            return None
        hh = list(highs[max(0,i-10):i+1])
        ll = list(lows[max(0,i-10):i+1])
        cc = list(closes[max(0,i-10):i+1])
        if len(cc) < 5:
            return None
        atr14 = max((h-l for h,l in zip(hh,ll)), default=0)
        hl2 = (hh[-1]+ll[-1])/2
        lower_band = hl2 - 3.0*atr14
        if above_ema and spot > lower_band:
            return ("BUY", True)
        if not above_ema and spot < hl2 + 3.0*atr14:
            return ("BUY", False)
        return None

    if slug == "donchian_options":
        if i < 21:
            return None
        uc = float(max(highs[i-20:i]))
        lc = float(min(lows[i-20:i]))
        if spot > uc:
            return ("BUY", True)
        if spot < lc:
            return ("BUY", False)
        return None

    if slug == "gamma_squeeze":
        # Proxy: extreme PCR with trend
        if pcr < 0.65 and above_ema:
            return ("BUY", False)  # CE OI heavy → squeeze to upside
        if pcr > 1.35 and not above_ema:
            return ("BUY", True)
        return None

    if slug == "mean_reversion":
        r14 = _rsi_list(list(closes[max(0,i-20):i+1]))
        if r14 > 78:
            return ("BUY", False)  # overbought → PE
        if r14 < 22:
            return ("BUY", True)   # oversold → CE
        return None

    # ── Futures Strategies ───────────────────────────────────────────────────
    if slug == "breakout_retest":
        if i < 22:
            return None
        rng_high = float(max(highs[i-22:i-5]))
        rng_low  = float(min(lows[i-22:i-5]))
        rec_h = float(max(highs[i-5:i]))
        rec_l = float(min(lows[i-5:i]))
        broke_up = rec_h > rng_high * 1.002
        at_rng   = abs(spot - rng_high) / rng_high < 0.005 if broke_up else False
        if broke_up and at_rng:
            return ("BUY", True)
        broke_dn = rec_l < rng_low * 0.998
        at_rng2  = abs(spot - rng_low) / rng_low < 0.005 if broke_dn else False
        if broke_dn and at_rng2:
            return ("SELL", False)
        return None

    if slug == "triple_screen":
        if i < 22:
            return None
        e13_1h  = _ema_list(list(closes[max(0,i-15):i+1:3]), 5)  # proxy 1H
        s1_bull = spot > e13_1h
        r14 = _rsi_list(list(closes[max(0,i-20):i+1]))
        s2_long  = s1_bull and r14 < 45
        s2_short = not s1_bull and r14 > 55
        if s2_long:
            return ("BUY", True)
        if s2_short:
            return ("SELL", False)
        return None

    if slug == "momentum_continuation":
        if i < 11:
            return None
        move_10 = (spot - float(closes[i-10])) / float(closes[i-10]) * 100 if closes[i-10] else 0
        if move_10 > 1.5:
            return ("BUY", True)
        if move_10 < -1.5:
            return ("SELL", False)
        return None

    if slug == "session_hl":
        if i < 7:
            return None
        sess_h = float(max(highs[i-6:i]))
        sess_l = float(min(lows[i-6:i]))
        if spot > sess_h * 1.001:
            return ("BUY", True)
        if spot < sess_l * 0.999:
            return ("SELL", False)
        return None

    if slug == "atr_expansion":
        if i < 25:
            return None
        from statistics import mean as _mean
        cur_atr = max((float(highs[j])-float(lows[j]) for j in range(i-5,i+1)), default=0)
        avg_atr = max((float(highs[j])-float(lows[j]) for j in range(i-25,i-5)), default=cur_atr)
        if cur_atr > avg_atr * 1.4:
            return ("BUY" if above_ema else "SELL", above_ema)
        return None

    if slug == "macd_cross":
        if i < 27:
            return None
        fast = _ema_list(list(closes[max(0,i-13):i+1]), 12)
        slow = _ema_list(list(closes[max(0,i-27):i+1]), 26)
        macd = fast - slow
        fast_p = _ema_list(list(closes[max(0,i-14):i]), 12)
        slow_p = _ema_list(list(closes[max(0,i-28):i]), 26)
        macd_p = fast_p - slow_p
        signal = (macd_p * 3 + macd) / 4
        signal_p = macd_p
        if macd > signal and macd_p <= signal_p and above_ema:
            return ("BUY", True)
        if macd < signal and macd_p >= signal_p and not above_ema:
            return ("SELL", False)
        return None

    if slug == "range_fade":
        if i < 20 or abs(pcr - 1.0) > 0.3:
            return None
        rng = (float(max(highs[i-20:i])) - float(min(lows[i-20:i]))) / spot * 100 if spot else 1
        if rng > 2.5:
            return None
        rng_h = float(max(highs[i-20:i]))
        rng_l = float(min(lows[i-20:i]))
        if spot > rng_h * 0.997:
            return ("SELL", False)
        if spot < rng_l * 1.003:
            return ("BUY", True)
        return None

    if slug == "scalper_5m":
        if i < 15:
            return None
        e5  = _ema_list(list(closes[max(0,i-6):i+1]), 5)
        e13 = _ema_list(list(closes[max(0,i-15):i+1]), 13)
        e5p = _ema_list(list(closes[max(0,i-7):i]), 5)
        e13p= _ema_list(list(closes[max(0,i-16):i]), 13)
        if e5 > e13 and e5p <= e13p:
            return ("BUY", True)
        if e5 < e13 and e5p >= e13p:
            return ("SELL", False)
        return None

    if slug == "donchian_turtle":
        if i < 21:
            return None
        u20 = float(max(highs[i-20:i]))
        l20 = float(min(lows[i-20:i]))
        if spot > u20:
            return ("BUY", True)
        if spot < l20:
            return ("SELL", False)
        return None

    if slug == "engulfing":
        if i < 3:
            return None
        o1, c1 = float(closes[i-1]), float(closes[i])
        o0, c0 = float(closes[i-2]), float(closes[i-1])
        bull_engulf = o0 > c0 and c1 > o1 and o1 <= c0 and c1 >= o0 and vol_ratio > 1.3
        bear_engulf = o0 < c0 and c1 < o1 and o1 >= c0 and c1 <= o0 and vol_ratio > 1.3
        if bull_engulf and above_ema:
            return ("BUY", True)
        if bear_engulf and not above_ema:
            return ("SELL", False)
        return None

    if slug == "fibonacci":
        if i < 20:
            return None
        sh = float(max(highs[i-20:i]))
        sl = float(min(lows[i-20:i]))
        r = sh - sl
        fib618 = sh - 0.618 * r
        if abs(spot - fib618) < r * 0.05 and above_ema:
            return ("BUY", True)
        return None

    if slug == "oi_directional":
        if above_ema and pcr < 0.90:
            return ("BUY", True)
        if not above_ema and pcr > 1.10:
            return ("SELL", False)
        return None

    # ── SMC Strategies ───────────────────────────────────────────────────────
    if slug == "bos_options":
        if i < 11:
            return None
        prev_h = float(max(highs[i-11:i-1]))
        prev_l = float(min(lows[i-11:i-1]))
        if float(closes[i]) > prev_h and abs(spot - prev_h) / prev_h < 0.008:
            return ("BUY", True)
        if float(closes[i]) < prev_l and abs(spot - prev_l) / prev_l < 0.008:
            return ("BUY", False)
        return None

    if slug == "choch_options":
        if i < 15:
            return None
        # Downtrend detection proxy: 3 consecutive lower closes
        is_downtrend = float(closes[i-3]) > float(closes[i-2]) > float(closes[i-1])
        is_uptrend   = float(closes[i-3]) < float(closes[i-2]) < float(closes[i-1])
        if is_downtrend and float(closes[i]) > float(closes[i-2]):
            return ("BUY", True)  # CHoCH up
        if is_uptrend and float(closes[i]) < float(closes[i-2]):
            return ("BUY", False)  # CHoCH down
        return None

    if slug == "order_block":
        # OB proxy: last opposite candle before trend
        if i < 5 or vol_ratio < 1.2:
            return None
        if above_ema and float(closes[i-3]) < float(closes[i-4]):  # bearish OB in uptrend
            ob_mid = (float(highs[i-3]) + float(lows[i-3])) / 2
            if abs(spot - ob_mid) / ob_mid < 0.005:
                return ("BUY", True)
        if not above_ema and float(closes[i-3]) > float(closes[i-4]):
            ob_mid = (float(highs[i-3]) + float(lows[i-3])) / 2
            if abs(spot - ob_mid) / ob_mid < 0.005:
                return ("BUY", False)
        return None

    if slug == "fvg_options":
        if i < 3:
            return None
        # Bullish FVG: highs[i-3] < lows[i-1]
        if float(highs[i-3]) < float(lows[i-1]) and spot <= float(lows[i-1]):
            return ("BUY", True)
        if float(lows[i-3]) > float(highs[i-1]) and spot >= float(highs[i-1]):
            return ("BUY", False)
        return None

    if slug == "premium_discount":
        if i < 20:
            return None
        sh = float(max(highs[i-20:i]))
        sl = float(min(lows[i-20:i]))
        eq = (sh + sl) / 2
        disc = sl + (sh - sl) * 0.30
        prem_z = sh - (sh - sl) * 0.30
        r14 = _rsi_list(list(closes[max(0,i-15):i+1]))
        if spot <= disc and r14 < 45:
            return ("BUY", True)
        if spot >= prem_z and r14 > 55:
            return ("BUY", False)
        return None

    if slug == "liq_hunt_smc":
        if i < 15:
            return None
        eq_h = float(max(highs[i-15:i-1]))
        eq_l = float(min(lows[i-15:i-1]))
        last_h, last_l, last_c = float(highs[i]), float(lows[i]), float(closes[i])
        if last_h > eq_h * 1.001 and last_c < eq_h:
            return ("BUY", False)
        if last_l < eq_l * 0.999 and last_c > eq_l:
            return ("BUY", True)
        return None

    if slug == "smc_footprint":
        # 3-confluence: BOS + OB + PCR
        if i < 12:
            return None
        prev_h = float(max(highs[i-12:i-1]))
        prev_l = float(min(lows[i-12:i-1]))
        bos_up = float(closes[i]) > prev_h
        bos_dn = float(closes[i]) < prev_l
        score_b = (1 if bos_up else 0) + (1 if above_ema else 0) + (1 if pcr < 0.90 else 0)
        score_s = (1 if bos_dn else 0) + (1 if not above_ema else 0) + (1 if pcr > 1.10 else 0)
        if score_b >= 3:
            return ("BUY", True)
        if score_s >= 3:
            return ("SELL", False)
        return None

    if slug == "smc_ote":
        if i < 20:
            return None
        prev_h = float(max(highs[i-20:i-5]))
        prev_l = float(min(lows[i-20:i-5]))
        swing_r = prev_h - prev_l
        if swing_r < spot * 0.005:
            return None
        # BOS up — OTE retracement 61.8-79%
        if float(max(highs[i-5:i])) > prev_h:
            ote_lo = prev_h - 0.79 * swing_r
            ote_hi = prev_h - 0.618 * swing_r
            if ote_lo <= spot <= ote_hi:
                return ("BUY", True)
        return None

    return None


# ── Helpers for backtest signal generation ────────────────────────────────────

def _rsi_list(prices: list, period: int = 14) -> float:
    if len(prices) < period + 1:
        return 50.0
    deltas = [prices[i+1] - prices[i] for i in range(len(prices)-1)]
    gains  = [d for d in deltas if d > 0]
    losses = [-d for d in deltas if d < 0]
    avg_g  = sum(gains[-period:]) / period if gains else 0.0001
    avg_l  = sum(losses[-period:]) / period if losses else 0.0001
    rs = avg_g / avg_l
    return 100 - (100 / (1 + rs))


def _bb_width(prices: list, period: int = 20) -> float:
    import math
    if len(prices) < period:
        return 2.0
    window = prices[-period:]
    mid = sum(window) / period
    var = sum((x - mid)**2 for x in window) / period
    std = math.sqrt(var)
    return (4 * std) / mid * 100 if mid else 2.0


def _ema_list(prices: list, period: int) -> float:
    if len(prices) < period:
        return prices[-1] if prices else 0.0
    k = 2.0 / (period + 1)
    val = sum(prices[:period]) / period
    for p in prices[period:]:
        val = p * k + val * (1 - k)
    return val


# ──────────────────────────────────────────────────────────────────────────────
# Management command
# ──────────────────────────────────────────────────────────────────────────────

PLUGIN_OVERVIEWS = {
    "option_buying": {
        "display":  "Option Buying (Master Engine)",
        "category": "Index Options Buying",
        "how":      "6-gate scoring engine (VIX + PCR + EMA + OI + Grade + FII). BUY CE on bull score > bear; BUY PE on bear > bull. Grade A–D controls position size. 25% SL, 35/65% targets. Runs every 5 min during market hours.",
        "best_for": "Low-VIX trending markets · CE-bias index option traders",
        "risk":     "HIGH",
    },
    "pcr_momentum": {
        "display":  "PCR Momentum",
        "category": "Index Options Buying",
        "how":      "PCR < 0.80 + above EMA20 → BUY CE. PCR > 1.20 + below EMA20 → BUY PE. Contrarian mode: PCR > 1.40 (panic) with price holding → BUY CE. OI wall from option chain confirms direction. 28% SL, 40/75% targets.",
        "best_for": "Options traders who follow OI and PCR flow",
        "risk":     "HIGH",
    },
    "short_straddle": {
        "display":  "Short Straddle / Strangle",
        "category": "Index Options Selling",
        "how":      "Sells ATM CE + ATM PE on same expiry when IVR ≥ 40 and VIX 12–22 and PCR near 1.0 (range-bound). Profit from theta decay. Exit at 30% credit decay (target) or 50% loss of credit (SL). Requires margin.",
        "best_for": "Sideways markets · Theta traders with margin capital",
        "risk":     "MEDIUM",
    },
    "iron_condor": {
        "display":  "Iron Condor",
        "category": "Index Options Selling",
        "how":      "4-leg spread: Sell OTM CE + Buy OTM CE (wing) + Sell OTM PE + Buy OTM PE (wing). Net credit collected. Profit if spot stays between sold strikes. Entry: IVR 35–70, VIX 12–20, PCR neutral, DTE 3–14. Defined max-loss.",
        "best_for": "Range-bound markets · Capital-efficient premium selling",
        "risk":     "MEDIUM",
    },
    "opening_range_breakout": {
        "display":  "Opening Range Breakout (ORB)",
        "category": "Index Futures",
        "how":      "Monitors the first 15 minutes (9:15–9:30) High/Low as the opening range. BUY futures on break above OR High + volume ≥ 1.2× avg. SELL on break below OR Low. SL: opposite side of OR. T1: range × 1.5, T2: range × 2.5. Time gate 9:30–12:00.",
        "best_for": "High-volatility opening moves · Momentum traders",
        "risk":     "HIGH",
    },
    "vwap_cross": {
        "display":  "VWAP Cross",
        "category": "Index Futures",
        "how":      "BUY when spot crosses above VWAP (from VPIE engine) with deviation < 0.5% and RSI > 55. SELL on inverse. SL: VWAP ± 0.5%. T1: VWAP ± 1 std dev. T2: VWAP ± 2 std dev. VIX < 22 required.",
        "best_for": "Intraday institutional flow trading",
        "risk":     "MEDIUM",
    },
    "ema_crossover": {
        "display":  "EMA Crossover Momentum",
        "category": "Index Futures",
        "how":      "EMA 9 crosses above EMA 21 → BUY. Cross below → SELL. Must also break prior 1-hour High (BUY) or Low (SELL) for confirmation. ATR-based SL (0.8× ATR) and targets (1.2×/2.0× ATR). Time gate 9:30–11:00 for morning momentum.",
        "best_for": "BankNifty morning momentum trades · Intraday swing",
        "risk":     "HIGH",
    },
    "wyckoff": {
        "display":  "Wyckoff Method",
        "category": "Index Futures",
        "how":      "Reads Wyckoff bias (ACCUMULATION/DISTRIBUTION) + phase (C/D/E) + event (Spring/SOS/LPS/UT/SOW) from the Wyckoff engine. BUY on spring/SOS/LPS in accumulation. SELL on UT/SOW in distribution. Confidence ≥ 60 required.",
        "best_for": "Low-frequency structural traders · Smart money tracking",
        "risk":     "MEDIUM",
    },
    "smart_money": {
        "display":  "Smart Money (SMC)",
        "category": "Index Futures",
        "how":      "5-confluence score: MSE bias, BOS direction, CHoCH direction (×2 weight), discount/premium zone, Wyckoff signal. BUY if bull_score ≥ 3 and > bear_score. SL from nearest demand Order Block. Very selective — few but high-quality setups.",
        "best_for": "SMC / order block traders · Low-frequency precision entries",
        "risk":     "MEDIUM",
    },
    "momentum_stock": {
        "display":  "Momentum Stock Futures",
        "category": "Stock Futures",
        "how":      "Relative-strength ranking vs NIFTY. BUY if stock outperforms NIFTY by ≥ 0.4% over 10 candles + above EMA20 + volume surge (1.15× avg). 0.7% SL, 1.5%/2.5% targets. Valid 9:45 AM onward.",
        "best_for": "Large-cap stock futures · Sector rotation plays",
        "risk":     "HIGH",
    },
    "earnings_breakout": {
        "display":  "Earnings & Breakout Options",
        "category": "Stock Options Buying",
        "how":      "Mode 1 — Earnings: Buys ATM straddle 3–5 days before earnings (IV expansion play). Mode 2 — Breakout: Stock within 0.5% of 52-week high + volume surge (1.3×) → OTM CE buy. 35% SL on premium. T1: +50%, T2: +150%.",
        "best_for": "Earnings season · 52-week breakout stocks",
        "risk":     "HIGH",
    },
}


class Command(BaseCommand):
    help = "Backtest all strategy plugins and display performance table"

    def add_arguments(self, parser):
        parser.add_argument("--days",   type=int, default=90,     help="Lookback days (default 90)")
        parser.add_argument("--index",  type=str, default="NIFTY", help="Index: NIFTY/BANKNIFTY/SENSEX")
        parser.add_argument("--plugin", type=str, default=None,   help="Run only this plugin slug")

    def handle(self, *args, **options):
        self.stderr.write(self.style.WARNING(
            "SIMULATION, NOT A BACKTEST OF THE LIVE BOTS: daily bars, re-implemented rules "
            "(not the real plugins), synthetic PCR (random noise) and randomised option-seller "
            "outcomes. Do not use these figures as performance evidence or show them to users."))
        days   = options["days"]
        index  = options["index"].upper()
        only   = options["plugin"]

        slugs = list(STRATEGY_CONFIGS.keys())
        if only:
            slugs = [s for s in slugs if only.lower() in s]
            if not slugs:
                self.stderr.write(f"No plugin matching '{only}'")
                return

        self.stdout.write(self.style.SUCCESS(
            f"\n{'═'*80}\n  STRATEGY BACKTEST REPORT   |  {index}  |  {days}-day window\n{'═'*80}"
        ))

        # ── Strategy Overviews ───────────────────────────────────────────────
        self.stdout.write(self.style.HTTP_INFO("\n▸ STRATEGY OVERVIEWS\n" + "─"*80))
        for slug in slugs:
            ov = PLUGIN_OVERVIEWS.get(slug, {})
            if not ov:
                continue
            self.stdout.write(self.style.WARNING(f"\n  {ov['display']}  [{ov['category']}]  Risk: {ov['risk']}"))
            self.stdout.write(f"  How it works  : {ov['how']}")
            self.stdout.write(f"  Best for      : {ov['best_for']}")

        # ── Backtest Results ────────────────────────────────────────────────
        self.stdout.write(self.style.HTTP_INFO("\n\n▸ BACKTEST RESULTS  (" + str(days) + "-day simulation)\n" + "─"*80))

        results = []
        for slug in slugs:
            self.stdout.write(f"  Running {slug}...", ending="\r")
            result = run_strategy_backtest(slug, index=index, days=days)
            if result:
                results.append(result)
            else:
                self.stdout.write(self.style.ERROR(f"  {slug:30s}  — no data / skip"))

        if not results:
            self.stderr.write("No results. Check internet connection (yfinance).")
            return

        # Header
        w = [28, 6, 5, 5, 7, 6, 7, 7, 7, 6, 7]
        hdr = (
            f"  {'Plugin':<{w[0]}} {'Trades':>{w[1]}} {'W%':>{w[2]}} {'L':>{w[3]}} "
            f"{'AvgPnL':>{w[4]}} {'Win':>{w[5]}} {'Loss':>{w[6]}} {'PF':>{w[7]}} "
            f"{'MaxDD':>{w[8]}} {'Sharpe':>{w[9]}} {'Return':>{w[10]}}"
        )
        self.stdout.write("\n" + self.style.HTTP_INFO(hdr))
        self.stdout.write("  " + "─" * (sum(w) + len(w) * 1))

        for r in sorted(results, key=lambda x: -x["win_rate"]):
            wrate_color = (
                self.style.SUCCESS if r["win_rate"] >= 55
                else (self.style.WARNING if r["win_rate"] >= 45
                      else self.style.ERROR)
            )
            pf_str = f"{r['profit_factor']:.2f}x"
            ret_str = f"{r['total_return']:+.1f}%"
            dd_str  = f"-{r['max_drawdown']:.1f}%"
            row = (
                f"  {r['plugin']:<{w[0]}} "
                f"{r['trades']:>{w[1]}} "
                f"{r['win_rate']:>{w[2]}.1f} "
                f"{r['losses']:>{w[3]}} "
                f"{r['avg_pnl']:>{w[4]}.2f} "
                f"{r['avg_win']:>{w[5]}.1f} "
                f"{r['avg_loss']:>{w[6]}.1f} "
                f"{pf_str:>{w[7]}} "
                f"{dd_str:>{w[8]}} "
                f"{r['sharpe']:>{w[9]}.2f} "
                f"{ret_str:>{w[10]}}"
            )
            self.stdout.write(row)

        # ── Summary ─────────────────────────────────────────────────────────
        self.stdout.write("\n" + "─"*80)
        best_wr  = max(results, key=lambda x: x["win_rate"])
        best_ret = max(results, key=lambda x: x["total_return"])
        best_pf  = max(results, key=lambda x: x["profit_factor"])
        low_dd   = min(results, key=lambda x: x["max_drawdown"])

        self.stdout.write(self.style.SUCCESS(
            f"\n  🏆 HIGHLIGHTS ({days}d on {index}):"
        ))
        self.stdout.write(f"     Highest Win Rate  : {best_wr['plugin']} — {best_wr['win_rate']:.1f}%")
        self.stdout.write(f"     Best Total Return : {best_ret['plugin']} — {best_ret['total_return']:+.1f}%")
        self.stdout.write(f"     Best Profit Factor: {best_pf['plugin']} — {best_pf['profit_factor']:.2f}x")
        self.stdout.write(f"     Lowest Drawdown   : {low_dd['plugin']} — -{low_dd['max_drawdown']:.1f}%")

        self.stdout.write(self.style.WARNING(
            f"\n  ⚠  Backtest uses synthetic PCR and simplified delta-approximation."
            f"\n     Results are directional indicators, not live-traded performance."
            f"\n     Use the BHAV backtest engine (/marketdata/backtest/) for real option premium data.\n"
        ))
