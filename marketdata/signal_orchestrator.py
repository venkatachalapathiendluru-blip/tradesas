"""
marketdata/signal_orchestrator.py

Central orchestration loop for live trade management.
Called periodically by Celery (every 2 min during market hours).

Responsibilities:
  - Update master signal (confidence, entry status, quality grade)
  - Compute trade health for active alerts
  - Re-validate entry conditions (VIX spikes, support breaks, premium overextension)
  - Generate Smart Hold vs Exit guidance
  - Broadcast updates via WebSocket
  - Trigger Telegram lifecycle events
"""

import json
import logging
from datetime import date, datetime, timedelta

import pytz

logger = logging.getLogger(__name__)


def _get_premium_velocity(index: str, atm: float, ce_ltp: float, pe_ltp: float) -> dict:
    """Compare current ATM premiums to cached values and return 5-min % velocity."""
    from django.core.cache import cache

    cache_key = f"prem_vel:{index}:{atm}"
    prev = cache.get(cache_key) or {"ce": ce_ltp, "pe": pe_ltp}
    prev_ce = prev.get("ce") or ce_ltp
    prev_pe = prev.get("pe") or pe_ltp
    cache.set(cache_key, {"ce": ce_ltp, "pe": pe_ltp}, timeout=360)
    ce_vel = round(((ce_ltp - prev_ce) / prev_ce * 100), 1) if prev_ce else 0
    pe_vel = round(((pe_ltp - prev_pe) / prev_pe * 100), 1) if prev_pe else 0
    return {"ce_5m": ce_vel, "pe_5m": pe_vel, "ce_ltp": ce_ltp, "pe_ltp": pe_ltp}


def _compute_entry_status(
    ltp: float, entry_lo: float, entry_hi: float, t1: float
) -> dict:
    """Return entry status based on where ltp sits relative to entry zone."""
    if ltp <= 0 or entry_hi <= 0:
        return {"status": "UNKNOWN", "label": "No data", "ok": False}
    if ltp < entry_lo:
        return {"status": "BELOW_ZONE", "label": "Below entry zone — wait", "ok": False}
    if ltp <= entry_hi:
        return {"status": "IN_ZONE", "label": "In entry zone — ready", "ok": True}
    if t1 and ltp < t1:
        return {
            "status": "ABOVE_ZONE",
            "label": "Missed entry — above zone",
            "ok": False,
        }
    return {"status": "AT_TARGET", "label": "Near target — late entry", "ok": False}


def _compute_trade_health(
    alert, spot: float, ltp: float, vix: float, dte: int = 1
) -> dict:
    """Score an active trade 0-100 based on distance from SL/target, theta, momentum."""
    try:
        entry = float(alert.entry_hi)
        sl = float(alert.stop_loss)
        t1 = float(alert.target1)
        t2 = float(alert.target2)
    except Exception:
        return {
            "score": 50,
            "verdict": "HOLD",
            "distance_from_sl_pct": 20,
            "distance_from_target_pct": 20,
            "theta_decay_risk": "LOW",
            "details": [],
        }

    sl_dist = round((ltp - sl) / sl * 100, 1) if sl else 100
    t1_dist = round((t1 - ltp) / t1 * 100, 1) if t1 else 100
    t2_dist = round((t2 - ltp) / t2 * 100, 1) if t2 else 100

    score = 50
    if sl_dist > 20:
        score += 20
    elif sl_dist > 10:
        score += 10
    elif sl_dist < 5:
        score -= 20

    if t1_dist <= 0:
        score += 20
    elif t1_dist < 10:
        score += 10

    theta_risk = "HIGH" if dte == 0 else ("MEDIUM" if dte <= 2 else "LOW")
    if dte == 0:
        score -= 15
    elif dte <= 2:
        score -= 5

    vix_risk = vix > 22
    if vix_risk:
        score -= 10

    score = max(0, min(100, score))
    verdict = "EXIT" if score < 35 else ("WATCH" if score < 60 else "HOLD")

    return {
        "score": score,
        "verdict": verdict,
        "distance_from_sl_pct": sl_dist,
        "distance_from_target_pct": t1_dist,
        "distance_from_t2_pct": t2_dist,
        "theta_decay_risk": theta_risk,
        "details": [],
    }


def orchestrate(index: str = "NIFTY"):
    """
    Main orchestration tick. Call every 2 minutes during market hours.
    Returns a dict of all computed state for WebSocket broadcast.
    """
    from django.core.cache import cache
    from django.utils import timezone
    from marketdata.free_live_data import get_index_quote
    from marketdata.models import TradeAlert, MarketRecord, GlobalRiskState
    from marketdata.master_signal_engine import premium_heat, signal_maturity

    state = {
        "index": index,
        "timestamp": datetime.now(pytz.timezone("Asia/Kolkata")).strftime("%H:%M:%S"),
    }

    _last_spot_key = f"orchestrator:last_spot:{index}"
    try:
        quote = get_index_quote(index)
        spot = float(quote.get("price") or 0)
        # Bad-tick guard: a garbage print (2026-07-03: 22486 vs real ~24300)
        # once seeded the rolling low and fired a false DRIFT RALLY. Reject
        # prints >3% from the last good spot (≤5 min old), or >6% from
        # prev_close when no recent spot exists (gap-open tolerance).
        if spot > 0:
            _ref = cache.get(_last_spot_key) or 0
            _tol = 3.0
            if not _ref:
                _ref = float(quote.get("prev_close") or 0)
                _tol = 6.0
            if _ref and abs(spot - _ref) / _ref * 100 > _tol:
                logger.warning(
                    "BAD TICK [%s] — spot %.0f deviates >%.0f%% from "
                    "reference %.0f (src=%s). Discarding.",
                    index,
                    spot,
                    _tol,
                    _ref,
                    quote.get("source"),
                )
                spot = 0
        if spot <= 0:
            # Live API failed — use last known good spot (up to 5 min old)
            # so the drift detector keeps running during brief outages.
            spot = cache.get(_last_spot_key) or 0
            if spot <= 0:
                return state
        else:
            cache.set(_last_spot_key, spot, timeout=300)
        state["spot"] = round(spot, 2)
    except Exception:
        spot = cache.get(_last_spot_key) or 0
        if spot <= 0:
            return state
        state["spot"] = round(spot, 2)

    # ── 0a. Spike detector — sudden 2-min move ≥0.8% ─────────────
    # Catches gap opens, circuit moves, big news prints.
    # Cooldown: 20 min — 10 min was too short; rapid multi-spike events
    # (e.g. news-driven +0.8% then -0.8% within 10 min) both fired,
    # creating whipsaw signals. 20 min gives the engine time to confirm direction.
    _prev_spot_key = f"orchestrator:prev_spot:{index}"
    _rapid_lock_key = f"rapid_trigger:lock:{index}"
    _prev_spot = cache.get(_prev_spot_key)
    cache.set(_prev_spot_key, spot, timeout=180)  # keep 3 min (covers 1-2 ticks)

    if _prev_spot and not cache.get(_rapid_lock_key):
        _move_pct = abs((spot - _prev_spot) / _prev_spot * 100)
        if _move_pct >= 0.8:
            cache.set(_rapid_lock_key, 1, timeout=1200)  # 20-min cooldown
            try:
                from accounts.tasks import generate_trade_signals

                generate_trade_signals.apply_async(kwargs={"rapid": True})
                logger.warning(
                    "SPIKE EVENT [%s] — spot moved %.2f%% in 2 min (%.0f→%.0f). "
                    "Forcing immediate signal refresh.",
                    index,
                    _move_pct,
                    _prev_spot,
                    spot,
                )
                state["rapid_event"] = {
                    "triggered": True,
                    "kind": "spike",
                    "move_pct": round(_move_pct, 2),
                    "prev_spot": round(_prev_spot),
                    "spot": round(spot),
                }
            except Exception as _re:
                logger.error("Spike event dispatch failed [%s]: %s", index, _re)

    # ── 0b. Rolling peak/trough drift detector ────────────────────
    # Catches gradual intraday falls/rallies that never produce a single
    # 2-min spike. Tracks the 60-min rolling high and low; if current spot
    # drops ≥0.75% from the 60-min high (or rallies ≥0.75% from 60-min low)
    # a sustained trend signal is fired. Cooldown: 30 min per index.
    _high_key = f"orchestrator:rolling_high:{index}"  # max spot in last 60 min
    _low_key = f"orchestrator:rolling_low:{index}"  # min spot in last 60 min
    _drift_lock_key = f"drift_trigger:lock:{index}"

    _cached_high = cache.get(_high_key)
    _cached_low = cache.get(_low_key)
    _rolling_high = _cached_high if _cached_high is not None else spot
    _rolling_low = _cached_low if _cached_low is not None else spot

    # Update rolling high/low (TTL keeps a 60-min window)
    if spot > _rolling_high:
        _rolling_high = spot
    if spot < _rolling_low:
        _rolling_low = spot
    cache.set(_high_key, _rolling_high, timeout=3600)
    cache.set(_low_key, _rolling_low, timeout=3600)

    if not cache.get(_drift_lock_key):
        _fall_pct = (
            (_rolling_high - spot) / _rolling_high * 100
        )  # how far below 60-min high
        _rally_pct = (
            (spot - _rolling_low) / _rolling_low * 100
        )  # how far above 60-min low

        if _fall_pct >= 0.65:
            cache.set(_drift_lock_key, 1, timeout=1800)  # 30-min cooldown
            # Reset high so the next drift is measured fresh
            cache.set(_high_key, spot, timeout=3600)
            try:
                from accounts.tasks import generate_trade_signals

                generate_trade_signals.apply_async(kwargs={"rapid": True})
                logger.warning(
                    "DRIFT FALL [%s] — spot %.2f%% below 60-min high (%.0f→%.0f). "
                    "Forcing immediate signal refresh.",
                    index,
                    _fall_pct,
                    _rolling_high,
                    spot,
                )
                state["rapid_event"] = {
                    "triggered": True,
                    "kind": "drift_fall",
                    "move_pct": round(-_fall_pct, 2),
                    "high_spot": round(_rolling_high),
                    "spot": round(spot),
                }
            except Exception as _de:
                logger.error("Drift-fall dispatch failed [%s]: %s", index, _de)

        elif _rally_pct >= 0.65:
            cache.set(_drift_lock_key, 1, timeout=1800)
            cache.set(_low_key, spot, timeout=3600)
            try:
                from accounts.tasks import generate_trade_signals

                generate_trade_signals.apply_async(kwargs={"rapid": True})
                logger.warning(
                    "DRIFT RALLY [%s] — spot %.2f%% above 60-min low (%.0f→%.0f). "
                    "Forcing immediate signal refresh.",
                    index,
                    _rally_pct,
                    _rolling_low,
                    spot,
                )
                state["rapid_event"] = {
                    "triggered": True,
                    "kind": "drift_rally",
                    "move_pct": round(_rally_pct, 2),
                    "low_spot": round(_rolling_low),
                    "spot": round(spot),
                }
            except Exception as _de:
                logger.error("Drift-rally dispatch failed [%s]: %s", index, _de)

    # ── 1. Get latest market record ────────────────────────────────
    record = (
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")
        .first()
    )
    vix = float(record.vix) if record and record.vix else 15.0
    pcr = float(record.pcr) if record and record.pcr else 1.0
    state["vix"] = round(vix, 1)
    state["pcr"] = round(pcr, 2)

    # ── 2. Compute step/atm/dte ──────────────────────────────────
    step = {"NIFTY": 50, "SENSEX": 100}.get(index, 50)
    atm = round(spot / step) * step
    try:
        from optionchain.services import _bs_price
        from datetime import date as _date

        expiry_weekday = (
            3 if index == "SENSEX" else 1
        )  # SENSEX=Thu, NIFTY=Tue (SEBI Oct 2024)
        today = _date.today()
        dte = (expiry_weekday - today.weekday()) % 7 or 7
        T = dte / 365
        ce_p, pe_p, _ = _bs_price(spot, atm, T, 0.065, vix / 100)
        ce_ltp = ce_p
        pe_ltp = pe_p
    except Exception:
        ce_ltp = 0
        pe_ltp = 0

    # ── 3. Compute unified signal ─────────────────────────────────
    from marketdata.signal_engine import compute_signal as unified_compute

    unified = unified_compute(
        spot=spot,
        vix=float(vix or 15),
        vix_available=bool(record and record.vix),
        pcr=float(pcr or 1),
        max_pain=0,
        ce_wall_oi=0,
        pe_wall_oi=0,
        ce_wall_dist=999,
        pe_wall_dist=999,
        change_pct=0,
        dte=dte,
        atm=atm,
        step=step,
    )
    _stability_score = {"STABLE": 80, "MODERATE": 50, "DANGEROUS": 20}.get(
        unified.stability, 50
    )
    signal = {
        "direction": unified.direction,
        "conf_pct": unified.confidence_score,
        "confidence": unified.confidence,
        "quality_grade": unified.quality_grade,
        "quality_label": unified.quality_label,
        "stability": {"label": unified.stability, "score": _stability_score},
        "short_term_trade": None,
    }
    if unified.entry_zone and unified.targets:
        signal["short_term_trade"] = {
            "entry_hi": unified.entry_zone[1],
            "entry_lo": unified.entry_zone[0],
            "t1": unified.targets[0],
        }
    state["signal"] = {
        "direction": unified.direction,
        "conf_pct": unified.confidence_score,
        "confidence": unified.confidence,
        "quality_grade": unified.quality_grade,
        "quality_label": unified.quality_label,
    }

    vel = _get_premium_velocity(index, atm, ce_ltp, pe_ltp)
    state["premium_velocity"] = vel

    vel_pct = (
        vel.get("ce_5m", 0)
        if signal and signal.get("direction") == "BULLISH"
        else vel.get("pe_5m", 0)
    )
    heat = premium_heat(vel_pct)
    state["premium_heat"] = heat

    # ── 4. Entry status for the current signal ────────────────────
    st = signal.get("short_term_trade") if signal else None
    if st:
        entry_hi = float(st.get("entry_hi", 0))
        entry_lo = float(st.get("entry_lo", 0))
        t1 = float(st.get("t1", 0))
        entry_status = _compute_entry_status(ce_ltp, entry_lo, entry_hi, t1)
        state["entry_status"] = entry_status
        state["signal_maturity"] = signal_maturity(
            entry_status.get("status") if entry_status else None
        )

    # ── 5. Live Confidence Evolution ──────────────────────────────
    # Compare against cached previous confidence
    _conf_cache_key = f"orchestrator:conf:{index}"
    _prev_conf = cache.get(_conf_cache_key) or (
        signal.get("conf_pct", 0) if signal else 0
    )
    _current_conf = signal.get("conf_pct", 0) if signal else 0

    conf_reasons = _compute_confidence_reasons(signal, vix, vel, heat)
    conf_trend = (
        "strengthening"
        if _current_conf > _prev_conf
        else ("weakening" if _current_conf < _prev_conf else "stable")
    )
    state["confidence"] = {
        "current": _current_conf,
        "previous": _prev_conf,
        "delta": round(_current_conf - _prev_conf, 1),
        "trend": conf_trend,
        "reasons": conf_reasons,
    }
    cache.set(_conf_cache_key, _current_conf, timeout=600)

    # ── 6. Entry Re-validation ────────────────────────────────────
    # Also pass the latest DB signal's spot so spot-reversal can be detected
    _active_sig_spot = 0.0
    _active_sig_dir = ""
    try:
        from accounts.models import TradeSignal as _TSOrch

        _db_sig = (
            _TSOrch.objects.filter(index=index, outcome="PENDING")
            .order_by("-generated_at")
            .first()
        )
        if _db_sig:
            _active_sig_spot = float(_db_sig.spot or 0)
            _active_sig_dir = _db_sig.direction or ""
    except Exception:
        pass

    revalidation = _revalidate_entry(
        signal,
        vix,
        spot,
        vel,
        heat,
        dte,
        active_signal_spot=_active_sig_spot,
        active_signal_dir=_active_sig_dir,
    )
    state["revalidation"] = revalidation
    _is_reversal = any(
        "REVERSAL" in (r or "") for r in (revalidation or {}).get("reasons", [])
    )
    if revalidation and (revalidation.get("invalidated") or _is_reversal):
        state["entry_invalidated"] = True
        state["invalidation_reason"] = revalidation.get("reason", "")
    else:
        state["entry_invalidated"] = False

    # ── 7. Active trade health + Smart Hold/Exit ─────────────────
    try:
        active_alerts = TradeAlert.objects.filter(
            index=index, status__in=("TRIGGERED", "TARGET1_HIT")
        ).order_by("-created_at")

        if active_alerts.exists():
            alert = active_alerts.first()
            health = _compute_trade_health(alert, spot, spot, vix, dte=dte)
            state["trade_health"] = health
            state["smart_guidance"] = _smart_hold_or_exit(health, alert, spot, vix, dte)
            # persist health to DB
            from marketdata.models import TradeHealth

            TradeHealth.objects.update_or_create(
                alert=alert,
                defaults={
                    "score": health["score"],
                    "distance_from_sl_pct": health["distance_from_sl_pct"],
                    "distance_from_target_pct": health["distance_from_target_pct"],
                    "time_in_trade_minutes": health.get("time_in_trade_minutes", 0),
                    "theta_decay_risk": health["theta_decay_risk"],
                    "verdict": health["verdict"],
                    "details": health.get("details", []),
                },
            )
            state["active_alert"] = {
                "id": alert.id,
                "strike": alert.strike,
                "direction": alert.direction,
                "status": alert.status,
                "entry_hi": float(alert.entry_hi),
                "stop_loss": float(alert.stop_loss),
                "target1": float(alert.target1),
                "target2": float(alert.target2),
            }
    except Exception as e:
        logger.warning("Orchestrator trade health failed: %s", e)

    # ── 8. Global Risk Switch ─────────────────────────────────────
    _direction = signal.get("direction") if signal else "NEUTRAL"
    _vel_pct = vel.get("ce_5m" if _direction == "BULLISH" else "pe_5m", 0) if vel else 0
    _heat_label = heat.get("heat") if heat else "COOL"
    risk_state = update_global_risk(index, vix, _vel_pct, dte, _heat_label)
    state["risk"] = risk_state

    # ── 9. Live Market State ──────────────────────────────────────
    stability_score = 50
    if signal:
        stability = signal.get("stability") or {}
        stability_score = stability.get("score", 50)
    market_state = {
        "regime": signal.get("direction", "NEUTRAL") if signal else "NEUTRAL",
        "stability_score": stability_score,
        "vix": round(vix, 1),
        "dte": dte,
        "risk_on": risk_state.get("risk_on", False),
        "risk_reason": risk_state.get("reason"),
    }
    state["market_state"] = market_state

    # ── 10. Log events for significant changes ────────────────────
    _log_orchestrator_events(index, state, signal)

    # ── 11. Broadcast via WebSocket ───────────────────────────────
    _broadcast_state(index, state)

    return state


def _compute_confidence_reasons(
    signal: dict, vix: float, vel: dict, heat: dict
) -> list:
    """Explain why confidence changed."""
    reasons = []
    if not signal:
        return reasons

    direction = signal.get("direction", "NEUTRAL")
    vel_pct = vel.get("ce_5m" if direction == "BULLISH" else "pe_5m", 0)

    if vel_pct > 8:
        reasons.append(
            {"icon": "bi-graph-up-arrow", "ok": True, "text": "Momentum strengthening"}
        )
    elif vel_pct < -5:
        reasons.append(
            {"icon": "bi-graph-down-arrow", "ok": False, "text": "Momentum weakening"}
        )

    if vix < 14:
        reasons.append(
            {
                "icon": "bi-thermometer-sun",
                "ok": True,
                "text": "VIX calm — controlled decay",
            }
        )
    elif vix > 22:
        reasons.append(
            {"icon": "bi-thermometer-high", "ok": False, "text": "VIX spike detected"}
        )

    quality_grade = signal.get("quality_grade", "B")
    if quality_grade in ("A+", "A"):
        reasons.append(
            {"icon": "bi-award", "ok": True, "text": "Quality grade: " + quality_grade}
        )
    elif quality_grade == "D":
        reasons.append(
            {"icon": "bi-shield-x", "ok": False, "text": "Low quality grade — avoid"}
        )

    heat_label = heat.get("heat") if heat else None
    if heat_label == "OVERHEATED":
        reasons.append(
            {
                "icon": "bi-exclamation-triangle",
                "ok": False,
                "text": "Premium overextended",
            }
        )
    elif heat_label == "WARM":
        reasons.append(
            {"icon": "bi-activity", "ok": True, "text": "Healthy premium movement"}
        )

    return reasons


def _revalidate_entry(
    signal: dict,
    vix: float,
    spot: float,
    vel: dict,
    heat: dict,
    dte: int,
    active_signal_spot: float = 0,
    active_signal_dir: str = "",
) -> dict | None:
    """
    Continuously re-check entry conditions.
    Returns invalidation dict if conditions have worsened.
    active_signal_spot / active_signal_dir: the spot price when the DB signal was generated,
    used to detect spot-reversal against the active signal direction.
    """
    if not signal:
        return None

    direction = signal.get("direction", "NEUTRAL")
    vel_pct = vel.get("ce_5m" if direction == "BULLISH" else "pe_5m", 0)

    reasons = []

    # ── Spot reversal against active signal direction ─────────────
    # CE signal but market fell ≥0.4% from signal spot → EXIT NOW
    if active_signal_spot and active_signal_dir and spot:
        _spot_chg = (spot - active_signal_spot) / active_signal_spot * 100
        if active_signal_dir == "CE" and _spot_chg < -0.4:
            reasons.insert(
                0,
                f"REVERSAL: market fell {abs(_spot_chg):.1f}% from CE entry spot — EXIT immediately",
            )
        elif active_signal_dir == "PE" and _spot_chg > 0.4:
            reasons.insert(
                0,
                f"REVERSAL: market rallied {_spot_chg:.1f}% from PE entry spot — EXIT immediately",
            )

    # VIX spike
    if vix > 24:
        reasons.append(
            f"VIX spiked to {vix:.1f} — options now expensive, IV crush risk"
        )
    elif vix > 20 and vix <= 24:
        reasons.append(f"VIX elevated at {vix:.1f} — reduce position size")

    # Premium overextension
    if vel_pct > 18:
        reasons.append(
            f"Premium moved +{vel_pct:.0f}% in 5 min — chase risk, downgrading"
        )
    elif vel_pct > 12:
        reasons.append(f"Premium moved +{vel_pct:.0f}% — late entry risk")

    # Heat check
    heat_label = heat.get("heat") if heat else None
    if heat_label == "OVERHEATED":
        reasons.append("Premium overheating — wait for pullback")

    # Expiry proximity
    if dte == 0:
        reasons.append("Expiry day — extreme theta decay, do not enter")

    if not reasons:
        return {"valid": True, "invalidated": False}

    # Determine severity
    has_critical = any("spiked" in r or "chase" in r or "Expiry" in r for r in reasons)
    downgrade_pct = 30 if has_critical else 15

    return {
        "valid": False,
        "invalidated": has_critical,
        "downgrade_pct": downgrade_pct,
        "reason": " • ".join(reasons),
        "reasons": reasons,
    }


def _smart_hold_or_exit(
    health: dict, alert, current_price: float, vix: float, dte: int
) -> dict:
    """
    Generate AI-style guidance for managing an active trade.
    """
    guidance = []
    recommendation = "HOLD"

    # Momentum check
    if health["score"] >= 75:
        guidance.append(
            {"icon": "bi-check-circle", "ok": True, "text": "Momentum still healthy"}
        )
    elif health["score"] >= 50:
        guidance.append(
            {
                "icon": "bi-exclamation-circle",
                "ok": True,
                "text": "Monitor closely — conditions neutral",
            }
        )
    else:
        guidance.append(
            {
                "icon": "bi-x-circle",
                "ok": False,
                "text": "Momentum weakening — consider exit",
            }
        )
        recommendation = "EXIT"

    # Distance from SL
    dist = health.get("distance_from_sl_pct", 100)
    if dist < 5:
        guidance.append(
            {
                "icon": "bi-shield-exclamation",
                "ok": False,
                "text": "Very close to SL — risk high",
            }
        )
        recommendation = "EXIT"
    elif dist < 10:
        guidance.append(
            {"icon": "bi-shield", "ok": False, "text": "Moderate SL buffer — tighten"}
        )

    # Target proximity
    dist_t = health.get("distance_from_target_pct", 100)
    if dist_t <= 0:
        guidance.append(
            {"icon": "bi-trophy", "ok": True, "text": "Target achieved — book profits"}
        )
        recommendation = "EXIT"
    elif dist_t < 10:
        guidance.append(
            {
                "icon": "bi-bullseye",
                "ok": True,
                "text": f"Target within {dist_t:.0f}% — hold for full target",
            }
        )

    # VIX
    if vix > 22:
        guidance.append(
            {
                "icon": "bi-thermometer-high",
                "ok": False,
                "text": "VIX elevated — prepare for reversal",
            }
        )
    elif vix < 14:
        guidance.append(
            {"icon": "bi-snow", "ok": True, "text": "VIX calm — decay controlled"}
        )

    # Theta
    if dte == 0:
        guidance.append(
            {
                "icon": "bi-clock",
                "ok": False,
                "text": "Expiry day — exit before 2:45 PM",
            }
        )
        recommendation = "EXIT"
    elif dte <= 2:
        guidance.append(
            {
                "icon": "bi-clock",
                "ok": True,
                "text": "Near expiry — book as target approaches",
            }
        )

    if recommendation == "HOLD" and health["verdict"] == "WATCH":
        recommendation = "WATCH"

    return {
        "recommendation": recommendation,
        "details": guidance,
    }


def _log_orchestrator_events(index: str, state: dict, signal: dict | None):
    """Log significant lifecycle events detected during this orchestration tick."""
    from django.core.cache import cache

    # Confidence change (log once per direction change, not every tick)
    conf = state.get("confidence", {})
    delta = conf.get("delta", 0)
    if abs(delta) >= 5:
        direction = "UP" if delta > 0 else "DOWN"
        cache_key = f"orchestrator:last_conf_log:{index}"
        last_log = cache.get(cache_key) or 0
        from time import time

        if time() - last_log > 300:  # at most once per 5 min
            cache.set(cache_key, int(time()), timeout=600)
            log_event(
                index,
                f"CONFIDENCE_{direction}",
                f"Confidence {conf.get('trend', 'changed')} by {abs(delta):.1f}% to {conf.get('current', 0)}%",
                details={"delta": delta, "current": conf.get("current")},
            )

    # Entry invalidation
    if state.get("entry_invalidated"):
        reval = state.get("revalidation", {})
        log_event(
            index,
            "SIGNAL_INVALIDATED",
            reval.get("reason", "Entry conditions worsened"),
            details={"reason": reval.get("reasons", [])},
        )

    # Risk triggered
    risk = state.get("risk", {})
    if risk.get("risk_on"):
        cache_key = f"orchestrator:last_risk_log:{index}"
        if not cache.get(cache_key):
            cache.set(cache_key, True, timeout=120)
            log_event(
                index,
                "RISK_TRIGGERED",
                risk.get("reason", "Risk conditions detected"),
                details={"triggered_by": risk.get("triggered_by")},
            )

    # Health change
    health = state.get("trade_health")
    if health:
        cache_key = f"orchestrator:last_health_verdict:{index}"
        prev_verdict = cache.get(cache_key)
        if prev_verdict and prev_verdict != health.get("verdict"):
            log_event(
                index,
                "HEALTH_CHANGE",
                f"Health changed from {prev_verdict} to {health.get('verdict')} ({health.get('score')}/100)",
                details={
                    "from": prev_verdict,
                    "to": health.get("verdict"),
                    "score": health.get("score"),
                },
            )
        cache.set(cache_key, health.get("verdict"), timeout=600)

    # Smart guidance (log when recommendation changes)
    guidance = state.get("smart_guidance")
    if guidance:
        cache_key = f"orchestrator:last_guidance:{index}"
        prev_rec = cache.get(cache_key)
        if prev_rec and prev_rec != guidance.get("recommendation"):
            log_event(
                index,
                "GUIDANCE_ISSUED",
                f"Recommendation: {guidance.get('recommendation')}",
                details={"from": prev_rec, "to": guidance.get("recommendation")},
            )
        cache.set(cache_key, guidance.get("recommendation"), timeout=600)


def _broadcast_state(index: str, state: dict):
    """Send state dict to the WebSocket group for this index."""
    try:
        from channels.layers import get_channel_layer
        from asgiref.sync import async_to_sync

        layer = get_channel_layer()
        if layer:
            async_to_sync(layer.group_send)(
                f"trade_{index}",
                {
                    "type": "trade_update",
                    "data": state,
                },
            )
    except Exception as e:
        logger.debug("WS broadcast failed: %s", e)


def log_event(
    index: str, event_type: str, summary: str, alert=None, details: dict | None = None
):
    """
    Append an immutable event to TradeEventLog for replay/debugging.
    """
    try:
        from marketdata.models import TradeEventLog

        TradeEventLog.objects.create(
            index=index,
            alert=alert,
            event_type=event_type,
            summary=summary,
            details=details or {},
        )
    except Exception as e:
        logger.debug("log_event failed: %s", e)


def update_global_risk(
    index: str, vix: float, vel_pct: float, dte: int, heat_label: str
):
    """
    Evaluate global risk conditions and set/clear the risk switch.
    Returns the current risk state dict.
    """
    from django.utils import timezone
    from marketdata.models import GlobalRiskState

    now = timezone.now()
    risk_reasons = []
    risk_on = False
    triggered_by = None
    auto_reset = None

    # VIX extreme
    if vix > 28:
        risk_reasons.append(f"VIX {vix:.1f} — extreme volatility")
        triggered_by = "vix_extreme"
        risk_on = True
        auto_reset = now + timedelta(hours=2)

    # Premium overheat
    if vel_pct > 25 and heat_label == "OVERHEATED":
        risk_reasons.append(f"Premium +{vel_pct:.0f}% in 5 min — overheating")
        triggered_by = "premium_overheat"
        risk_on = True
        auto_reset = now + timedelta(minutes=30)

    # Expiry day + late
    if dte == 0:
        risk_reasons.append("Expiry day — automatic caution")
        if triggered_by is None:
            triggered_by = "expiry_day"
            risk_on = True
            auto_reset = now.replace(hour=15, minute=30, second=0)

    # No risk → clear the switch
    if not risk_on:
        GlobalRiskState.objects.update_or_create(
            index=index,
            defaults={
                "risk_on": False,
                "reason": "",
                "triggered_by": "",
                "auto_reset_at": None,
            },
        )
        return {"risk_on": False, "reason": None}

    reason_str = " • ".join(risk_reasons)
    GlobalRiskState.objects.update_or_create(
        index=index,
        defaults={
            "risk_on": True,
            "reason": reason_str,
            "triggered_by": triggered_by or "unknown",
            "auto_reset_at": auto_reset,
        },
    )

    log_event(
        index,
        "RISK_TRIGGERED",
        reason_str,
        details={"triggered_by": triggered_by, "auto_reset": str(auto_reset)},
    )

    return {
        "risk_on": True,
        "reason": reason_str,
        "auto_reset": str(auto_reset) if auto_reset else None,
    }
