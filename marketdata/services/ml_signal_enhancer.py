"""
ML Signal Enhancer — feature-based confidence adjustment.

No external ML library. Uses pure DB aggregation over resolved TradeSignal rows
to learn which feature combinations produce reliable signals, then adjusts
confidence scores at signal time. Fully auditable and SEBI-explainable.

Design:
  1. extract_features()     — maps signal dict → discrete feature buckets
  2. compute_ml_adjustment() — looks up MLFeatureWeight rows, weighted average → delta
  3. enhance_signal()        — wraps 1+2, injects ml_adjusted_conf into signal dict
  4. learn_from_signals()    — called by retrain_ml_weights Celery task (Sunday 7 AM)
                               scans resolved TradeSignals → updates MLFeatureWeight rows
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Feature extractors ────────────────────────────────────────────────────────

def extract_features(signal_dict: dict, index: str) -> Dict[str, str]:
    """
    Map a signal dict to discrete feature buckets used for weight lookup.

    Returns a dict like:
        {
            "vix_bucket":   "low",
            "pcr_bucket":   "bearish",
            "regime":       "TREND_DOWN",
            "grade_bucket": "AB",
            "time_bucket":  "morning",
            "dte_bucket":   "near",
            "direction":    "BEARISH",
        }
    """
    import datetime
    import pytz

    features: Dict[str, str] = {}

    # VIX bucket
    vix = float(signal_dict.get("vix") or 15.0)
    if vix < 14:
        features["vix_bucket"] = "low"
    elif vix < 18:
        features["vix_bucket"] = "medium"
    elif vix < 24:
        features["vix_bucket"] = "high"
    else:
        features["vix_bucket"] = "extreme"

    # PCR bucket
    pcr = float(signal_dict.get("pcr") or 1.0)
    if pcr >= 1.4:
        features["pcr_bucket"] = "very_bullish"   # lots of puts = market hedged = CE buyer's market
    elif pcr >= 1.1:
        features["pcr_bucket"] = "bullish"
    elif pcr >= 0.9:
        features["pcr_bucket"] = "neutral"
    elif pcr >= 0.7:
        features["pcr_bucket"] = "bearish"
    else:
        features["pcr_bucket"] = "very_bearish"

    # Regime — from signal dict or classify inline
    regime = signal_dict.get("regime", "")
    if not regime:
        try:
            from marketdata.signal_engine import _classify_regime
            change_pct = float(signal_dict.get("live_pct") or signal_dict.get("change_pct") or 0)
            regime = _classify_regime(vix, pcr, change_pct)
        except Exception:
            regime = "NEUTRAL"
    features["regime"] = str(regime)

    # Grade bucket
    grade = signal_dict.get("quality_grade") or signal_dict.get("grade") or "C"
    if grade in ("A+", "A"):
        features["grade_bucket"] = "AB_plus"
    elif grade == "B":
        features["grade_bucket"] = "B"
    elif grade == "C":
        features["grade_bucket"] = "C"
    else:
        features["grade_bucket"] = "D"

    # Time of day (IST)
    try:
        ist = pytz.timezone("Asia/Kolkata")
        now_ist = datetime.datetime.now(ist)
        hour = now_ist.hour
        if hour < 11:
            features["time_bucket"] = "morning"
        elif hour < 13:
            features["time_bucket"] = "midday"
        else:
            features["time_bucket"] = "afternoon"
    except Exception:
        features["time_bucket"] = "morning"

    # DTE bucket
    dte = int(signal_dict.get("dte") or 7)
    if dte <= 1:
        features["dte_bucket"] = "expiry"
    elif dte <= 3:
        features["dte_bucket"] = "near"
    elif dte <= 7:
        features["dte_bucket"] = "mid"
    else:
        features["dte_bucket"] = "far"

    # Direction
    direction = signal_dict.get("direction") or ""
    features["direction"] = direction.upper() if direction else "NEUTRAL"

    return features


def compute_ml_adjustment(features: Dict[str, str], index: str) -> tuple[int, List[dict]]:
    """
    Look up MLFeatureWeight rows for each feature bucket.
    Returns (net_delta, breakdown_list) where net_delta is the confidence adjustment.

    Clamped to [-15, +10] total to prevent ML from dominating rule-based confidence.
    Breakdown list records each feature's contribution for audit.
    """
    try:
        from autotrade.models import MLFeatureWeight

        breakdown = []
        total_delta = 0

        for feature_name, bucket in features.items():
            try:
                weight = MLFeatureWeight.objects.get(
                    index=index.upper(),
                    feature_name=feature_name,
                    bucket=bucket,
                )
                if weight.sample_size >= 10:  # minimum sample size for trust
                    breakdown.append({
                        "feature": feature_name,
                        "bucket": bucket,
                        "confidence_delta": weight.confidence_delta,
                        "win_rate": weight.win_rate,
                        "sample_size": weight.sample_size,
                    })
                    total_delta += weight.confidence_delta
            except MLFeatureWeight.DoesNotExist:
                pass  # No learned weight yet — skip, no adjustment

        # Clamp total adjustment
        net_delta = max(-15, min(10, total_delta))
        return net_delta, breakdown

    except Exception as exc:
        logger.debug("ML adjustment lookup failed (non-fatal): %s", exc)
        return 0, []


def enhance_signal(signal_dict: dict, index: str) -> dict:
    """
    Inject ml_adjusted_conf and ml_breakdown into the signal dict.

    Called in generate_trade_signal_for_index() just before return.
    Non-raising — on any error, returns signal_dict unchanged.
    """
    try:
        base_conf = int(signal_dict.get("conf_pct") or signal_dict.get("confidence_score") or 50)
        features = extract_features(signal_dict, index)
        net_delta, breakdown = compute_ml_adjustment(features, index)

        # Regime-adjusted boost from RegimeAccuracy (existing model)
        regime_delta = _regime_accuracy_delta(features.get("regime", ""), index)
        total_delta = max(-15, min(10, net_delta + regime_delta))

        ml_adjusted = max(20, min(95, base_conf + total_delta))

        signal_dict["ml_adjusted_conf"] = ml_adjusted
        signal_dict["ml_net_delta"] = total_delta
        signal_dict["ml_breakdown"] = breakdown
        signal_dict["ml_features"] = features
        signal_dict["ml_regime_delta"] = regime_delta

    except Exception as exc:
        logger.debug("enhance_signal failed (non-fatal): %s", exc)

    return signal_dict


def _regime_accuracy_delta(regime: str, index: str) -> int:
    """
    Read RegimeAccuracy (existing model) to get a regime-specific confidence delta.
    +5 if this regime has >65% historical win rate, -10 if <40%.
    """
    if not regime:
        return 0
    try:
        from marketdata.models import RegimeAccuracy

        ra = RegimeAccuracy.objects.filter(index=index.upper(), regime=regime).first()
        if ra and ra.sample_size >= 5:
            if ra.win_rate > 65:
                return 5
            elif ra.win_rate < 40:
                return -10
    except Exception:
        pass
    return 0


# ── Weight learning ───────────────────────────────────────────────────────────

def learn_from_signals(index: str, lookback_days: int = 90) -> dict:
    """
    Scan resolved TradeSignal rows, bucket them by feature, compute per-bucket
    win rates, and update/create MLFeatureWeight rows.

    Called by `retrain_ml_weights` Celery task.
    Returns a summary dict for logging.
    """
    try:
        from accounts.models import TradeSignal
        from autotrade.models import MLFeatureWeight
        from django.utils import timezone

        cutoff = timezone.now() - timedelta(days=lookback_days)
        resolved_outcomes = ("WIN_T1", "WIN_T2", "LOSS", "EXPIRED")

        signals = TradeSignal.objects.filter(
            index=index.upper(),
            generated_at__gte=cutoff,
            outcome__in=resolved_outcomes,
        ).values("direction", "confidence_score", "vix", "pcr", "pnl_pct", "outcome",
                 "generated_at", "valid_until")

        if not signals:
            logger.info("[ML TRAIN] No resolved signals for %s in last %d days", index, lookback_days)
            return {"index": index, "signals": 0}

        # Group by feature bucket → accumulate wins/losses/pnl
        from collections import defaultdict
        buckets: Dict[tuple, dict] = defaultdict(lambda: {"wins": 0, "total": 0, "pnl_sum": 0.0})

        for sig in signals:
            is_win = sig["outcome"] in ("WIN_T1", "WIN_T2")
            pnl = float(sig.get("pnl_pct") or 0)

            # Extract features for this historical signal
            synthetic = {
                "vix": sig["vix"],
                "pcr": sig["pcr"],
                "quality_grade": _conf_to_grade(sig["confidence_score"]),
                "direction": sig["direction"],
                "dte": 5,  # approximate — DTE not stored on TradeSignal
            }

            # Approximate time bucket from generated_at hour (IST)
            try:
                import pytz
                ist_hour = sig["generated_at"].astimezone(pytz.timezone("Asia/Kolkata")).hour
                if ist_hour < 11:
                    synthetic["_time"] = "morning"
                elif ist_hour < 13:
                    synthetic["_time"] = "midday"
                else:
                    synthetic["_time"] = "afternoon"
            except Exception:
                synthetic["_time"] = "morning"

            feats = _extract_features_from_signal_row(synthetic)
            for feat_name, bucket_val in feats.items():
                key = (feat_name, bucket_val)
                buckets[key]["total"] += 1
                if is_win:
                    buckets[key]["wins"] += 1
                buckets[key]["pnl_sum"] += pnl

        # Write MLFeatureWeight rows
        updated = 0
        for (feat_name, bucket_val), stats in buckets.items():
            total = stats["total"]
            if total < 3:
                continue  # not enough data
            wins = stats["wins"]
            win_rate = wins / total * 100
            avg_pnl = stats["pnl_sum"] / total

            # Compute confidence delta: >65% WR → +5, >55% → +3, <40% → -10, <50% → -5
            if win_rate > 65:
                delta = 5
            elif win_rate > 55:
                delta = 3
            elif win_rate >= 50:
                delta = 0
            elif win_rate >= 45:
                delta = -3
            elif win_rate >= 40:
                delta = -5
            else:
                delta = -10

            MLFeatureWeight.objects.update_or_create(
                index=index.upper(),
                feature_name=feat_name,
                bucket=bucket_val,
                defaults={
                    "sample_size": total,
                    "wins": wins,
                    "win_rate": round(win_rate, 2),
                    "avg_pnl_pct": round(avg_pnl, 3),
                    "confidence_delta": delta,
                },
            )
            updated += 1

        logger.info(
            "[ML TRAIN] %s: processed %d signals, updated %d feature weights",
            index, len(list(signals)), updated,
        )
        return {"index": index, "signals": len(list(signals)), "weights_updated": updated}

    except Exception as exc:
        logger.error("[ML TRAIN] learn_from_signals(%s) failed: %s", index, exc, exc_info=True)
        return {"index": index, "error": str(exc)}


def _extract_features_from_signal_row(row: dict) -> Dict[str, str]:
    """Simplified feature extraction for historical TradeSignal rows (no live data)."""
    features = {}

    vix = float(row.get("vix") or 15.0)
    if vix < 14:
        features["vix_bucket"] = "low"
    elif vix < 18:
        features["vix_bucket"] = "medium"
    elif vix < 24:
        features["vix_bucket"] = "high"
    else:
        features["vix_bucket"] = "extreme"

    pcr = float(row.get("pcr") or 1.0)
    if pcr >= 1.4:
        features["pcr_bucket"] = "very_bullish"
    elif pcr >= 1.1:
        features["pcr_bucket"] = "bullish"
    elif pcr >= 0.9:
        features["pcr_bucket"] = "neutral"
    elif pcr >= 0.7:
        features["pcr_bucket"] = "bearish"
    else:
        features["pcr_bucket"] = "very_bearish"

    grade = row.get("quality_grade", "C")
    if grade in ("A+", "A"):
        features["grade_bucket"] = "AB_plus"
    elif grade == "B":
        features["grade_bucket"] = "B"
    elif grade == "C":
        features["grade_bucket"] = "C"
    else:
        features["grade_bucket"] = "D"

    features["time_bucket"] = row.get("_time", "morning")
    features["direction"] = str(row.get("direction", "NEUTRAL")).upper()

    return features


def _conf_to_grade(conf: Optional[int]) -> str:
    if conf is None:
        return "C"
    if conf >= 75:
        return "A"
    if conf >= 60:
        return "B"
    if conf >= 45:
        return "C"
    return "D"
