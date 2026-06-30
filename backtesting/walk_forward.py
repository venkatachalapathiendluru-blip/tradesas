"""
Walk-Forward Backtesting Framework

Tests strategy robustness by:
  1. Training on in-sample window
  2. Testing on out-of-sample window
  3. Rolling the window forward
  4. Aggregating OOS (out-of-sample) performance

This prevents over-fitting — a strategy that passes walk-forward is
likely to work on unseen data.

Usage:
    from backtesting.walk_forward import WalkForwardRunner
    runner = WalkForwardRunner(
        index="NIFTY",
        total_days=365,
        train_days=120,
        test_days=30,
        step_days=30,
    )
    report = runner.run()
    print(report.summary())
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)

# ── Result types ──────────────────────────────────────────────────────────────

@dataclass
class WindowResult:
    window_id: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    # In-sample metrics
    is_trades: int = 0
    is_win_rate: float = 0.0
    is_avg_pnl: float = 0.0
    is_sharpe: float = 0.0
    is_max_dd: float = 0.0
    # Out-of-sample metrics
    oos_trades: int = 0
    oos_win_rate: float = 0.0
    oos_avg_pnl: float = 0.0
    oos_sharpe: float = 0.0
    oos_max_dd: float = 0.0
    # Degradation ratio (oos / is — ideally close to 1.0)
    wr_degradation: float = 0.0
    pnl_degradation: float = 0.0


@dataclass
class WalkForwardReport:
    index: str
    windows: List[WindowResult] = field(default_factory=list)
    # Aggregate OOS metrics
    total_oos_trades: int = 0
    aggregate_oos_win_rate: float = 0.0
    aggregate_oos_avg_pnl: float = 0.0
    aggregate_oos_sharpe: float = 0.0
    aggregate_oos_max_dd: float = 0.0
    efficiency_ratio: float = 0.0   # avg OOS win rate / avg IS win rate
    is_robust: bool = False         # True if efficiency_ratio >= 0.7

    def summary(self) -> str:
        lines = [
            f"Walk-Forward Report — {self.index}",
            f"Windows tested: {len(self.windows)}",
            f"Total OOS trades: {self.total_oos_trades}",
            f"Aggregate OOS Win Rate: {self.aggregate_oos_win_rate:.1f}%",
            f"Aggregate OOS Avg P&L: {self.aggregate_oos_avg_pnl:+.1f}%",
            f"Aggregate OOS Sharpe: {self.aggregate_oos_sharpe:.2f}",
            f"Aggregate OOS Max Drawdown: {self.aggregate_oos_max_dd:.1f}%",
            f"Efficiency Ratio (OOS/IS): {self.efficiency_ratio:.2f}",
            f"Strategy Robust: {'YES ✓' if self.is_robust else 'NO ✗ — may be over-fit'}",
        ]
        for w in self.windows:
            lines.append(
                f"  Window {w.window_id}: IS {w.train_start}→{w.train_end} "
                f"[WR {w.is_win_rate:.0f}%] | "
                f"OOS {w.test_start}→{w.test_end} "
                f"[WR {w.oos_win_rate:.0f}%, P&L {w.oos_avg_pnl:+.1f}%]"
            )
        return "\n".join(lines)


# ── Metrics helpers ───────────────────────────────────────────────────────────

def _sharpe(pnl_series: List[float], risk_free: float = 0.065) -> float:
    if len(pnl_series) < 2:
        return 0.0
    arr = np.array(pnl_series)
    daily_rf = risk_free / 252
    excess = arr - daily_rf
    std = excess.std()
    if std == 0:
        return 0.0
    return float(excess.mean() / std * np.sqrt(252))


def _max_drawdown(pnl_series: List[float]) -> float:
    if not pnl_series:
        return 0.0
    equity = np.cumsum(pnl_series)
    peak = np.maximum.accumulate(equity)
    dd = equity - peak
    return float(abs(dd.min()))


def _compute_metrics(trades: list) -> dict:
    """trades: list of dicts with 'outcome' ('WIN'/'LOSS') and 'pnl_pct' (float)"""
    if not trades:
        return {"trades": 0, "win_rate": 0.0, "avg_pnl": 0.0, "sharpe": 0.0, "max_dd": 0.0}
    wins = [t for t in trades if t.get("outcome") in ("WIN", "WIN_T1", "WIN_T2")]
    pnls = [t.get("pnl_pct", 0.0) for t in trades]
    return {
        "trades": len(trades),
        "win_rate": len(wins) / len(trades) * 100,
        "avg_pnl": float(np.mean(pnls)) if pnls else 0.0,
        "sharpe": _sharpe(pnls),
        "max_dd": _max_drawdown(pnls),
    }


# ── Core runner ───────────────────────────────────────────────────────────────

class WalkForwardRunner:
    """
    Walk-forward backtesting on the TradeAssist signal history.

    Parameters:
        index:       "NIFTY" | "SENSEX" | "BANKNIFTY"
        total_days:  total lookback period in days (default 365)
        train_days:  in-sample window size in days (default 120)
        test_days:   out-of-sample window size in days (default 30)
        step_days:   how many days to advance per iteration (default 30)
        signal_type: "MAIN" | "SCALP" | None (all)
    """

    def __init__(
        self,
        index: str = "NIFTY",
        total_days: int = 365,
        train_days: int = 120,
        test_days: int = 30,
        step_days: int = 30,
        signal_type: Optional[str] = None,
    ):
        self.index = index.upper()
        self.total_days = total_days
        self.train_days = train_days
        self.test_days = test_days
        self.step_days = step_days
        self.signal_type = signal_type

    def _fetch_signals(self) -> List[dict]:
        """Fetch resolved TradeSignal records from the DB."""
        from accounts.models import TradeSignal
        from django.utils import timezone
        import datetime

        cutoff = timezone.now() - datetime.timedelta(days=self.total_days)
        qs = TradeSignal.objects.filter(
            index=self.index,
            generated_at__gte=cutoff,
            outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
        ).exclude(pnl_pct__isnull=True).order_by("generated_at")

        if self.signal_type:
            qs = qs.filter(signal_type=self.signal_type)

        return [
            {
                "date": s.generated_at,
                "outcome": s.outcome,
                "pnl_pct": float(s.pnl_pct or 0),
                "confidence_score": s.confidence_score or 0,
                "direction": s.direction,
                "vix": s.vix,
            }
            for s in qs
        ]

    def _split_window(
        self, signals: List[dict], train_start, train_end, test_start, test_end
    ) -> tuple:
        is_trades = [s for s in signals if train_start <= s["date"] <= train_end]
        oos_trades = [s for s in signals if test_start <= s["date"] <= test_end]
        return is_trades, oos_trades

    def run(self) -> WalkForwardReport:
        """Execute walk-forward test. Returns WalkForwardReport."""
        import datetime
        from django.utils import timezone

        report = WalkForwardReport(index=self.index)
        signals = self._fetch_signals()

        if len(signals) < 10:
            logger.warning("Walk-forward: insufficient signals (%d) for %s", len(signals), self.index)
            return report

        # Convert to timezone-aware datetimes for comparison
        all_dates = [s["date"] for s in signals]
        earliest = min(all_dates)
        latest = max(all_dates)

        window_id = 1
        train_start = earliest

        while True:
            train_end = train_start + datetime.timedelta(days=self.train_days)
            test_start = train_end + datetime.timedelta(days=1)
            test_end = test_start + datetime.timedelta(days=self.test_days)

            if test_end > latest:
                break

            is_trades, oos_trades = self._split_window(
                signals, train_start, train_end, test_start, test_end
            )

            if len(is_trades) < 3 or len(oos_trades) < 1:
                train_start += datetime.timedelta(days=self.step_days)
                window_id += 1
                continue

            is_m = _compute_metrics(is_trades)
            oos_m = _compute_metrics(oos_trades)

            wr_deg = oos_m["win_rate"] / (is_m["win_rate"] + 1e-9)
            pnl_deg = oos_m["avg_pnl"] / (abs(is_m["avg_pnl"]) + 1e-9)

            window = WindowResult(
                window_id=window_id,
                train_start=str(train_start.date()),
                train_end=str(train_end.date()),
                test_start=str(test_start.date()),
                test_end=str(test_end.date()),
                is_trades=is_m["trades"],
                is_win_rate=is_m["win_rate"],
                is_avg_pnl=is_m["avg_pnl"],
                is_sharpe=is_m["sharpe"],
                is_max_dd=is_m["max_dd"],
                oos_trades=oos_m["trades"],
                oos_win_rate=oos_m["win_rate"],
                oos_avg_pnl=oos_m["avg_pnl"],
                oos_sharpe=oos_m["sharpe"],
                oos_max_dd=oos_m["max_dd"],
                wr_degradation=round(wr_deg, 2),
                pnl_degradation=round(pnl_deg, 2),
            )
            report.windows.append(window)

            train_start += datetime.timedelta(days=self.step_days)
            window_id += 1

        # Aggregate OOS metrics
        if report.windows:
            all_oos = []
            for w in report.windows:
                # Re-fetch OOS trades for aggregation
                pass
            oos_wins = [w for w in report.windows if w.oos_win_rate > 0]
            report.total_oos_trades = sum(w.oos_trades for w in report.windows)
            report.aggregate_oos_win_rate = (
                sum(w.oos_win_rate * w.oos_trades for w in report.windows) /
                (report.total_oos_trades + 1e-9)
            )
            report.aggregate_oos_avg_pnl = float(np.mean([w.oos_avg_pnl for w in report.windows]))
            report.aggregate_oos_sharpe = float(np.mean([w.oos_sharpe for w in report.windows]))
            report.aggregate_oos_max_dd = float(np.mean([w.oos_max_dd for w in report.windows]))

            avg_is_wr = float(np.mean([w.is_win_rate for w in report.windows]))
            report.efficiency_ratio = report.aggregate_oos_win_rate / (avg_is_wr + 1e-9)
            report.is_robust = report.efficiency_ratio >= 0.70

        return report


def run_walk_forward_task(index: str = "NIFTY") -> dict:
    """
    Convenience function called by Celery task or management command.
    Returns a dict (JSON-serializable) for API response.
    """
    try:
        runner = WalkForwardRunner(
            index=index,
            total_days=365,
            train_days=90,
            test_days=30,
            step_days=30,
        )
        report = runner.run()
        return {
            "index": report.index,
            "windows_tested": len(report.windows),
            "total_oos_trades": report.total_oos_trades,
            "aggregate_oos_win_rate": round(report.aggregate_oos_win_rate, 1),
            "aggregate_oos_avg_pnl": round(report.aggregate_oos_avg_pnl, 2),
            "aggregate_oos_sharpe": round(report.aggregate_oos_sharpe, 2),
            "aggregate_oos_max_dd": round(report.aggregate_oos_max_dd, 1),
            "efficiency_ratio": round(report.efficiency_ratio, 2),
            "is_robust": report.is_robust,
            "verdict": "ROBUST ✓" if report.is_robust else "OVER-FIT WARNING ✗",
            "windows": [
                {
                    "id": w.window_id,
                    "train": f"{w.train_start} → {w.train_end}",
                    "test": f"{w.test_start} → {w.test_end}",
                    "is_wr": round(w.is_win_rate, 1),
                    "oos_wr": round(w.oos_win_rate, 1),
                    "is_pnl": round(w.is_avg_pnl, 2),
                    "oos_pnl": round(w.oos_avg_pnl, 2),
                    "wr_degradation": round(w.wr_degradation, 2),
                }
                for w in report.windows
            ],
        }
    except Exception as e:
        logger.exception("Walk-forward error for %s: %s", index, e)
        return {"error": str(e), "index": index}
