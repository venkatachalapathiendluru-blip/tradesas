"""
backtesting/metrics.py — Trade performance metrics calculator.

READ-ONLY: no DB writes, no live trading impact.
"""
from __future__ import annotations
import math
from typing import List, Dict, Optional


def win_rate(trades: List[Dict]) -> float:
    """Percentage of trades that hit target (WIN_T1 or WIN_T2)."""
    if not trades:
        return 0.0
    wins = sum(1 for t in trades if t.get("outcome") in ("WIN", "WIN_T1", "WIN_T2"))
    return round(wins / len(trades) * 100, 2)


def loss_rate(trades: List[Dict]) -> float:
    resolved = [t for t in trades if t.get("outcome") in
                ("WIN", "WIN_T1", "WIN_T2", "LOSS", "EXPIRED")]
    if not resolved:
        return 0.0
    losses = sum(1 for t in resolved if t.get("outcome") == "LOSS")
    return round(losses / len(resolved) * 100, 2)


def profit_factor(trades: List[Dict]) -> float:
    """Sum of gross profits / sum of gross losses. >1 = edge exists."""
    gross_win  = sum(t["pnl_pct"] for t in trades if (t.get("pnl_pct") or 0) > 0)
    gross_loss = sum(abs(t["pnl_pct"]) for t in trades if (t.get("pnl_pct") or 0) < 0)
    if gross_loss == 0:
        return 9.99 if gross_win > 0 else 0.0
    return round(gross_win / gross_loss, 3)


def expectancy(trades: List[Dict]) -> float:
    """Average P&L per trade (positive = edge). In % terms."""
    pnls = [t.get("pnl_pct") or 0 for t in trades]
    if not pnls:
        return 0.0
    return round(sum(pnls) / len(pnls), 3)


def max_drawdown(trades: List[Dict]) -> float:
    """Maximum peak-to-trough drawdown on equity curve (cumulative P&L %)."""
    if not trades:
        return 0.0
    cumulative = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in trades:
        cumulative += (t.get("pnl_pct") or 0)
        if cumulative > peak:
            peak = cumulative
        dd = peak - cumulative
        if dd > max_dd:
            max_dd = dd
    return round(max_dd, 2)


def sharpe_ratio(trades: List[Dict], risk_free_annual: float = 6.5) -> float:
    """
    Simplified Sharpe using per-trade P&L as 'daily returns'.
    risk_free_annual is India risk-free rate in %.
    """
    pnls = [t.get("pnl_pct") or 0 for t in trades]
    if len(pnls) < 2:
        return 0.0
    n = len(pnls)
    mean_ret = sum(pnls) / n
    variance = sum((p - mean_ret) ** 2 for p in pnls) / (n - 1)
    std_dev  = math.sqrt(variance) if variance > 0 else 0.0001
    # Annualise: ~252 trading days/year, ~1 trade/day approx
    rf_per_trade = risk_free_annual / 252
    sharpe = (mean_ret - rf_per_trade) / std_dev * math.sqrt(252)
    return round(sharpe, 3)


def avg_holding_bars(trades: List[Dict]) -> float:
    """Average number of bars (days) held. Uses entry/exit dates if available."""
    bars = []
    for t in trades:
        if t.get("entry_date") and t.get("exit_date"):
            try:
                import datetime
                entry = datetime.datetime.fromisoformat(str(t["entry_date"]))
                exit_ = datetime.datetime.fromisoformat(str(t["exit_date"]))
                bars.append((exit_ - entry).days)
            except Exception:
                bars.append(1)
        else:
            bars.append(1)
    return round(sum(bars) / len(bars), 2) if bars else 1.0


def consecutive_stats(trades: List[Dict]) -> Dict:
    """Max win streak, max loss streak, current streak."""
    max_win_streak = max_loss_streak = current_streak = 0
    current_type = None
    streak = 0
    for t in trades:
        is_win = t.get("outcome") in ("WIN", "WIN_T1", "WIN_T2")
        is_loss = t.get("outcome") == "LOSS"
        if not (is_win or is_loss):
            continue
        t_type = "W" if is_win else "L"
        if t_type == current_type:
            streak += 1
        else:
            current_type = t_type
            streak = 1
        if t_type == "W":
            max_win_streak = max(max_win_streak, streak)
        else:
            max_loss_streak = max(max_loss_streak, streak)
    return {
        "max_win_streak":  max_win_streak,
        "max_loss_streak": max_loss_streak,
        "current_streak":  streak,
        "current_type":    current_type or "N",
    }


def equity_curve(trades: List[Dict]) -> List[Dict]:
    """Return cumulative P&L series for charting."""
    cumulative = 0.0
    curve = []
    for i, t in enumerate(trades):
        cumulative += (t.get("pnl_pct") or 0)
        curve.append({
            "trade_n":    i + 1,
            "date":       t.get("entry_date") or t.get("trade_date") or "",
            "pnl_pct":    round(t.get("pnl_pct") or 0, 2),
            "cumulative": round(cumulative, 2),
            "outcome":    t.get("outcome", ""),
        })
    return curve


def full_metrics(trades: List[Dict], label: str = "") -> Dict:
    """All metrics in one call."""
    resolved = [t for t in trades if t.get("outcome") not in (None, "PENDING")]
    wins   = [t for t in resolved if t.get("outcome") in ("WIN", "WIN_T1", "WIN_T2")]
    losses = [t for t in resolved if t.get("outcome") == "LOSS"]
    t2_wins = [t for t in resolved if t.get("outcome") == "WIN_T2"]
    expired = [t for t in resolved if t.get("outcome") == "EXPIRED"]
    pnls   = [t.get("pnl_pct") or 0 for t in resolved]
    win_pnls  = [t.get("pnl_pct") or 0 for t in wins]
    loss_pnls = [t.get("pnl_pct") or 0 for t in losses]

    cs = consecutive_stats(resolved)

    return {
        "label":            label,
        "total_trades":     len(trades),
        "resolved_trades":  len(resolved),
        "wins":             len(wins),
        "losses":           len(losses),
        "t2_wins":          len(t2_wins),
        "expired":          len(expired),
        "win_rate":         win_rate(resolved),
        "loss_rate":        loss_rate(resolved),
        "profit_factor":    profit_factor(resolved),
        "expectancy":       expectancy(resolved),
        "max_drawdown":     max_drawdown(resolved),
        "sharpe":           sharpe_ratio(resolved),
        "avg_pnl":          round(sum(pnls) / len(pnls), 2) if pnls else 0,
        "avg_win":          round(sum(win_pnls) / len(win_pnls), 2) if win_pnls else 0,
        "avg_loss":         round(sum(loss_pnls) / len(loss_pnls), 2) if loss_pnls else 0,
        "max_win":          round(max(pnls), 2) if pnls else 0,
        "max_loss":         round(min(pnls), 2) if pnls else 0,
        "total_pnl":        round(sum(pnls), 2),
        "avg_holding_bars": avg_holding_bars(resolved),
        "max_win_streak":   cs["max_win_streak"],
        "max_loss_streak":  cs["max_loss_streak"],
        "equity_curve":     equity_curve(resolved),
    }
