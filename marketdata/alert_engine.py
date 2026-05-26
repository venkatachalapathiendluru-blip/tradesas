"""
marketdata/alert_engine.py

Real-time trade alert engine.
Combines:
  - Historical PatternMatcher (backtester.py) — similar past setups
  - OptionBuyerSafetyScore — CE/PE/AVOID safety verdict
  - _generate_trade_plan() — strike, entry, T1, T2, SL, R:R
  - VIX + FII/DII alignment scoring

Produces TradeAlert records and diagnoses failures when SL is hit.
"""

import logging
import math
from datetime import date, timedelta, datetime

from django.utils import timezone

logger = logging.getLogger(__name__)

# Minimum confidence to fire an alert (0-100)
MIN_CONFIDENCE = 55


def generate_alert(index="NIFTY", timeframe="INTRADAY"):
    """
    Generate a TradeAlert for today's conditions.
    Returns the created TradeAlert or None if confidence too low.
    """
    from .models import MarketRecord, TradeAlert
    from .views import _generate_trade_plan, _vix_interpretation, _pcr_interpretation
    from marketdata.free_live_data import get_index_quote

    today = date.today()
    step = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}.get(index, 50)

    # ── 1. Get current market record ────────────────────────────────
    record = MarketRecord.objects.filter(index=index, interval="1d").order_by("-date").first()
    if not record:
        logger.warning("No MarketRecord found for %s", index)
        return None

    # Use live price if available, else stored close
    try:
        quote = get_index_quote(index)
        spot = float(quote.get("price") or 0) or float(record.close)
    except Exception:
        spot = float(record.close)

    atm = round(spot / step) * step
    vix = float(record.vix) if record.vix else None
    pcr = float(record.pcr) if record.pcr else 0
    fii_net = float(record.fii_net)
    dii_net = float(record.dii_net)

    # ── 2. Pattern matching — find similar historical setups ─────────
    backtest_score = 50
    pattern_matches = 0
    backtest_success_rate = 0.5
    try:
        from trade_plans.backtester import PatternMatcher
        matcher = PatternMatcher(index=index)
        result = matcher.find_similar_setups(
            current_date=record.date,
            lookback_days=730,
        )
        if result and result.get("matches"):
            pattern_matches = len(result["matches"])
            backtest_success_rate = result.get("success_rate", 0.5)
            backtest_score = int(backtest_success_rate * 100)
    except Exception as e:
        logger.debug("PatternMatcher unavailable: %s", e)

    # ── 3. Safety score ──────────────────────────────────────────────
    safety_score = 50
    safety_verdict = "UNKNOWN"
    suggested_side = "NONE"
    try:
        from marketdata.models import OptionBuyerSafetyScore
        safety = OptionBuyerSafetyScore.objects.filter(index=index).order_by("-created_at").first()
        if safety:
            safety_score = int(safety.overall_score or 50)
            safety_verdict = safety.verdict or "UNKNOWN"
            suggested_side = safety.suggested_side or "NONE"
    except Exception as e:
        logger.debug("SafetyScore unavailable: %s", e)

    # ── 4. VIX suitability score ─────────────────────────────────────
    vix_score = 50
    vix_trend, vix_state, vix_advice, vix_color = _vix_interpretation(vix, None)
    if vix:
        if 14 <= vix <= 22:
            vix_score = 75  # ideal range for buying
        elif vix < 12:
            vix_score = 25  # too cheap, IV crush risk
        elif vix > 28:
            vix_score = 40  # too expensive, overpaying
        else:
            vix_score = 55

    # ── 5. FII/DII alignment score ───────────────────────────────────
    net_flow = fii_net + dii_net
    fii_score = 60
    if net_flow > 2000:
        fii_score = 80
    elif net_flow > 500:
        fii_score = 65
    elif net_flow < -2000:
        fii_score = 20
    elif net_flow < -500:
        fii_score = 35

    # ── 6. Composite confidence ───────────────────────────────────────
    # Weights: backtest 35%, safety 30%, VIX 20%, FII 15%
    confidence = int(
        backtest_score * 0.35 +
        safety_score * 0.30 +
        vix_score * 0.20 +
        fii_score * 0.15
    )

    signals_json = {
        "backtest": {"score": backtest_score, "matches": pattern_matches, "success_rate": round(backtest_success_rate * 100, 1)},
        "safety":   {"score": safety_score, "verdict": safety_verdict, "suggested_side": suggested_side},
        "vix":      {"score": vix_score, "value": vix, "trend": vix_trend, "state": vix_state},
        "fii_dii":  {"score": fii_score, "fii_net": fii_net, "dii_net": dii_net, "net_flow": net_flow},
        "composite_confidence": confidence,
    }

    if confidence < MIN_CONFIDENCE:
        logger.info("Confidence %d < %d for %s — no alert fired", confidence, MIN_CONFIDENCE, index)
        return None

    # ── 7. Direction from multi-timeframe candle predictions ─────────
    #  This is the same source as the daily setup page, so alerts stay
    #  consistent with what the CE/PE prediction section shows.
    from .views import _generate_multitf_predictions
    expiry_weekday = 3 if index == "SENSEX" else 1   # Thu=SENSEX, Tue=NIFTY/BN
    dte_for_mtf = (expiry_weekday - today.weekday()) % 7 or 7
    mtf_direction = None
    mtf_conf = 0
    try:
        preds = _generate_multitf_predictions(index, spot, vix or 15.0, dte_for_mtf)
        st = preds.get("short_term")
        if st and st.get("direction") in ("CE", "PE"):
            mtf_direction = st["direction"]
            mtf_conf = int(st.get("confidence", 0))
            # Blend: multitf 55% weight, fundamental scores 45%
            confidence = int(mtf_conf * 0.55 + confidence * 0.45)
    except Exception as e:
        logger.warning("multitf_predictions unavailable for alert (%s): %s", index, e)

    if confidence < MIN_CONFIDENCE:
        logger.info("Blended confidence %d < %d for %s — no alert", confidence, MIN_CONFIDENCE, index)
        return None

    # ── 8. Generate trade plan for price levels ───────────────────────
    vix_eff = vix or 15.0
    top_call = [{"strike": atm + step * i, "oi": 0, "iv": round(vix_eff, 1), "ltp": 0} for i in range(1, 5)]
    top_put  = [{"strike": atm - step * i, "oi": 0, "iv": round(vix_eff, 1), "ltp": 0} for i in range(1, 5)]

    plan = _generate_trade_plan(
        index=index, spot=spot, pcr=pcr, max_pain=0,
        top_call_oi=top_call, top_put_oi=top_put,
        vix=vix, vix_trend=vix_trend, step=step,
    )
    if not plan:
        return None

    # ── 9. Resolve direction: multitf > safety override > PCR ────────
    if mtf_direction:
        direction = mtf_direction
        # Adjust strike and trigger text to match the chosen direction
        if direction == "CE":
            plan["primary_strike"] = atm + step
            plan["trigger"] = f"Buy CE if spot sustains above {atm}. Confirm with green candle."
            plan["avoid"] = f"Avoid CE if spot drops below {atm - step}."
        else:
            plan["primary_strike"] = atm - step
            plan["trigger"] = f"Buy PE on rejection of {atm + step}. Confirm with red candle."
            plan["avoid"] = f"Avoid PE if spot breaks and holds above {atm + step}."
        plan["direction"] = direction
    elif plan["direction"] == "WAIT":
        return None
    else:
        direction = plan["direction"]

    # Safety score can still override if it has a strong conviction
    if suggested_side == "CALL" and direction == "PE" and safety_score >= 70:
        direction = "CE"
        plan["primary_strike"] = atm + step
        plan["trigger"] = f"Buy CE if spot sustains above {atm}. Safety engine strongly bullish."
        plan["avoid"] = f"Avoid CE if spot drops below {atm - step}."
    elif suggested_side == "PUT" and direction == "CE" and safety_score >= 70:
        direction = "PE"
        plan["primary_strike"] = atm - step
        plan["trigger"] = f"Buy PE on rejection of {atm + step}. Safety engine strongly bearish."
        plan["avoid"] = f"Avoid PE if spot breaks above {atm + step}."

    if direction not in ("CE", "PE"):
        return None

    # ── 10. Save alert ────────────────────────────────────────────────
    expiry_weekday = 3 if index == "SENSEX" else 1   # Thu=SENSEX, Tue=NIFTY/BN
    dte = (expiry_weekday - today.weekday()) % 7 or 7

    alert = TradeAlert.objects.create(
        index=index,
        signal_date=today,
        direction=direction,
        timeframe=timeframe,
        atm=atm,
        strike=plan["primary_strike"],
        entry_lo=plan["entry_lo"],
        entry_hi=plan["entry_hi"],
        target1=plan["t1"],
        target2=plan["t2"],
        stop_loss=plan["sl"],
        rr_ratio=plan["rr_t2"],
        confidence=confidence,
        vix_at_signal=vix,
        pcr_at_signal=pcr,
        fii_net=fii_net,
        bias=record.calculated_decision,
        signals_json=signals_json,
        reason=plan.get("reason", ""),
        trigger_rule=plan.get("trigger", ""),
        avoid_rule=plan.get("avoid", ""),
    )
    logger.info("TradeAlert created: %s %s %s confidence=%d", index, direction, plan["primary_strike"], confidence)

    # Telegram notification
    try:
        from accounts.telegram_service import notify_alert
        notify_alert(alert)
    except Exception:
        pass

    return alert


def monitor_alerts():
    """
    Check all open alerts against current prices.
    Call this every 2 minutes during market hours (9:15–15:30 IST).
    Updates alert status and creates TradeResult on close.
    """
    import pytz
    from .models import TradeAlert
    from marketdata.free_live_data import get_index_quote

    ist = pytz.timezone("Asia/Kolkata")
    now_ist = datetime.now(ist)
    if not (now_ist.hour == 9 and now_ist.minute >= 15 or
            9 < now_ist.hour < 15 or
            now_ist.hour == 15 and now_ist.minute <= 30):
        return

    open_alerts = TradeAlert.objects.filter(status__in=("OPEN", "TRIGGERED"))
    for alert in open_alerts:
        try:
            quote = get_index_quote(alert.index)
            current_price = float(quote.get("price") or 0)
            if current_price <= 0:
                continue

            entry_mid = (float(alert.entry_lo) + float(alert.entry_hi)) / 2

            # Mark as triggered once price enters entry range
            if alert.status == "OPEN" and float(alert.entry_lo) <= current_price <= float(alert.entry_hi):
                alert.status = "TRIGGERED"
                alert.trigger_price = current_price
                alert.trigger_time = timezone.now()
                alert.save(update_fields=["status", "trigger_price", "trigger_time"])

            if alert.status == "TRIGGERED":
                # Check SL
                if current_price <= float(alert.stop_loss):
                    _close_alert(alert, "SL_HIT", current_price)
                # Check T2
                elif current_price >= float(alert.target2):
                    _close_alert(alert, "TARGET2_HIT", current_price)
                # Check T1
                elif current_price >= float(alert.target1):
                    alert.status = "TARGET1_HIT"
                    alert.save(update_fields=["status"])

            # Expire if signal_date + 2 days passed
            if alert.signal_date < (date.today() - timedelta(days=2)):
                _close_alert(alert, "EXPIRED", current_price)

        except Exception as e:
            logger.warning("Error monitoring alert %d: %s", alert.id, e)


def _close_alert(alert, status, exit_price):
    """Close an alert and create a TradeResult with diagnosis."""
    from .models import TradeAlert, TradeResult

    alert.status = status
    alert.save(update_fields=["status"])

    entry = float(alert.entry_hi)
    sl = float(alert.stop_loss)
    pnl_pct = round((exit_price - entry) / entry * 100, 2) if entry else 0

    outcome_map = {
        "TARGET2_HIT": "WIN",
        "TARGET1_HIT": "PARTIAL",
        "SL_HIT": "LOSS",
        "EXPIRED": "EXPIRED",
    }
    outcome = outcome_map.get(status, "EXPIRED")

    hold = None
    if alert.trigger_time:
        hold = timezone.now() - alert.trigger_time

    diagnosis_text = ""
    failed_signals = []
    missed_points = []

    if outcome == "LOSS":
        failed_signals, missed_points, diagnosis_text = diagnose_failure(alert)

    TradeResult.objects.get_or_create(
        alert=alert,
        defaults=dict(
            outcome=outcome,
            exit_price=exit_price,
            pnl_pct=pnl_pct,
            hit_level=status.replace("_HIT", "").replace("TARGET2", "T2").replace("TARGET1", "T1"),
            hold_duration=hold,
            failed_signals=failed_signals,
            missed_points=missed_points,
            diagnosis_text=diagnosis_text,
        )
    )


def diagnose_failure(alert):
    """
    When a trade hits SL, analyse why it failed.
    Returns (failed_signals, missed_points, diagnosis_text).
    """
    from .models import MarketRecord

    failed = []
    missed = []
    lines = []

    try:
        rec = MarketRecord.objects.filter(
            index=alert.index, interval="1d", date=alert.signal_date
        ).first()
        if not rec:
            return [], [], "No record for diagnosis date."

        spot = float(rec.close)
        vix = float(rec.vix) if rec.vix else None
        fii = float(rec.fii_net)
        dii = float(rec.dii_net)
        pcr = float(rec.pcr)

        # VIX analysis
        if vix and vix < 12:
            failed.append("vix_too_low")
            missed.append(f"VIX was {vix:.1f} — very low, premiums thin, IV crush risk")
            lines.append(f"VIX {vix:.1f} below 12 — option buying in low-vol is high risk.")

        if vix and vix > 26:
            failed.append("vix_too_high")
            missed.append(f"VIX was {vix:.1f} — too elevated, overpaid for premium")
            lines.append(f"VIX {vix:.1f} elevated — entered expensive premium, delta insufficient.")

        # FII/DII analysis
        net_flow = fii + dii
        if alert.direction == "CE" and net_flow < -1000:
            failed.append("fii_contra_ce")
            missed.append(f"FII net sold {abs(net_flow):,.0f}Cr but CE was bought — contra signal")
            lines.append(f"Institutions net sold ₹{abs(net_flow):,.0f}Cr — contra to CE trade.")

        if alert.direction == "PE" and net_flow > 1000:
            failed.append("fii_contra_pe")
            missed.append(f"FII net bought {net_flow:,.0f}Cr but PE was bought — contra signal")
            lines.append(f"Institutions net bought ₹{net_flow:,.0f}Cr — contra to PE trade.")

        # PCR analysis
        if alert.direction == "CE" and pcr < 0.7:
            failed.append("pcr_bearish_for_ce")
            missed.append(f"PCR {pcr:.2f} was bearish (<0.7) — call buying against PCR signal")
            lines.append(f"PCR {pcr:.2f} showed call writers dominant — CE was against market structure.")

        if alert.direction == "PE" and pcr > 1.4:
            failed.append("pcr_bullish_for_pe")
            missed.append(f"PCR {pcr:.2f} was extremely bullish — PE was against PCR signal")
            lines.append(f"PCR {pcr:.2f} showed put writers dominating — PE was against market structure.")

        # DTE (expiry day) analysis
        from datetime import date
        today_wd = alert.signal_date.weekday()
        if today_wd == 3:  # Thursday = expiry for NIFTY
            failed.append("expiry_day_theta")
            missed.append("Trade entered on expiry day — theta decay extreme")
            lines.append("Entered on Thursday (expiry) — theta crushed premium rapidly.")

        # Bias mismatch
        bias = rec.calculated_decision
        if alert.direction == "CE" and bias == "Bearish":
            failed.append("trend_mismatch_ce")
            missed.append(f"Daily trend was Bearish but CE was bought — trend counter-trade")
            lines.append("Daily trend was bearish — buying CE was against the trend.")

        if alert.direction == "PE" and bias == "Bullish":
            failed.append("trend_mismatch_pe")
            missed.append(f"Daily trend was Bullish but PE was bought — trend counter-trade")
            lines.append("Daily trend was bullish — buying PE was against the trend.")

        if not lines:
            lines.append("Signal conditions appeared valid — market moved against position. Review 30m intraday data for entry timing.")

    except Exception as e:
        logger.warning("Diagnosis failed: %s", e)
        return [], [], f"Diagnosis error: {e}"

    return failed, missed, " | ".join(lines)
