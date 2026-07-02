"""
marketdata/top_buys.py — Top option-buy picks across NIFTY / SENSEX / BANKNIFTY.

For each index, the best CURRENT candidate is the highest-ranked PENDING
TradeSignal of the day, where

    rank = confidence_score × engine_weight(strategy, index)

i.e. an engine's live 30-day win-rate weight directly discounts its picks —
a 70-conf signal from a ×0.5 engine ranks below a 40-conf signal from a
×1.0 engine. Indices with no live signal return an honest WAIT entry
(never a fabricated pick). Cached 60s.
"""

from __future__ import annotations

import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")

_STRAT_LABELS = {
    "TREND": "Trend", "SCALP": "Quick Scalp", "VOLPROFILE": "Volume Profile",
    "SMARTMONEY": "Smart Money", "NIGHTPLAN": "Night Plan", "HARMONICS": "Harmonics",
}


def get_top_buys() -> list[dict]:
    """Returns one entry per index, ranked best-first."""
    cached = cache.get("top_buys_v1")
    if cached is not None:
        return cached

    results = []
    try:
        import datetime

        import pytz
        from django.utils import timezone

        from accounts.models import TradeSignal
        from autotrade.services.engine_weights import get_engine_weight

        _ist = pytz.timezone("Asia/Kolkata")
        today = timezone.now().astimezone(_ist).date()

        for index in _INDICES:
            best = None
            for s in TradeSignal.objects.filter(
                index=index, direction__in=["CE", "PE"],
                generated_at__date=today, outcome="PENDING",
            ):
                w = get_engine_weight(s.strategy_source, index)
                rank = float(s.confidence_score or 0) * w["weight"]
                if rank <= 0:
                    continue
                if best is None or rank > best["rank"]:
                    best = {
                        "index": index,
                        "status": "BUY",
                        "rank": round(rank, 1),
                        "direction": s.direction,
                        "strike": int(s.strike),
                        "entry_lo": float(s.entry_lo or 0),
                        "entry_hi": float(s.entry_hi or 0),
                        "sl": float(s.stop_loss or 0),
                        "t1": float(s.target1 or 0),
                        "confidence": int(s.confidence_score or 0),
                        "engine": _STRAT_LABELS.get(s.strategy_source, s.strategy_source),
                        "weight": w["weight"],
                        "fired_at": s.generated_at.astimezone(_ist).strftime("%H:%M"),
                    }
            if best:
                results.append(best)
            else:
                results.append({
                    "index": index,
                    "status": "WAIT",
                    "rank": 0,
                    "reason": "No live signal right now — engines scan every 5 min",
                })

        results.sort(key=lambda x: -x["rank"])
    except Exception as exc:
        logger.debug("top_buys failed: %s", exc)
        results = [
            {"index": i, "status": "WAIT", "rank": 0, "reason": "data unavailable"}
            for i in _INDICES
        ]

    cache.set("top_buys_v1", results, 60)
    return results
