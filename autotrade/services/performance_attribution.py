"""
Performance Attribution — P&L breakdown by strategy, instrument, regime, time, weekday.

Called by the Risk Dashboard to explain WHERE profits and losses come from.
All functions are read-only DB queries over closed option trades (AutoTrade).
It read closed FuturesPosition rows until futures trading was removed (20 Oct 2026),
so option buyers always saw an empty report.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Dict, List

logger = logging.getLogger(__name__)


def get_attribution_report(user, days: int = 30) -> dict:
    """
    Full attribution report for the last N days of closed option trades.

    Returns:
    {
        "by_strategy":   [{"label": "TREND", "trades": 12, "win_rate": 58.3, "total_pnl": 4200, "avg_pnl": 350}],
        "by_instrument": [{"label": "NIFTY CE", ...}],
        "by_time":       [{"label": "Morning (9-11)", ...}],
        "by_weekday":    [{"label": "Monday", ...}],
        "summary":       {"total_trades": N, "total_pnl": X, "win_rate": Y}
    }
    """
    try:
        from accounts.models import TradeSignal
        from accounts.signal_grading import signal_id_from_ref
        from autotrade.models import AutoTrade
        from autotrade.services.engine_stage import trade_engine
        from django.utils import timezone

        cutoff = timezone.now() - timedelta(days=days)
        trades = list(AutoTrade.objects.filter(user=user, status="CLOSED", closed_at__gte=cutoff))
        sids = {t.id: signal_id_from_ref(t.signal_ref) for t in trades}
        src = dict(TradeSignal.objects.filter(id__in=[i for i in sids.values() if i])
                   .values_list("id", "strategy_source"))
        # Net of charges where recorded — what the buyer actually kept.
        closed = [{
            "strategy_name": trade_engine(t.signal_ref, src.get(sids[t.id])),
            "instrument": f"{t.index} {t.option_type}",
            "direction": t.option_type,
            "realized_pnl": float(t.net_pnl if t.net_pnl is not None else t.pnl or 0),
            "closed_at": t.closed_at,
        } for t in trades]

        if not closed:
            return _empty_report()

        return {
            "by_strategy":   _group_by(closed, _strategy_label),
            "by_instrument": _group_by(closed, lambda r: r["instrument"]),
            "by_time":       _group_by(closed, _time_label),
            "by_weekday":    _group_by(closed, _weekday_label),
            "by_direction":  _group_by(closed, lambda r: r["direction"]),
            "summary":       _summary(closed),
            "period_days":   days,
        }

    except Exception as exc:
        logger.warning("get_attribution_report failed: %s", exc)
        return _empty_report()


# ── Grouping helpers ──────────────────────────────────────────────────────────

def _group_by(rows: List[dict], key_fn) -> List[dict]:
    """
    Group rows by key_fn(row), compute per-group stats, return sorted by total_pnl desc.
    """
    from collections import defaultdict
    groups: Dict[str, dict] = defaultdict(lambda: {"trades": 0, "wins": 0, "total_pnl": 0.0})

    for row in rows:
        key = key_fn(row)
        g = groups[key]
        g["trades"] += 1
        pnl = float(row.get("realized_pnl") or 0)
        g["total_pnl"] += pnl
        if pnl > 0:
            g["wins"] += 1

    result = []
    for label, g in groups.items():
        t = g["trades"]
        result.append({
            "label": label,
            "trades": t,
            "win_rate": round(g["wins"] / t * 100, 1) if t else 0,
            "total_pnl": round(g["total_pnl"], 0),
            "avg_pnl": round(g["total_pnl"] / t, 0) if t else 0,
        })

    return sorted(result, key=lambda x: x["total_pnl"], reverse=True)


def _strategy_label(row: dict) -> str:
    """Extract a short strategy name from strategy_name field."""
    name = str(row.get("strategy_name") or "unknown")
    if name.startswith("COPY:"):
        return "Copy Trade"
    # Plugin names like "opening_range_breakout" → "ORB"
    name_map = {
        "opening_range_breakout": "ORB",
        "vwap_cross": "VWAP Cross",
        "wyckoff_accumulation": "Wyckoff",
        "smart_money_concepts": "Smart Money",
        "option_buying_signal": "Option Signal",
    }
    for plugin, short in name_map.items():
        if plugin in name.lower():
            return short
    # Return first 20 chars of strategy_name for custom ones
    return name[:20] or "Manual"


def _time_label(row: dict) -> str:
    """IST hour → morning/midday/afternoon."""
    try:
        import pytz
        ist = row["closed_at"].astimezone(pytz.timezone("Asia/Kolkata"))
        h = ist.hour
        if h < 11:
            return "Morning (9-11)"
        if h < 13:
            return "Midday (11-13)"
        return "Afternoon (13-15:30)"
    except Exception:
        return "Unknown"


def _weekday_label(row: dict) -> str:
    """0=Monday … 4=Friday."""
    try:
        days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
        return days[row["closed_at"].weekday()]
    except Exception:
        return "Unknown"


def _summary(rows: List[dict]) -> dict:
    total = len(rows)
    wins = sum(1 for r in rows if float(r.get("realized_pnl") or 0) > 0)
    total_pnl = sum(float(r.get("realized_pnl") or 0) for r in rows)
    return {
        "total_trades": total,
        "wins": wins,
        "losses": total - wins,
        "win_rate": round(wins / total * 100, 1) if total else 0,
        "total_pnl": round(total_pnl, 0),
        "avg_pnl": round(total_pnl / total, 0) if total else 0,
    }


def _empty_report() -> dict:
    return {
        "by_strategy": [], "by_instrument": [], "by_time": [],
        "by_weekday": [], "by_direction": [],
        "summary": {"total_trades": 0, "wins": 0, "losses": 0,
                    "win_rate": 0, "total_pnl": 0, "avg_pnl": 0},
        "period_days": 30,
    }
