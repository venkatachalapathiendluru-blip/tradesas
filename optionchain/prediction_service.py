"""
Prediction intelligence persistence layer.
Logs every signal decision → PredictionSnapshot + manages outcome tracking.
"""

import datetime
import json
import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

# ── Signal version (bump when algo changes) ─────────────────────────────────
SIGNAL_VERSION = "v1.0"

# ── Signal state machine ────────────────────────────────────────────────────
SIGNAL_STATES = [
    "WAIT",
    "FORMING",
    "BUY_CE",
    "WEAKENING",
    "INVALIDATED",
    "BUY_PE",
    "STRONG_BEARISH",
]


def _classify_regime(
    spot: float, prev_spot: Optional[float], vix: float, pcr: float
) -> str:
    """Classify the current market regime."""
    if vix > 22:
        return "high_volatility"
    if vix > 18:
        return "elevated_volatility"
    if prev_spot and spot:
        change_pct = (spot - prev_spot) / prev_spot * 100
        if abs(change_pct) < 0.15:
            return "range_bound"
        if change_pct > 0.3:
            return "trending_up"
        if change_pct < -0.3:
            return "trending_down"
    if pcr >= 1.1:
        return "put_support"
    if pcr <= 0.8:
        return "call_dominated"
    return "neutral"


def _classify_state(
    spot: float, vix: float, atm_ce: float, atm_pe: float, straddle: float
) -> str:
    """Classify the market state based on premiums and volatility."""
    if straddle > 0 and atm_ce > 0 and atm_pe > 0:
        skew = atm_ce / atm_pe if atm_pe else 1
        if skew > 1.3:
            return "call_premium_dominant"
        if skew < 0.7:
            return "put_premium_dominant"
    if vix > 20:
        return "fear_elevated"
    if vix < 14:
        return "complacent"
    return "balanced"


def _build_reason_json(
    vix: float,
    pcr: float,
    mp_gap_pct: float,
    oi_bias: str,
    dte: int,
    iv: float,
    atm_ce: float = 0,
    atm_pe: float = 0,
) -> dict:
    """Build structured reason_json — the gold asset for AI training."""
    # VIX
    if vix > 22:
        vix_label = "bearish_high_vol"
    elif vix > 18:
        vix_label = "neutral_elevated"
    elif vix < 13:
        vix_label = "bullish_low_vol"
    elif vix < 16:
        vix_label = "bullish_stable"
    else:
        vix_label = "neutral"

    # PCR
    if pcr >= 1.3:
        pcr_label = "bullish_strong"
    elif pcr >= 1.0:
        pcr_label = "bullish"
    elif pcr <= 0.7:
        pcr_label = "bearish_strong"
    elif pcr <= 0.9:
        pcr_label = "bearish"
    else:
        pcr_label = "neutral"

    # Max pain
    if abs(mp_gap_pct) < 0.5:
        mp_label = "neutral"
    elif mp_gap_pct > 1.5:
        mp_label = "bearish_gravity_below"
    elif mp_gap_pct < -1.5:
        mp_label = "bullish_gravity_above"
    else:
        mp_label = "slight_skew"

    # OI walls
    if oi_bias == "BULLISH":
        oi_label = "bullish_wall_support"
    elif oi_bias == "BEARISH":
        oi_label = "bearish_wall_resistance"
    else:
        oi_label = "neutral"

    # DTE
    if dte <= 1:
        dte_label = "expiry_day_put_bias"
    elif dte <= 3:
        dte_label = "near_expiry_neutral"
    else:
        dte_label = "normal_bullish"

    # IV
    if iv > 20:
        iv_label = "high_iv_sell_premium"
    elif iv < 12:
        iv_label = "low_iv_buy_premium"
    else:
        iv_label = "normal_iv"

    # Price action (derived from premiums & skew)
    price_action_label = "neutral"
    if atm_ce and atm_pe:
        skew = atm_ce / max(atm_pe, 0.01)
        if skew > 1.5:
            price_action_label = "call_skew_bullish"
        elif skew < 0.6:
            price_action_label = "put_skew_bearish"

    return {
        "vix": vix_label,
        "pcr": pcr_label,
        "max_pain": mp_label,
        "oi_walls": oi_label,
        "dte": dte_label,
        "iv": iv_label,
        "price_action": price_action_label,
    }


def log_prediction_snapshot(
    index: str,
    signal: str,  # CE / PE / WAIT
    bias: str,  # BULLISH / BEARISH / NEUTRAL
    confidence: float,
    confidence_label: str,
    bull_score: float,
    bear_score: float,
    spot: float,
    atm: float,
    atm_ce: float,
    atm_pe: float,
    straddle: float,
    vix: float,
    pcr: float,
    max_pain: float,
    ce_wall: float,
    pe_wall: float,
    total_call_oi: int,
    total_put_oi: int,
    iv: float,
    dte: int,
    # v2 engine fields
    trend_strength: float = 0,
    market_regime: str = "",
    trade_permission: str = "",
    wait_reason: str = "",
    closing_pattern: str = "",
    scenario_bullish: float = 0,
    scenario_bearish: float = 0,
    scenario_sideways: float = 0,
    regime_transitions: list = None,
    # Trade levels
    entry_low: float = 0,
    entry_high: float = 0,
    sl: float = 0,
    t1: float = 0,
    t2: float = 0,
    prev_spot: Optional[float] = None,
    **kwargs,
) -> Optional[int]:
    """
    Log one prediction snapshot to the DB.
    Returns the snapshot pk or None on error.
    Designed to be called from data_cache._refresh_one() after _compute_signal().
    """
    try:
        from django.db import transaction
        from optionchain.models import PredictionSnapshot

        mp_gap_pct = (spot - max_pain) / spot * 100 if max_pain and spot else 0

        # Determine OI wall bias
        oi_bias = "NEUTRAL"
        if ce_wall and pe_wall and spot:
            ce_dist = ce_wall - spot
            pe_dist = spot - pe_wall
            if ce_dist > 0 and pe_dist > 0:
                if ce_dist < pe_dist * 0.7:
                    oi_bias = "BEARISH"
                elif pe_dist < ce_dist * 0.7:
                    oi_bias = "BULLISH"

        reason_json = _build_reason_json(
            vix, pcr, mp_gap_pct, oi_bias, dte, iv, atm_ce, atm_pe
        )

        regime = market_regime or _classify_regime(spot, prev_spot, vix, pcr)
        state = _classify_state(spot, vix, atm_ce, atm_pe, straddle)

        signal_label = (
            f"BUY_{signal}" if signal != "WAIT" else (trade_permission or "WAIT")
        )

        with transaction.atomic():
            snapshot = PredictionSnapshot.objects.create(
                index_name=index.upper(),
                signal=signal_label,
                signal_bias=bias,
                confidence=round(confidence, 1),
                confidence_label=confidence_label,
                signal_strength=int(max(bull_score, bear_score)),
                signal_version=SIGNAL_VERSION,
                market_state=state,
                market_regime=regime,
                spot_price=round(spot, 2),
                atm_strike=atm,
                ce_ltp=round(atm_ce, 2) if atm_ce else None,
                pe_ltp=round(atm_pe, 2) if atm_pe else None,
                straddle=round(straddle, 2) if straddle else None,
                vix=round(vix, 1) if vix else None,
                pcr=round(pcr, 2) if pcr else None,
                max_pain=round(max_pain, 1) if max_pain else None,
                oi_call_wall=ce_wall,
                oi_put_wall=pe_wall,
                total_call_oi=total_call_oi,
                total_put_oi=total_put_oi,
                atm_iv=round(iv, 1) if iv else None,
                entry_low=round(entry_low, 2) if entry_low else None,
                entry_high=round(entry_high, 2) if entry_high else None,
                sl=round(sl, 2) if sl else None,
                t1=round(t1, 2) if t1 else None,
                t2=round(t2, 2) if t2 else None,
                # v2 fields
                trend_strength=round(trend_strength, 1) if trend_strength else None,
                trade_permission=trade_permission or "",
                wait_reason=wait_reason or "",
                closing_pattern=closing_pattern or "",
                scenario_bullish=(
                    round(scenario_bullish, 1) if scenario_bullish else None
                ),
                scenario_bearish=(
                    round(scenario_bearish, 1) if scenario_bearish else None
                ),
                scenario_sideways=(
                    round(scenario_sideways, 1) if scenario_sideways else None
                ),
                regime_transitions=regime_transitions or [],
                reason_json=reason_json,
            )

        return snapshot.pk

    except Exception as e:
        logger.warning("Prediction snapshot failed: %s", e, exc_info=True)
        return None


# ── Outcome tracking ──────────────────────────────────────────────────────────
_outcome_last_run: float = 0.0
_OUTCOME_INTERVAL = 60  # seconds between outcome check runs
_OUTCOME_GRADE_WINDOW_MIN = 15  # grade only predictions 15–30 min old
_SESSION_OPEN = datetime.time(9, 15)  # IST
_SESSION_CLOSE = datetime.time(15, 30)


def check_outcomes(spot_getter=None):
    """
    Evaluate all predictions that lack an outcome record.
    Called periodically from the cache refresh loop.
    Compares predicted direction against actual price movement.
    """
    global _outcome_last_run
    now = time.time()
    if now - _outcome_last_run < _OUTCOME_INTERVAL:
        return
    _outcome_last_run = now

    try:
        from django.db import transaction
        from django.utils import timezone
        from marketdata.holidays import IST, is_trading_day
        from optionchain.models import PredictionSnapshot, SignalOutcome

        # Outcomes are graded against the spot *now*, so only predictions
        # whose 15-min horizon just elapsed can be graded honestly. Older
        # ones (e.g. the backlog from before outcome saving worked) would be
        # scored against an unrelated price, so they are left ungraded.
        cutoff = timezone.now() - datetime.timedelta(minutes=15)
        stale = cutoff - datetime.timedelta(minutes=_OUTCOME_GRADE_WINDOW_MIN)
        if not is_trading_day(cutoff.astimezone(IST).date()):
            return
        predictions = (
            PredictionSnapshot.objects.filter(
                timestamp__lte=cutoff,
                timestamp__gt=stale,
                outcome__isnull=True,
            )
            .select_related("outcome")
            .order_by("timestamp")[:100]
        )

        if not predictions:
            return

        # Get current spot prices
        spots = {}
        if spot_getter and callable(spot_getter):
            for idx in set(p.index_name for p in predictions):
                spots[idx] = spot_getter(idx)

        for pred in predictions:
            # Off-session snapshots see a frozen spot — always "FLAT"
            if not (_SESSION_OPEN <= pred.timestamp.astimezone(IST).time() <= _SESSION_CLOSE):
                continue
            try:
                _evaluate_prediction(pred, spots.get(pred.index_name))
            except Exception as e:
                logger.debug("Outcome eval error #%s: %s", pred.id, e)

    except Exception as e:
        logger.debug("Outcome check run failed: %s", e)


def _evaluate_prediction(pred, current_spot: Optional[float]):
    """Evaluate a single prediction against actual price movement.

    Computes outcome, direction accuracy, entry/timing quality,
    max drawdown, and risk/reward quality.
    """
    from django.utils import timezone

    if not current_spot or not pred.spot_price:
        return

    from optionchain.models import SignalOutcome

    spot_move = current_spot - pred.spot_price
    move_pct = spot_move / pred.spot_price * 100

    is_bullish = pred.signal_bias == "BULLISH"
    is_bearish = pred.signal_bias == "BEARISH"

    max_fav = 0.0
    max_adv = 0.0
    result = "OPEN"
    acc_score = 0.5
    direction_accuracy = 0.5
    entry_quality_val = 0.5
    rr_quality_val = 0.5
    timing_quality_val = 0.5

    if is_bullish:
        direction_accuracy = min(1.0, max(0.0, 0.5 + move_pct / 2))
        if spot_move > 0:
            max_fav = spot_move
            acc_score = min(1.0, 0.5 + move_pct / 2)
            result = "FAVORABLE" if abs(move_pct) > 0.1 else "FLAT"
        else:
            max_adv = abs(spot_move)
            acc_score = max(0.0, 0.5 - abs(move_pct) / 2)
            result = "ADVERSE" if abs(move_pct) > 0.1 else "FLAT"
    elif is_bearish:
        direction_accuracy = min(1.0, max(0.0, 0.5 - move_pct / 2))
        if spot_move < 0:
            max_fav = abs(spot_move)
            acc_score = min(1.0, 0.5 + abs(move_pct) / 2)
            result = "FAVORABLE" if abs(move_pct) > 0.1 else "FLAT"
        else:
            max_adv = spot_move
            acc_score = max(0.0, 0.5 - move_pct / 2)
            result = "ADVERSE" if abs(move_pct) > 0.1 else "FLAT"
    else:
        # WAIT — neutral, score based on range tightness
        acc_score = max(0, 1 - abs(move_pct) * 2)
        direction_accuracy = acc_score
        result = "STABLE" if abs(move_pct) < 0.3 else "MOVED"

    # ── Entry quality: how close was entry range to premium low? ────────
    # Good entry means spot didn't immediately move against us
    if pred.entry_low and pred.entry_high:
        entry_mid = (pred.entry_low + pred.entry_high) / 2
        if entry_mid > 0:
            # If spot moved favorably from mid, entry was good
            if (is_bullish and spot_move > 0) or (is_bearish and spot_move < 0):
                entry_quality_val = min(1.0, 0.5 + abs(move_pct) * 1.5)
            else:
                entry_quality_val = max(0.0, 0.5 - abs(move_pct) * 1.5)
        else:
            entry_quality_val = 0.5
    else:
        entry_quality_val = 0.5

    # ── Max drawdown: track worst adverse move ─────────────────────────
    max_drawdown_val = round(max_adv, 2) if max_adv else 0.0

    # ── R/R quality: did favorable outweigh adverse? ───────────────────
    if max_fav > 0 and max_adv > 0:
        ratio = max_fav / max_adv
        rr_quality_val = min(1.0, ratio / 3)  # 3:1 → 1.0
    elif max_fav > 0:
        rr_quality_val = 1.0
    elif max_adv > 0:
        rr_quality_val = 0.0
    else:
        rr_quality_val = 0.5

    # ── Timing quality: reward per unit of adverse move ────────────────
    if max_fav > 0 and max_adv > 0:
        timing_quality_val = min(1.0, (max_fav - max_adv) / (max_fav + max_adv) + 0.5)
    elif max_fav > 0:
        timing_quality_val = 1.0
    elif max_adv > 0:
        timing_quality_val = 0.0
    else:
        timing_quality_val = 0.5

    # ── Failure reasons ──────────────────────────────────────────────────
    failure_reasons = []
    if result == "ADVERSE":
        if abs(move_pct) > 0.5:
            failure_reasons.append("large_opposite_move")
        if is_bullish and move_pct < -0.3:
            failure_reasons.append("bullish_failed_momentum")
        elif is_bearish and move_pct > 0.3:
            failure_reasons.append("bearish_failed_momentum")
    if entry_quality_val < 0.3:
        failure_reasons.append("poor_entry")
    if rr_quality_val < 0.3:
        failure_reasons.append("poor_rr")
    if timing_quality_val < 0.3:
        failure_reasons.append("bad_timing")
    if max_drawdown_val > pred.spot_price * 0.01 and result == "ADVERSE":
        failure_reasons.append("high_drawdown")

    SignalOutcome.objects.update_or_create(
        prediction=pred,
        defaults={
            "future_spot_15m": round(current_spot, 2),
            "max_favorable_move": round(max_fav, 2) if max_fav else None,
            "max_adverse_move": round(max_adv, 2) if max_adv else None,
            "result": result,
            "accuracy_score": round(acc_score, 4),
            "direction_accuracy": round(direction_accuracy, 4),
            "entry_quality": round(entry_quality_val, 4),
            "max_drawdown": max_drawdown_val,
            "rr_quality": round(rr_quality_val, 4),
            "timing_quality": round(timing_quality_val, 4),
            "failure_reasons": failure_reasons,
            "evaluated_at": timezone.now(),
        },
    )


# ── Signal state machine ──────────────────────────────────────────────────────
_last_signal_state: dict = (
    {}
)  # {index: {"state": str, "confidence": float, "ts": float}}


def update_signal_state(
    index: str, signal: str, confidence: float, spot: float
) -> Optional[int]:
    """
    Track signal state transitions.
    Returns SignalStateLog pk or None.
    """
    global _last_signal_state
    prev = _last_signal_state.get(index.upper(), {})

    curr_state = signal if signal in SIGNAL_STATES else signal
    prev_state = prev.get("state", "WAIT")
    prev_conf = prev.get("confidence", 0)

    if curr_state == prev_state and abs(confidence - prev_conf) < 5:
        return None  # no meaningful change

    try:
        from optionchain.models import SignalStateLog

        trigger = ""
        if curr_state != prev_state:
            trigger = f"{prev_state}→{curr_state}"
        if abs(confidence - prev_conf) >= 10:
            trigger += f" conf:{prev_conf:.0f}→{confidence:.0f}"

        # Find matching prediction snapshot
        pred_id = None
        try:
            from optionchain.models import PredictionSnapshot

            snap = (
                PredictionSnapshot.objects.filter(
                    index_name=index.upper(),
                )
                .order_by("-timestamp")
                .first()
            )
            if snap:
                pred_id = snap.pk
        except Exception:
            pass

        entry = SignalStateLog.objects.create(
            index_name=index.upper(),
            prev_state=prev_state,
            curr_state=curr_state,
            confidence=round(confidence, 1),
            spot=round(spot, 2) if spot else None,
            trigger=trigger.strip(),
            prediction_id=pred_id,
        )

        _last_signal_state[index.upper()] = {
            "state": curr_state,
            "confidence": confidence,
            "ts": time.time(),
        }
        return entry.pk

    except Exception as e:
        logger.debug("Signal state log error: %s", e)
        return None
