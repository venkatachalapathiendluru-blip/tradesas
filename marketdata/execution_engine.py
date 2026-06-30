"""
Phase 2 execution intelligence.

This module separates bias from executable trade state. It only promotes a
signal when live structure, premium behavior, smart money, session phase, and
risk filters agree.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.core.cache import cache
from django.utils import timezone

ENTRY_STATES = (
    "WATCHING",
    "FORMING",
    "READY",
    "TRIGGERED",
    "ACTIVE",
    "TARGET_HIT",
    "SL_HIT",
    "CANCELLED",
    "EXPIRED",
)

_SMART_MONEY_MEMORY: dict[str, dict[str, float | int]] = {}
_VIX_MEMORY: dict[str, float] = {}


@dataclass
class LiveContext:
    index: str
    spot: float
    atm: int
    vix: float
    pcr: float
    dte: int
    chain: dict
    signal: dict


def get_live_context(index: str) -> LiveContext | None:
    from optionchain.data_cache import get as get_option_cache

    data = get_option_cache(index)
    if not data:
        return None
    return LiveContext(
        index=index,
        spot=float(data.get("spot") or 0),
        atm=int(data.get("atm") or 0),
        vix=float(data.get("vix") or 0),
        pcr=float(data.get("pcr") or 1),
        dte=_dte_from_expiry(data.get("expiry") or "", index),
        chain=data.get("chain") or {},
        signal=data.get("signal") or {},
    )


def _dte_from_expiry(expiry: str, index: str) -> int:
    if expiry:
        try:
            exp = datetime.strptime(expiry, "%d-%b-%Y").date()
            return max((exp - timezone.localdate()).days, 0)
        except Exception:
            pass
    expiry_weekday = 3 if index == "SENSEX" else 1
    return (expiry_weekday - timezone.localdate().weekday()) % 7 or 7


def session_phase(now: datetime | None = None, dte: int = 7) -> dict[str, Any]:
    now = now or timezone.localtime()
    mins = now.hour * 60 + now.minute
    if dte <= 1:
        base = "EXPIRY_DANGER"
        risk = 35
    elif mins < 9 * 60 + 45:
        base = "OPENING_VOLATILITY"
        risk = 25
    elif mins < 10 * 60 + 15:
        base = "OPENING_CONFIRMATION"
        risk = 10
    elif 12 * 60 <= mins < 13 * 60 + 45:
        base = "LUNCH_CHOP"
        risk = 20
    elif mins >= 14 * 60 + 30:
        base = "POWER_HOUR"
        risk = 10
    else:
        base = "TREND_CONTINUATION"
        risk = 0
    return {"phase": base, "risk_penalty": risk}


def option_premium(ctx: LiveContext, strike: int, direction: str) -> float:
    row = ctx.chain.get(str(strike), ctx.chain.get(strike, {}))
    return float(row.get("ce" if direction == "CE" else "pe") or 0)


def _atm_row(ctx: LiveContext) -> dict:
    return ctx.chain.get(str(ctx.atm), ctx.chain.get(ctx.atm, {})) or {}


def compute_smart_money_snapshot(
    ctx: LiveContext, persist: bool = True
) -> dict[str, Any]:
    row = _atm_row(ctx)
    ce = float(row.get("ce") or 0)
    pe = float(row.get("pe") or 0)
    ce_oi = int(row.get("ce_oi") or 0)
    pe_oi = int(row.get("pe_oi") or 0)
    key = f"phase2:smart_money:last:{ctx.index}"
    prev = cache.get(key) or _SMART_MONEY_MEMORY.get(ctx.index) or {}
    if persist:
        _SMART_MONEY_MEMORY[ctx.index] = {
            "ce": ce,
            "pe": pe,
            "ce_oi": ce_oi,
            "pe_oi": pe_oi,
        }
        cache.set(
            key, {"ce": ce, "pe": pe, "ce_oi": ce_oi, "pe_oi": pe_oi}, timeout=900
        )

    ce_pchg = _pct_change(float(prev.get("ce") or ce), ce)
    pe_pchg = _pct_change(float(prev.get("pe") or pe), pe)
    ce_oichg = ce_oi - int(prev.get("ce_oi") or ce_oi)
    pe_oichg = pe_oi - int(prev.get("pe_oi") or pe_oi)

    score = 0.0
    reasons = []
    if pe_oichg > abs(ce_oichg) * 1.2 and pe_pchg <= 2:
        score += 25
        reasons.append("aggressive PE writing")
    if ce_oichg > abs(pe_oichg) * 1.2 and ce_pchg <= 2:
        score -= 25
        reasons.append("aggressive CE writing")
    if pe_pchg > 5 and ce_pchg < 1:
        score -= 30
        reasons.append("PE premium expanding while CE weakens")
    if ce_pchg > 5 and pe_pchg < 1:
        score += 30
        reasons.append("CE premium expanding while PE weakens")
    if abs(ce_pchg) > 8 and abs(pe_pchg) > 8:
        reasons.append("both ATM premiums expanding")
        direction = "TRAP"
    elif abs(score) < 12 and abs(ce_oichg + pe_oichg) > 0:
        direction = "HEDGED"
    elif score >= 20:
        direction = "BULLISH"
    elif score <= -20:
        direction = "BEARISH"
    elif ce_oichg < 0 and pe_oichg < 0:
        direction = "EXITING_POSITIONS"
    else:
        direction = "NEUTRAL"

    payload = {
        "direction": direction,
        "score": round(score, 1),
        "ce_oi_change": ce_oichg,
        "pe_oi_change": pe_oichg,
        "ce_premium_change_pct": round(ce_pchg, 1),
        "pe_premium_change_pct": round(pe_pchg, 1),
        "atm_strike": ctx.atm,
        "spot": round(ctx.spot, 2),
        "reasons": reasons,
    }
    if persist:
        try:
            from marketdata.models import SmartMoneySnapshot

            SmartMoneySnapshot.objects.create(index=ctx.index, **payload)
        except Exception:
            pass
    return payload


def _pct_change(prev: float, cur: float) -> float:
    if prev <= 0:
        return 0.0
    return (cur - prev) / prev * 100


def detect_news_impact(
    index: str, ctx: LiveContext | None = None, persist: bool = True
) -> dict[str, Any]:
    from marketdata.models import MarketNews

    since = timezone.now() - timedelta(hours=2)
    latest = (
        MarketNews.objects.filter(published_dt__gte=since)
        .order_by("-impact_score", "-published_dt")
        .first()
    )
    prev_vix = float(
        cache.get(f"phase2:vix:last:{index}")
        or _VIX_MEMORY.get(index)
        or (ctx.vix if ctx else 0)
    )
    cur_vix = float(ctx.vix if ctx else prev_vix)
    _VIX_MEMORY[index] = cur_vix
    cache.set(f"phase2:vix:last:{index}", cur_vix, timeout=3600)
    vix_jump = cur_vix - prev_vix

    impact = abs(float(latest.impact_score)) if latest else 0
    is_news_driven = bool((latest and impact >= 0.5) or vix_jump >= 2.0)
    penalty = 20 if is_news_driven else 0
    action = "Avoid new entries temporarily" if is_news_driven else "No news override"
    payload = {
        "headline": latest.title if latest else "",
        "source": latest.source if latest else "",
        "sentiment": latest.sentiment.upper() if latest else "NEUTRAL",
        "impact_score": round(float(latest.impact_score), 2) if latest else 0,
        "is_news_driven": is_news_driven,
        "confidence_penalty": penalty,
        "action": action,
        "vix_jump": round(vix_jump, 1),
    }
    if persist and is_news_driven:
        try:
            from marketdata.models import NewsMarketImpact, VolatilityEvent

            NewsMarketImpact.objects.create(
                index=index,
                **{
                    k: payload[k]
                    for k in (
                        "headline",
                        "source",
                        "sentiment",
                        "impact_score",
                        "is_news_driven",
                        "confidence_penalty",
                        "action",
                    )
                },
            )
            if vix_jump >= 2:
                VolatilityEvent.objects.create(
                    index=index,
                    event_type="VIX_SPIKE",
                    vix=cur_vix,
                    previous_vix=prev_vix,
                    severity="HIGH",
                    action=action,
                    payload={"vix_jump": vix_jump},
                )
        except Exception:
            pass
    return payload


def multi_timeframe_confirmation(index: str, direction: str) -> dict[str, Any]:
    from marketdata.models import MarketRecord

    score = 50
    frames = {}
    for interval, weight in (("1m", 20), ("5m", 35), ("15m", 45)):
        rec = (
            MarketRecord.objects.filter(index=index, interval=interval)
            .order_by("-date", "-hour")
            .first()
        )
        trend = "NEUTRAL"
        if rec:
            delta = float(rec.close) - float(rec.open)
            trend = "BULLISH" if delta > 0 else ("BEARISH" if delta < 0 else "NEUTRAL")
            expected = "BULLISH" if direction == "CE" else "BEARISH"
            if trend == expected:
                score += weight * 0.5
            elif trend != "NEUTRAL":
                score -= weight * 0.6
        frames[interval] = trend
    return {"score": max(0, min(100, round(score, 1))), "frames": frames}


def safety_filters(
    ctx: LiveContext, direction: str, smart_money: dict, news: dict
) -> list[str]:
    phase = session_phase(dte=ctx.dte)
    reasons = []
    sideways = float((ctx.signal.get("scenario") or {}).get("sideways_prob") or 0)
    if sideways > 60:
        reasons.append("sideways compression")
    if phase["phase"] == "LUNCH_CHOP":
        reasons.append("lunch chop")
    if phase["phase"] == "OPENING_VOLATILITY":
        reasons.append("fake opening move risk")
    if phase["phase"] == "EXPIRY_DANGER":
        reasons.append("expiry theta trap")
    if news.get("is_news_driven"):
        reasons.append("news-driven volatility")
    sm_dir = smart_money.get("direction")
    if direction == "CE" and sm_dir in ("BEARISH", "TRAP", "EXITING_POSITIONS"):
        reasons.append(f"smart money {sm_dir.lower()}")
    if direction == "PE" and sm_dir in ("BULLISH", "TRAP", "EXITING_POSITIONS"):
        reasons.append(f"smart money {sm_dir.lower()}")
    return reasons


def build_entry_plan(
    ctx: LiveContext, direction: str, confidence: int
) -> dict[str, Any]:
    step = {"NIFTY": 50, "SENSEX": 100}.get(ctx.index, 50)
    strike = ctx.atm + step if direction == "CE" else ctx.atm - step
    premium = option_premium(ctx, strike, direction) or option_premium(
        ctx, ctx.atm, direction
    )
    if not premium:
        premium = float(ctx.signal.get("premium") or 0)

    trigger_level = ctx.atm + step if direction == "CE" else ctx.atm - step
    vol_mult = 1.0 + max(0, ctx.vix - 16) / 50
    entry_lo = round(premium * 0.97, 2)
    entry_hi = round(premium * 1.06, 2)
    sl = round(premium * (0.76 if ctx.dte <= 1 else 0.72), 2)
    t1 = round(premium * (1.28 * vol_mult), 2)
    t2 = round(premium * (1.58 * vol_mult), 2)
    return {
        "status": "READY" if confidence >= 65 else "FORMING",
        "strike": strike,
        "trigger_level": round(trigger_level, 2),
        "entry_lo": entry_lo,
        "entry_hi": entry_hi,
        "sl": sl,
        "t1": t1,
        "t2": t2,
        "rr": round((t2 - premium) / max(premium - sl, 1), 2),
        "trigger_rule": (
            f"Spot below {trigger_level:.0f} with 5m candle close, PE premium expansion, CE weakening"
            if direction == "PE"
            else f"Spot above {trigger_level:.0f} with 5m candle close, CE premium expansion, PE weakening"
        ),
    }


def validate_entry_trigger(alert, ctx: LiveContext) -> dict[str, Any]:
    direction = alert.direction
    trigger_level = float(alert.trigger_level or 0)
    premium = option_premium(ctx, int(alert.strike), direction)
    smart_money = compute_smart_money_snapshot(ctx)
    news = detect_news_impact(ctx.index, ctx)
    mtf = multi_timeframe_confirmation(ctx.index, direction)
    blockers = safety_filters(ctx, direction, smart_money, news)

    broke_level = (
        ctx.spot <= trigger_level if direction == "PE" else ctx.spot >= trigger_level
    )
    premium_ok = (
        smart_money.get("pe_premium_change_pct", 0) > 2 and direction == "PE"
    ) or (smart_money.get("ce_premium_change_pct", 0) > 2 and direction == "CE")
    sm_ok = smart_money["direction"] == ("BEARISH" if direction == "PE" else "BULLISH")
    candle_ok = mtf["frames"].get("5m") == (
        "BEARISH" if direction == "PE" else "BULLISH"
    )

    checks = {
        "breakout_confirmation": broke_level,
        "candle_close_confirmation": candle_ok,
        "momentum_confirmation": mtf["score"] >= 60,
        "premium_expansion_confirmation": premium_ok,
        "smart_money_confirmation": sm_ok,
    }
    ready = all(checks.values()) and not blockers
    state = "TRIGGERED" if ready else ("CANCELLED" if blockers else "READY")
    return {
        "state": state,
        "ready": ready,
        "premium": round(premium, 2),
        "checks": checks,
        "blockers": blockers,
        "smart_money": smart_money,
        "news": news,
        "mtf": mtf,
    }


def update_live_trade_metrics(alert, premium: float) -> dict[str, Any]:
    entry = float(alert.trigger_price or alert.entry_hi or 0)
    old = alert.live_metrics or {}
    mfe = max(float(old.get("max_favorable_excursion") or 0), premium - entry)
    mae = min(float(old.get("max_adverse_excursion") or 0), premium - entry)
    t2_dist = max(float(alert.target2) - entry, 1)
    progress = max(0, min(100, (premium - entry) / t2_dist * 100))
    pnl = ((premium - entry) / entry * 100) if entry else 0
    weakening = premium < float(old.get("last_premium") or premium) and progress < 40
    metrics = {
        "live_pnl_pct": round(pnl, 2),
        "max_favorable_excursion": round(mfe, 2),
        "max_adverse_excursion": round(mae, 2),
        "target_progress_pct": round(progress, 1),
        "momentum_weakening": weakening,
        "last_premium": round(premium, 2),
        "updated_at": timezone.now().isoformat(),
    }
    alert.live_metrics = metrics
    alert.save(update_fields=["live_metrics"])
    return metrics


def persist_lifecycle(
    alert, state: str, reason: str, payload: dict | None = None, force: bool = False
) -> None:
    previous = alert.lifecycle_state or alert.status
    if previous == state and not force:
        return
    if previous != state:
        alert.lifecycle_state = state
        if state in dict(alert.STATUS_CHOICES):
            alert.status = state
        alert.save(update_fields=["lifecycle_state", "status"])
    try:
        from marketdata.models import SignalLifecycleEvent

        SignalLifecycleEvent.objects.create(
            index=alert.index,
            alert=alert,
            previous_state=previous,
            state=state,
            reason=reason,
            payload=payload or {},
        )
    except Exception:
        pass


def compute_execution_quality(alert, exit_price: float, outcome: str) -> dict[str, Any]:
    entry = float(alert.trigger_price or alert.entry_hi or 0)
    metrics = alert.live_metrics or {}
    mfe = float(metrics.get("max_favorable_excursion") or 0)
    mae = abs(float(metrics.get("max_adverse_excursion") or 0))
    risk = max(entry - float(alert.initial_stop_loss or alert.stop_loss), 1)
    reward = max(float(alert.target2) - entry, 1)
    entry_quality = 85 if alert.trigger_context else 55
    exit_quality = 85 if outcome in ("WIN", "PARTIAL") else 35
    rr_quality = min(100, reward / risk * 30)
    drawdown_quality = max(0, 100 - mae / risk * 50)
    capture = (
        min(100, max(0, (exit_price - entry) / max(mfe, 1) * 100)) if mfe > 0 else 0
    )
    final = round(
        entry_quality * 0.25
        + exit_quality * 0.20
        + rr_quality * 0.20
        + drawdown_quality * 0.20
        + capture * 0.15,
        1,
    )
    payload = {
        "entry_timing_quality": round(entry_quality, 1),
        "exit_timing_quality": round(exit_quality, 1),
        "rr_quality": round(rr_quality, 1),
        "drawdown_quality": round(drawdown_quality, 1),
        "continuation_capture_pct": round(capture, 1),
        "max_favorable_excursion": round(mfe, 2),
        "max_adverse_excursion": round(mae, 2),
        "final_score": final,
        "notes": [
            (
                "confirmation-based entry"
                if alert.trigger_context
                else "entry confirmation incomplete"
            )
        ],
    }
    try:
        from marketdata.models import TradeExecutionQuality

        TradeExecutionQuality.objects.update_or_create(alert=alert, defaults=payload)
    except Exception:
        pass
    return payload
