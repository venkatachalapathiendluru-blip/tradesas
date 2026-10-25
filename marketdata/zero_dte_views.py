"""
marketdata/zero_dte_views.py — 0DTE War Room

Specialized view for expiry-day option trading. Provides:
- Which index expires today (NIFTY/SENSEX by weekday)
- Live ATM premium with time-to-expiry
- Theta decay calculator (premium at each hour)
- 0DTE-specific rules (tighter SL, no trades after 2:15 PM, scalp only)
- Live conditions specifically calibrated for 0DTE

Uses the existing signal infrastructure — no new Celery tasks needed.
"""
from __future__ import annotations

import datetime
import logging
import math

import pytz

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)
_IST = pytz.timezone("Asia/Kolkata")

# Expiry schedule post-SEBI Oct 2024
_EXPIRY_WEEKDAY = {
    "NIFTY": 1,      # Tuesday
    "SENSEX": 3,     # Thursday
    "BANKNIFTY": 1,  # Monthly last Tuesday (weekly discontinued)
}


def _today_expiring_indices() -> list[str]:
    """Return list of indices that expire today."""
    now = datetime.datetime.now(_IST)
    wd = now.weekday()
    expiring = []
    for idx, wd_exp in _EXPIRY_WEEKDAY.items():
        if idx == "BANKNIFTY":
            # Monthly: skip for daily check — too complex without full calendar
            continue
        if wd == wd_exp:
            expiring.append(idx)
    return expiring


def _minutes_to_expiry() -> int:
    """Minutes from now until 3:30 PM IST market close."""
    now = datetime.datetime.now(_IST)
    close = now.replace(hour=15, minute=30, second=0, microsecond=0)
    delta = (close - now).total_seconds() / 60
    return max(0, int(delta))


def _theta_decay_schedule(premium: float, minutes_left: int) -> list[dict]:
    """
    Approximate option premium decay using square-root-of-time scaling.
    Returns a list of (time_label, estimated_premium) checkpoints.
    """
    checkpoints = []
    schedule_minutes = [
        ("9:15 AM", 375),
        ("10:00 AM", 330),
        ("11:00 AM", 270),
        ("12:00 PM", 210),
        ("1:00 PM", 150),
        ("2:00 PM", 90),
        ("2:30 PM", 60),
        ("3:00 PM", 30),
        ("3:15 PM", 15),
        ("3:30 PM", 0),
    ]
    for label, mins in schedule_minutes:
        if mins <= minutes_left or minutes_left == 0:
            # Decay proportional to sqrt(mins_left / 375) — theta asymptote
            frac = math.sqrt(max(mins, 0.5) / 375)
            est = max(1, round(premium * frac, 1))
            checkpoints.append({
                "label": label,
                "minutes": mins,
                "premium": est,
                "is_current": abs(mins - minutes_left) < 35,
            })
    return checkpoints


def _dte_conditions(
    index: str, spot: float, vix: float, pcr: float,
    max_pain: float = 0, step: int = 50,
) -> list[dict]:
    """0DTE-specific entry conditions (stricter than swing)."""
    mins = _minutes_to_expiry()

    # Max pain pinning: on expiry day spot gravitates to max pain and chops
    # there — a buyer needs spot at least one strike step away for a move.
    if max_pain and spot:
        _mp_dist = abs(spot - max_pain)
        _mp_met = _mp_dist >= step
        _mp_val = f"{_mp_dist:.0f}pts from {max_pain:.0f}"
    else:
        _mp_met, _mp_val = True, "no data"

    # Scheduled event risk from the seeded events calendar (RBI/Fed/CPI…).
    _ev_met, _ev_val = True, "clear"
    try:
        from accounts.market_events import get_today_event_risk

        _risk = get_today_event_risk()
        if _risk.get("has_event"):
            _ev_val = _risk.get("label") or _risk.get("title") or "event today"
            _ev_met = _risk.get("severity") != "HIGH"
    except Exception:
        _ev_val = "check failed"

    conditions = [
        {
            "label": "VIX < 20",
            "met": vix < 20,
            "value": f"{vix:.1f}",
            "detail": "Higher VIX means IV crush risk — avoid if VIX > 20 on expiry",
        },
        {
            "label": "Trade window open",
            "met": 60 < mins < 330,
            "value": f"{mins}min left",
            "detail": "Only trade between 9:20 AM and 2:15 PM — theta accelerates after 2:15",
        },
        {
            "label": "PCR not extreme",
            "met": 0.6 <= pcr <= 1.6,
            "value": f"{pcr:.2f}",
            "detail": "Extreme PCR on 0DTE = market maker trap risk. Safe zone: 0.6-1.6",
        },
        {
            "label": "Spot away from max pain",
            "met": _mp_met,
            "value": _mp_val,
            "detail": f"Max Pain is a gravity level — need ≥ {step}pts distance for a directional move",
        },
        {
            "label": "No high-impact event",
            "met": _ev_met,
            "value": _ev_val,
            "detail": "HIGH-severity scheduled events (RBI, Fed, CPI) whipsaw 0DTE premiums",
        },
    ]
    return conditions


@login_required
@require_GET
def zero_dte_page(request):
    """0DTE War Room — expiry day trading dashboard."""
    now = datetime.datetime.now(_IST)
    expiring = _today_expiring_indices()
    index = request.GET.get("index", expiring[0] if expiring else "NIFTY").upper()

    minutes_left = _minutes_to_expiry()
    is_market_open = (
        now.weekday() < 5 and
        ((now.hour == 9 and now.minute >= 15) or (10 <= now.hour <= 14) or
         (now.hour == 15 and now.minute <= 30))
    )
    trade_window_open = is_market_open and minutes_left > 60  # no trades after 2:15 PM

    # Pull live data from caches
    spot = 0.0
    vix = 17.0
    _live_vix = False
    pcr = 1.0
    atm_premium = 0.0
    atm_strike = 0
    max_pain = 0.0

    try:
        from optionchain import data_cache
        oc = data_cache.get(index) or {}
        # cache key is "spot" ("underlying" never existed — spot was always 0
        # here, which silently killed the trade-plan card and ATM math)
        spot = float(oc.get("spot", 0) or oc.get("underlying", 0) or 0)
        pcr = float(oc.get("pcr", 1.0) or 1.0)
        max_pain = float(oc.get("max_pain", 0) or 0)
        if oc.get("vix"):          # current reading only (0.0 = stale/unavailable)
            vix = float(oc["vix"])
            _live_vix = True
    except Exception:
        pass

    # Daily DB value only when there is no current reading — it used to
    # overwrite the live VIX every time, showing a past value as current.
    if not _live_vix:
        try:
            from marketdata.models_indicators import VIXIndicator
            row = VIXIndicator.objects.order_by("-date").first()
            vix = float(row.vix_value) if row else 17.0
        except Exception:
            pass

    try:
        from marketdata.models import get_index_config
        cfg = get_index_config(index)
        step = cfg["strike_step"]
        lot_size = cfg["lot_size"]
        if spot > 0:
            atm_strike = round(spot / step) * step
            # Estimate ATM premium via BS
            T = max(minutes_left / (375 * 365), 1e-6)
            sigma = vix / 100
            atm_premium = (atm_strike * sigma * math.sqrt(T)) / 2.5
            atm_premium = round(max(atm_premium, 1), 1)
    except Exception:
        step = 50
        lot_size = 65

    decay_schedule = _theta_decay_schedule(atm_premium, minutes_left)
    conditions = _dte_conditions(index, spot, vix, pcr, max_pain=max_pain, step=step)
    conditions_met = sum(1 for c in conditions if c["met"])

    # 0DTE specific risk params (tighter than swing)
    sl_pct = 15       # 15% SL (vs 25% for swing)
    t1_pct = 20       # T1 at +20%
    t2_pct = 40       # T2 at +40%

    trade_plan = None
    if atm_premium > 0 and spot > 0:
        sl = round(atm_premium * (1 - sl_pct / 100), 1)
        t1 = round(atm_premium * (1 + t1_pct / 100), 1)
        t2 = round(atm_premium * (1 + t2_pct / 100), 1)
        trade_plan = {
            "atm_strike": atm_strike,
            "atm_premium": atm_premium,
            "sl": sl,
            "sl_pct": sl_pct,
            "t1": t1,
            "t1_pct": t1_pct,
            "t2": t2,
            "t2_pct": t2_pct,
            "lot_size": lot_size,
            "capital_per_lot": round(atm_premium * lot_size),
            "max_loss_per_lot": round((atm_premium - sl) * lot_size),
            "t1_profit_per_lot": round((t1 - atm_premium) * lot_size),
            "rr": round((t1 - atm_premium) / max(atm_premium - sl, 0.1), 1),
            "exit_rule": "Exit ALL by 2:15 PM — theta accelerates after 2:15",
        }

    # 0DTE rules for display
    rules = [
        {"icon": "⏱", "rule": "Entry window", "desc": "Trade ONLY between 9:20 AM – 2:15 PM"},
        {"icon": "✂️", "rule": "Tight SL", "desc": "15% stop loss — exit immediately if hit"},
        {"icon": "📦", "rule": "Half position", "desc": "Use 50% of your normal lot size on 0DTE"},
        {"icon": "🎯", "rule": "Book at T1", "desc": "Book 100% at T1 on 0DTE — no overnight holds"},
        {"icon": "🚫", "rule": "No re-entry", "desc": "Max 2 trades per day on expiry — stop after 2 losses"},
        {"icon": "⚡", "rule": "Momentum only", "desc": "Enter ONLY if spot breaks ATH/ATL of last 15-min candle"},
    ]

    # Recent 0DTE signal history
    from accounts.models import TradeSignal
    from django.utils import timezone
    recent_0dte = (
        TradeSignal.objects
        .filter(index=index, direction__in=["CE", "PE"])
        .order_by("-generated_at")[:5]
    )

    return render(request, "marketdata/zero_dte.html", {
        "index": index,
        "expiring_today": expiring,
        "is_expiry_day": index in expiring,
        "now_ist": now.strftime("%H:%M IST"),
        "minutes_left": minutes_left,
        "is_market_open": is_market_open,
        "trade_window_open": trade_window_open,
        "spot": spot,
        "vix": vix,
        "pcr": pcr,
        "atm_strike": atm_strike,
        "atm_premium": atm_premium,
        "decay_schedule": decay_schedule,
        "conditions": conditions,
        "conditions_met": conditions_met,
        "conditions_total": len(conditions),
        "trade_plan": trade_plan,
        "rules": rules,
        "recent_signals": recent_0dte,
        "active_nav": "zero_dte",
    })


@login_required
@require_GET
def zero_dte_api(request):
    """JSON endpoint for 0DTE status — used by auto-refresh."""
    index = request.GET.get("index", "NIFTY").upper()
    minutes_left = _minutes_to_expiry()
    expiring = _today_expiring_indices()

    spot = 0.0
    try:
        from optionchain import data_cache
        oc = data_cache.get(index) or {}
        spot = float(oc.get("spot", 0) or oc.get("underlying", 0) or 0)
    except Exception:
        pass

    try:
        from marketdata.models import get_index_config
        cfg = get_index_config(index)
        step = cfg["strike_step"]
        atm = round(spot / step) * step if spot > 0 else 0
    except Exception:
        atm = 0

    return JsonResponse({
        "index": index,
        "is_expiry_day": index in expiring,
        "expiring_today": expiring,
        "minutes_left": minutes_left,
        "trade_window_open": 60 < minutes_left < 330,
        "spot": spot,
        "atm_strike": atm,
    })
