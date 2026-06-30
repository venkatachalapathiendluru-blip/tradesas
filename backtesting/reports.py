"""
backtesting/reports.py — Generate all research reports.

Writes to reports/ directory.
READ-ONLY with respect to live trading data.
"""

from __future__ import annotations
import os
import json
import csv
import logging
import datetime
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)

REPORTS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "reports")


def _ensure_reports_dir():
    os.makedirs(REPORTS_DIR, exist_ok=True)


# ─────────────────────────────────────────────────────────────────────────────
# Signal Attribution Analysis (Phase 3)
# ─────────────────────────────────────────────────────────────────────────────


def signal_attribution(trades: List[Dict]) -> Dict[str, Dict]:
    """
    For each signal name that appears in trades["signals_fired"] or
    trades["signals_used"], compute accuracy metrics.

    Works with both Tier A/B/C data.
    Returns {signal_name: {accuracy, win_rate_contribution, fp_rate, fn_rate}}
    """
    signal_outcomes: Dict[str, List] = {}

    for trade in trades:
        outcome = trade.get("outcome")
        if outcome not in ("WIN", "WIN_T1", "WIN_T2", "LOSS"):
            continue
        is_win = outcome in ("WIN", "WIN_T1", "WIN_T2")
        direction = trade.get("direction", "CE")

        # signals_fired: list of (name, bias_str) tuples — Tier C
        fired = trade.get("signals_fired") or []
        if isinstance(fired, list):
            for item in fired:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    name, bias = str(item[0]), str(item[1])
                elif isinstance(item, dict):
                    name, bias = item.get("name", "?"), item.get("bias", "NEUTRAL")
                else:
                    continue
                signal_outcomes.setdefault(name, []).append(
                    {
                        "is_win": is_win,
                        "aligned": (bias == "BULLISH" and direction == "CE")
                        or (bias == "BEARISH" and direction == "PE"),
                    }
                )

        # signals_used: dict or list — Tier B BacktestTrade
        used = trade.get("signals_used") or {}
        if isinstance(used, dict):
            for name, info in used.items():
                if isinstance(info, dict):
                    bias = info.get("bias", "NEUTRAL")
                elif isinstance(info, str):
                    bias = info
                else:
                    continue
                signal_outcomes.setdefault(name, []).append(
                    {
                        "is_win": is_win,
                        "aligned": (bias == "BULLISH" and direction == "CE")
                        or (bias == "BEARISH" and direction == "PE"),
                    }
                )
        elif isinstance(used, list):
            for item in used:
                if isinstance(item, dict):
                    name = item.get("name", "?")
                    bias = item.get("bias", "NEUTRAL")
                    signal_outcomes.setdefault(name, []).append(
                        {
                            "is_win": is_win,
                            "aligned": (bias == "BULLISH" and direction == "CE")
                            or (bias == "BEARISH" and direction == "PE"),
                        }
                    )

    results = {}
    total_trades = len(
        [t for t in trades if t.get("outcome") in ("WIN", "WIN_T1", "WIN_T2", "LOSS")]
    )
    for name, outcomes in signal_outcomes.items():
        if len(outcomes) < 3:
            continue
        aligned = [o for o in outcomes if o["aligned"]]
        if not aligned:
            continue
        n = len(aligned)
        wins_when_aligned = sum(1 for o in aligned if o["is_win"])
        losses_when_aligned = n - wins_when_aligned
        acc = round(wins_when_aligned / n * 100, 1) if n else 0
        fp = round(losses_when_aligned / n * 100, 1) if n else 0
        fn = round((total_trades - wins_when_aligned) / max(total_trades, 1) * 100, 1)
        results[name] = {
            "occurrences": n,
            "accuracy": acc,
            "win_rate": acc,
            "false_positive": fp,
            "false_negative": fn,
            "win_contribution": round(
                wins_when_aligned / max(total_trades, 1) * 100, 1
            ),
        }
    return dict(sorted(results.items(), key=lambda x: -x[1]["accuracy"]))


# ─────────────────────────────────────────────────────────────────────────────
# Dynamic Weight Research (Phase 6)
# ─────────────────────────────────────────────────────────────────────────────


def weight_recommendations(attribution: Dict[str, Dict]) -> Dict[str, Dict]:
    """
    Current weights from _W dict. Compare against attribution accuracy.
    Returns recommendations (INCREASE/DECREASE/MAINTAIN).

    CRITICAL: These are RECOMMENDATIONS ONLY — not applied automatically.
    """
    current_weights = {
        "PCR": 18,
        "India VIX": 15,
        "OI Walls": 15,
        "FII+DII Flow": 12,
        "Day Momentum": 12,
        "Max Pain": 10,
        "Pivot": 8,
        "Backtest": 5,
        "Multi-TF": 14,
        "AI·Claude": 10,
        "AI·Gemini": 10,
        "IV Rank": 7,
        "OI Change": 7,
        "BankNifty": 6,
        "Global Cue": 6,
        "Orderflow": 7,
    }

    recommendations = {}
    for signal, stats in attribution.items():
        current_w = current_weights.get(signal, 0)
        acc = stats.get("accuracy", 50)
        occurrences = stats.get("occurrences", 0)

        if occurrences < 5:
            action = "INSUFFICIENT_DATA"
        elif acc >= 70:
            action = "INCREASE"
            new_w = round(current_w * 1.2)
        elif acc >= 58:
            action = "MAINTAIN"
            new_w = current_w
        elif acc < 45:
            action = "DECREASE"
            new_w = round(current_w * 0.8)
        else:
            action = "MAINTAIN"
            new_w = current_w

        recommendations[signal] = {
            "current_weight": current_w,
            "accuracy": acc,
            "occurrences": occurrences,
            "action": action,
            "recommended_weight": new_w if "new_w" in dir() else current_w,
            "change_pct": (
                round(
                    (
                        recommendations.get(signal, {}).get(
                            "recommended_weight", current_w
                        )
                        - current_w
                    )
                    / max(current_w, 1)
                    * 100,
                    1,
                )
                if current_w
                else 0
            ),
        }

    return dict(sorted(recommendations.items(), key=lambda x: -x[1].get("accuracy", 0)))


# ─────────────────────────────────────────────────────────────────────────────
# Premium Expansion Analysis (Phase 7)
# ─────────────────────────────────────────────────────────────────────────────


def premium_expansion_analysis(trades: List[Dict]) -> Dict:
    """
    Study relationship between premium expansion/contraction and trade outcome.
    Uses entry_lo, exit_price, outcome from real trades.
    """
    expanding = []  # entry_hi > entry_lo by > 5%
    contracting = []  # entry_hi <= entry_lo or close

    for t in trades:
        if t.get("outcome") not in ("WIN", "WIN_T1", "WIN_T2", "LOSS"):
            continue
        lo = float(t.get("entry_lo") or 0)
        hi = float(t.get("entry_hi") or 0)
        if lo <= 0:
            continue
        spread_pct = (hi - lo) / lo * 100 if lo else 0
        is_win = t.get("outcome") in ("WIN", "WIN_T1", "WIN_T2")
        if spread_pct > 5:
            expanding.append(is_win)
        else:
            contracting.append(is_win)

    def _wr(lst):
        return round(sum(lst) / len(lst) * 100, 1) if lst else 0

    return {
        "expanding_count": len(expanding),
        "expanding_win_rate": _wr(expanding),
        "contracting_count": len(contracting),
        "contracting_win_rate": _wr(contracting),
        "expansion_edge": round(_wr(expanding) - _wr(contracting), 1),
        "conclusion": (
            "Expanding premiums correlate with higher win rate (+{}%). "
            "Consider using premium spread > 5% as an entry filter.".format(
                round(_wr(expanding) - _wr(contracting), 1)
            )
            if len(expanding) > 5 and _wr(expanding) > _wr(contracting)
            else "Insufficient data or no clear premium expansion edge detected."
        ),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Report Writers
# ─────────────────────────────────────────────────────────────────────────────


def write_backtest_json(result: Dict, filename: str = "backtest_summary.json"):
    """Write backtest result to reports/backtest_summary.json"""
    _ensure_reports_dir()
    out = {k: v for k, v in result.items() if k != "trades"}  # exclude full trade list
    out["generated_at"] = datetime.datetime.now().isoformat()
    path = os.path.join(REPORTS_DIR, filename)
    with open(path, "w") as f:
        json.dump(out, f, indent=2, default=str)
    logger.info("Written: %s", path)
    return path


def write_backtest_csv(trades: List[Dict], filename: str = "backtest_summary.csv"):
    """Write individual trades to reports/backtest_summary.csv"""
    _ensure_reports_dir()
    if not trades:
        return None
    path = os.path.join(REPORTS_DIR, filename)
    fieldnames = [
        "entry_date",
        "index",
        "direction",
        "confidence",
        "confidence_score",
        "strike",
        "entry_lo",
        "entry_hi",
        "stop_loss",
        "target1",
        "target2",
        "vix",
        "pcr",
        "spot",
        "outcome",
        "pnl_pct",
        "exit_price",
        "net_score",
        "source",
    ]
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for t in trades:
            writer.writerow(t)
    logger.info("Written: %s (%d rows)", path, len(trades))
    return path


def write_signal_quality_report(
    attribution: Dict, metrics: Dict, filename: str = "signal_quality_report.md"
):
    """Write signal attribution report to reports/signal_quality_report.md"""
    _ensure_reports_dir()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    index = metrics.get("index", "NIFTY")
    total = metrics.get("total_trades", 0)
    wr = metrics.get("win_rate", 0)
    path = os.path.join(REPORTS_DIR, filename)

    lines = [
        f"# Signal Quality Report — {index}",
        f"",
        f"**Generated:** {now}  ",
        f"**Dataset:** {total} trades · Win Rate: {wr}%  ",
        f"**Data Tiers:** {', '.join(metrics.get('data_tiers', ['unknown']))}",
        f"",
        f"---",
        f"",
        f"## Signal Accuracy Rankings",
        f"",
        f"| Signal | Occurrences | Accuracy % | Win Contribution | False Positive |",
        f"|---|---|---|---|---|",
    ]

    for name, stats in attribution.items():
        lines.append(
            f"| {name} | {stats['occurrences']} | **{stats['accuracy']}%** | "
            f"{stats['win_contribution']}% | {stats['false_positive']}% |"
        )

    lines += [
        f"",
        f"---",
        f"",
        f"## Overall Backtest Performance",
        f"",
        f"| Metric | Value |",
        f"|---|---|",
        f"| Total Trades | {total} |",
        f"| Win Rate | {wr}% |",
        f"| Loss Rate | {metrics.get('loss_rate', 0)}% |",
        f"| Profit Factor | {metrics.get('profit_factor', 0)} |",
        f"| Expectancy | {metrics.get('expectancy', 0)}% per trade |",
        f"| Max Drawdown | {metrics.get('max_drawdown', 0)}% |",
        f"| Sharpe Ratio | {metrics.get('sharpe', 0)} |",
        f"| Avg P&L | {metrics.get('avg_pnl', 0)}% |",
        f"| Avg Win | {metrics.get('avg_win', 0)}% |",
        f"| Avg Loss | {metrics.get('avg_loss', 0)}% |",
        f"| Max Win Streak | {metrics.get('max_win_streak', 0)} |",
        f"| Max Loss Streak | {metrics.get('max_loss_streak', 0)} |",
        f"",
        f"---",
        f"",
        f"*This report is read-only research. No production signals were modified.*",
    ]

    with open(path, "w") as f:
        f.write("\n".join(lines))
    logger.info("Written: %s", path)
    return path


def write_weight_recommendations(
    recs: Dict, filename: str = "weight_recommendations.md"
):
    """Write weight recommendations to reports/weight_recommendations.md"""
    _ensure_reports_dir()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    path = os.path.join(REPORTS_DIR, filename)

    lines = [
        f"# Signal Weight Recommendations",
        f"",
        f"**Generated:** {now}",
        f"",
        f"> ⚠️ RESEARCH ONLY — These are recommendations, not applied changes.",
        f"> Current production weights remain unchanged.",
        f"",
        f"---",
        f"",
        f"| Signal | Current Weight | Accuracy | Action | Recommended Weight |",
        f"|---|---|---|---|---|",
    ]

    for name, rec in recs.items():
        action_icon = {
            "INCREASE": "⬆",
            "DECREASE": "⬇",
            "MAINTAIN": "→",
            "INSUFFICIENT_DATA": "❓",
        }.get(rec.get("action", ""), "→")
        lines.append(
            f"| {name} | {rec['current_weight']} | {rec['accuracy']}% | "
            f"{action_icon} {rec['action']} | **{rec.get('recommended_weight', rec['current_weight'])}** |"
        )

    lines += [
        f"",
        f"---",
        f"",
        f"## Key Findings",
        f"",
        f"Signals with accuracy ≥70% have empirical evidence to support higher weighting.",
        f"Signals with accuracy <45% should be investigated — may be adding noise.",
        f"Insufficient data signals need more historical trades before conclusions.",
        f"",
        f"**To apply any recommendation**, update `_W` dict in `master_signal_engine.py`",
        f"after validating on a paper-trade forward test for at least 30 trades.",
        f"",
        f"*This report is read-only research. No production weights were modified.*",
    ]

    with open(path, "w") as f:
        f.write("\n".join(lines))
    logger.info("Written: %s", path)
    return path


def write_premium_expansion_report(
    analysis: Dict, filename: str = "premium_expansion_study.md"
):
    """Write premium expansion study to reports/premium_expansion_study.md"""
    _ensure_reports_dir()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    path = os.path.join(REPORTS_DIR, filename)

    lines = [
        f"# Premium Expansion Study",
        f"",
        f"**Generated:** {now}",
        f"",
        f"## Hypothesis",
        f"",
        f"When the ATM option premium is expanding (entry_hi significantly > entry_lo),",
        f"the trade has better odds of success versus when premiums are flat or contracting.",
        f"",
        f"## Results",
        f"",
        f"| Category | Trade Count | Win Rate |",
        f"|---|---|---|",
        f"| Premium Expanding (spread > 5%) | {analysis['expanding_count']} | **{analysis['expanding_win_rate']}%** |",
        f"| Premium Flat/Contracting | {analysis['contracting_count']} | **{analysis['contracting_win_rate']}%** |",
        f"| Edge from Expansion | — | **{analysis['expansion_edge']:+}%** |",
        f"",
        f"## Conclusion",
        f"",
        f"{analysis['conclusion']}",
        f"",
        f"---",
        f"",
        f"*This report is read-only research. No production signals were modified.*",
    ]

    with open(path, "w") as f:
        f.write("\n".join(lines))
    logger.info("Written: %s", path)
    return path


class ReportGenerator:
    """
    Single entry point to generate ALL research reports.
    Safe to run at any time — does not affect live trading.
    """

    def __init__(self, index: str = "NIFTY", years: int = 2, tier: str = "auto"):
        self.index = index.upper()
        self.years = years
        self.tier = tier

    def generate_all(self) -> Dict[str, str]:
        """Run all phases and return dict of {report_name: file_path}."""
        from backtesting.engine import BacktestRunner
        from backtesting.metrics import full_metrics

        logger.info(
            "ReportGenerator: starting for %s %dyr tier=%s",
            self.index,
            self.years,
            self.tier,
        )

        runner = BacktestRunner(self.index, self.years, self.tier)
        result = runner.run()
        trades = result.get("trades", [])

        attribution = signal_attribution(trades)
        weight_recs = weight_recommendations(attribution)
        prem_study = premium_expansion_analysis(trades)

        paths = {}
        paths["backtest_json"] = write_backtest_json(result)
        paths["backtest_csv"] = write_backtest_csv(trades)
        paths["signal_quality"] = write_signal_quality_report(attribution, result)
        paths["weight_recs"] = write_weight_recommendations(weight_recs)
        paths["premium_expansion"] = write_premium_expansion_report(prem_study)

        logger.info("ReportGenerator: all reports written to %s", REPORTS_DIR)
        return {
            "paths": paths,
            "metrics": {k: v for k, v in result.items() if k != "trades"},
            "attribution": attribution,
            "weight_recs": weight_recs,
            "prem_study": prem_study,
        }
