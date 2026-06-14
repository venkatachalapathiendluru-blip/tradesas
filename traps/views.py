"""Views for the traps / smart money module."""
from __future__ import annotations

import json
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

INDEX_CHOICES = ["NIFTY", "BANKNIFTY", "SENSEX"]
INDEX_STEP    = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


@login_required
def dashboard(request):
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"

    from .models import TrapSignal, SmartMoneyLevel
    from .oi_flow import get_oi_flow, get_pcr_signal
    from .big_move_scanner import scan
    from .smart_money import get_levels_for_display, compute_and_save_levels
    from optionchain import data_cache

    # ── Live market data ─────────────────────────────────────────────────────
    cached = data_cache.get(index)
    spot     = float(cached.get("spot", 0)) if cached else 0
    pcr      = float(cached.get("pcr", 1.0)) if cached else 1.0
    max_pain = float(cached.get("max_pain", 0)) if cached else 0
    vix      = float(cached.get("vix", 15)) if cached else 15
    atm      = round(spot / INDEX_STEP.get(index, 50)) * INDEX_STEP.get(index, 50) if spot else 0

    # ── Active trap signals ──────────────────────────────────────────────────
    now = timezone.now()
    active_signals = TrapSignal.objects.filter(
        index=index,
        status="ACTIVE",
        created_at__gte=now - timedelta(hours=4),
    ).order_by("-confidence", "-created_at")[:10]

    # Expire stale signals
    TrapSignal.objects.filter(
        index=index, status="ACTIVE",
        expires_at__lt=now,
    ).update(status="EXPIRED")

    # Recent triggered/expired for log
    recent_history = TrapSignal.objects.filter(
        index=index,
        created_at__gte=now - timedelta(hours=8),
    ).exclude(status="ACTIVE").order_by("-created_at")[:8]

    # ── OI flow ─────────────────────────────────────────────────────────────
    flow     = get_oi_flow(index, lookback_minutes=10)
    pcr_sig  = get_pcr_signal(pcr)

    # ── Smart money levels ───────────────────────────────────────────────────
    # Compute if none exist for today
    from .models import SmartMoneyLevel
    from datetime import date
    if not SmartMoneyLevel.objects.filter(index=index, date=date.today(), is_active=True).exists():
        try:
            compute_and_save_levels(index)
        except Exception:
            pass
    sm_levels = get_levels_for_display(index)

    # Sort levels by distance from spot for the price ladder
    if spot:
        sm_levels_sorted = sorted(sm_levels, key=lambda x: abs(x["price"] - spot))[:12]
    else:
        sm_levels_sorted = sm_levels[:12]

    # ── Big move setups ──────────────────────────────────────────────────────
    big_moves = scan(index)

    # ── OI flow chart data (near ATM strikes) ───────────────────────────────
    near_atm = flow.get("near_atm", [])
    chart_labels    = [str(s) for s, _ in near_atm]
    chart_ce_delta  = [v["ce_delta"] for _, v in near_atm]
    chart_pe_delta  = [v["pe_delta"] for _, v in near_atm]
    chart_ce_oi     = [v["ce_oi"] for _, v in near_atm]
    chart_pe_oi     = [v["pe_oi"] for _, v in near_atm]

    # ── Signal counts for stats ──────────────────────────────────────────────
    today_signals = TrapSignal.objects.filter(
        index=index, created_at__date=now.date()
    )
    stats = {
        "total_today": today_signals.count(),
        "active_now":  active_signals.count(),
        "buy_ce":      today_signals.filter(action="BUY_CE").count(),
        "buy_pe":      today_signals.filter(action="BUY_PE").count(),
        "high_conf":   today_signals.filter(confidence__gte=70).count(),
    }

    # ── Institutional signals from OI flow ───────────────────────────────────
    inst_signals = flow.get("institutional_signals", [])

    ctx = {
        "active_nav":     "traps",
        "index":          index,
        "indices":        INDEX_CHOICES,
        "spot":           spot,
        "atm":            atm,
        "pcr":            pcr,
        "max_pain":       max_pain,
        "vix":            vix,
        "active_signals": active_signals,
        "recent_history": recent_history,
        "flow":           flow,
        "pcr_signal":     pcr_sig,
        "sm_levels":      sm_levels,
        "sm_levels_sorted": sm_levels_sorted,
        "big_moves":      big_moves,
        "stats":          stats,
        "inst_signals":   inst_signals,
        "oi_flow_score":  flow.get("oi_flow_score", 0),
        # Chart data
        "chart_labels":    json.dumps(chart_labels),
        "chart_ce_delta":  json.dumps(chart_ce_delta),
        "chart_pe_delta":  json.dumps(chart_pe_delta),
        "chart_ce_oi":     json.dumps(chart_ce_oi),
        "chart_pe_oi":     json.dumps(chart_pe_oi),
    }
    return render(request, "traps/dashboard.html", ctx)


@login_required
@require_GET
def api_flow(request):
    """JSON endpoint — returns live OI flow for a given index."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .oi_flow import get_oi_flow
    flow = get_oi_flow(index, lookback_minutes=10)
    return JsonResponse(flow)


@login_required
@require_GET
def api_signals(request):
    """JSON endpoint — returns active trap signals."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .models import TrapSignal
    now = timezone.now()
    signals = TrapSignal.objects.filter(
        index=index, status="ACTIVE",
        created_at__gte=now - timedelta(hours=4),
    ).order_by("-confidence")[:10]

    data = []
    for s in signals:
        data.append({
            "id":           s.id,
            "trap_type":    s.trap_type,
            "trap_label":   s.get_trap_type_display(),
            "action":       s.action,
            "confidence":   s.confidence,
            "confidence_label": s.confidence_label,
            "spot":         s.spot,
            "strike":       s.strike,
            "entry_lo":     s.entry_lo,
            "entry_hi":     s.entry_hi,
            "target1":      s.target1,
            "target2":      s.target2,
            "stop_loss":    s.stop_loss,
            "pcr":          s.pcr_at_signal,
            "vix":          s.vix_at_signal,
            "trigger_reasons": s.trigger_reasons,
            "created_at":   s.created_at.strftime("%H:%M"),
        })
    return JsonResponse({"signals": data, "count": len(data)})


@login_required
@require_GET
def api_trading_signal(request):
    """JSON endpoint — full 5-condition CE/PE buy signal for option buyers."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .signal_composer import get_trading_signal
    data = get_trading_signal(index)
    return JsonResponse(data)


@login_required
@require_GET
def api_cvd(request):
    """JSON endpoint — CVD + block trades + GEX + premium flow."""
    index = request.GET.get("index", "NIFTY").upper()
    if index not in INDEX_CHOICES:
        index = "NIFTY"
    from .cvd_engine import get_orderflow_dashboard
    data = get_orderflow_dashboard(index)
    return JsonResponse(data)


@login_required
@require_GET
def api_run_now(request):
    """Manually trigger detection (for testing / on-demand)."""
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

        return JsonResponse({
            "ok": True,
            "snap_count": snap_count,
            "trap_signals": len(raw),
            "big_move_setups": len(big),
            "index": index,
        })
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)
