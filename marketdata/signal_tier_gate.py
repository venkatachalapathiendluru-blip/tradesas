"""
Confidence-tier gate: stop publishing a (engine, confidence) tier whose own
recent record is clearly bad.

Evidence (60 days, resolved signals): HIGH tier ≈ 58% of decided signals win;
sub-HIGH tiers of SCALP / SMARTMONEY / OCCHAIN won 2/16, 1/13 and 1/17 — mostly
expiring flat or stopping out. Those rows lower the published win rate and feed
users trades that statistically lose.

Rule: a tier is blocked when it has >= MIN_RESOLVED resolved signals
(win / loss / expired) in the lookback and wins/resolved < MIN_WIN_SHARE.

Self-healing: a blocked tier produces no new rows, so its old rows age out of
the window; once resolved < MIN_RESOLVED the gate opens again (fail-open) and
the tier is re-tested. Any error also fails open — this gate may only ever
remove a signal that history says loses, never block on missing data.
Kill switch: SIGNAL_TIER_GATE=false.
"""
from __future__ import annotations

import datetime
import logging
import os

from django.core.cache import cache

logger = logging.getLogger(__name__)

MIN_RESOLVED = 12
MIN_WIN_SHARE = 0.20
LOOKBACK_DAYS = 60
_TTL = 900


def tier_stats(source: str, confidence: str) -> dict:
    from django.utils import timezone

    from accounts.models import TradeSignal

    qs = TradeSignal.objects.filter(
        strategy_source=(source or "").upper(),
        confidence=(confidence or "").upper(),
        direction__in=["CE", "PE"],
        generated_at__gte=timezone.now() - datetime.timedelta(days=LOOKBACK_DAYS),
        outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
    )
    resolved = qs.count()
    wins = qs.filter(outcome__in=["WIN_T1", "WIN_T2"]).count()
    return {"resolved": resolved, "wins": wins,
            "share": (wins / resolved) if resolved else None}


def tier_blocked(source: str, confidence: str):
    """(blocked: bool, reason: str). Fail-open."""
    if os.getenv("SIGNAL_TIER_GATE", "true").lower() == "false":
        return False, ""
    key = f"tier_gate:{(source or '').upper()}:{(confidence or '').upper()}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    result = (False, "")
    try:
        s = tier_stats(source, confidence)
        if s["resolved"] >= MIN_RESOLVED and s["share"] < MIN_WIN_SHARE:
            result = (True, f"{source} {confidence}: {s['wins']}/{s['resolved']} resolved signals won "
                            f"({s['share'] * 100:.0f}%) in {LOOKBACK_DAYS}d — tier paused")
    except Exception as exc:
        logger.debug("tier gate lookup failed (fail-open): %s", exc)
    cache.set(key, result, _TTL)
    return result
