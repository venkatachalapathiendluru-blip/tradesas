from functools import wraps
from django.shortcuts import redirect, render
from django.contrib.auth.decorators import login_required


def pro_required(view_func):
    """
    Gate for Pro/Trial features.
    - Unauthenticated → login redirect
    - Staff/superuser → always allowed
    - Trial or paid → allowed
    - Free / expired → in-context subscription gate (no redirect)
    """
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/login/?next={request.path}")
        if request.user.is_staff or request.user.is_superuser:
            return view_func(request, *args, **kwargs)
        # Only the subscription LOOKUP is guarded. The view runs outside the
        # try: an error inside it used to be swallowed and shown to a paying
        # user as the paywall, hiding the real failure.
        try:
            sub = request.user.subscription
            active = bool(sub.is_active)   # trial OR paid — full access
        except Exception:
            sub, active = None, False
        if active:
            return view_func(request, *args, **kwargs)
        return _render_subscription_gate(request, sub)
    return wrapper


def preview_for_non_pro(view_func):
    """
    Like pro_required but shows a signal-history teaser instead of the gate
    (used for the signal-history page where a preview adds conversion value).
    """
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/login/?next={request.path}")
        if request.user.is_staff or request.user.is_superuser:
            return view_func(request, *args, **kwargs)
        try:
            active = bool(request.user.subscription.is_active)
        except Exception:
            active = False
        if active:   # view outside the try — same reason as pro_required
            return view_func(request, *args, **kwargs)
        return _render_locked_preview(request)
    return wrapper


def _render_subscription_gate(request, sub):
    """
    Renders the in-context subscription gate — stays on the same URL,
    shows what the feature is about, trial CTA or upgrade plans.
    """
    from django.utils import timezone

    # Page-name mapping for the lock screen headline
    path = request.path
    _PAGE_NAMES = {
        "/autotrade/pnl-book/":       ("P&L Book",       "Track every trade, virtual balance, and equity curve."),
        "/autotrade/algo-vault/":     ("Algo Vault",      "Browse 57 institutional-grade trading strategies."),
        "/autotrade/algo-vault/single/": ("Algo Vault",  "Deploy a single algorithm in paper or live mode."),
        "/autotrade/algo-vault/combo/":  ("Algo Bundle",  "Run multiple correlated strategies as one portfolio."),
        "/autotrade/broker-setup/":   ("Broker Setup",    "Connect Upstox, Kite, or Dhan and go live."),
        "/autotrade/risk/":           ("Risk Dashboard",  "Daily drawdown, exposure limits, and risk metrics."),
        "/autotrade/scanner/":        ("Stock Scanner",   "Momentum screener across 50+ F&O stocks."),
        "/autotrade/alerts/":         ("Smart Alerts",    "Custom price, VIX, and PCR alert rules."),
        "/marketdata/backtest/":      ("Strategy Lab",    "90-day NSE backtest engine with real BHAV data."),
        "/marketdata/night-plan/":    ("Night Plan",      "Overnight holding analysis generated at 3 PM."),
    }
    feature_name, feature_desc = _PAGE_NAMES.get(path, ("Pro Feature", "Unlock the full platform to access this."))

    never_trialed = (sub is None) or (not sub.has_ever_trialed)
    trial_expired = (sub is not None) and (sub.status == "trial") and not sub.is_on_trial

    return render(request, "accounts/subscription_gate.html", {
        "feature_name": feature_name,
        "feature_desc": feature_desc,
        "sub": sub,
        "never_trialed": never_trialed,
        "trial_expired": trial_expired,
        "page_url": path,
    })


def _render_locked_preview(request):
    """Signal-history teaser for non-subscribers."""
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

    OUTCOME_CSS = {"WIN_T2": "win2", "WIN_T1": "win1", "LOSS": "loss", "EXPIRED": "neut"}
    OUTCOME_LABEL = {"WIN_T2": "T2 Hit", "WIN_T1": "T1 Hit", "LOSS": "Loss", "EXPIRED": "Expired"}

    signals = []
    for s in qs:
        signals.append({
            "date": s.generated_at.astimezone(ist).strftime("%-d %b"),
            "time": s.generated_at.astimezone(ist).strftime("%H:%M"),
            "direction": s.direction,
            "strike": s.strike,
            "outcome": s.outcome,
            "outcome_css": OUTCOME_CSS.get(s.outcome, "neut"),
            "outcome_label": OUTCOME_LABEL.get(s.outcome, "—"),
            "pnl_pct": round(s.pnl_pct, 1) if s.pnl_pct else None,
            "is_win": s.outcome in ("WIN_T1", "WIN_T2"),
        })

    total = len(signals)
    wins = sum(1 for s in signals if s["is_win"])
    losses = sum(1 for s in signals if s["outcome"] == "LOSS")
    expired = sum(1 for s in signals if s["outcome"] == "EXPIRED")
    win_rate = round(wins / total * 100, 1) if total else 0
    pnls = [s["pnl_pct"] for s in signals if s["pnl_pct"] is not None]
    avg_pnl = round(sum(pnls) / len(pnls), 1) if pnls else 0

    equity_points = []
    running = 0.0
    for s in reversed(signals):
        if s["pnl_pct"] is not None:
            running += s["pnl_pct"]
            equity_points.append(round(running, 1))

    spot = 0.0
    try:
        from optionchain.data_cache import get as _dc_get
        _dc = _dc_get(index) or {}
        spot = float(_dc.get("spot", 0) or 0)
    except Exception:
        pass

    _PAGE_LABELS = {
        "/marketdata/war-room/": "War Room",
        "/option-chain/": "Option Chain",
        "/marketdata/risk-gauge/": "Risk Gauge",
        "/marketdata/strategy-lab/": "Strategy Lab",
        "/sniper/dashboard/": "Sniper Levels",
    }
    page_title = next((v for k, v in _PAGE_LABELS.items() if request.path.startswith(k)), "Pro Feature")

    return render(request, "marketdata/preview_locked.html", {
        "index": index, "spot": spot,
        "signals": signals, "total": total, "wins": wins, "losses": losses,
        "expired": expired, "win_rate": win_rate, "avg_pnl": avg_pnl,
        "equity_points": equity_points, "page_title": page_title,
        "page_url": request.path,
        "sub": getattr(request.user, "subscription", None),
    })
