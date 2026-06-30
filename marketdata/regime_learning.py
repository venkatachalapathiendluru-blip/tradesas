"""
marketdata/regime_learning.py

Regime Persistence + Historical Learning Service.
Logs regime snapshots, queries historical performance, adjusts confidence
based on which regimes have produced reliable signals.
"""

from __future__ import annotations
from datetime import date, timedelta
from typing import Optional

from django.db.models import Avg, Q

from marketdata.models import RegimeRecord, RegimeAccuracy
from marketdata.signal_engine import _classify_regime, _market_stability, compute_signal


def log_regime(
    index: str = "NIFTY",
    vix: float = 15.0,
    pcr: float = 1.0,
    change_pct: float = 0.0,
    dte: int = 7,
) -> RegimeRecord:
    """
    Snapshot the current regime and persist it.
    Returns the created RegimeRecord.
    """
    regime = _classify_regime(vix, pcr, change_pct)
    stability_label, stability_score = _market_stability(vix, dte, change_pct)

    # Compute regime score — how confident/conclusive is this classification?
    # Higher when VIX, PCR, or change_pct is more extreme
    regime_score = _compute_regime_score(vix, pcr, change_pct)

    return RegimeRecord.objects.create(
        index=index.upper(),
        vix=round(vix, 2),
        pcr=round(pcr, 2),
        change_pct=round(change_pct, 2),
        regime=regime,
        regime_score=regime_score,
        stability_label=stability_label,
        stability_score=stability_score,
        dte=dte,
        date=date.today(),
    )


def _compute_regime_score(vix: float, pcr: float, change_pct: float) -> int:
    """Confidence in the regime classification (0-100)."""
    score = 30  # baseline
    if vix > 26:
        score += 40  # panic is extreme
    elif vix > 22:
        score += 25
    elif vix > 18:
        score += 10
    if pcr >= 1.3 or pcr <= 0.7:
        score += 20
    elif pcr >= 1.1 or pcr <= 0.9:
        score += 10
    if abs(change_pct) > 1.0:
        score += 20
    elif abs(change_pct) > 0.5:
        score += 10
    if abs(change_pct) >= 0.15 and vix <= 18 and 0.8 < pcr < 1.2:
        score -= 15  # range_bound/neutral — less conclusive
    return min(100, max(0, score))


def get_recent_regimes(index: str = "NIFTY", hours: int = 6) -> list[RegimeRecord]:
    """Return regime snapshots from the last N hours."""
    from django.utils import timezone

    cutoff = timezone.now() - timedelta(hours=hours)
    return list(
        RegimeRecord.objects.filter(
            index=index.upper(), timestamp__gte=cutoff
        ).order_by("-timestamp")[:100]
    )


def get_regime_summary(index: str = "NIFTY", days: int = 30) -> list[dict]:
    """
    Aggregate: how many observations of each regime in the last N days,
    and what's the average stability score.
    """
    from django.db.models import Count, Avg

    cutoff = date.today() - timedelta(days=days)
    from django.db.models import Count

    cutoff = date.today() - timedelta(days=days)
    qs = RegimeRecord.objects.filter(index=index.upper(), date__gte=cutoff)
    agg = qs.values("regime").annotate(count=Count("id")).order_by("-count")
    return [
        {
            "regime": r["regime"],
            "count": r["count"],
        }
        for r in agg
    ]


def get_regime_accuracy(
    index: str = "NIFTY", regime: Optional[str] = None
) -> list[dict]:
    """
    Return accuracy stats for all regimes (or a specific one).
    """
    qs = RegimeAccuracy.objects.filter(index=index.upper())
    if regime:
        qs = qs.filter(regime=regime)
    return [
        {
            "regime": r.regime,
            "sample_size": r.sample_size,
            "wins": r.wins,
            "losses": r.losses,
            "win_rate": round(r.win_rate * 100, 1),
            "avg_pnl_pct": round(r.avg_pnl_pct, 2),
            "avg_rr": round(r.avg_rr, 2),
        }
        for r in qs.order_by("-sample_size")
    ]


def record_outcome(
    index: str,
    regime: str,
    pnl_pct: float,
    rr: float = 0.0,
    won: Optional[bool] = None,
) -> RegimeAccuracy:
    """
    Record a trade outcome for a regime. Updates win/loss stats.
    If won is None, determined from pnl_pct > 0.
    """
    if won is None:
        won = pnl_pct > 0
    obj, _ = RegimeAccuracy.objects.get_or_create(
        index=index.upper(),
        regime=regime,
    )
    obj.sample_size += 1
    if won:
        obj.wins += 1
    else:
        obj.losses += 1
    obj.win_rate = obj.wins / max(obj.sample_size, 1)
    # Rolling average
    obj.avg_pnl_pct = (
        (obj.avg_pnl_pct * (obj.sample_size - 1)) + pnl_pct
    ) / obj.sample_size
    obj.avg_rr = ((obj.avg_rr * (obj.sample_size - 1)) + rr) / obj.sample_size
    obj.save()
    return obj


def confidence_adjustment(index: str = "NIFTY", regime: Optional[str] = None) -> dict:
    """
    Return a confidence multiplier based on historical regime performance.
    Returns dict with 'multiplier' (0.0-2.0), 'regime_win_rate', 'sample_size'.
    """
    if not regime:
        return {
            "multiplier": 1.0,
            "regime_win_rate": 0,
            "sample_size": 0,
            "note": "No regime data",
        }
    try:
        acc = RegimeAccuracy.objects.get(index=index.upper(), regime=regime)
    except RegimeAccuracy.DoesNotExist:
        return {
            "multiplier": 1.0,
            "regime_win_rate": 0,
            "sample_size": 0,
            "note": "No historical data",
        }
    if acc.sample_size < 3:
        return {
            "multiplier": 1.0,
            "regime_win_rate": acc.win_rate,
            "sample_size": acc.sample_size,
            "note": "Insufficient data",
        }
    mult = 0.6 + (acc.win_rate * 0.8)  # 0.6 to 1.4 range
    mult = min(1.4, max(0.6, mult))
    return {
        "multiplier": round(mult, 2),
        "regime_win_rate": round(acc.win_rate * 100, 1),
        "sample_size": acc.sample_size,
        "note": f"Historical win rate {acc.win_rate:.0%} across {acc.sample_size} trades",
    }


def get_regime_transitions(index: str = "NIFTY", hours: int = 24) -> list[dict]:
    """
    Detect regime transitions by comparing consecutive regime snapshots.
    Returns list of {from_regime, to_regime, at_timestamp} events.
    """
    from django.utils import timezone

    cutoff = timezone.now() - timedelta(hours=hours)
    records = list(
        RegimeRecord.objects.filter(
            index=index.upper(), timestamp__gte=cutoff
        ).order_by("timestamp")
    )
    transitions = []
    for i in range(1, len(records)):
        if records[i].regime != records[i - 1].regime:
            transitions.append(
                {
                    "from_regime": records[i - 1].regime,
                    "to_regime": records[i].regime,
                    "at": records[i].timestamp.strftime("%H:%M"),
                    "vix": records[i].vix,
                    "pcr": records[i].pcr,
                }
            )
    return transitions


def get_dominant_regime(index: str = "NIFTY", hours: int = 3) -> Optional[str]:
    """
    Return the most frequently observed regime in the last N hours.
    Returns None if no records found.
    """
    from django.utils import timezone

    cutoff = timezone.now() - timedelta(hours=hours)
    qs = RegimeRecord.objects.filter(index=index.upper(), timestamp__gte=cutoff)
    if not qs.exists():
        return None
    # Most recent record is the best indicator
    latest = qs.order_by("-timestamp").first()
    return latest.regime if latest else None
