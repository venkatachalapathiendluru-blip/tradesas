"""Views for the traps / smart money module."""

from __future__ import annotations

import json
from datetime import timedelta, date

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

INDEX_CHOICES = ["NIFTY", "BANKNIFTY", "SENSEX"]
INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


@login_required
def dashboard(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"

    from .models import TrapSignal, SmartMoneyLevel
    from .oi_flow import get_oi_flow, get_pcr_signal
    from .big_move_scanner import scan
    from .smart_money import get_levels_for_display, compute_and_save_levels
    from .signal_composer import get_trading_signal
    from .cvd_engine import get_orderflow_dashboard
    from .footprint import get_footprint
    from marketdata.services.volume_profile_engine import get_vpie_result
    from marketdata.services.market_structure_engine import get_mse_result
    from optionchain import data_cache

    # ── Live market data ─────────────────────────────────────────────────────
    cached = data_cache.get(index)
    spot = float(cached.get("spot", 0)) if cached else 0
    pcr = float(cached.get("pcr", 1.0)) if cached else 1.0
    max_pain = float(cached.get("max_pain", 0)) if cached else 0
    vix = float(cached.get("vix", 15)) if cached else 15
    try:
        from optionchain import vix as _vixmod

        vix_info = _vixmod.display_fields(_vixmod.from_payload(cached))
    except Exception:
        vix_info = {}
    atm = (
        round(spot / INDEX_STEP.get(index, 50)) * INDEX_STEP.get(index, 50)
        if spot
        else 0
    )

    # ── VPIE & MSE ───────────────────────────────────────────────────────────
    try:
        vpie = get_vpie_result(index)
    except Exception:
        vpie = {"has_data": False, "state": "ERROR"}

    try:
        mse = get_mse_result(index)
    except Exception:
        mse = {
            "structure_type": "RANGE",
            "confidence": 0,
            "error": "unavailable",
            "trade_readiness_score": 0,
            "market_structure_score": 0,
            "recent_events": [],
            "drivers": [],
            "narrative": "",
        }

    # ── Orderflow dashboard (CVD + GEX + Premium flow) ───────────────────────
    try:
        orderflow = get_orderflow_dashboard(index)
    except Exception:
        orderflow = {"has_data": False}

    # ── Footprint + signal composer ──────────────────────────────────────────
    try:
        fp = get_footprint(index, minutes=15)
    except Exception:
        fp = {"has_data": False, "vwap": 0}

    try:
        trading_signal = get_trading_signal(index)
    except Exception:
        trading_signal = {
            "signal": "WAIT",
            "score": 0,
            "max_score": 5,
            "ce_score": 0,
            "pe_score": 0,
            "ce_conditions": [],
            "pe_conditions": [],
            "confidence_label": "LOW",
        }

    # ── Active trap signals ──────────────────────────────────────────────────
    now = timezone.now()
    active_signals = TrapSignal.objects.filter(
        index=index,
        status="ACTIVE",
        created_at__gte=now - timedelta(hours=4),
    ).order_by("-confidence", "-created_at")[:10]

    TrapSignal.objects.filter(
        index=index,
        status="ACTIVE",
        expires_at__lt=now,
    ).update(status="EXPIRED")

    recent_history = (
        TrapSignal.objects.filter(
            index=index,
            created_at__gte=now - timedelta(hours=8),
        )
        .exclude(status="ACTIVE")
        .order_by("-created_at")[:8]
    )

    # ── OI flow ─────────────────────────────────────────────────────────────
    flow = get_oi_flow(index, lookback_minutes=10)
    pcr_sig = get_pcr_signal(pcr)

    # ── Smart money levels ───────────────────────────────────────────────────
    if not SmartMoneyLevel.objects.filter(
        index=index, date=date.today(), is_active=True
    ).exists():
        try:
            compute_and_save_levels(index)
        except Exception:
            pass
    sm_levels = get_levels_for_display(index)

    if spot:
        sm_levels_sorted = sorted(sm_levels, key=lambda x: abs(x["price"] - spot))[:16]
    else:
        sm_levels_sorted = sm_levels[:16]

    # ── Big move setups ──────────────────────────────────────────────────────
    big_moves = scan(index)

    # ── OI flow chart data ───────────────────────────────────────────────────
    near_atm = flow.get("near_atm", [])
    chart_labels = [str(s) for s, _ in near_atm]
    chart_ce_delta = [v["ce_delta"] for _, v in near_atm]
    chart_pe_delta = [v["pe_delta"] for _, v in near_atm]
    chart_ce_oi = [v["ce_oi"] for _, v in near_atm]
    chart_pe_oi = [v["pe_oi"] for _, v in near_atm]

    # ── Signal counts for stats ──────────────────────────────────────────────
    today_signals = TrapSignal.objects.filter(index=index, created_at__date=now.date())
    stats = {
        "total_today": today_signals.count(),
        "active_now": active_signals.count(),
        "buy_ce": today_signals.filter(action="BUY_CE").count(),
        "buy_pe": today_signals.filter(action="BUY_PE").count(),
        "high_conf": today_signals.filter(confidence__gte=70).count(),
    }

    # ── VP bars as JSON for JS chart ─────────────────────────────────────────
    vp_bars_json = "[]"
    if vpie.get("has_data") and vpie.get("day", {}).get("bars"):
        vp_bars_json = json.dumps(vpie["day"]["bars"])

    ctx = {
        "active_nav": "traps",
        "index": index,
        "indices": INDEX_CHOICES,
        "spot": spot,
        "atm": atm,
        "pcr": pcr,
        "max_pain": max_pain,
        "vix": vix,
        "vix_info": vix_info,
        "vpie": vpie,
        "mse": mse,
        "orderflow": orderflow,
        "fp": fp,
        "trading_signal": trading_signal,
        "active_signals": active_signals,
        "recent_history": recent_history,
        "flow": flow,
        "pcr_signal": pcr_sig,
        "sm_levels": sm_levels,
        "sm_levels_sorted": sm_levels_sorted,
        "big_moves": big_moves,
        "stats": stats,
        "inst_signals": flow.get("institutional_signals", []),
        "oi_flow_score": flow.get("oi_flow_score", 0),
        "vp_bars_json": vp_bars_json,
        # Chart data
        "chart_labels": json.dumps(chart_labels),
        "chart_ce_delta": json.dumps(chart_ce_delta),
        "chart_pe_delta": json.dumps(chart_pe_delta),
        "chart_ce_oi": json.dumps(chart_ce_oi),
        "chart_pe_oi": json.dumps(chart_pe_oi),
    }
    return render(request, "traps/dashboard.html", ctx)


# ── JSON API endpoints ────────────────────────────────────────────────────────


@login_required
@require_GET
def api_flow(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .oi_flow import get_oi_flow

    return JsonResponse(get_oi_flow(index, lookback_minutes=10))


@login_required
@require_GET
def api_signals(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .models import TrapSignal

    now = timezone.now()
    signals = TrapSignal.objects.filter(
        index=index,
        status="ACTIVE",
        created_at__gte=now - timedelta(hours=4),
    ).order_by("-confidence")[:10]

    data = [
        {
            "id": s.id,
            "trap_type": s.trap_type,
            "trap_label": s.get_trap_type_display(),
            "action": s.action,
            "confidence": s.confidence,
            "confidence_label": s.confidence_label,
            "spot": s.spot,
            "strike": s.strike,
            "entry_lo": s.entry_lo,
            "entry_hi": s.entry_hi,
            "target1": s.target1,
            "target2": s.target2,
            "stop_loss": s.stop_loss,
            "pcr": s.pcr_at_signal,
            "vix": s.vix_at_signal,
            "trigger_reasons": s.trigger_reasons,
            "created_at": s.created_at.strftime("%H:%M"),
        }
        for s in signals
    ]
    return JsonResponse({"signals": data, "count": len(data)})


@login_required
@require_GET
def api_trading_signal(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .signal_composer import get_trading_signal

    return JsonResponse(get_trading_signal(index))


@login_required
@require_GET
def api_cvd(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .cvd_engine import get_orderflow_dashboard

    return JsonResponse(get_orderflow_dashboard(index))


@login_required
@require_GET
def api_vpie(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from marketdata.services.volume_profile_engine import get_vpie_result

    return JsonResponse(get_vpie_result(index))


@login_required
@require_GET
def api_mse(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from marketdata.services.market_structure_engine import get_mse_result

    return JsonResponse(get_mse_result(index))


@login_required
@require_GET
def api_footprint(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .footprint import get_footprint

    return JsonResponse(get_footprint(index, minutes=15))


@login_required
@require_GET
def api_run_now(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    try:
        from .oi_flow import take_snapshot
        from .detector import detect_all_traps, save_signals
        from .smart_money import compute_and_save_levels
        from .big_move_scanner import scan

        snap_count = take_snapshot(index)
        raw = detect_all_traps(index)
        save_signals(index, raw)
        compute_and_save_levels(index)
        big = scan(index)

        return JsonResponse(
            {
                "ok": True,
                "snap_count": snap_count,
                "trap_signals": len(raw),
                "big_move_setups": len(big),
                "index": index,
            }
        )
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)
