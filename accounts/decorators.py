from functools import wraps
from django.shortcuts import redirect, render
from django.contrib.auth.decorators import login_required


def pro_required(view_func):
    """Blocks non-subscribers → /pricing/?locked=1. Staff/superusers bypass."""

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.conf import settings

            return redirect(
                f"{getattr(settings, 'LOGIN_URL', '/login/')}?next={request.path}"
            )
        if request.user.is_staff or request.user.is_superuser:
            return view_func(request, *args, **kwargs)
        try:
            if not request.user.subscription.is_pro:
                return redirect("/pricing/?locked=1")
        except Exception:
            return redirect("/pricing/?locked=1")
        return view_func(request, *args, **kwargs)

    return wrapper


def preview_for_non_pro(view_func):
    """
    Shows a signal-history teaser to non-subscribers instead of redirecting.
    Staff / superusers always get the real view.
    """

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.conf import settings

            return redirect(
                f"{getattr(settings, 'LOGIN_URL', '/login/')}?next={request.path}"
            )
        if request.user.is_staff or request.user.is_superuser:
            return view_func(request, *args, **kwargs)
        is_pro = False
        try:
            is_pro = request.user.subscription.is_pro
        except Exception:
            pass
        if not is_pro:
            return _render_locked_preview(request)
        return view_func(request, *args, **kwargs)

    return wrapper


def _render_locked_preview(request):
    """Locked preview with signal history + equity sparkline data for non-subscribers."""
    from accounts.models import TradeSignal
    from django.utils import timezone
    import datetime, pytz

    ist = pytz.timezone("Asia/Kolkata")
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        index = "NIFTY"

    cutoff = timezone.now() - datetime.timedelta(days=30)
    qs = TradeSignal.objects.filter(
        index=index,
        generated_at__gte=cutoff,
        outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"],
    ).order_by("-generated_at")[:15]

    OUTCOME_CSS = {
        "WIN_T2": "win2",
        "WIN_T1": "win1",
        "LOSS": "loss",
        "EXPIRED": "neut",
    }
    OUTCOME_LABEL = {
        "WIN_T2": "T2 Hit",
        "WIN_T1": "T1 Hit",
        "LOSS": "Loss",
        "EXPIRED": "Expired",
    }

    signals = []
    for s in qs:
        signals.append(
            {
                "date": s.generated_at.astimezone(ist).strftime("%-d %b"),
                "time": s.generated_at.astimezone(ist).strftime("%H:%M"),
                "direction": s.direction,
                "strike": s.strike,
                "outcome": s.outcome,
                "outcome_css": OUTCOME_CSS.get(s.outcome, "neut"),
                "outcome_label": OUTCOME_LABEL.get(s.outcome, "—"),
                "pnl_pct": round(s.pnl_pct, 1) if s.pnl_pct else None,
                "is_win": s.outcome in ("WIN_T1", "WIN_T2"),
            }
        )

    total = len(signals)
    wins = sum(1 for s in signals if s["is_win"])
    losses = sum(1 for s in signals if s["outcome"] == "LOSS")
    expired = sum(1 for s in signals if s["outcome"] == "EXPIRED")
    win_rate = round(wins / total * 100, 1) if total else 0
    pnls = [s["pnl_pct"] for s in signals if s["pnl_pct"] is not None]
    avg_pnl = round(sum(pnls) / len(pnls), 1) if pnls else 0

    # Build cumulative P&L series for sparkline (oldest→newest)
    equity_points = []
    running = 0.0
    for s in reversed(signals):
        if s["pnl_pct"] is not None:
            running += s["pnl_pct"]
            equity_points.append(round(running, 1))

    # Spot price from cache
    spot = 0.0
    try:
        from optionchain.data_cache import get as _dc_get

        _dc = _dc_get(index) or {}
        spot = float(_dc.get("spot", 0) or 0)
    except Exception:
        pass

    # Page label from URL
    path = request.path
    page_labels = {
        "/marketdata/war-room/": "War Room",
        "/option-chain/": "Option Chain",
        "/marketdata/risk-gauge/": "Risk Gauge",
        "/marketdata/strategy-lab/": "Strategy Lab",
        "/marketdata/swing-brief/": "Swing Brief",
        "/marketdata/index-pulse/": "Index Pulse",
        "/marketdata/candle-scanner/": "Candle Scanner",
        "/marketdata/market-intel/": "Market Intel",
        "/sniper/dashboard/": "Sniper Levels",
        "/reversal-signals/": "Reversal Signals",
        "/market-intelligence/trade-plans/": "Trade Plans",
        "/marketdata/index-pulse/": "Index Pulse",
        "/marketdata/market-intel/": "Market Intel",
        "/marketdata/alerts/": "Alerts",
    }
    page_title = next(
        (v for k, v in page_labels.items() if path.startswith(k)), "Pro Feature"
    )

    return render(
        request,
        "marketdata/preview_locked.html",
        {
            "index": index,
            "spot": spot,
            "signals": signals,
            "total": total,
            "wins": wins,
            "losses": losses,
            "expired": expired,
            "win_rate": win_rate,
            "avg_pnl": avg_pnl,
            "equity_points": equity_points,
            "page_title": page_title,
            "page_url": path,
            "sub": getattr(request.user, "subscription", None),
        },
    )
