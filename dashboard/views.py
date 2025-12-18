import yfinance as yf
from django.shortcuts import render
from django.db.models import Q
from datetime import datetime, timedelta
from marketdata.models import MarketRecord, SniperLevel, SniperTrade, MarketSnapshot
from option_reversal.models import OptionReversal
from tradeapp.models import TradePlan

def dashboard(request):
    context = {}

    # Fetch live market data for all indices
    try:
        indices = {
            'NIFTY': '^NSEI',
            'SENSEX': '^BSESN',
            'BANKNIFTY': '^NSEBANK'
        }

        market_data = {}
        for name, symbol in indices.items():
            try:
                ticker = yf.Ticker(symbol)
                hist = ticker.history(period="2d", interval="1d")
                if len(hist) >= 2:
                    current = float(hist['Close'].iloc[-1])
                    prev = float(hist['Close'].iloc[-2])
                    change = current - prev
                    change_pct = (change / prev) * 100
                    market_data[name] = {
                        'price': round(current, 2),
                        'change': round(change, 2),
                        'change_pct': round(change_pct, 2),
                        'direction': 'up' if change > 0 else 'down'
                    }
                else:
                    market_data[name] = {'price': 0, 'change': 0, 'change_pct': 0, 'direction': 'neutral'}
            except:
                market_data[name] = {'price': 0, 'change': 0, 'change_pct': 0, 'direction': 'neutral'}

        context['market_data'] = market_data
    except Exception as e:
        context['market_data'] = {}

    # Latest sniper levels for all indices
    try:
        recent_snipers = SniperLevel.objects.filter(
            date__gte=datetime.now().date() - timedelta(days=1)
        ).order_by('-date', '-created_at')[:6]
        context['sniper_levels'] = recent_snipers
    except:
        context['sniper_levels'] = []

    # Recent market records
    try:
        recent_records = MarketRecord.objects.filter(
            interval='1d'
        ).order_by('-date')[:5]
        context['recent_records'] = recent_records
    except:
        context['recent_records'] = []

    # Active trade plans
    try:
        active_plans = TradePlan.objects.filter(
            status='Pending'
        ).order_by('-created_at')[:5]
        context['active_plans'] = active_plans
    except:
        context['active_plans'] = []

    # Recent reversals
    try:
        recent_reversals = OptionReversal.objects.order_by('-timestamp')[:5]
        context['recent_reversals'] = recent_reversals
    except:
        context['recent_reversals'] = []

    # Market snapshots
    try:
        latest_snapshots = MarketSnapshot.objects.order_by('-timestamp')[:3]
        context['latest_snapshots'] = latest_snapshots
    except:
        context['latest_snapshots'] = []

    # Summary statistics
    try:
        total_records = MarketRecord.objects.filter(interval='1d').count()
        total_snipers = SniperLevel.objects.count()
        total_plans = TradePlan.objects.count()
        successful_plans = TradePlan.objects.filter(status='Hit Target').count()

        context['stats'] = {
            'total_records': total_records,
            'total_snipers': total_snipers,
            'total_plans': total_plans,
            'successful_plans': successful_plans,
            'win_rate': round((successful_plans / total_plans * 100), 2) if total_plans > 0 else 0
        }
    except:
        context['stats'] = {
            'total_records': 0,
            'total_snipers': 0,
            'total_plans': 0,
            'successful_plans': 0,
            'win_rate': 0
        }

    return render(request, "dashboard/dashboard.html", context)
