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
    step = {"NIFTY": 50, "SENSEX": 100}.get(index, 50)

    # ── 1. Get current market record ────────────────────────────────
    record = (
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")
        .first()
    )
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

    # ── 2. Pattern matching (removed — trade_plans app deleted) ─────────
    backtest_score = 50
    pattern_matches = 0
    backtest_success_rate = 0.5

    # ── 3. Safety score ──────────────────────────────────────────────
    safety_score = 50
    safety_verdict = "UNKNOWN"
    suggested_side = "NONE"
    try:
        from marketdata.models import OptionBuyerSafetyScore

        safety = (
            OptionBuyerSafetyScore.objects.filter(index=index)
            .order_by("-created_at")
            .first()
        )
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
        backtest_score * 0.35
        + safety_score * 0.30
        + vix_score * 0.20
        + fii_score * 0.15
    )

    signals_json = {
        "backtest": {
            "score": backtest_score,
            "matches": pattern_matches,
            "success_rate": round(backtest_success_rate * 100, 1),
        },
        "safety": {
            "score": safety_score,
            "verdict": safety_verdict,
            "suggested_side": suggested_side,
        },
        "vix": {
            "score": vix_score,
            "value": vix,
            "trend": vix_trend,
            "state": vix_state,
        },
        "fii_dii": {
            "score": fii_score,
            "fii_net": fii_net,
            "dii_net": dii_net,
            "net_flow": net_flow,
        },
        "composite_confidence": confidence,
    }

    if confidence < MIN_CONFIDENCE:
        logger.info(
            "Confidence %d < %d for %s — no alert fired",
            confidence,
            MIN_CONFIDENCE,
            index,
        )
        return None

    # ── 7. Direction from multi-timeframe candle predictions ─────────
    #  This is the same source as the daily setup page, so alerts stay
    #  consistent with what the CE/PE prediction section shows.
    from .views import _generate_multitf_predictions

    expiry_weekday = 3 if index == "SENSEX" else 1  # Thu=SENSEX, Tue=NIFTY/BN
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
        logger.info(
            "Blended confidence %d < %d for %s — no alert",
            confidence,
            MIN_CONFIDENCE,
            index,
        )
        return None

    # ── 8. Generate trade plan for price levels ───────────────────────
    vix_eff = vix or 15.0
    top_call = [
        {"strike": atm + step * i, "oi": 0, "iv": round(vix_eff, 1), "ltp": 0}
        for i in range(1, 5)
    ]
    top_put = [
        {"strike": atm - step * i, "oi": 0, "iv": round(vix_eff, 1), "ltp": 0}
        for i in range(1, 5)
    ]

    plan = _generate_trade_plan(
        index=index,
        spot=spot,
        pcr=pcr,
        max_pain=0,
        top_call_oi=top_call,
        top_put_oi=top_put,
        vix=vix,
        vix_trend=vix_trend,
        step=step,
    )
    if not plan:
        return None

    # ── 9. Resolve direction: multitf > safety override > PCR ────────
    if mtf_direction:
        direction = mtf_direction
        # Adjust strike and trigger text to match the chosen direction
        if direction == "CE":
            plan["primary_strike"] = atm + step
            plan["trigger"] = (
                f"Buy CE if spot sustains above {atm}. Confirm with green candle."
            )
            plan["avoid"] = f"Avoid CE if spot drops below {atm - step}."
        else:
            plan["primary_strike"] = atm - step
            plan["trigger"] = (
                f"Buy PE on rejection of {atm + step}. Confirm with red candle."
            )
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
        plan["trigger"] = (
            f"Buy CE if spot sustains above {atm}. Safety engine strongly bullish."
        )
        plan["avoid"] = f"Avoid CE if spot drops below {atm - step}."
    elif suggested_side == "PUT" and direction == "CE" and safety_score >= 70:
        direction = "PE"
        plan["primary_strike"] = atm - step
        plan["trigger"] = (
            f"Buy PE on rejection of {atm + step}. Safety engine strongly bearish."
        )
        plan["avoid"] = f"Avoid PE if spot breaks above {atm + step}."

    if direction not in ("CE", "PE"):
        return None

    # ── 10. Phase 2 execution validation ──────────────────────────────
    try:
        from marketdata.execution_engine import (
            build_entry_plan,
            compute_smart_money_snapshot,
            detect_news_impact,
            get_live_context,
            multi_timeframe_confirmation,
            safety_filters,
        )

        ctx = get_live_context(index)
        if ctx:
            smart_money = compute_smart_money_snapshot(ctx)
            news_impact = detect_news_impact(index, ctx)
            mtf = multi_timeframe_confirmation(index, direction)
            blockers = safety_filters(ctx, direction, smart_money, news_impact)
            phase2_penalty = int(news_impact.get("confidence_penalty") or 0)
            if mtf.get("score", 0) < 55:
                phase2_penalty += 15
            if blockers:
                logger.info(
                    "Phase2 blocked alert for %s: %s", index, ", ".join(blockers)
                )
                return None
            confidence = max(0, confidence - phase2_penalty)
            if confidence < 65:
                logger.info(
                    "Phase2 confidence %d < 65 for %s — no alert", confidence, index
                )
                return None
            execution_plan = build_entry_plan(ctx, direction, confidence)
            plan["primary_strike"] = execution_plan["strike"]
            plan["entry_lo"] = execution_plan["entry_lo"]
            plan["entry_hi"] = execution_plan["entry_hi"]
            plan["sl"] = execution_plan["sl"]
            plan["t1"] = execution_plan["t1"]
            plan["t2"] = execution_plan["t2"]
            plan["rr_t2"] = execution_plan["rr"]
            plan["trigger"] = execution_plan["trigger_rule"]
            signals_json["phase2"] = {
                "smart_money": smart_money,
                "news": news_impact,
                "multi_timeframe": mtf,
                "safety_blockers": blockers,
                "execution_plan": execution_plan,
            }
        else:
            execution_plan = {}
    except Exception as e:
        logger.warning("Phase2 execution validation failed: %s", e)
        execution_plan = {}

    # ── 11. Save alert ────────────────────────────────────────────────
    expiry_weekday = 3 if index == "SENSEX" else 1  # Thu=SENSEX, Tue=NIFTY/BN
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
        signals_json={
            **signals_json,
            "why_bullets": [],
        },  # populated by master engine on next run
        reason=plan.get("reason", ""),
        trigger_rule=plan.get("trigger", ""),
        avoid_rule=plan.get("avoid", ""),
        status="READY",
        lifecycle_state="READY",
        trigger_level=execution_plan.get("trigger_level") if execution_plan else None,
        trigger_context={},
        execution_plan=execution_plan,
    )
    try:
        from marketdata.execution_engine import persist_lifecycle

        persist_lifecycle(
            alert,
            "READY",
            "Bias validated; waiting for live trigger",
            execution_plan,
            force=True,
        )
    except Exception:
        pass
    logger.info(
        "TradeAlert created: %s %s %s confidence=%d",
        index,
        direction,
        plan["primary_strike"],
        confidence,
    )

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
    if not (
        now_ist.hour == 9
        and now_ist.minute >= 15
        or 9 < now_ist.hour < 15
        or now_ist.hour == 15
        and now_ist.minute <= 30
    ):
        return

    open_alerts = TradeAlert.objects.filter(
        status__in=(
            "WATCHING",
            "FORMING",
            "READY",
            "OPEN",
            "TRIGGERED",
            "ACTIVE",
            "TARGET1_HIT",
        )
    )
    for alert in open_alerts:
        try:
            quote = get_index_quote(alert.index)
            current_price = float(quote.get("price") or 0)
            if current_price <= 0:
                continue
            try:
                from marketdata.execution_engine import (
                    get_live_context,
                    option_premium,
                    persist_lifecycle,
                    update_live_trade_metrics,
                    validate_entry_trigger,
                )

                ctx = get_live_context(alert.index)
            except Exception:
                ctx = None

            premium = 0
            if ctx:
                premium = option_premium(ctx, int(alert.strike), alert.direction)
            if premium <= 0:
                premium = (
                    current_price
                    if alert.status in ("TRIGGERED", "ACTIVE", "TARGET1_HIT")
                    else 0
                )

            # Save initial stop loss on first check
            if not alert.initial_stop_loss:
                alert.initial_stop_loss = alert.stop_loss
                alert.save(update_fields=["initial_stop_loss"])

            # Confirmation-based trigger: spot level + 5m structure + premium + smart money.
            if alert.status in ("WATCHING", "FORMING", "READY", "OPEN") and ctx:
                validation = validate_entry_trigger(alert, ctx)
                alert.trigger_context = validation
                alert.save(update_fields=["trigger_context"])
                if validation["state"] == "CANCELLED":
                    alert.status = "CANCELLED"
                    alert.lifecycle_state = "CANCELLED"
                    alert.save(update_fields=["status", "lifecycle_state"])
                    persist_lifecycle(
                        alert,
                        "CANCELLED",
                        "Safety filter cancelled setup",
                        validation,
                        force=True,
                    )
                    continue
                if validation["ready"]:
                    if not (
                        float(alert.entry_lo)
                        <= validation["premium"]
                        <= float(alert.entry_hi)
                    ):
                        persist_lifecycle(
                            alert,
                            "READY",
                            "Trigger valid but premium outside entry zone",
                            validation,
                            force=True,
                        )
                        continue
                    alert.status = "ACTIVE"
                    alert.lifecycle_state = "ACTIVE"
                    alert.trigger_price = validation["premium"]
                    alert.trigger_time = timezone.now()
                    alert.save(
                        update_fields=[
                            "status",
                            "lifecycle_state",
                            "trigger_price",
                            "trigger_time",
                            "trigger_context",
                        ]
                    )
                    persist_lifecycle(
                        alert,
                        "ACTIVE",
                        "Live entry trigger confirmed",
                        validation,
                        force=True,
                    )
                    premium = validation["premium"]

            if alert.status in ("TRIGGERED", "ACTIVE", "TARGET1_HIT") and premium > 0:
                metrics = update_live_trade_metrics(alert, premium)
                # Check SL
                if premium <= float(alert.stop_loss):
                    _close_alert(alert, "SL_HIT", premium)
                # Check T2
                elif premium >= float(alert.target2):
                    _close_alert(alert, "TARGET2_HIT", premium)
                # Check T1 — first time hit: notify, trail SL to entry
                elif premium >= float(alert.target1) and alert.status in (
                    "TRIGGERED",
                    "ACTIVE",
                ):
                    old_sl = float(alert.stop_loss)
                    new_sl = float(alert.entry_hi)  # move SL to entry (cost-lock)
                    alert.status = "TARGET1_HIT"
                    alert.lifecycle_state = "TARGET_HIT"
                    if new_sl > old_sl:
                        alert.stop_loss = new_sl
                        alert.trailing_stop_active = True
                        alert.trail_count += 1
                    alert.save(
                        update_fields=[
                            "status",
                            "lifecycle_state",
                            "stop_loss",
                            "trailing_stop_active",
                            "trail_count",
                        ]
                    )
                    persist_lifecycle(
                        alert,
                        "TARGET_HIT",
                        "Target 1 achieved; stop moved to entry",
                        metrics,
                        force=True,
                    )
                    try:
                        from accounts.telegram_service import (
                            notify_target_hit,
                            notify_trailing_sl,
                        )

                        notify_target_hit(alert, "TARGET1", premium)
                        if new_sl > old_sl:
                            notify_trailing_sl(
                                alert, old_sl, new_sl, "Target 1 achieved — cost locked"
                            )
                    except Exception:
                        pass
                # Trail SL further: after T1, on each check move SL to current - buffer
                elif alert.status == "TARGET1_HIT" and alert.trailing_stop_active:
                    buffer_pct = 5.0  # trail 5% below current
                    trail_sl = round(premium * (1 - buffer_pct / 100), 2)
                    old_sl = float(alert.stop_loss)
                    if trail_sl > old_sl:
                        alert.stop_loss = trail_sl
                        alert.trail_count += 1
                        alert.save(update_fields=["stop_loss", "trail_count"])
                        persist_lifecycle(
                            alert,
                            "TARGET_HIT",
                            "Trailing stop updated",
                            {"old_sl": old_sl, "new_sl": trail_sl},
                            force=True,
                        )
                        try:
                            from accounts.telegram_service import notify_trailing_sl

                            notify_trailing_sl(
                                alert,
                                old_sl,
                                trail_sl,
                                "Trailing stop moved up with price",
                            )
                        except Exception:
                            pass

            # Expire if signal_date + 2 days passed
            if alert.signal_date < (date.today() - timedelta(days=2)):
                _close_alert(alert, "EXPIRED", current_price)

        except Exception as e:
            logger.warning("Error monitoring alert %d: %s", alert.id, e)


def _close_alert(alert, status, exit_price):
    """Close an alert and create a TradeResult with diagnosis."""
    from .models import TradeAlert, TradeResult

    alert.status = status
    alert.lifecycle_state = (
        "SL_HIT"
        if status == "SL_HIT"
        else ("TARGET_HIT" if status in ("TARGET1_HIT", "TARGET2_HIT") else status)
    )
    alert.save(update_fields=["status", "lifecycle_state"])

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
            hit_level=status.replace("_HIT", "")
            .replace("TARGET2", "T2")
            .replace("TARGET1", "T1"),
            hold_duration=hold,
            failed_signals=failed_signals,
            missed_points=missed_points,
            diagnosis_text=diagnosis_text,
        ),
    )
    try:
        from marketdata.execution_engine import (
            compute_execution_quality,
            persist_lifecycle,
        )

        compute_execution_quality(alert, exit_price, outcome)
        persist_lifecycle(
            alert,
            alert.lifecycle_state,
            f"Trade closed: {status}",
            {"exit_price": exit_price, "outcome": outcome},
            force=True,
        )
    except Exception:
        pass

    # Send Telegram notification for actionable outcomes
    try:
        from accounts.telegram_service import notify_sl_hit, notify_target_hit

        if status == "SL_HIT":
            notify_sl_hit(alert, exit_price)
        elif status == "TARGET2_HIT":
            notify_target_hit(alert, "TARGET2", exit_price)
    except Exception:
        pass


def diagnose_failure(alert):
    """
    When a trade hits SL, analyse why it failed.
    Returns (failed_signals, missed_points, diagnosis_text).
    """
    from .models import MarketRecord, SignalFailureDiagnosis

    failed = []
    missed = []
    lines = []

    try:
        rec = MarketRecord.objects.filter(
            index=alert.index, interval="1d", date=alert.signal_date
        ).first()
        if not rec:
            ctx = alert.trigger_context or {}
            failed = [k for k, ok in (ctx.get("checks") or {}).items() if not ok]
            missed = [k.replace("_", " ") for k in failed]
            blockers = ctx.get("blockers") or []
            failed.extend(str(b).replace(" ", "_") for b in blockers)
            text = "No daily record available; diagnosis based on live trigger context."
            if failed:
                text += " Missed confirmations: " + ", ".join(missed or failed) + "."
            try:
                SignalFailureDiagnosis.objects.update_or_create(
                    alert=alert,
                    defaults={
                        "primary_reason": failed[0] if failed else "no_follow_through",
                        "reasons": list(dict.fromkeys(failed)),
                        "missed_confirmations": list(dict.fromkeys(missed)),
                        "market_context": ctx,
                        "explanation": text,
                    },
                )
            except Exception:
                pass
            return list(dict.fromkeys(failed)), list(dict.fromkeys(missed)), text

        spot = float(rec.close)
        vix = float(rec.vix) if rec.vix else None
        fii = float(rec.fii_net)
        dii = float(rec.dii_net)
        pcr = float(rec.pcr)

        # VIX analysis
        if vix and vix < 12:
            failed.append("vix_too_low")
            missed.append(f"VIX was {vix:.1f} — very low, premiums thin, IV crush risk")
            lines.append(
                f"VIX {vix:.1f} below 12 — option buying in low-vol is high risk."
            )

        if vix and vix > 26:
            failed.append("vix_too_high")
            missed.append(f"VIX was {vix:.1f} — too elevated, overpaid for premium")
            lines.append(
                f"VIX {vix:.1f} elevated — entered expensive premium, delta insufficient."
            )

        # FII/DII analysis
        net_flow = fii + dii
        if alert.direction == "CE" and net_flow < -1000:
            failed.append("fii_contra_ce")
            missed.append(
                f"FII net sold {abs(net_flow):,.0f}Cr but CE was bought — contra signal"
            )
            lines.append(
                f"Institutions net sold ₹{abs(net_flow):,.0f}Cr — contra to CE trade."
            )

        if alert.direction == "PE" and net_flow > 1000:
            failed.append("fii_contra_pe")
            missed.append(
                f"FII net bought {net_flow:,.0f}Cr but PE was bought — contra signal"
            )
            lines.append(
                f"Institutions net bought ₹{net_flow:,.0f}Cr — contra to PE trade."
            )

        # PCR analysis
        if alert.direction == "CE" and pcr < 0.7:
            failed.append("pcr_bearish_for_ce")
            missed.append(
                f"PCR {pcr:.2f} was bearish (<0.7) — call buying against PCR signal"
            )
            lines.append(
                f"PCR {pcr:.2f} showed call writers dominant — CE was against market structure."
            )

        if alert.direction == "PE" and pcr > 1.4:
            failed.append("pcr_bullish_for_pe")
            missed.append(
                f"PCR {pcr:.2f} was extremely bullish — PE was against PCR signal"
            )
            lines.append(
                f"PCR {pcr:.2f} showed put writers dominating — PE was against market structure."
            )

        # DTE (expiry day) analysis
        from datetime import date

        today_wd = alert.signal_date.weekday()
        if today_wd == 3:  # Thursday = expiry for NIFTY
            failed.append("expiry_day_theta")
            missed.append("Trade entered on expiry day — theta decay extreme")
            lines.append(
                "Entered on Thursday (expiry) — theta crushed premium rapidly."
            )

        # Bias mismatch
        bias = rec.calculated_decision
        if alert.direction == "CE" and bias == "Bearish":
            failed.append("trend_mismatch_ce")
            missed.append(
                f"Daily trend was Bearish but CE was bought — trend counter-trade"
            )
            lines.append("Daily trend was bearish — buying CE was against the trend.")

        if alert.direction == "PE" and bias == "Bullish":
            failed.append("trend_mismatch_pe")
            missed.append(
                f"Daily trend was Bullish but PE was bought — trend counter-trade"
            )
            lines.append("Daily trend was bullish — buying PE was against the trend.")

        if not lines:
            lines.append(
                "Signal conditions appeared valid — market moved against position. Review 30m intraday data for entry timing."
            )

        ctx = alert.trigger_context or {}
        checks = ctx.get("checks") or {}
        for key, ok in checks.items():
            if not ok:
                failed.append(key)
                missed.append(key.replace("_", " "))

        blockers = ctx.get("blockers") or []
        for blocker in blockers:
            failed.append(str(blocker).replace(" ", "_"))
            lines.append(f"Blocked condition appeared during/after trigger: {blocker}.")

        sm = ctx.get("smart_money") or {}
        if sm.get("direction") in ("TRAP", "EXITING_POSITIONS"):
            failed.append("smart_money_reversal")
            missed.append(f"Smart money state was {sm.get('direction')}")
            lines.append(f"Smart money shifted to {sm.get('direction')} near entry.")

        news = ctx.get("news") or {}
        if news.get("is_news_driven"):
            failed.append("news_driven_reversal")
            missed.append(news.get("headline") or "News-driven volatility")
            lines.append(
                "Market became news-driven; technical confirmation lost reliability."
            )

    except Exception as e:
        logger.warning("Diagnosis failed: %s", e)
        return [], [], f"Diagnosis error: {e}"

    diagnosis_text = " | ".join(dict.fromkeys(lines))
    primary = failed[0] if failed else "no_follow_through"
    try:
        SignalFailureDiagnosis.objects.update_or_create(
            alert=alert,
            defaults={
                "primary_reason": primary,
                "reasons": list(dict.fromkeys(failed)),
                "missed_confirmations": list(dict.fromkeys(missed)),
                "market_context": alert.trigger_context or {},
                "explanation": diagnosis_text,
            },
        )
    except Exception:
        pass
    return list(dict.fromkeys(failed)), list(dict.fromkeys(missed)), diagnosis_text
