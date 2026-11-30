import json
import secrets
import logging
import datetime
from datetime import date
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.utils import timezone

from .models import (
    Strategy,
    StrategyBacktestResult,
    WebhookConfig,
    StrategyAlgo,
    DeployedAlgo,
    AlgoTrade,
    AlgoDailyPnL,
)
PreBuiltAlgo = StrategyAlgo  # local alias for backward compat during transition

logger = logging.getLogger(__name__)

CONDITION_TEMPLATES = {
    "RSI Oversold": {
        "type": "indicator",
        "indicator": "RSI",
        "period": 14,
        "comparison": "<",
        "value": 35,
    },
    "RSI Overbought": {
        "type": "indicator",
        "indicator": "RSI",
        "period": 14,
        "comparison": ">",
        "value": 65,
    },
    "EMA Crossover (Bull)": {
        "type": "indicator",
        "indicator": "EMA",
        "period": 9,
        "comparison": "price_above",
    },
    "EMA Crossover (Bear)": {
        "type": "indicator",
        "indicator": "EMA",
        "period": 9,
        "comparison": "price_below",
    },
    "MACD Bull": {
        "type": "indicator",
        "indicator": "MACD",
        "period": 12,
        "comparison": ">",
        "value": 0,
    },
    "MACD Bear": {
        "type": "indicator",
        "indicator": "MACD",
        "period": 12,
        "comparison": "<",
        "value": 0,
    },
    "VIX Safe (<18)": {"type": "vix", "comparison": "<", "value": 18},
    "VIX High (>22)": {"type": "vix", "comparison": ">", "value": 22},
    "PCR Bullish (>1.2)": {"type": "pcr", "comparison": ">", "value": 1.2},
    "PCR Bearish (<0.8)": {"type": "pcr", "comparison": "<", "value": 0.8},
    "TradeAssist Signal (CE)": {
        "type": "signal",
        "direction": "CE",
        "min_confidence": "HIGH",
    },
    "TradeAssist Signal (PE)": {
        "type": "signal",
        "direction": "PE",
        "min_confidence": "HIGH",
    },
    "Morning Session": {"type": "time", "after": "09:30", "before": "11:30"},
    "Full Session": {"type": "time", "after": "09:30", "before": "14:30"},
    "Supertrend Bull": {
        "type": "indicator",
        "indicator": "SUPERTREND",
        "comparison": "bullish",
    },
    "Supertrend Bear": {
        "type": "indicator",
        "indicator": "SUPERTREND",
        "comparison": "bearish",
    },
}


@login_required
def strategy_list(request):
    my_strategies = Strategy.objects.filter(user=request.user).order_by("-updated_at")
    templates = Strategy.objects.filter(is_template=True, is_public=True).order_by(
        "-template_win_rate"
    )
    marketplace = Strategy.objects.filter(
        is_public=True, marketplace_price__isnull=False
    ).order_by("-marketplace_purchases")[:12]

    live_count = my_strategies.filter(status="live").count()
    paper_count = my_strategies.filter(status="paper").count()
    draft_count = my_strategies.filter(status="draft").count()

    return render(
        request,
        "strategy/list.html",
        {
            "my_strategies": my_strategies,
            "templates": templates,
            "marketplace": marketplace,
            "live_count": live_count,
            "paper_count": paper_count,
            "draft_count": draft_count,
            "active_nav": "strategy",
        },
    )


@login_required
def strategy_create(request):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        inst = request.POST.get("instrument", "NIFTY_FUT")
        tf = request.POST.get("timeframe", "5m")
        desc = request.POST.get("description", "")
        sl_v = float(request.POST.get("sl_value", 50))
        tgt_rr = float(request.POST.get("target_rr", 2.0))
        lots = int(request.POST.get("lots", 1))
        max_dl = float(request.POST.get("max_daily_loss", 3000))

        # Parse entry conditions from JSON
        try:
            conditions_json = request.POST.get("entry_conditions_json", "[]")
            entry_conditions = json.loads(conditions_json)
        except Exception:
            entry_conditions = []

        if not name:
            messages.error(request, "Strategy name is required")
            return redirect("strategy:create")

        strategy = Strategy.objects.create(
            user=request.user,
            name=name,
            description=desc,
            instrument=inst,
            timeframe=tf,
            entry_conditions=entry_conditions,
            sl_value=sl_v,
            target_rr=tgt_rr,
            lots=lots,
            max_daily_loss=max_dl,
            status="draft",
        )
        messages.success(
            request, f"Strategy '{name}' created. Start paper trading to test it."
        )
        return redirect("strategy:detail", pk=strategy.pk)

    return render(
        request,
        "strategy/create.html",
        {
            "condition_templates": CONDITION_TEMPLATES,
            "instruments": [
                "NIFTY_FUT",
                "BANKNIFTY_FUT",
                "SENSEX_FUT",
                "FINNIFTY_FUT",
                "NIFTY_OPT",
                "BANKNIFTY_OPT",
                "SENSEX_OPT",
            ],
            "active_nav": "strategy",
        },
    )


@login_required
def strategy_clone_template(request, pk):
    """Clone a public template into the user's own strategies."""
    tmpl = get_object_or_404(Strategy, pk=pk, is_template=True)
    clone = Strategy.objects.create(
        user=request.user,
        name=f"{tmpl.name} (My Copy)",
        description=tmpl.description,
        instrument=tmpl.instrument,
        timeframe=tmpl.timeframe,
        entry_conditions=tmpl.entry_conditions,
        exit_conditions=tmpl.exit_conditions,
        sl_type=tmpl.sl_type,
        sl_value=tmpl.sl_value,
        target_type=tmpl.target_type,
        target_rr=tmpl.target_rr,
        max_daily_loss=tmpl.max_daily_loss,
        status="paper",
    )
    messages.success(
        request,
        f"Strategy cloned. Now in paper trading mode — test it before going live.",
    )
    return redirect("strategy:detail", pk=clone.pk)


@login_required
def strategy_detail(request, pk):
    strategy = get_object_or_404(Strategy, pk=pk, user=request.user)
    backtest_results = strategy.backtest_results.all()[:5]

    # Evaluate conditions against live data right now
    live_eval = None
    try:
        from .condition_engine import ConditionEngine

        engine = ConditionEngine(strategy.index_name, strategy.timeframe)
        passed, reason = engine.evaluate_all(strategy.entry_conditions)
        live_eval = {"passed": passed, "reason": reason}
    except Exception as e:
        live_eval = {"passed": False, "reason": str(e)}

    import datetime

    today_minus_90 = (datetime.date.today() - datetime.timedelta(days=90)).isoformat()

    # Prepare equity curve data for latest completed backtest
    bt_equity = "[]"
    for bt in backtest_results:
        if bt.status == "DONE" and bt.equity_curve:
            bt_equity = json.dumps(bt.equity_curve)
            break

    return render(
        request,
        "strategy/detail.html",
        {
            "strategy": strategy,
            "backtest_results": backtest_results,
            "live_eval": live_eval,
            "condition_labels": _condition_labels(strategy.entry_conditions),
            "active_nav": "strategy",
            "today_minus_90": today_minus_90,
            "bt_equity": bt_equity,
        },
    )


@login_required
@require_POST
def strategy_update_status(request, pk):
    strategy = get_object_or_404(Strategy, pk=pk, user=request.user)
    new_status = request.POST.get("status")
    if new_status in ("paper", "live", "paused", "archived"):
        strategy.status = new_status
        strategy.save(update_fields=["status"])
        messages.success(request, f"Strategy status → {new_status.upper()}")
    return redirect("strategy:detail", pk=pk)


@login_required
@require_POST
def strategy_run_backtest(request, pk):
    strategy = get_object_or_404(Strategy, pk=pk, user=request.user)
    from_date = request.POST.get("from_date")
    to_date = request.POST.get("to_date") or str(timezone.now().date())

    import datetime

    try:
        fd = datetime.date.fromisoformat(from_date)
        td = datetime.date.fromisoformat(to_date)
    except Exception:
        fd = datetime.date.today() - datetime.timedelta(days=90)
        td = datetime.date.today()

    result = StrategyBacktestResult.objects.create(
        strategy=strategy,
        from_date=fd,
        to_date=td,
        status="RUNNING",
    )

    # Run synchronously for now (Celery async version can be added later)
    try:
        from .backtester import FuturesBacktester

        bt = FuturesBacktester()
        stats = bt.run(strategy, fd, td)
        result.status = "DONE"
        result.total_trades = stats.get("total_trades", 0)
        result.wins = stats.get("wins", 0)
        result.losses = stats.get("losses", 0)
        result.win_rate = stats.get("win_rate", 0)
        result.total_pnl = stats.get("total_pnl", 0)
        result.avg_pnl = stats.get("avg_pnl", 0)
        result.max_drawdown = stats.get("max_drawdown", 0)
        result.sharpe_ratio = stats.get("sharpe_ratio", 0)
        result.equity_final = stats.get("equity_final", 0)
        result.return_pct = stats.get("return_pct", 0)
        result.equity_curve = stats.get("equity_curve", [])
        result.trade_log = stats.get("trades", [])
        result.save()
        messages.success(
            request,
            f"Backtest complete: {result.win_rate}% win rate, ₹{result.total_pnl:,.0f} PnL",
        )
    except Exception as e:
        result.status = "ERROR"
        result.error_msg = str(e)
        result.save()
        messages.error(request, f"Backtest error: {e}")

    return redirect("strategy:detail", pk=pk)


@login_required
@require_POST
def strategy_deploy(request, pk):
    """Deploy a custom Strategy into the auto-execution pipeline."""
    strategy = get_object_or_404(Strategy, pk=pk, user=request.user)
    mode = request.POST.get("mode", "paper")
    if mode not in ("paper", "live"):
        mode = "paper"

    from autotrade.models import StrategyDeployment

    deployment, created = StrategyDeployment.objects.update_or_create(
        user=request.user,
        strategy=strategy,
        defaults={
            "name": strategy.name,
            "strategy_type": "CUSTOM",
            "index": strategy.index_name,
            "multiplier": strategy.lots,
            "paper_mode": mode == "paper",
            "state": "WAITING",
        },
    )
    strategy.status = mode
    strategy.save(update_fields=["status"])
    messages.success(request, f"Strategy deployed in {mode.upper()} mode.")
    return redirect("strategy:detail", pk=pk)


# ── Advanced Backtesting Terminal ─────────────────────────────────


@login_required
def backtest_terminal(request):
    """GET: render page. POST (AJAX): run backtest."""
    my_strategies = Strategy.objects.filter(user=request.user).order_by("-updated_at")

    if request.method == "POST":
        try:
            data = json.loads(request.body)
        except Exception:
            data = request.POST.dict()

        strategy_id = data.get("strategy_id") or request.POST.get("strategy_id")
        from_date = data.get("from_date") or request.POST.get("from_date")
        to_date = data.get("to_date") or request.POST.get("to_date")
        capital = float(data.get("capital", 100000))
        lots = int(data.get("lots", 0)) or None
        sl_value = float(data.get("sl_value", 0)) or None
        target_rr = float(data.get("target_rr", 0)) or None

        if not strategy_id:
            return JsonResponse({"error": "Select a strategy"}, status=400)

        strategy = get_object_or_404(Strategy, pk=int(strategy_id), user=request.user)

        try:
            fd = datetime.date.fromisoformat(from_date)
            td = datetime.date.fromisoformat(to_date)
        except Exception:
            td = datetime.date.today()
            fd = td - datetime.timedelta(days=90)

        from .advanced_backtester import StrategyBacktester

        bt = StrategyBacktester()
        stats = bt.run(strategy, fd, td, capital=capital, lots=lots or strategy.lots,
                       sl_value=sl_value, target_rr=target_rr)

        return JsonResponse(stats)

    # GET — render page
    today = date.today()
    ninety_days_ago = today - datetime.timedelta(days=180)

    # Serialise JSONFields to valid JSON strings for HTML data attributes
    for s in my_strategies:
        s.entry_conditions_json = json.dumps(s.entry_conditions)

    return render(request, "strategy/backtest_terminal.html", {
        "my_strategies": my_strategies,
        "today": today.isoformat(),
        "ninety_days_ago": ninety_days_ago.isoformat(),
        "active_nav": "backtest_terminal",
    })


# ── Webhook Views ────────────────────────────────────────────────


@login_required
def webhook_list(request):
    webhooks = WebhookConfig.objects.filter(user=request.user)
    return render(
        request,
        "strategy/webhooks.html",
        {
            "webhooks": webhooks,
            "active_nav": "strategy",
            "my_strategies": Strategy.objects.filter(
                user=request.user, status__in=["paper", "live"]
            ),
        },
    )


@login_required
@require_POST
def webhook_create(request):
    name = request.POST.get("name", "TradingView Alert")
    strategy_id = request.POST.get("strategy_id")
    strategy = None
    if strategy_id:
        try:
            strategy = Strategy.objects.get(pk=strategy_id, user=request.user)
        except Strategy.DoesNotExist:
            pass
    token = secrets.token_urlsafe(32)
    WebhookConfig.objects.create(
        user=request.user, name=name, token=token, strategy=strategy
    )
    messages.success(request, "Webhook created. Use the URL in your TradingView alert.")
    return redirect("strategy:webhooks")


@csrf_exempt
def tradingview_webhook(request, token):
    """Public endpoint — no login required. Validates token then queues trade."""
    if request.method != "POST":
        return JsonResponse({"error": "POST only"}, status=405)
    try:
        wh = WebhookConfig.objects.get(token=token, is_active=True)
    except WebhookConfig.DoesNotExist:
        return JsonResponse({"error": "Invalid or inactive webhook token"}, status=403)

    try:
        payload = json.loads(request.body)
    except Exception:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    # Log trigger
    wh.last_triggered = timezone.now()
    wh.trigger_count += 1
    wh.save(update_fields=["last_triggered", "trigger_count"])

    action = payload.get("action", "buy").upper()
    instrument = payload.get("instrument", "NIFTY_FUT")
    lots = int(payload.get("lots", 1))
    price = float(payload.get("price", 0))
    sl = float(payload.get("sl", 0))
    target = float(payload.get("target", 0))

    # Event protection (shared gate; fails closed)
    from autotrade.services.buyer_protection import event_entry_gate

    _ev_ok, _ev_reason = event_entry_gate()
    if not _ev_ok:
        return JsonResponse({"error": _ev_reason}, status=409)

    # The webhook only ever opened FUTURES paper positions; futures trading
    # was removed (20 Oct 2026). Accept and log, but place nothing.
    return JsonResponse(
        {"status": "ignored", "action": action, "instrument": instrument,
         "reason": "futures trading removed — this platform executes option-buyer signals only"},
        status=410,
    )


# ── Portfolio Views ───────────────────────────────────────────────


@login_required
def portfolio_dashboard(request):
    from portfolio.models import Portfolio, DailyPnL
    from autotrade.models import AutoTrade, FuturesPosition

    portfolio, _ = Portfolio.objects.get_or_create(user=request.user)

    # Refresh portfolio stats
    _refresh_portfolio(request.user, portfolio)

    daily_pnl = DailyPnL.objects.filter(user=request.user).order_by("date")
    equity_curve = [
        {
            "date": str(d.date),
            "value": float(portfolio.initial_capital) + float(d.cumulative),
        }
        for d in daily_pnl
    ]

    open_options = AutoTrade.objects.filter(user=request.user, status="OPEN")
    open_futures = FuturesPosition.objects.filter(user=request.user, status="OPEN")
    recent_trades = list(
        AutoTrade.objects.filter(user=request.user).order_by("-created_at")[:20]
    )
    recent_futures = list(
        FuturesPosition.objects.filter(user=request.user).order_by("-opened_at")[:10]
    )

    return render(
        request,
        "strategy/portfolio.html",
        {
            "portfolio": portfolio,
            "equity_curve": json.dumps(equity_curve),
            "open_options": open_options,
            "open_futures": open_futures,
            "recent_trades": recent_trades,
            "recent_futures": recent_futures,
            "active_nav": "portfolio",
        },
    )


@login_required
@require_POST
def kill_switch(request):
    from autotrade.rms import run_emergency_stop

    try:
        result = run_emergency_stop(request.user)
    except Exception as exc:  # noqa: BLE001 - the operator must see a failure, never a 500
        from autotrade.services.safety_alerts import safety_alert

        safety_alert(f"kill_crash:{request.user.pk}",
                     f"Kill switch for user {request.user.pk} FAILED to run: {str(exc)[:200]}", user=request.user)
        messages.error(request, "KILL SWITCH FAILED to run — new entries may NOT be disabled. Set the kill "
                                "switch in AutoTrade settings and check your broker positions now. "
                                f"Error: {str(exc)[:200]}")
        return redirect("strategy:portfolio")
    if not result["entries_disabled"]:
        messages.error(request, "KILL SWITCH WARNING — the entry block could not be confirmed in the database "
                                "(a fallback block was attempted). Check AutoTrade settings now.")
    if result.get("in_progress"):
        messages.warning(request, "A kill-switch run was already in progress; this request only re-applied "
                                  "the entry block.")
    _msg = (
        f"KILL SWITCH ACTIVATED — new entries {'disabled' if result['entries_disabled'] else 'NOT CONFIRMED disabled'}. "
        f"Paper trades closed: {result['options_closed']}. "
        f"Broker BUY orders cancelled: {result['broker_orders_cancelled']}/{result['broker_orders_attempted']}"
        f"{'' if result['broker_cancel_verified'] else ' (NOT verified)'}."
    )
    if result["live_left_open"]:
        _msg += (
            f" LIVE positions NOT sold (still open under their stops): trades {result['live_left_open']} "
            "— exit them yourself if needed."
        )
    if result.get("live_unprotected"):
        _msg += (f" WITHOUT a broker-confirmed stop: trades {result['live_unprotected']} — protect or exit "
                 "them in the Upstox app now.")
    if result["errors"]:
        _msg += " Problems: " + "; ".join(result["errors"])[:300]
    messages.error(request, _msg)
    return redirect("strategy:portfolio")


def _refresh_portfolio(user, portfolio):
    """Recalculate portfolio metrics from trade history."""
    from autotrade.models import AutoTrade, FuturesPosition
    from portfolio.models import DailyPnL
    import datetime, statistics, math

    closed_opts = AutoTrade.objects.filter(user=user, status="CLOSED")
    closed_futs = FuturesPosition.objects.filter(user=user, status="CLOSED")

    all_pnl = [float(t.pnl) for t in closed_opts] + [t.total_pnl for t in closed_futs]
    total_pnl = sum(all_pnl)
    total_trades = len(all_pnl)
    wins = sum(1 for p in all_pnl if p > 0)
    win_rate = round(wins / total_trades * 100, 1) if total_trades else 0

    # Sharpe
    sharpe = 0.0
    if len(all_pnl) >= 5:
        try:
            rf_daily = 0.068 / 252
            capital = float(portfolio.initial_capital)
            returns = [p / capital for p in all_pnl]
            excess = [r - rf_daily for r in returns]
            mean_e = statistics.mean(excess)
            std_e = statistics.stdev(excess) if len(excess) > 1 else 1
            sharpe = round(mean_e / std_e * math.sqrt(252), 3) if std_e else 0
        except Exception:
            pass

    portfolio.total_pnl = total_pnl
    portfolio.total_trades = total_trades
    portfolio.win_rate = win_rate
    portfolio.sharpe_ratio = sharpe
    portfolio.current_value = float(portfolio.initial_capital) + total_pnl
    if float(portfolio.current_value) > float(portfolio.peak_capital):
        portfolio.peak_capital = portfolio.current_value
    portfolio.save()


def _condition_labels(conditions: list) -> list:
    labels = []
    for c in conditions:
        ctype = c.get("type", "")
        if ctype == "indicator":
            ind = c.get("indicator", "")
            labels.append(
                f"{ind}({c.get('period','')}) {c.get('comparison','')} {c.get('value','')}"
            )
        elif ctype == "time":
            labels.append(f"Time: {c.get('after','')}–{c.get('before','')}")
        elif ctype == "signal":
            labels.append(
                f"Platform signal: {c.get('direction','')} [{c.get('min_confidence','')}]"
            )
        elif ctype == "vix":
            labels.append(f"VIX {c.get('comparison','')} {c.get('value','')}")
        elif ctype == "pcr":
            labels.append(f"PCR {c.get('comparison','')} {c.get('value','')}")
        else:
            labels.append(str(c))
    return labels


# ── Pre-Built Algo Views ──────────────────────────────────────────────────────


def algo_list(request):
    """GET /algos/ — TradeAssist Pro-style pre-built algo cards."""
    algos = PreBuiltAlgo.objects.filter(is_active=True)
    user_deployed_ids = set()
    if request.user.is_authenticated:
        user_deployed_ids = set(
            DeployedAlgo.objects.filter(user=request.user).values_list(
                "algo_id", flat=True
            )
        )
    return render(
        request,
        "strategy/algo_list.html",
        {
            "algos": algos,
            "user_deployed_ids": user_deployed_ids,
        },
    )


def algo_detail(request, slug):
    """GET /algos/<slug>/ — full detail with P&L calendar + equity chart."""
    algo = get_object_or_404(PreBuiltAlgo, slug=slug, is_active=True)
    user_deployment = None
    if request.user.is_authenticated:
        user_deployment = DeployedAlgo.objects.filter(
            user=request.user, algo=algo
        ).first()

    monthly_data = []
    if algo.monthly_returns:
        month_names = [
            "",
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        ]
        for key in sorted(algo.monthly_returns.keys()):
            val = algo.monthly_returns[key]
            try:
                year, month = key.split("-")
                monthly_data.append(
                    {
                        "key": key,
                        "year": year,
                        "month": int(month),
                        "month_name": month_names[int(month)],
                        "return_pct": val,
                        "positive": float(val) >= 0,
                    }
                )
            except Exception:
                pass

    import json as _json

    equity_json = _json.dumps(algo.equity_curve_1y or [])
    trade_log = algo.equity_curve_1y or []  # reuse field; actual trades in seed

    return render(
        request,
        "strategy/algo_detail.html",
        {
            "algo": algo,
            "user_deployment": user_deployment,
            "monthly_data": monthly_data,
            "equity_json": equity_json,
            "trade_log": trade_log[-50:],
        },
    )


@login_required
def algo_deploy(request, slug):
    """POST /algos/<slug>/deploy/ — deploy or update a user's algo."""
    algo = get_object_or_404(PreBuiltAlgo, slug=slug, is_active=True)
    if request.method != "POST":
        return JsonResponse({"success": False, "message": "POST required"}, status=405)

    mode = request.POST.get("mode", "paper")
    if mode not in ("paper", "live"):
        mode = "paper"
    try:
        multiplier = max(1, min(int(request.POST.get("multiplier", 1)), 5))
    except (ValueError, TypeError):
        multiplier = 1

    if mode == "live":
        try:
            from autotrade.models import AutoTradeProfile

            profile = AutoTradeProfile.objects.get(user=request.user)
            if not profile.upstox_access_token:
                return JsonResponse(
                    {
                        "success": False,
                        "message": "Connect your Upstox account first in AutoTrade Settings.",
                    }
                )
        except Exception:
            return JsonResponse(
                {
                    "success": False,
                    "message": "Set up your AutoTrade profile before deploying live.",
                }
            )

    lots = algo.lot_size * multiplier
    deployed, created = DeployedAlgo.objects.update_or_create(
        user=request.user,
        algo=algo,
        defaults={
            "mode": mode,
            "multiplier": multiplier,
            "lots": lots,
            "status": "active",
        },
    )
    action = "deployed" if created else "updated"
    # Update deployed users count
    PreBuiltAlgo.objects.filter(pk=algo.pk).update(
        deployed_users_count=DeployedAlgo.objects.filter(algo=algo).count()
    )
    return JsonResponse(
        {
            "success": True,
            "message": f"Strategy {action} in {mode} mode ({multiplier}x).",
            "redirect_url": f"/algos/{slug}/",
        }
    )


@login_required
@require_POST
def algo_stop(request, slug):
    """POST /algos/<slug>/stop/ — pause or stop a deployed algo."""
    algo = get_object_or_404(PreBuiltAlgo, slug=slug)
    action = request.POST.get("action", "pause")
    if action == "pause":
        new_status = "paused"
    elif action == "resume":
        new_status = "active"
    else:
        new_status = "stopped"
    DeployedAlgo.objects.filter(user=request.user, algo=algo).update(status=new_status)
    return JsonResponse({"success": True, "status": new_status})


@login_required
def algo_portfolio(request):
    """GET /algos/portfolio/ — user's deployed algos, open positions, order history."""
    deployments = (
        DeployedAlgo.objects.filter(user=request.user)
        .select_related("algo")
        .order_by("-deployed_at")
    )

    open_trades = (
        AlgoTrade.objects.filter(deployed_algo__user=request.user, status="OPEN")
        .select_related("deployed_algo__algo")
        .order_by("-entry_time")
    )

    recent_trades = (
        AlgoTrade.objects.filter(deployed_algo__user=request.user, status="CLOSED")
        .select_related("deployed_algo__algo")
        .order_by("-exit_time")[:50]
    )

    total_today_pnl = sum(float(d.today_pnl) for d in deployments)
    total_overall_pnl = sum(float(d.total_pnl) for d in deployments)
    active_count = deployments.filter(status="active").count()

    return render(
        request,
        "strategy/algo_portfolio.html",
        {
            "deployments": deployments,
            "open_trades": open_trades,
            "recent_trades": recent_trades,
            "total_today_pnl": round(total_today_pnl, 2),
            "total_overall_pnl": round(total_overall_pnl, 2),
            "active_count": active_count,
        },
    )


@login_required
def algo_course(request):
    """Advanced Algo Trading Course — structured curriculum."""
    modules = [
        {
            "id": 1,
            "title": "Introduction to Algorithmic Trading",
            "icon": "bi bi-compass-fill",
            "color": "#3b82f6",
            "lessons": [
                "What is algo trading and why it matters",
                "F&O market structure for algorithmic traders",
                "Types of algo strategies: trend, mean-reversion, breakout, scalping",
                "How TradeAssist Pro bridges signals → strategies → execution",
                "Risk management fundamentals for automated trading",
            ],
            "duration": "25 min",
        },
        {
            "id": 2,
            "title": "Technical Indicators Deep Dive",
            "icon": "bi bi-bar-chart-fill",
            "color": "#8b5cf6",
            "lessons": [
                "Moving averages: SMA, EMA, WMA, HMA, TEMA, KAMA",
                "Momentum oscillators: RSI, Stochastic, MACD, CCI, MFI",
                "Volatility bands: Bollinger, Keltner, Donchian, ATR",
                "Volume analysis: OBV, VWAP, CMF, Force Index",
                "Composite indicators: SuperTrend, PSAR, Ichimoku, Vortex",
                "Market context: VIX, PCR, OI Change, Max Pain, FII/DII flows",
                "100+ indicators available in the Strategy Builder",
            ],
            "duration": "45 min",
        },
        {
            "id": 3,
            "title": "Building Your First Strategy",
            "icon": "bi bi-pencil-square",
            "color": "#22c55e",
            "lessons": [
                "Navigating the No-Code Strategy Builder",
                "Setting entry conditions: combining indicators with AND/OR logic",
                "Exit conditions: SL, Target, trailing, and indicator-based exits",
                "Instrument selection: FUT vs OPT, NIFTY vs BANKNIFTY vs SENSEX",
                "Position sizing: fixed lots, capital %, risk-based",
                "Paper trading your strategy on the Simulator",
            ],
            "duration": "35 min",
        },
        {
            "id": 4,
            "title": "Backtesting Like a Pro",
            "icon": "bi bi-flask",
            "color": "#f59e0b",
            "lessons": [
                "Setting up a backtest in the Backtest Terminal",
                "Understanding backtest metrics: win rate, avg RR, Sharpe, max drawdown",
                "OHLCV vs tick-data limitations and how to interpret results",
                "Avoiding overfitting: walk-forward analysis and out-of-sample testing",
                "Comparing multiple strategies side by side",
                "From backtest to live: the paper → live deployment pipeline",
            ],
            "duration": "40 min",
        },
        {
            "id": 5,
            "title": "Strategy Deployment & Automation",
            "icon": "bi bi-robot",
            "color": "#ef4444",
            "lessons": [
                "Algo Vault: deploying 46+ pre-built strategies",
                "Single Algo vs Combo Pack deployment modes",
                "Algo Forge: building custom strategies from scratch",
                "Active Bots dashboard: monitoring live deployments",
                "AutoTrade integration: signals → broker orders automatically",
                "Broker setup: connecting Upstox, Zerodha Kite, Dhan",
                "EOD auto-square-off, SL protection, and trailing SL",
            ],
            "duration": "30 min",
        },
        {
            "id": 6,
            "title": "Advanced Concepts",
            "icon": "bi bi-stars",
            "color": "#06b6d4",
            "lessons": [
                "Multi-leg option strategies (vertical spreads, strangles, iron condors)",
                "Copy Trading: mirror top-performing traders",
                "Fund Manager Mode: managing client capital",
                "Webhooks: TradingView & Chartink integration",
                "Market Structure: BOS, CHoCH, order blocks, sweep detection",
                "Volume Profile: VPIE, CVD, footprint analysis",
                "Building custom indicators with the Market Intel toolkit",
            ],
            "duration": "50 min",
        },
        {
            "id": 7,
            "title": "Risk Management & Psychology",
            "icon": "bi bi-shield-check",
            "color": "#ec4899",
            "lessons": [
                "Position sizing formulas: Kelly Criterion, fixed fractional",
                "Daily loss limits and drawdown controls in AutoTrade",
                "Kill Switch: emergency stop for all active bots",
                "Correlation risk when running multiple algos simultaneously",
                "The psychology of automated trading: trust the system",
                "Journaling trades and reviewing performance with the Trade Journal",
            ],
            "duration": "25 min",
        },
    ]
    return render(request, "strategy/algo_course.html", {"modules": modules, "active_nav": "course"})


@login_required
def strategy_compare(request):
    """
    GET /strategy/compare/?ids=1,2,3&days=90

    Returns JSON comparison of multiple strategies' backtest metrics side-by-side.
    Runs the StrategyBacktester for each strategy and returns a unified result
    dict with metrics for template rendering or chart display.
    """
    from django.http import JsonResponse
    from strategy.models import Strategy
    from strategy.advanced_backtester import StrategyBacktester, compute_sharpe, compute_max_dd
    import datetime

    raw_ids = request.GET.get("ids", "")
    days    = int(request.GET.get("days", 90))

    try:
        ids = [int(i.strip()) for i in raw_ids.split(",") if i.strip()]
    except ValueError:
        return JsonResponse({"ok": False, "error": "Invalid strategy IDs"}, status=400)

    if not ids:
        return JsonResponse({"ok": False, "error": "No strategy IDs provided"}, status=400)

    if len(ids) > 5:
        return JsonResponse({"ok": False, "error": "Max 5 strategies at once"}, status=400)

    strategies = Strategy.objects.filter(pk__in=ids, user=request.user)
    if not strategies.exists():
        return JsonResponse({"ok": False, "error": "No matching strategies found"}, status=404)

    to_date   = datetime.date.today()
    from_date = to_date - datetime.timedelta(days=days)
    backtester = StrategyBacktester()

    results = []
    for s in strategies:
        res = backtester.run(s, from_date, to_date)
        if "error" in res:
            results.append({
                "id": s.pk, "name": s.name, "error": res["error"],
            })
            continue

        trades   = res.get("trades", [])
        equity   = res.get("equity_curve", [])
        wins     = [t for t in trades if t.get("outcome") == "WIN"]
        losses   = [t for t in trades if t.get("outcome") == "LOSS"]
        total    = len(trades)
        win_rate = round(wins.__len__() / total * 100) if total else 0
        pnl_list = [float(t.get("pnl_pct", 0)) for t in trades]
        avg_pnl  = round(sum(pnl_list) / len(pnl_list), 2) if pnl_list else 0
        sharpe   = compute_sharpe(pnl_list)
        max_dd   = compute_max_dd(equity)[0] if equity else 0.0

        results.append({
            "id": s.pk,
            "name": s.name,
            "total_trades": total,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": win_rate,
            "avg_pnl_pct": avg_pnl,
            "sharpe": round(sharpe, 2),
            "max_drawdown": round(max_dd, 2),
            "total_pnl_pct": round(sum(pnl_list), 2),
            "equity_curve": equity[:50] if len(equity) > 50 else equity,
        })

    # Rank by Sharpe ratio
    ranked = sorted(
        [r for r in results if "error" not in r],
        key=lambda x: x["sharpe"],
        reverse=True,
    )
    for i, r in enumerate(ranked):
        r["rank"] = i + 1

    return JsonResponse({
        "ok": True,
        "from_date": str(from_date),
        "to_date": str(to_date),
        "period_days": days,
        "results": results,
        "ranked_by_sharpe": [r["id"] for r in ranked],
    })
