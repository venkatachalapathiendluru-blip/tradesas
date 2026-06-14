import logging
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.utils import timezone
from django.contrib import messages

from .models import AutoTradeProfile, AutoTrade, StrategyDeployment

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

    # Deployed algos for quick-view
    dep_qs = StrategyDeployment.objects.filter(user=request.user).select_related("algo").order_by("-deployed_at")[:4]
    deployments_ctx = []
    for dep in dep_qs:
        trades_for_dep = AutoTrade.objects.filter(user=request.user, signal_ref=str(dep.id))
        dep_pnl = sum(float(t.pnl or 0) for t in trades_for_dep.filter(status="CLOSED"))
        deployments_ctx.append({
            "id": dep.id,
            "algo_name": dep.algo.name if dep.algo else dep.name,
            "algo_slug": dep.algo.slug if dep.algo else None,
            "algo_risk": dep.algo.risk_level if dep.algo else None,
            "status": dep.state,
            "today_pnl": 0,
            "running_pnl": dep_pnl,
            "net_pct": round(dep_pnl / max(1, float(dep.algo.min_investment if dep.algo else 10000)) * 100, 1),
            "multiplier": dep.multiplier if hasattr(dep, "multiplier") else 1,
            "trade_count": trades_for_dep.count(),
        })

    running_pnl = sum(float(t.pnl or 0) for t in open_trades)
    active_deps = StrategyDeployment.objects.filter(
        user=request.user, state__in=['RUNNING', 'WAITING']
    ).count()

    return render(request, "autotrade/dashboard.html", {
        "profile":       profile,
        "open_trades":   open_trades,
        "closed_trades": closed_trades[:20],
        "deployments":   deployments_ctx,
        "stats": {
            "total":         wins + losses,
            "wins":          wins,
            "losses":        losses,
            "win_rate":      win_rate,
            "total_pnl":     round(total_pnl, 2),
            "daily_pnl":     float(profile.daily_pnl),
            "daily_pnl_abs": abs(float(profile.daily_pnl)),
            "running_pnl":   round(running_pnl, 2),
            "open_count":    len(open_trades),
            "active_deps":   active_deps,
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


# ── Pre-Built Algos ───────────────────────────────────────────────────────────

@login_required
def prebuilt_overview(request):
    from .models import PreBuiltAlgo
    featured = list(PreBuiltAlgo.objects.filter(is_active=True, is_featured=True)[:3])
    # Ensure we always have the 3 featured slots
    highest_wr  = PreBuiltAlgo.objects.filter(is_active=True, is_highest_win_rate=True).first()
    most_dep    = PreBuiltAlgo.objects.filter(is_active=True, is_most_deployed=True).first()
    most_profit = PreBuiltAlgo.objects.filter(is_active=True, is_most_profitable=True).first()

    recommended_individual = list(PreBuiltAlgo.objects.filter(
        is_active=True, is_recommended=True, algo_type='INDIVIDUAL'
    )[:3])
    recommended_bundled = list(PreBuiltAlgo.objects.filter(
        is_active=True, is_recommended=True, algo_type='BUNDLED'
    )[:3])
    recommended_algofolio = list(PreBuiltAlgo.objects.filter(
        is_active=True, is_recommended=True, algo_type='ALGOFOLIO'
    )[:3])

    individual_algos = list(PreBuiltAlgo.objects.filter(is_active=True, algo_type='INDIVIDUAL')[:6])
    bundled_algos    = list(PreBuiltAlgo.objects.filter(is_active=True, algo_type='BUNDLED')[:6])

    return render(request, 'autotrade/prebuilt_overview.html', {
        'active_nav':            'prebuilt_overview',
        'highest_wr':            highest_wr,
        'most_dep':              most_dep,
        'most_profit':           most_profit,
        'recommended_individual': recommended_individual,
        'recommended_bundled':   recommended_bundled,
        'recommended_algofolio': recommended_algofolio,
        'individual_algos':      individual_algos,
        'bundled_algos':         bundled_algos,
    })


@login_required
def prebuilt_individual(request):
    from .models import PreBuiltAlgo
    cat_filter = request.GET.get('cat', '')
    qs = PreBuiltAlgo.objects.filter(is_active=True, algo_type='INDIVIDUAL')
    if cat_filter:
        qs = qs.filter(category=cat_filter)
    categories = [
        ('', 'All'),
        ('INDEX_OPTIONS_BUY',  'Index Options Buying'),
        ('INDEX_OPTIONS_SELL', 'Index Options Selling'),
        ('STOCK_OPTIONS_BUY',  'Stock Options Buying'),
        ('STOCK_OPTIONS_SELL', 'Stock Options Selling'),
        ('INDEX_FUTURES',      'Index Futures'),
        ('STOCK_FUTURES',      'Stock Futures'),
        ('EQUITY',             'Equity Futures'),
    ]
    return render(request, 'autotrade/prebuilt_algos_list.html', {
        'active_nav':   'prebuilt_individual',
        'algo_type':    'INDIVIDUAL',
        'page_title':   'Individual Algos',
        'page_banner':  'Powerful Individual Algos',
        'page_sub':     'Optimise Your Trading with Multi-Strategy Precision',
        'algos':        list(qs),
        'categories':   categories,
        'cat_filter':   cat_filter,
    })


@login_required
def prebuilt_bundled(request):
    from .models import PreBuiltAlgo
    cat_filter = request.GET.get('cat', '')
    qs = PreBuiltAlgo.objects.filter(is_active=True, algo_type__in=['BUNDLED', 'ALGOFOLIO'])
    if cat_filter:
        qs = qs.filter(category=cat_filter)
    categories = [
        ('', 'All'),
        ('INDEX_OPTIONS_BUY',  'Index Options Buying'),
        ('INDEX_OPTIONS_SELL', 'Index Options Selling'),
        ('INDEX_FUTURES',      'Index Futures'),
        ('STOCK_FUTURES',      'Stock Futures'),
    ]
    return render(request, 'autotrade/prebuilt_algos_list.html', {
        'active_nav':   'prebuilt_bundled',
        'algo_type':    'BUNDLED',
        'page_title':   'Bundled Algos',
        'page_banner':  'Powerful Bundled Algos',
        'page_sub':     'Multi-Strategy Bundles for Diversified Returns',
        'algos':        list(qs),
        'categories':   categories,
        'cat_filter':   cat_filter,
    })


@login_required
def prebuilt_detail(request, slug):
    from .models import PreBuiltAlgo
    from django.shortcuts import get_object_or_404
    algo = get_object_or_404(PreBuiltAlgo, slug=slug, is_active=True)
    profile = _get_or_create_profile(request.user)
    components = list(algo.components.select_related('sub_algo').all())
    paper = request.session.get('trading_mode', 'VIRTUAL') == 'VIRTUAL'

    # Check if user already deployed this algo
    from .models import StrategyDeployment
    user_deployment = StrategyDeployment.objects.filter(
        user=request.user, algo=algo
    ).first()

    return render(request, 'autotrade/prebuilt_detail.html', {
        'active_nav':      'prebuilt_overview',
        'algo':            algo,
        'components':      components,
        'profile':         profile,
        'paper_mode':      paper,
        'user_deployment': user_deployment,
    })


@login_required
@require_POST
def prebuilt_deploy(request, slug):
    """AJAX deploy of a pre-built algo — returns JSON."""
    import json
    from .models import PreBuiltAlgo, StrategyDeployment
    from django.shortcuts import get_object_or_404

    algo = get_object_or_404(PreBuiltAlgo, slug=slug, is_active=True)
    data = json.loads(request.body or '{}')
    multiplier = max(1, int(data.get('multiplier', 1)))
    order_type = data.get('order_type', 'VIRTUAL')   # LIVE or VIRTUAL
    paper      = (order_type == 'VIRTUAL')

    dep = StrategyDeployment.objects.create(
        user           = request.user,
        algo           = algo,
        name           = algo.name,
        strategy_type  = 'CE_BUY',
        index          = 'NIFTY',
        multiplier     = multiplier,
        capital_per_lot= float(algo.min_investment),
        paper_mode     = paper,
        state          = 'WAITING',
    )
    return JsonResponse({
        'ok':    True,
        'dep_id': dep.id,
        'name':  dep.name,
        'mode':  'VIRTUAL' if paper else 'LIVE',
        'redirect': f'/autotrade/strategy/{dep.id}/',
    })


# ── My Algos ──────────────────────────────────────────────────────────────────

@login_required
def my_algos(request):
    from .models import StrategyDeployment
    from .analytics import compute_strategy_analytics
    import pytz, datetime

    _IST = pytz.timezone('Asia/Kolkata')
    today = timezone.now().astimezone(_IST).date()
    paper = request.session.get('trading_mode', 'VIRTUAL') == 'VIRTUAL'

    deployments = StrategyDeployment.objects.filter(
        user=request.user, paper_mode=paper
    ).select_related('algo')

    dep_list = []
    total_pnl = 0
    total_trades = 0
    running_count = 0
    for dep in deployments:
        today_pnl   = dep.today_pnl()
        running_pnl = dep.running_pnl()
        capital     = float(dep.capital_deployed) or 1
        net_pct     = round((today_pnl + running_pnl) / capital * 100, 2) if capital else 0
        trade_count = dep.trades.count()
        total_pnl  += today_pnl + running_pnl
        total_trades += trade_count
        if dep.state == 'RUNNING':
            running_count += 1
        dep_list.append({
            'id':         dep.id,
            'algo_name':  dep.algo.name if dep.algo else dep.name,
            'algo_slug':  dep.algo.slug if dep.algo else None,
            'algo_risk':  dep.algo.risk_level if dep.algo else None,
            'status':     dep.state,
            'today_pnl':  round(today_pnl, 2),
            'running_pnl': round(running_pnl, 2),
            'net_pct':    net_pct,
            'multiplier': dep.multiplier,
            'trade_count': trade_count,
            'created_at': dep.deployed_at.strftime('%d %b %Y') if dep.deployed_at else '—',
            'order_type': 'LIVE' if not dep.paper_mode else 'VIRTUAL',
        })

    return render(request, 'autotrade/my_algos.html', {
        'active_nav':    'my_algos',
        'deployments':   dep_list,
        'running_count': running_count,
        'total_pnl':     round(total_pnl, 2),
        'total_trades':  total_trades,
        'paper_mode':    paper,
    })


# ── Strategy Builder ──────────────────────────────────────────────────────────

@login_required
def strategy_builder(request):
    return render(request, 'autotrade/strategy_builder.html', {
        'active_nav': 'strategy_builder',
    })


# ── My Account ────────────────────────────────────────────────────────────────

@login_required
def my_account(request):
    profile = _get_or_create_profile(request.user)
    return render(request, 'autotrade/my_account.html', {
        'active_nav': 'my_account',
        'profile':    profile,
    })


@login_required
@require_POST
def account_update(request):
    user = request.user
    first = request.POST.get('first_name', '').strip()
    last  = request.POST.get('last_name', '').strip()
    if first:
        user.first_name = first
    if last:
        user.last_name = last
    user.save(update_fields=['first_name', 'last_name'])
    messages.success(request, 'Profile updated.')
    return redirect('autotrade:my_account')


# ── Contact Us ────────────────────────────────────────────────────────────────

@login_required
def contact_us(request):
    return render(request, 'autotrade/contact_us.html', {
        'active_nav': 'contact_us',
    })


# ── FAQ ───────────────────────────────────────────────────────────────────────

@login_required
def faq(request):
    faqs = {
        'Account Setup & Token Validation': [
            ("Why does my dashboard say 'Disconnected' in red?",
             "Your broker token has expired. Go to My Account → Broker Connection and reconnect your Upstox account. Tokens expire every 24 hours and need to be refreshed daily before market hours."),
            ("What is the 'Refresh Margin' option?",
             "This fetches your current available margin from Upstox in real-time. Click the ↻ Refresh button in the broker bar on the Portfolio page to update."),
            ("How do I view my broker login details?",
             "Go to My Account → Broker Connection section. Your connected broker and token expiry details are shown there."),
            ("Do I need to log in every day to generate a token?",
             "Yes, Upstox requires daily OAuth token refresh. You need to reconnect via My Account → Broker Connection each morning before 9:15 AM."),
            ("What is 'Regenerate Token' and when do I use it?",
             "Use the Connect Upstox button in My Account or the AutoTrade Settings page to generate a fresh OAuth token after the previous one expires."),
            ("What happens if I forget to log in?",
             "If you miss the daily token refresh, AutoTrade will not be able to place live orders. Virtual/Paper trading will continue to work normally."),
        ],
        'Deployed Algos & Strategy Status': [
            ("What do LIVE, WAITING, PAUSED and STOPPED mean?",
             "WAITING: Strategy is active but no position is open yet. LIVE/RUNNING: An open position exists. PAUSED: Strategy skips signals for today. STOPPED: Strategy is permanently deactivated."),
            ("Can I restart a stopped strategy?",
             "No — once stopped, a strategy cannot be restarted. You need to deploy a new strategy. Use the Restart Trades button (available in My Algos) for PAUSED strategies only."),
            ("Why can't I stop a strategy while it shows LIVE?",
             "You must square off all open positions before stopping a strategy. The 'Active Position Detected' modal will guide you."),
            ("What is 'Investment Multiplier'?",
             "It scales the minimum investment. A 3x multiplier means the strategy deploys 3× the minimum capital, taking proportionally larger positions."),
        ],
        'Virtual Trading (Paper Trading)': [
            ("What is Virtual Trading?",
             "Virtual trading simulates real algo trading without using real money. All signals, orders, and P&L are computed but no actual Upstox orders are placed."),
            ("How do I switch between Virtual and Live mode?",
             "Use the Trading Mode toggle in the Portfolio page header or the sidebar Trading Mode card. Switching reloads your portfolio to show the selected mode's data."),
            ("Does Virtual mode use real market prices?",
             "Yes — virtual trades use live market prices for entry/exit simulation. The P&L reflects what would have happened in real trading."),
        ],
        'Trader Controls & Risk Management': [
            ("What is the Master Square Off button?",
             "It immediately closes ALL open positions across ALL strategies. Use it only in emergencies as it cannot be undone."),
            ("What is the Daily Loss Limit?",
             "AutoTrade stops placing new orders for the day when your combined losses exceed this limit (default ₹3,000). Set it in AutoTrade Settings."),
            ("What happens at 3:28 PM?",
             "The EOD Force-Close task automatically squares off all open F&O positions. F&O positions cannot be held overnight as MIS products."),
        ],
        'Algo Strategies & Robots': [
            ("What is a Pre-Built Algo?",
             "Pre-built algos are ready-to-deploy algorithmic strategies created by TradeAssist Pro. They have backtested performance statistics and can be deployed instantly."),
            ("What is a Bundled Algo?",
             "A bundled algo combines multiple individual strategies into one deployment. Capital is split across component algos according to their weight allocation."),
            ("How is the win rate calculated?",
             "Win rate = (Winning trades / Total closed trades) × 100. A trade is a win if it exits at profit (Target hit) and a loss if it exits at SL or with negative P&L."),
        ],
        'Strategy Builder & Code': [
            ("What is Strategy Builder 1.0?",
             "Strategy Builder 1.0 is the current available builder for creating custom algo strategies. The next-generation builder with Indicator-based, Time-based, Pine Script, and AI builders is coming soon."),
            ("When will the new Strategy Builder be available?",
             "The next-generation Strategy Builder is currently under development. Stay tuned for updates via Telegram alerts."),
        ],
    }
    # Convert dict → list of category objects for template
    icons = ['🔑','🤖','📄','🛡️','⚡','🔨']
    faq_categories = []
    for idx, (cat_name, questions) in enumerate(faqs.items()):
        cat_id = cat_name.lower().replace(' ', '-').replace('&', 'and')
        faq_categories.append({
            'id':        cat_id,
            'name':      cat_name,
            'icon':      icons[idx % len(icons)],
            'questions': [{'q': q, 'a': a} for q, a in questions],
        })

    return render(request, 'autotrade/faq.html', {
        'active_nav':     'faq',
        'faq_categories': faq_categories,
    })
