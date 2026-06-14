# trade_plans/views.py
"""
Django Views for Trade Plans UI
"""

from datetime import date, timedelta

from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse
from django.core.paginator import Paginator
from django.contrib import messages
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt

from .models import TradePlan, TradeExecution, TradePlanSettings, DailyPrediction
from .plan_generator import generate_trade_plan, get_next_weekly_expiry


def trade_plans_dashboard(request):
    """
    Main trade plans dashboard
    Shows:
    - Market mode badge
    - Latest pending plan (if any)
    - Quick stats
    - Recent history
    """
    instrument = request.GET.get("instrument", "NIFTY")
    
    # Handle plan generation request
    if request.method == "POST" and "generate_plan" in request.POST:
        force = request.POST.get("force") == "1"
        plan = generate_trade_plan(instrument=instrument, force=force)
        if plan:
            messages.success(
                request, 
                f"Generated plan: {plan.side}@{plan.strike} "
                f"(Confidence: {plan.confidence_bucket})"
            )
        else:
            messages.warning(request, "No plan generated - conditions not met")
        return redirect("trade_plans:dashboard")
    
    # Get market intelligence data
    market_mode = "UNKNOWN"
    safety_score = None
    vix_value = None
    
    try:
        from marketdata.models_indicators import OptionBuyerSafetyScore, VIXIndicator
        
        safety = OptionBuyerSafetyScore.objects.filter(
            index=instrument
        ).order_by("-timestamp").first()
        
        if safety:
            safety_score = safety.overall_score
            if safety.verdict in ["SAFE_CALL", "SAFE_PUT"]:
                market_mode = "SAFE"
            elif "UNSAFE" in safety.verdict:
                market_mode = "DANGER"
            else:
                market_mode = "WARNING"
        
        vix = VIXIndicator.objects.order_by("-date").first()
        if vix:
            vix_value = float(vix.vix_value)
    except Exception:
        pass
    
    # Get latest pending plan — today only (stale plans from prior sessions are not shown)
    today = date.today()
    latest_plan = TradePlan.objects.filter(
        instrument=instrument,
        status__in=["PENDING", "READY"],
        created_at__date=today,
    ).order_by("-created_at").first()

    # Build pre-market / option-buyer context shown when no today plan exists
    premarket_ctx = None
    try:
        import pytz, datetime as _dt
        from optionchain.data_cache import get as _dc_get
        _tz = pytz.timezone("Asia/Kolkata")
        _now = _dt.datetime.now(_tz)
        _is_mkt = (
            _now.weekday() < 5 and
            ((_now.hour == 9 and _now.minute >= 15) or
             (10 <= _now.hour <= 14) or
             (_now.hour == 15 and _now.minute <= 30))
        )
        _next = _now.date() + _dt.timedelta(days=1)
        while _next.weekday() >= 5:
            _next += _dt.timedelta(days=1)
        _next_label = _next.strftime("%A, %d %b %Y")
        _is_weekend = (_now.weekday() >= 5)

        _dc = _dc_get(instrument)
        _sig_dir = None
        _sig_conf = None
        _spot = None
        _vix_live = None
        _gift_pct = None
        if _dc:
            _sig = _dc.get("signal", {}) or {}
            _sig_dir = _sig.get("direction")
            _sig_conf = float(_sig.get("confidence", 0) or 0)
            _spot = _dc.get("spot")
            _vix_live = _dc.get("vix")

        try:
            from marketdata.views import _fetch_global_markets, _gift_nifty_live
            _gm = _fetch_global_markets()
            _lp = float(_dc.get("change_pct") or 0) if _dc else 0
            _gift_pct, _ = _gift_nifty_live(_lp, _gm)
        except Exception:
            pass

        _bias = None
        if _sig_dir in ("CE", "PE"):
            _bias = _sig_dir
        elif _gift_pct is not None:
            _bias = "CE" if _gift_pct > 0.2 else ("PE" if _gift_pct < -0.2 else None)

        premarket_ctx = {
            "is_market_open": _is_mkt,
            "is_weekend": _is_weekend,
            "next_trading_day": _next_label,
            "signal_direction": _sig_dir,
            "signal_confidence": round(_sig_conf) if _sig_conf else None,
            "spot": _spot,
            "vix": _vix_live,
            "gift_nifty_pct": round(_gift_pct, 2) if _gift_pct is not None else None,
            "buyer_bias": _bias,
        }
    except Exception:
        pass

    # Get recent plans for quick stats
    recent_plans = TradePlan.objects.filter(
        instrument=instrument,
        created_at__date__gte=today - timedelta(days=7)
    )
    
    stats = {
        "total": recent_plans.count(),
        "wins": recent_plans.filter(result="WIN").count(),
        "losses": recent_plans.filter(result="LOSS").count(),
        "pending": recent_plans.filter(status__in=["PENDING", "READY", "EXECUTED"]).count()
    }
    
    wins_losses = stats["wins"] + stats["losses"]
    stats["win_rate"] = round(stats["wins"] / wins_losses * 100, 1) if wins_losses > 0 else 0
    
    # Recent history — deduplicated: one per (side, strike), most recent first
    _seen = set()
    _deduped = []
    for _p in TradePlan.objects.filter(instrument=instrument).order_by("-created_at")[:40]:
        _key = (getattr(_p, "side", None), getattr(_p, "strike", None))
        if _key not in _seen:
            _seen.add(_key)
            _deduped.append(_p)
        if len(_deduped) >= 8:
            break
    recent_history = _deduped
    
    # Settings
    settings = TradePlanSettings.get_settings()
    
    # Next expiry
    next_expiry = get_next_weekly_expiry()
    days_to_expiry = (next_expiry - today).days
    
    context = {
        "instrument": instrument,
        "market_mode": market_mode,
        "safety_score": safety_score,
        "vix_value": vix_value,
        "latest_plan": latest_plan,
        "stats": stats,
        "recent_history": recent_history,
        "settings": settings,
        "next_expiry": next_expiry,  # Keep as date object for template filters
        "next_expiry_str": next_expiry.isoformat(),  # String version for JSON
        "days_to_expiry": days_to_expiry,
        "instruments": ["NIFTY", "SENSEX"],
        "active_nav": "trade_plans",
        "premarket_ctx": premarket_ctx,
    }

    return render(request, "trade_plans/dashboard.html", context)


def trade_plans_history(request):
    """
    Trade plans history with filtering and pagination
    """
    instrument = request.GET.get("instrument", "")
    status_filter = request.GET.get("status", "")
    result_filter = request.GET.get("result", "")
    confidence_filter = request.GET.get("confidence", "")
    plan_origin_filter = request.GET.get("plan_origin", "")
    date_from = request.GET.get("date_from", "")
    date_to = request.GET.get("date_to", "")
    page = request.GET.get("page", 1)
    
    plans = TradePlan.objects.all()
    
    if instrument:
        plans = plans.filter(instrument=instrument)
    if status_filter:
        plans = plans.filter(status=status_filter)
    if result_filter:
        plans = plans.filter(result=result_filter)
    if confidence_filter:
        plans = plans.filter(confidence_bucket=confidence_filter)
    if plan_origin_filter:
        plans = plans.filter(plan_origin=plan_origin_filter)
    if date_from:
        plans = plans.filter(predicted_at__date__gte=date_from)
    if date_to:
        plans = plans.filter(predicted_at__date__lte=date_to)
    
    plans = plans.order_by("-created_at")
    
    paginator = Paginator(plans, 20)
    page_obj = paginator.get_page(page)
    
    # Calculate aggregate stats
    total = plans.count()
    wins = plans.filter(result="WIN").count()
    losses = plans.filter(result="LOSS").count()
    
    context = {
        "page_obj": page_obj,
        "instrument": instrument,
        "status_filter": status_filter,
        "result_filter": result_filter,
        "confidence_filter": confidence_filter,
        "plan_origin_filter": plan_origin_filter,
        "date_from": date_from,
        "date_to": date_to,
        "total": total,
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / (wins + losses) * 100, 1) if (wins + losses) > 0 else 0,
        "status_choices": TradePlan._meta.get_field("status").choices,
        "result_choices": TradePlan._meta.get_field("result").choices,
        "confidence_choices": TradePlan._meta.get_field("confidence_bucket").choices,
        "instruments": ["NIFTY", "SENSEX"]
    }
    
    return render(request, "trade_plans/history.html", context)


def trade_plan_detail(request, plan_id):
    """
    Detailed view of a single trade plan
    """
    plan = get_object_or_404(TradePlan, id=plan_id)
    
    # Calculate target prices and profits
    entry = float(plan.entry_price_est) if plan.entry_price_est else 0
    lot_size = plan.lot_size
    
    # Target calculations
    target_1_price = round(entry * 1.30, 2)  # +30%
    target_1_profit = round(entry * 0.30 * lot_size, 0)
    
    target_2_price = round(entry * 1.50, 2)  # +50%
    target_2_profit = round(entry * 0.50 * lot_size, 0)
    
    target_3_price = float(plan.target_price) if plan.target_price else round(entry * (1 + float(plan.target_pct) / 100), 2)
    target_3_profit = round(entry * float(plan.target_pct) / 100 * lot_size, 0)
    
    # Stop loss calculation
    sl_loss = round(entry * float(plan.stop_loss_pct) / 100 * lot_size, 0)
    
    # Handle actions
    if request.method == "POST":
        action = request.POST.get("action")
        
        if action == "execute" and plan.status in ["PENDING", "READY"]:
            entry_price = request.POST.get("entry_price")
            if entry_price:
                from decimal import Decimal
                entry_price = Decimal(entry_price)
            else:
                entry_price = plan.entry_price_est or Decimal("100")
            
            quantity = int(request.POST.get("quantity", plan.suggested_lots))
            
            execution = TradeExecution.objects.create(
                tradeplan=plan,
                actual_entry_time=timezone.now(),
                actual_entry_price=entry_price,
                quantity=quantity
            )
            
            plan.status = "EXECUTED"
            plan.executed_at = timezone.now()
            plan.executed_price = entry_price
            plan.save()
            
            messages.success(request, f"Plan executed at {entry_price}")
            return redirect("trade_plans:detail", plan_id=plan_id)
        
        elif action == "dismiss" and plan.status in ["PENDING", "READY"]:
            reason = request.POST.get("reason", "User dismissed")
            plan.status = "CANCELLED"
            plan.result_reason = reason
            plan.save()
            
            messages.info(request, "Plan dismissed")
            return redirect("trade_plans:dashboard")
        
        elif action == "close" and plan.status == "EXECUTED":
            exit_price = request.POST.get("exit_price")
            if exit_price:
                from decimal import Decimal
                exit_price = Decimal(exit_price)
                
                execution = plan.executions.order_by("-created_at").first()
                if execution:
                    execution.exit_time = timezone.now()
                    execution.exit_price = exit_price
                    execution.closed_by_user = True
                    execution.calculate_pnl()
                    
                    plan.status = "CLOSED"
                    plan.final_pnl = execution.pnl
                    plan.final_pnl_pct = execution.pnl_pct
                    
                    if float(execution.pnl_pct) >= 0:
                        plan.result = "WIN" if float(execution.pnl_pct) >= float(plan.target_pct) else "BREAKEVEN"
                    else:
                        plan.result = "LOSS"
                    
                    plan.save()
                    
                    messages.success(request, f"Trade closed with P&L: {execution.pnl_pct}%")
                    return redirect("trade_plans:detail", plan_id=plan_id)
    
    # Get executions
    executions = plan.executions.all()
    
    context = {
        "plan": plan,
        "executions": executions,
        "backtest_matches": plan.backtest_matches.get("top_matches", [])[:5],
        "backtest_stats": plan.backtest_result_stats,
        "market_context": plan.market_context,
        # Target calculations
        "target_1_price": target_1_price,
        "target_1_profit": target_1_profit,
        "target_2_price": target_2_price,
        "target_2_profit": target_2_profit,
        "target_3_price": target_3_price,
        "target_3_profit": target_3_profit,
        "sl_loss": sl_loss,
    }
    
    return render(request, "trade_plans/detail.html", context)


def trade_plans_settings_view(request):
    """
    Trade plan settings page
    """
    settings = TradePlanSettings.get_settings()
    
    if request.method == "POST":
        # Update settings
        settings.base_lot = int(request.POST.get("base_lot", 1))
        settings.max_lots = int(request.POST.get("max_lots", 5))
        settings.risk_per_trade_pct = float(request.POST.get("risk_per_trade_pct", 2.0))
        settings.account_size = float(request.POST.get("account_size", 100000))
        settings.default_sl_pct = float(request.POST.get("default_sl_pct", 25))
        settings.default_target_pct = float(request.POST.get("default_target_pct", 40))
        settings.entry_window_minutes = int(request.POST.get("entry_window_minutes", 15))
        settings.min_confidence_for_plan = int(request.POST.get("min_confidence_for_plan", 35))
        settings.min_confidence_for_auto = int(request.POST.get("min_confidence_for_auto", 70))
        settings.max_vix_threshold = float(request.POST.get("max_vix_threshold", 25))
        settings.skip_first_n_minutes = int(request.POST.get("skip_first_n_minutes", 15))
        settings.max_days_to_expiry = int(request.POST.get("max_days_to_expiry", 7))
        settings.enabled = request.POST.get("enabled") == "on"
        settings.auto_execute_enabled = request.POST.get("auto_execute_enabled") == "on"
        settings.backtest_lookback_days = int(request.POST.get("backtest_lookback_days", 730))
        settings.min_backtest_samples = int(request.POST.get("min_backtest_samples", 5))
        
        settings.save()
        messages.success(request, "Settings saved successfully")
        return redirect("trade_plans:settings")
    
    context = {
        "settings": settings
    }
    
    return render(request, "trade_plans/settings.html", context)


@csrf_exempt
def api_execute_plan(request, plan_id):
    """Quick API endpoint for plan execution"""
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)
    
    try:
        plan = TradePlan.objects.get(id=plan_id)
        
        if plan.status not in ["PENDING", "READY"]:
            return JsonResponse({"error": f"Cannot execute plan with status {plan.status}"}, status=400)
        
        entry_price = plan.entry_price_est or 100
        
        execution = TradeExecution.objects.create(
            tradeplan=plan,
            actual_entry_time=timezone.now(),
            actual_entry_price=entry_price,
            quantity=plan.suggested_lots
        )
        
        plan.status = "EXECUTED"
        plan.executed_at = timezone.now()
        plan.executed_price = entry_price
        plan.save()
        
        return JsonResponse({
            "success": True,
            "execution_id": execution.id,
            "entry_price": str(entry_price)
        })
    
    except TradePlan.DoesNotExist:
        return JsonResponse({"error": "Plan not found"}, status=404)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@csrf_exempt
def api_dismiss_plan(request, plan_id):
    """Quick API endpoint for plan dismissal"""
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)
    
    try:
        plan = TradePlan.objects.get(id=plan_id)
        
        if plan.status not in ["PENDING", "READY"]:
            return JsonResponse({"error": f"Cannot dismiss plan with status {plan.status}"}, status=400)
        
        plan.status = "CANCELLED"
        plan.result_reason = "User dismissed"
        plan.save()
        
        return JsonResponse({"success": True})
    
    except TradePlan.DoesNotExist:
        return JsonResponse({"error": "Plan not found"}, status=404)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


# ── PREDICTION TRACKER ────────────────────────────────────────────────────────

def prediction_tracker(request):
    """
    Beginner-friendly prediction tracker.
    - Before market open: record your prediction
    - After market close: mark success/fail and write lesson
    """
    import warnings; warnings.filterwarnings('ignore')
    try:
        import yfinance as yf
    except Exception:
        yf = None
    from decimal import Decimal

    # Live data for pre-filling the form
    live = {}
    try:
        if yf:
            t = yf.Ticker('^NSEI')
            h = t.history(period='2d', interval='1d')
            live['spot'] = round(float(h['Close'].iloc[-1]), 2)
        else:
            live['spot'] = 0.0
    except:
        live['spot'] = 0.0

    if request.method == 'POST':
        action = request.POST.get('action', 'create')

        if action == 'create':
            pred = DailyPrediction.objects.create(
                date=date.today(),
                index=request.POST.get('index', 'NIFTY'),
                direction=request.POST.get('direction', 'BULLISH'),
                spot_at_prediction=request.POST.get('spot', live['spot']),
                entry_level=request.POST.get('entry_level', 0),
                target_1=request.POST.get('target_1', 0),
                target_2=request.POST.get('target_2') or None,
                stop_loss=request.POST.get('stop_loss', 0),
                option_strike=request.POST.get('option_strike') or None,
                option_type=request.POST.get('option_type') or None,
                option_entry_price=request.POST.get('option_entry_price') or None,
                pcr_at_entry=request.POST.get('pcr') or None,
                vix_at_entry=request.POST.get('vix') or None,
                gift_nifty_at_entry=request.POST.get('gift_nifty') or None,
                notes=request.POST.get('notes', ''),
            )
            messages.success(request, f'Prediction saved! ID #{pred.id}. Update outcome after market closes (3:30 PM).')
            return redirect('trade_plans:prediction_tracker')

        elif action == 'update_outcome':
            pred_id = request.POST.get('pred_id')
            pred = get_object_or_404(DailyPrediction, id=pred_id)
            pred.outcome = request.POST.get('outcome', 'PENDING')
            pred.actual_close = request.POST.get('actual_close') or None
            pred.option_exit_price = request.POST.get('option_exit_price') or None
            pred.lesson_learnt = request.POST.get('lesson_learnt', '')
            if pred.option_exit_price and pred.option_entry_price:
                try:
                    pred.pnl_points = float(pred.option_exit_price) - float(pred.option_entry_price)
                except:
                    pass
            pred.save()
            messages.success(request, f'Outcome updated → {pred.outcome}')
            return redirect('trade_plans:prediction_tracker')

    # Stats
    all_preds = DailyPrediction.objects.all()
    today_preds = DailyPrediction.objects.filter(date=date.today())
    decided = all_preds.filter(outcome__in=['SUCCESS', 'FAILED', 'PARTIAL'])
    wins = all_preds.filter(outcome='SUCCESS').count()
    losses = all_preds.filter(outcome='FAILED').count()
    win_rate = round(wins / decided.count() * 100, 1) if decided.exists() else 0
    streak_count, streak_type = DailyPrediction.streak()

    recent = all_preds[:20]

    context = {
        'live_spot': live['spot'],
        'today_preds': today_preds,
        'recent': recent,
        'total': all_preds.count(),
        'wins': wins,
        'losses': losses,
        'win_rate': win_rate,
        'streak_count': streak_count,
        'streak_type': streak_type,
        'today': date.today(),
    }
    return render(request, 'trade_plans/prediction_tracker.html', context)
