"""JSON API endpoints for portfolio module."""
import json
import pytz
from django.http import JsonResponse
from django.views.decorators.http import require_POST, require_GET
from django.contrib.auth.decorators import login_required
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import AutoTrade, AutoTradeProfile, StrategyDeployment, DailyPnLSnapshot
from .analytics import (
    compute_strategy_analytics, get_portfolio_summary,
    get_pnl_calendar, compute_daily_snapshot,
)

_IST = pytz.timezone('Asia/Kolkata')


def _ist_now():
    return timezone.now().astimezone(_IST)


def _mode(request):
    """Return paper_mode bool from session (default = paper)."""
    return request.session.get('trading_mode', 'VIRTUAL') == 'VIRTUAL'


# ── Mode toggle ────────────────────────────────────────────────────────────────

@login_required
@require_POST
def set_trading_mode(request):
    data = json.loads(request.body)
    mode = data.get('mode', 'VIRTUAL')
    request.session['trading_mode'] = mode
    return JsonResponse({'mode': mode})


# ── Portfolio summary ──────────────────────────────────────────────────────────

@login_required
@require_GET
def portfolio_summary(request):
    paper = _mode(request)
    summary = get_portfolio_summary(request.user, paper_mode=paper)
    return JsonResponse(summary)


# ── Deployment list ────────────────────────────────────────────────────────────

@login_required
@require_GET
def deployment_list(request):
    paper = _mode(request)
    deps  = StrategyDeployment.objects.filter(user=request.user, paper_mode=paper)
    state_filter = request.GET.get('state', '')
    if state_filter:
        deps = deps.filter(state=state_filter.upper())

    today = _ist_now().date()
    rows = []
    for d in deps:
        today_pnl = d.today_pnl()
        running   = d.running_pnl()
        rows.append({
            'id':            d.id,
            'name':          d.name,
            'index':         d.index,
            'state':         d.state,
            'multiplier':    d.multiplier,
            'capital':       float(d.capital_deployed),
            'today_pnl':     round(today_pnl, 2),
            'running_pnl':   round(running, 2),
            'total_pnl':     float(d.total_pnl),
            'total_trades':  d.total_trades,
            'deployed_at':   d.deployed_at.astimezone(_IST).strftime('%d %b %Y %H:%M'),
            'open_count':    d.open_trades().count(),
            'paper_mode':    d.paper_mode,
        })
    return JsonResponse({'deployments': rows, 'mode': 'VIRTUAL' if paper else 'LIVE'})


# ── Deployment actions ─────────────────────────────────────────────────────────

@login_required
@require_POST
def deployment_pause(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    if dep.state == 'STOPPED':
        return JsonResponse({'error': 'Strategy is stopped'}, status=400)

    dep.state = 'PAUSED'
    dep.paused_at = timezone.now()
    # auto-resume next trading day
    from marketdata.views import _next_nse_trading_day
    import datetime
    dep.paused_until = _next_nse_trading_day(datetime.date.today())
    dep.save(update_fields=['state', 'paused_at', 'paused_until'])
    return JsonResponse({'status': 'PAUSED', 'resume_date': str(dep.paused_until)})


@login_required
@require_POST
def deployment_resume(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    dep.state = 'WAITING'
    dep.paused_at = None
    dep.paused_until = None
    dep.save(update_fields=['state', 'paused_at', 'paused_until'])
    return JsonResponse({'status': 'WAITING'})


@login_required
@require_POST
def deployment_stop(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    if dep.has_open_positions():
        open_pos = list(dep.open_trades().values(
            'id', 'index', 'strike', 'option_type', 'entry_price', 'pnl', 'quantity'
        ))
        return JsonResponse({
            'blocked': True,
            'reason': 'active_positions',
            'message': 'Strategy has open positions. Square off first.',
            'open_positions': open_pos,
        }, status=409)

    dep.state = 'STOPPED'
    dep.stopped_at = timezone.now()
    dep.save(update_fields=['state', 'stopped_at'])
    return JsonResponse({'status': 'STOPPED'})


@login_required
@require_POST
def deployment_squareoff(request, dep_id):
    """Square off all open positions for a deployment."""
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    open_trades = list(dep.open_trades())
    closed_count = 0
    errors = []

    for trade in open_trades:
        try:
            if not trade.paper_trade:
                # Attempt live Upstox square-off
                try:
                    from .services.upstox_orders import place_market_sell
                    profile = AutoTradeProfile.objects.get(user=request.user)
                    place_market_sell(profile, trade)
                except Exception as e:
                    errors.append(str(e))
            # Always close locally
            trade.status = 'CLOSED'
            trade.exit_reason = 'MANUAL'
            trade.closed_at = timezone.now()
            trade.save(update_fields=['status', 'exit_reason', 'closed_at'])
            closed_count += 1
        except Exception as e:
            errors.append(str(e))

    dep.state = 'WAITING'
    dep.save(update_fields=['state'])
    return JsonResponse({'closed': closed_count, 'errors': errors})


@login_required
@require_POST
def squareoff_all(request):
    """Master square-off: close all open positions across all deployments."""
    paper = _mode(request)
    open_trades = AutoTrade.objects.filter(
        user=request.user, paper_trade=paper, status='OPEN'
    )
    count = open_trades.count()
    open_trades.update(
        status='CLOSED',
        exit_reason='MANUAL',
        closed_at=timezone.now(),
    )
    # Reset all running deployments to WAITING
    StrategyDeployment.objects.filter(
        user=request.user, paper_mode=paper, state='RUNNING'
    ).update(state='WAITING')
    return JsonResponse({'closed': count})


@login_required
@require_POST
def pause_all(request):
    paper = _mode(request)
    from marketdata.views import _next_nse_trading_day
    import datetime
    resume = _next_nse_trading_day(datetime.date.today())
    count = StrategyDeployment.objects.filter(
        user=request.user, paper_mode=paper, state__in=['WAITING', 'RUNNING']
    ).update(state='PAUSED', paused_at=timezone.now(), paused_until=resume)
    return JsonResponse({'paused': count})


@login_required
@require_POST
def stop_all(request):
    paper = _mode(request)
    # Block if any open positions exist
    open_count = AutoTrade.objects.filter(
        user=request.user, paper_trade=paper, status='OPEN'
    ).count()
    if open_count:
        return JsonResponse({
            'blocked': True,
            'message': f'{open_count} open positions detected. Use Master Square Off first.',
        }, status=409)

    count = StrategyDeployment.objects.filter(
        user=request.user, paper_mode=paper
    ).exclude(state='STOPPED').update(state='STOPPED', stopped_at=timezone.now())
    return JsonResponse({'stopped': count})


# ── Position popup ─────────────────────────────────────────────────────────────

@login_required
@require_GET
def position_popup(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    today = _ist_now().date()

    def _trade_dict(t, is_open):
        entry_val = float(t.entry_price or 0) * int(t.quantity or 0)
        roi = round(float(t.pnl or 0) / entry_val * 100, 2) if entry_val else 0
        return {
            'id':           t.id,
            'instrument':   f"{t.index} {t.strike}{t.option_type}",
            'index':        t.index,
            'strike':       t.strike,
            'option_type':  t.option_type,
            'lots':         t.lots,
            'quantity':     t.quantity,
            'entry_price':  float(t.entry_price or 0),
            'exit_price':   float(t.exit_price or 0) if t.exit_price else None,
            'sl_price':     float(t.sl_price or 0),
            'target_price': float(t.target_price or 0),
            'pnl':          float(t.pnl or 0),
            'roi':          roi,
            'status':       t.status,
            'exit_reason':  t.exit_reason,
            'created_at':   t.created_at.astimezone(_IST).strftime('%d %b %H:%M'),
            'closed_at':    t.closed_at.astimezone(_IST).strftime('%d %b %H:%M') if t.closed_at else None,
        }

    open_trades   = [_trade_dict(t, True)  for t in dep.open_trades()]
    closed_today  = [_trade_dict(t, False) for t in dep.trades.filter(status='CLOSED', closed_at__date=today)]

    today_pnl = dep.today_pnl()
    running   = dep.running_pnl()
    capital   = float(dep.capital_deployed) or 1
    roi_today = round((today_pnl + running) / capital * 100, 2) if capital else 0

    return JsonResponse({
        'deployment': {
            'id':       dep.id,
            'name':     dep.name,
            'state':    dep.state,
            'capital':  float(dep.capital_deployed),
        },
        'today_pnl':    round(today_pnl, 2),
        'running_pnl':  round(running, 2),
        'roi_today':    roi_today,
        'open':         open_trades,
        'closed_today': closed_today,
    })


# ── Strategy analytics ─────────────────────────────────────────────────────────

@login_required
@require_GET
def strategy_analytics(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    period = request.GET.get('period', 'month')
    include_charges = request.GET.get('include_charges', request.GET.get('charges', '0')) == '1'
    today = _ist_now().date()

    import datetime
    if period == 'week':
        from_date = today - datetime.timedelta(days=7)
    elif period == 'month':
        from_date = today.replace(day=1)
    elif period == 'custom':
        try:
            from_date = datetime.date.fromisoformat(request.GET.get('from', str(today.replace(day=1))))
            to_date   = datetime.date.fromisoformat(request.GET.get('to', str(today)))
        except ValueError:
            from_date = today.replace(day=1)
            to_date   = today
    else:
        from_date = dep.deployed_at.astimezone(_IST).date()

    to_date = today
    stats = compute_strategy_analytics(dep_id, from_date, to_date, include_charges)
    return JsonResponse(stats)


# ── Transaction history ────────────────────────────────────────────────────────

@login_required
@require_GET
def transaction_history(request, dep_id):
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    include_charges = request.GET.get('include_charges', request.GET.get('charges', '0')) == '1'
    page  = int(request.GET.get('page', 1))
    limit = int(request.GET.get('limit', 15))
    offset = (page - 1) * limit

    trades = AutoTrade.objects.filter(deployment_id=dep_id).order_by('-created_at')
    total  = trades.count()
    page_trades = trades[offset:offset + limit]

    running_total = 0.0
    rows = []
    for t in AutoTrade.objects.filter(deployment_id=dep_id).order_by('created_at'):
        pnl = float(t.pnl or 0)
        charge = float(t.brokerage or 0) + float(t.taxes or 0)
        running_total += (pnl - charge) if include_charges else pnl

    # Re-build with cumulative for page trades
    all_trades = list(AutoTrade.objects.filter(deployment_id=dep_id).order_by('created_at'))
    cum_map = {}
    running = 0.0
    for t in all_trades:
        pnl = float(t.pnl or 0)
        charge = float(t.brokerage or 0) + float(t.taxes or 0)
        running += (pnl - charge) if include_charges else pnl
        cum_map[t.id] = round(running, 2)

    rows = []
    for t in page_trades:
        pnl = float(t.pnl or 0)
        charge = float(t.brokerage or 0) + float(t.taxes or 0)
        net = pnl - charge if include_charges else pnl
        rows.append({
            'id':          t.id,
            'instrument':  f"{t.index} {t.strike}{t.option_type}",
            'lots':        t.lots,
            'quantity':    t.quantity,
            'entry_price': float(t.entry_price or 0),
            'exit_price':  float(t.exit_price or 0) if t.exit_price else None,
            'pnl':         pnl,
            'net_pnl':     round(net, 2),
            'brokerage':   round(charge, 2),
            'cumulative':  cum_map.get(t.id, 0),
            'status':      t.status,
            'exit_reason': t.exit_reason,
            'created_at':  t.created_at.astimezone(_IST).strftime('%d %b %Y %H:%M'),
            'closed_at':   t.closed_at.astimezone(_IST).strftime('%d %b %Y %H:%M') if t.closed_at else '—',
        })

    return JsonResponse({
        'rows': rows,
        'total': total,
        'page': page,
        'pages': (total + limit - 1) // limit,
    })


# ── P&L Calendar ──────────────────────────────────────────────────────────────

@login_required
@require_GET
def pnl_calendar(request):
    import datetime
    paper = _mode(request)
    today = _ist_now().date()
    year  = int(request.GET.get('year',  today.year))
    month = request.GET.get('month', '')
    month = int(month) if month else None
    dep_id = request.GET.get('dep_id')

    if dep_id:
        # Strategy-level calendar from AutoTrade
        trades = AutoTrade.objects.filter(
            deployment_id=dep_id, status='CLOSED', closed_at__year=year
        )
        if month:
            trades = trades.filter(closed_at__month=month)
        from collections import defaultdict
        day_map = defaultdict(float)
        for t in trades:
            d = t.closed_at.astimezone(_IST).date()
            day_map[str(d)] += float(t.pnl or 0)
        cal_data = {k: {'gross': round(v, 2), 'net': round(v, 2)} for k, v in day_map.items()}
    else:
        snap_map = get_pnl_calendar(request.user, paper_mode=paper, year=year, month=month)
        cal_data = {str(k): v for k, v in snap_map.items()}

    # Monthly rollups
    from collections import defaultdict
    month_totals = defaultdict(float)
    for date_str, v in cal_data.items():
        m = date_str[:7]
        month_totals[m] += v.get('gross', 0)

    return JsonResponse({
        'calendar': cal_data,
        'monthly': {k: round(v, 2) for k, v in month_totals.items()},
        'year': year,
        'month': month,
    })


# ── Broker status ──────────────────────────────────────────────────────────────

@login_required
@require_GET
def broker_status(request):
    try:
        profile = AutoTradeProfile.objects.get(user=request.user)
    except AutoTradeProfile.DoesNotExist:
        return JsonResponse({'connected': False})

    expiry_str = ''
    if profile.upstox_token_expiry:
        expiry_str = profile.upstox_token_expiry.astimezone(_IST).strftime('%d %b %Y %I:%M %p')

    margin_str = ''
    if profile.margin_available is not None:
        margin_str = f"₹{float(profile.margin_available):,.2f}"

    refreshed_str = ''
    if profile.margin_refreshed_at:
        refreshed_str = profile.margin_refreshed_at.astimezone(_IST).strftime('%H:%M IST')

    return JsonResponse({
        'connected':    profile.is_connected,
        'paper_mode':   profile.paper_mode,
        'token_expiry': expiry_str,
        'margin':       margin_str,
        'refreshed_at': refreshed_str,
        'enabled':      profile.enabled,
    })


@login_required
@require_POST
def refresh_margin(request):
    try:
        profile = AutoTradeProfile.objects.get(user=request.user)
    except AutoTradeProfile.DoesNotExist:
        return JsonResponse({'error': 'No profile'}, status=404)

    if not profile.upstox_access_token:
        return JsonResponse({'error': 'Broker not connected'}, status=400)

    try:
        import requests as _req
        resp = _req.get(
            'https://api.upstox.com/v2/user/get-funds-and-margin',
            headers={'Authorization': f'Bearer {profile.upstox_access_token}', 'Accept': 'application/json'},
            timeout=5,
        )
        data = resp.json()
        equity = data.get('data', {}).get('equity', {})
        available = equity.get('available_margin') or equity.get('net', 0)
        profile.margin_available = available
        profile.margin_refreshed_at = timezone.now()
        profile.save(update_fields=['margin_available', 'margin_refreshed_at'])
        return JsonResponse({'margin': float(available), 'margin_str': f"₹{float(available):,.2f}"})
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


# ── Order History ─────────────────────────────────────────────────────────────

@login_required
def order_history(request):
    from .models import AutoTrade
    page     = int(request.GET.get('page', 1))
    per_page = int(request.GET.get('limit', 20))
    seg      = request.GET.get('segment', '')
    status   = request.GET.get('status', '')

    qs = AutoTrade.objects.filter(user=request.user).order_by('-created_at')
    if seg:
        qs = qs.filter(index=seg)
    if status:
        qs = qs.filter(status=status)

    total = qs.count()
    trades = list(qs[(page - 1) * per_page: page * per_page])

    rows = []
    for t in trades:
        direction = 'up' if t.option_type == 'CE' else 'down'
        rows.append({
            'id':           t.id,
            'direction':    direction,
            'instrument':   f"{t.index} {t.strike} {t.option_type}",
            'index':        t.index,
            'strike':       t.strike,
            'option_type':  t.option_type,
            'strategy_name': t.deployment.name if t.deployment else 'Manual',
            'order_type':   'MIS',
            'entry_price':  float(t.entry_price),
            'exit_price':   float(t.exit_price) if t.exit_price else None,
            'lots':         t.lots,
            'qty':          t.quantity,
            'buy_order_id': t.buy_order_id or '—',
            'sl_order_id':  t.sl_order_id or '—',
            'segment':      'F&O',
            'status':       t.status,
            'status_label': 'Closed' if t.status == 'CLOSED' else ('Open' if t.status == 'OPEN' else t.status.title()),
            'pnl':          float(t.pnl),
            'pnl_pct':      round(float(t.pnl) / float(t.entry_price) * 100, 1) if t.entry_price else None,
            'paper_trade':  t.paper_trade,
            'created_at':   t.created_at.strftime('%d %b %Y'),
            'created_time': t.created_at.strftime('%I:%M %p'),
            'exit_reason':  t.exit_reason,
        })

    return JsonResponse({'rows': rows, 'total': total, 'page': page, 'per_page': per_page})


@login_required
def trade_detail(request, trade_id):
    from .models import AutoTrade
    try:
        t = AutoTrade.objects.get(id=trade_id, user=request.user)
    except AutoTrade.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    return JsonResponse({
        'id':           t.id,
        'instrument':   f"{t.index} {t.strike} {t.option_type}",
        'index':        t.index,
        'strike':       t.strike,
        'option_type':  t.option_type,
        'strategy_name': t.deployment.name if t.deployment else 'Manual',
        'status':       t.status,
        'status_label': 'Successful' if t.status == 'CLOSED' else t.status.title(),
        'order_type':   'MIS',
        'product':      'INTRADAY MIS',
        'contract':     f"NYKAA F&O FUT" if t.index not in ('NIFTY','SENSEX','BANKNIFTY') else f"{t.index} {t.option_type}",
        'exchange':     'NSE',
        'buy_order_id': t.buy_order_id or '—',
        'sl_order_id':  t.sl_order_id or '—',
        'entry_price':  float(t.entry_price),
        'exit_price':   float(t.exit_price) if t.exit_price else None,
        'sl_price':     float(t.sl_price),
        'target_price': float(t.target_price),
        'lots':         t.lots,
        'lot_size':     t.lot_size,
        'quantity':     t.quantity,
        'pnl':          float(t.pnl),
        'brokerage':    float(t.brokerage),
        'exit_reason':  t.exit_reason,
        'paper':        t.paper_trade,
        'created_at':   t.created_at.strftime('%I:%M %p'),
        'created_date': t.created_at.strftime('%d %b %Y'),
        'closed_at':    t.closed_at.strftime('%I:%M %p') if t.closed_at else None,
    })


@login_required
@require_POST
def deployment_restart(request, dep_id):
    from .models import StrategyDeployment
    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    if dep.has_open_positions():
        return JsonResponse({'error': 'Square off open positions first', 'blocked': True}, status=400)

    dep.state      = 'WAITING'
    dep.stopped_at = None
    dep.paused_at  = None
    dep.paused_until = None
    dep.save(update_fields=['state', 'stopped_at', 'paused_at', 'paused_until'])
    return JsonResponse({'status': 'WAITING', 'ok': True})
