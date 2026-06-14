import logging
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.utils import timezone
from django.contrib import messages

from .models import AutoTradeProfile, AutoTrade

logger = logging.getLogger(__name__)


def _get_or_create_profile(user):
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    return profile


# ── Dashboard ─────────────────────────────────────────────────────────────────

@login_required
def dashboard(request):
    profile = _get_or_create_profile(request.user)
    profile.reset_daily_pnl_if_needed()

    trades = AutoTrade.objects.filter(user=request.user).order_by("-created_at")[:50]

    open_trades   = [t for t in trades if t.status == "OPEN"]
    closed_trades = [t for t in trades if t.status == "CLOSED"]

    # Stats
    total_closed = AutoTrade.objects.filter(user=request.user, status="CLOSED")
    wins   = total_closed.filter(pnl__gt=0).count()
    losses = total_closed.filter(pnl__lte=0).count()
    total_pnl = sum(float(t.pnl) for t in total_closed)
    win_rate = round(wins / (wins + losses) * 100, 1) if (wins + losses) else 0

    return render(request, "autotrade/dashboard.html", {
        "profile":       profile,
        "open_trades":   open_trades,
        "closed_trades": closed_trades[:20],
        "stats": {
            "total":    wins + losses,
            "wins":     wins,
            "losses":   losses,
            "win_rate": win_rate,
            "total_pnl": round(total_pnl, 2),
            "daily_pnl": float(profile.daily_pnl),
            "daily_pnl_abs": abs(float(profile.daily_pnl)),
        },
        "active_nav": "autotrade",
    })


# ── Settings ──────────────────────────────────────────────────────────────────

@login_required
def settings_view(request):
    profile = _get_or_create_profile(request.user)

    if request.method == "POST":
        profile.lots_per_trade   = max(1, int(request.POST.get("lots", 1)))
        profile.max_open_trades  = max(1, min(5, int(request.POST.get("max_trades", 2))))
        profile.daily_loss_limit = max(500, float(request.POST.get("loss_limit", 3000)))
        profile.min_confidence   = request.POST.get("confidence", "HIGH")
        profile.paper_mode       = request.POST.get("paper_mode") == "1"
        indices_raw = request.POST.getlist("indices")
        profile.indices = ",".join(i.upper() for i in indices_raw if i) or "NIFTY"
        profile.save()
        messages.success(request, "Settings saved successfully.")
        return redirect("autotrade:dashboard")

    return render(request, "autotrade/settings.html", {
        "profile":    profile,
        "active_nav": "autotrade",
    })


# ── Upstox OAuth connect (per-user) ──────────────────────────────────────────

@login_required
def connect_upstox(request):
    """
    Redirect user to Upstox OAuth.
    IMPORTANT: redirect_uri MUST match exactly what is registered in Upstox developer app.
    We reuse the platform's existing callback (/marketdata/upstox/callback/) and pass
    state=autotrade_{user_id} so the callback knows to store the token per-user.
    """
    import os
    from urllib.parse import urlencode

    api_key      = os.environ.get("UPSTOX_API_KEY", "")
    redirect_uri = os.environ.get("UPSTOX_REDIRECT_URI", "")

    if not api_key:
        messages.error(request, "UPSTOX_API_KEY not set in .env — cannot connect.")
        return redirect("autotrade:settings")

    if not redirect_uri:
        messages.error(request, "UPSTOX_REDIRECT_URI not set in .env — cannot connect.")
        return redirect("autotrade:settings")

    url = "https://api.upstox.com/v2/login/authorization/dialog?" + urlencode({
        "response_type": "code",
        "client_id":     api_key,
        "redirect_uri":  redirect_uri,          # same registered URI as platform data feed
        "state":         f"autotrade_{request.user.id}",  # flag for callback to route correctly
    })
    return redirect(url)


@login_required
def upstox_callback(request):
    """
    This view is only used if someone somehow hits /autotrade/upstox/callback/ directly.
    The real callback is handled by marketdata/views.py upstox_callback() which checks
    for state=autotrade_{user_id} and stores the token in AutoTradeProfile.
    """
    messages.info(request, "Upstox callback received — check your connection status below.")
    return redirect("autotrade:settings")


@login_required
def disconnect_upstox(request):
    profile = _get_or_create_profile(request.user)
    profile.upstox_access_token = ""
    profile.enabled = False
    profile.save(update_fields=["upstox_access_token", "enabled"])
    messages.success(request, "Upstox account disconnected. AutoTrade disabled.")
    return redirect("autotrade:settings")


# ── Toggle enable/disable ─────────────────────────────────────────────────────

@login_required
@require_POST
def toggle_autotrade(request):
    profile = _get_or_create_profile(request.user)
    if not profile.is_connected and not profile.paper_mode:
        return JsonResponse({"ok": False, "error": "Connect your Upstox account first."})

    profile.enabled = not profile.enabled
    profile.save(update_fields=["enabled"])
    return JsonResponse({"ok": True, "enabled": profile.enabled})


# ── Manual exit ───────────────────────────────────────────────────────────────

@login_required
@require_POST
def manual_exit(request, trade_id):
    try:
        trade = AutoTrade.objects.get(id=trade_id, user=request.user, status="OPEN")
    except AutoTrade.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Trade not found."})

    if trade.paper_trade:
        from .tasks import _ltp_from_cache
        ltp = _ltp_from_cache(trade.index, trade.strike, trade.option_type)
        exit_price = float(ltp) if ltp else float(trade.entry_price)
    else:
        try:
            profile = trade.user.autotrade_profile
            from .services.upstox_orders import UpstoxOrderService
            svc = UpstoxOrderService(profile.upstox_access_token)
            if trade.sl_order_id:
                svc.cancel_order(trade.sl_order_id)
            svc.place_market_sell(trade.instrument_token, trade.quantity)
            exit_price = svc.get_ltp(trade.instrument_token) or float(trade.entry_price)
        except Exception as exc:
            return JsonResponse({"ok": False, "error": str(exc)})

    pnl = round((exit_price - float(trade.entry_price)) * trade.quantity, 2)
    trade.status      = "CLOSED"
    trade.exit_price  = exit_price
    trade.exit_reason = "MANUAL"
    trade.pnl         = pnl
    trade.closed_at   = timezone.now()
    trade.save()

    return JsonResponse({"ok": True, "pnl": pnl})


# ── API: list recent trades (for dashboard polling) ───────────────────────────

@login_required
def api_trades(request):
    trades = AutoTrade.objects.filter(user=request.user).order_by("-created_at")[:30]
    return JsonResponse({"trades": [
        {
            "id":          t.id,
            "index":       t.index,
            "strike":      t.strike,
            "type":        t.option_type,
            "lots":        t.lots,
            "entry":       float(t.entry_price),
            "sl":          float(t.sl_price),
            "target":      float(t.target_price),
            "exit":        float(t.exit_price) if t.exit_price else None,
            "pnl":         float(t.pnl),
            "status":      t.status,
            "exit_reason": t.exit_reason,
            "paper":       t.paper_trade,
            "created":     t.created_at.strftime("%d %b %H:%M"),
        }
        for t in trades
    ]})


# ── Portfolio page ─────────────────────────────────────────────────────────────

@login_required
def portfolio_page(request):
    from .models import StrategyDeployment
    from .analytics import get_portfolio_summary
    import pytz

    _IST = pytz.timezone('Asia/Kolkata')
    paper = request.session.get('trading_mode', 'VIRTUAL') == 'VIRTUAL'
    summary = get_portfolio_summary(request.user, paper_mode=paper)
    deployments = StrategyDeployment.objects.filter(user=request.user, paper_mode=paper)

    profile = _get_or_create_profile(request.user)
    return render(request, 'autotrade/portfolio.html', {
        'active_nav':   'portfolio',
        'summary':      summary,
        'deployments':  deployments,
        'paper_mode':   paper,
        'mode_label':   'VIRTUAL' if paper else 'LIVE',
        'profile':      profile,
    })


@login_required
def strategy_detail(request, dep_id):
    from .models import StrategyDeployment
    import pytz, datetime

    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        from django.http import Http404
        raise Http404

    _IST = pytz.timezone('Asia/Kolkata')
    today = timezone.now().astimezone(_IST).date()
    open_trades   = list(dep.open_trades())
    closed_today  = list(dep.trades.filter(status='CLOSED', closed_at__date=today))
    today_pnl     = dep.today_pnl()
    running_pnl   = dep.running_pnl()
    capital       = float(dep.capital_deployed) or 1
    gross_pct     = round((today_pnl + running_pnl) / capital * 100, 2) if capital else 0

    return render(request, 'autotrade/strategy_detail.html', {
        'active_nav':    'portfolio',
        'dep':           dep,
        'open_trades':   open_trades,
        'closed_today':  closed_today,
        'today_pnl':     round(today_pnl, 2),
        'running_pnl':   round(running_pnl, 2),
        'gross_pct':     gross_pct,
        'capital':       round(capital, 2),
    })


# ── Deploy New Strategy ────────────────────────────────────────────────────────

@login_required
def deploy_strategy(request):
    from .models import StrategyDeployment
    if request.method == 'POST':
        name          = request.POST.get('name', '').strip()
        strategy_type = request.POST.get('strategy_type', 'CE_BUY')
        index         = request.POST.get('index', 'NIFTY').upper()
        multiplier    = int(request.POST.get('multiplier', 1))
        capital       = request.POST.get('capital_per_lot', 0)
        paper         = request.POST.get('paper_mode', 'on') == 'on'

        if not name:
            messages.error(request, 'Strategy name is required.')
            return redirect('autotrade:deploy_strategy')

        dep = StrategyDeployment.objects.create(
            user=request.user,
            name=name,
            strategy_type=strategy_type,
            index=index,
            multiplier=multiplier,
            capital_per_lot=capital or 0,
            paper_mode=paper,
            state='WAITING',
        )
        messages.success(request, f'Strategy "{dep.name}" deployed successfully.')
        return redirect('autotrade:portfolio')

    return render(request, 'autotrade/deploy_strategy.html', {
        'active_nav': 'portfolio',
        'strategy_types': [
            ('CE_BUY',    'Option Buy CE (Bullish)'),
            ('PE_BUY',    'Option Buy PE (Bearish)'),
            ('STRADDLE',  'Short Straddle'),
            ('STRANGLE',  'Short Strangle'),
            ('FUTURES_L', 'Futures Long'),
            ('FUTURES_S', 'Futures Short'),
            ('CUSTOM',    'Custom'),
        ],
        'indices': ['NIFTY', 'BANKNIFTY', 'SENSEX'],
    })
