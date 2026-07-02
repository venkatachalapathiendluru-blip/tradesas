"""
autotrade/services/engine_weights.py

Auto-weighting of signal engines by their live rolling win rate.

Every strategy engine (TREND, SCALP, VOLPROFILE, SMARTMONEY, NIGHTPLAN,
HARMONICS) gets a weight derived from its resolved TradeSignal outcomes over
the last 30 days:

    decided < MIN_SAMPLE            → 1.00  (not enough data — neutral, never
                                             punish a young engine)
    win rate >= 55%                 → 1.00  (full size)
    45% – 54%                       → 0.75
    35% – 44%                       → 0.50
    <  35%                          → 0.00  (auto-execution disabled)

Where the weight applies — AUTOMATIC paths only:
  * lot sizing on the Celery auto-trade path (paper + live)
  * the war-room Auto-Paper executor (weight 0 → blocked)
Signals are ALWAYS still generated, persisted and shown — weighting gates
execution, not research. Manual execution (order ticket, option chain,
0DTE/terminal buttons) is never blocked: an explicit human click outranks
the statistics.

EXPIRED signals are deliberately excluded from the win-rate denominator
(they neither hit target nor stop; counting them as losses would punish
engines for flat markets). Weight is cached 15 min per (source, index).
"""

from __future__ import annotations

import logging

from django.core.cache import cache

logger = logging.getLogger(__name__)

MIN_SAMPLE = 10          # decided (win+loss) signals needed before weighting kicks in
LOOKBACK_DAYS = 30
_CACHE_TTL = 900         # 15 min

# (min_win_rate, weight) — first match wins, evaluated top-down
_TIERS = [
    (55, 1.00),
    (45, 0.75),
    (35, 0.50),
    (0, 0.00),
]


def get_engine_weight(strategy_source: str, index: str = None) -> dict:
    """
    Returns {"weight": float, "win_rate": int|None, "decided": int,
             "reason": str}. Fail-open: any error → weight 1.0.
    """
    src = (strategy_source or "TREND").upper()
    key = f"engine_weight:{src}:{index or 'ALL'}"
    cached = cache.get(key)
    if cached is not None:
        return cached

    result = {"weight": 1.0, "win_rate": None, "decided": 0, "reason": "no data — neutral"}
    try:
        import datetime

        from django.utils import timezone

        from accounts.models import TradeSignal

        qs = TradeSignal.objects.filter(
            strategy_source=src,
            generated_at__gte=timezone.now() - datetime.timedelta(days=LOOKBACK_DAYS),
            outcome__in=["WIN_T1", "WIN_T2", "LOSS"],
        )
        if index:
            qs = qs.filter(index=index)
        wins = qs.filter(outcome__in=["WIN_T1", "WIN_T2"]).count()
        decided = qs.count()

        if decided < MIN_SAMPLE:
            result = {
                "weight": 1.0,
                "win_rate": round(wins / decided * 100) if decided else None,
                "decided": decided,
                "reason": f"only {decided}/{MIN_SAMPLE} decided signals — neutral weight",
            }
        else:
            wr = round(wins / decided * 100)
            weight = next(w for floor, w in _TIERS if wr >= floor)
            result = {
                "weight": weight,
                "win_rate": wr,
                "decided": decided,
                "reason": f"{wr}% win rate over {decided} decided signals (30d)",
            }
    except Exception as exc:
        logger.debug("Engine weight lookup failed for %s (fail-open): %s", src, exc)

    cache.set(key, result, _CACHE_TTL)
    return result


def apply_weight_to_lots(lots: int, strategy_source: str, index: str = None):
    """
    (weighted_lots, weight_info). weighted_lots == 0 means auto-execution is
    disabled for this engine right now (weight 0 tier); callers should skip
    the trade and log weight_info["reason"].
    """
    info = get_engine_weight(strategy_source, index)
    w = info["weight"]
    if w >= 1.0:
        return lots, info
    if w <= 0:
        return 0, info
    return max(1, int(round(lots * w))), info
