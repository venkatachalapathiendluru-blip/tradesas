import logging
import re
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.views.decorators.csrf import ensure_csrf_cookie
from accounts.decorators import pro_required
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


def _log_positions_pnl_summary(user_id, *, open_count, invested, booked, unrealized, total, missing_ids):
    """Rate-limit an audit record of the inputs behind the portfolio P&L."""
    state = "quote_missing" if missing_ids else "marked"
    key = f"autotrade:pnl_summary_diag:{user_id}:{state}"
    try:
        should_log = cache.add(key, True, timeout=300)
    except Exception:
        recent = getattr(_log_positions_pnl_summary, "_recent", {})
        now = timezone.now().timestamp()
        should_log = now - recent.get(key, 0) >= 300
        if should_log:
            if len(recent) > 1000:
                recent.clear()
            recent[key] = now
            _log_positions_pnl_summary._recent = recent
    if not should_log:
        return
    logger.info(
        "positions_pnl_summary state=%s user_id=%s open_count=%s invested=%.2f "
        "booked_today=%.2f unrealized=%s total=%s missing_quote_trade_ids=%s",
        state, user_id, open_count, float(invested or 0), float(booked or 0),
        f"{float(unrealized):.2f}" if unrealized is not None else "unknown",
        f"{float(total):.2f}" if total is not None else "unknown",
        ",".join(str(i) for i in missing_ids) or "-",
    )


def _manual_exit_allowed_now():
    """Manual exits need a real market tape; never simulate off-hours fills."""
    import pytz

    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False, "Market closed (weekend). F&O exit is allowed 9:15 AM - 3:40 PM IST, Mon-Fri."
    mins = now.hour * 60 + now.minute
    if not (555 <= mins <= 940):  # 9:15 - 15:40, NSE Equity Derivatives
        return False, (
            f"Market closed (now {now.strftime('%H:%M')} IST). F&O exit is allowed "
            "9:15 AM - 3:40 PM IST, Mon-Fri."
        )
    return True, ""


# ── Dashboard ─────────────────────────────────────────────────────────────────


def _get_ltp_for_trade(trade):
    """Fetch current LTP from option chain cache for a paper trade."""
    try:
        from autotrade.tasks import _ltp_from_cache

        return _ltp_from_cache(trade.index, trade.strike, trade.option_type)
    except Exception:
        return None


@pro_required
def simulator_page(request):
    """Virtual Trading Simulator — standalone paper-trading terminal."""
    profile = _get_or_create_profile(request.user)
    open_trades = AutoTrade.objects.filter(
        user=request.user, status="OPEN", paper_trade=True
    ).select_related("user").order_by("-created_at")
    closed_base = AutoTrade.objects.filter(
        user=request.user, status="CLOSED", paper_trade=True
    ).select_related("user")
    wins = closed_base.filter(pnl__gt=0).count()
    losses = closed_base.filter(pnl__lt=0).count()
    total_closed_pnl = sum(
        float(t.pnl or 0) for t in closed_base.iterator()
    )
    # Last 20 for history table
    recent_closed = list(closed_base.order_by("-closed_at")[:20])
    win_rate = round(wins / max(wins + losses, 1) * 100)

    context = {
        "active_nav": "simulator",
        "page_title": "Virtual Trading Simulator",
        "profile": profile,
        "open_trades": open_trades,
        "closed_trades": recent_closed,
        "virtual_balance": float(profile.virtual_balance),
        "today_pnl": float(profile.daily_pnl),
        "wins": wins,
        "losses": losses,
        "total_pnl": round(total_closed_pnl, 2),
        "win_rate": win_rate,
    }
    return render(request, "autotrade/simulator.html", context)


@pro_required
def dashboard(request):
    profile = _get_or_create_profile(request.user)
    profile.reset_daily_pnl_if_needed()

    trades = AutoTrade.objects.filter(user=request.user).select_related("user", "deployment").order_by("-created_at")[:100]

    open_trades = [t for t in trades if t.status == "OPEN"]
    closed_trades = [t for t in trades if t.status == "CLOSED"]

    # ── Separate paper vs live ──────────────────────────────────────────────
    paper_open = [t for t in open_trades if t.paper_trade]
    live_open = [t for t in open_trades if not t.paper_trade]

    today = timezone.now().date()
    paper_closed_today = [
        t for t in closed_trades if t.paper_trade and t.created_at.date() == today
    ]
    live_closed = [t for t in closed_trades if not t.paper_trade]

    # ── Live LTP + running P&L for each open paper trade ───────────────────
    paper_open_ctx = []
    for t in paper_open:
        ltp = _get_ltp_for_trade(t)
        entry = float(t.entry_price)
        sl = float(t.sl_price)
        tgt = float(t.target_price)
        if ltp:
            running_pnl_pts = round(ltp - entry, 2)
            running_pnl_rs = round(running_pnl_pts * t.quantity, 2)
            running_pnl_pct = round(running_pnl_pts / entry * 100, 1) if entry else 0
        else:
            ltp = running_pnl_pts = running_pnl_rs = running_pnl_pct = None

        # Progress: 0% at entry, 100% at T1
        t1_dist = tgt - entry
        sl_dist = entry - sl
        if ltp and t1_dist > 0:
            progress = min(100, max(-100, round((ltp - entry) / t1_dist * 100)))
        else:
            progress = 0

        if running_pnl_rs is None:
            pnl_class = "flat"
        elif running_pnl_rs > 0:
            pnl_class = "profit"
        else:
            pnl_class = "loss"

        paper_open_ctx.append(
            {
                "trade": t,
                "ltp": round(ltp, 2) if ltp else None,
                "running_pnl": running_pnl_rs,
                "running_pnl_pct": running_pnl_pct,
                "progress": progress,
                "is_up": (ltp or 0) >= entry,
                "pnl_class": pnl_class,
            }
        )

    # ── Paper stats (all time) ──────────────────────────────────────────────
    all_paper_closed = AutoTrade.objects.filter(
        user=request.user, status="CLOSED", paper_trade=True
    )
    paper_wins = all_paper_closed.filter(pnl__gt=0).count()
    paper_losses = all_paper_closed.filter(pnl__lte=0).count()
    paper_total_pnl = sum(float(t.pnl) for t in all_paper_closed)
    paper_win_rate = (
        round(paper_wins / (paper_wins + paper_losses) * 100, 1)
        if (paper_wins + paper_losses)
        else 0
    )

    # ── Today's paper P&L ──────────────────────────────────────────────────
    today_paper_pnl = sum(float(t.pnl) for t in paper_closed_today)
    running_paper_pnl = sum((ctx["running_pnl"] or 0) for ctx in paper_open_ctx)

    # ── Live stats ─────────────────────────────────────────────────────────
    all_live_closed = AutoTrade.objects.filter(
        user=request.user, status="CLOSED", paper_trade=False
    )
    live_wins = all_live_closed.filter(pnl__gt=0).count()
    live_losses = all_live_closed.filter(pnl__lte=0).count()
    live_total_pnl = sum(float(t.pnl) for t in all_live_closed)
    live_win_rate = (
        round(live_wins / (live_wins + live_losses) * 100, 1)
        if (live_wins + live_losses)
        else 0
    )

    # ── Deployed algos for quick-view ──────────────────────────────────────
    dep_qs = (
        StrategyDeployment.objects.filter(user=request.user)
        .select_related("algo")
        .order_by("-deployed_at")[:4]
    )
    deployments_ctx = []
    for dep in dep_qs:
        trades_for_dep = AutoTrade.objects.filter(user=request.user, deployment=dep)
        dep_pnl = sum(float(t.pnl or 0) for t in trades_for_dep.filter(status="CLOSED"))
        deployments_ctx.append(
            {
                "id": dep.id,
                "algo_name": dep.algo.name if dep.algo else dep.name,
                "algo_slug": dep.algo.slug if dep.algo else None,
                "algo_risk": dep.algo.risk_level if dep.algo else None,
                "status": dep.state,
                "today_pnl": 0,
                "running_pnl": dep_pnl,
                "net_pct": round(
                    dep_pnl
                    / max(1, float(dep.algo.min_investment if dep.algo else 10000))
                    * 100,
                    1,
                ),
                "multiplier": dep.multiplier if hasattr(dep, "multiplier") else 1,
                "trade_count": trades_for_dep.count(),
            }
        )

    active_deps = StrategyDeployment.objects.filter(
        user=request.user, state__in=["RUNNING", "WAITING"]
    ).count()

    # ── Today's Signal Status (manual vs auto context card) ────────────────
    from accounts.models import TradeSignal

    _today_signals = {}
    for _idx in ["NIFTY", "SENSEX", "BANKNIFTY"]:
        _sig = (
            TradeSignal.objects.filter(index=_idx, generated_at__date=today)
            .order_by("-generated_at")
            .first()
        )
        if _sig:
            _today_signals[_idx] = {
                "direction": _sig.direction,
                "strike": _sig.strike,
                "entry_lo": float(_sig.entry_lo or 0),
                "entry_hi": float(_sig.entry_hi or 0),
                "sl": float(_sig.stop_loss or 0),
                "t1": float(_sig.target1 or 0),
                "confidence": _sig.confidence,
                "outcome": _sig.outcome,
                "time": (
                    _sig.generated_at.strftime("%H:%M") if _sig.generated_at else ""
                ),
            }

    # ── Setup Steps (onboarding checklist for activation flow) ─────────────
    from optionchain.upstox import is_authenticated as upstox_auth_ok
    from accounts.models import Subscription

    _sub = Subscription.objects.filter(user=request.user).first()
    _is_pro = _sub.is_pro if _sub else False
    _has_broker = (
        bool(profile.upstox_access_token)
        or bool(getattr(profile, "kite_access_token", None))
        or bool(getattr(profile, "dhan_access_token", None))
    )
    _has_algos = StrategyDeployment.objects.filter(user=request.user).exists()
    _algo_enabled = profile.enabled
    _is_live = not profile.paper_mode

    setup_steps = [
        {
            "id": "subscribe",
            "label": "Subscribe to Pro",
            "detail": "Unlock all signals and algo trading",
            "done": _is_pro,
            "url": "/accounts/pricing/",
            "cta": "Upgrade Now",
        },
        {
            "id": "broker",
            "label": "Connect Broker",
            "detail": "Link Upstox / Kite / Dhan for order execution",
            "done": _has_broker,
            "url": "/autotrade/upstox/connect/",
            "cta": "Connect",
        },
        {
            "id": "algo",
            "label": "Deploy an Algo",
            "detail": "Choose a pre-built strategy to trade automatically",
            "done": _has_algos,
            "url": "/autotrade/pre-built/",
            "cta": "Browse Algos",
        },
        {
            "id": "enable",
            "label": "Enable Algo Trading",
            "detail": "Flip the switch to start auto-execution",
            "done": _algo_enabled,
            "url": "/autotrade/broker-setup/",
            "cta": "Enable in Settings",
        },
        {
            "id": "live",
            "label": "Go Live (Real Orders)",
            "detail": "Switch from virtual to real money trading",
            "done": _is_live and _algo_enabled,
            "url": "/autotrade/broker-setup/",
            "cta": "Go Live",
        },
    ]
    setup_done = sum(1 for s in setup_steps if s["done"])
    setup_next = next((s for s in setup_steps if not s["done"]), None)

    # ── Upstox token status ─────────────────────────────────────────────────
    _upstox_ok = upstox_auth_ok()

    return render(
        request,
        "autotrade/dashboard.html",
        {
            "profile": profile,
            "open_trades": open_trades,
            "closed_trades": closed_trades[:20],
            "paper_open": paper_open_ctx,
            "paper_closed_today": paper_closed_today,
            "live_open": live_open,
            "live_closed": live_closed[:15],
            "deployments": deployments_ctx,
            "paper_stats": {
                "open": len(paper_open),
                "wins": paper_wins,
                "losses": paper_losses,
                "win_rate": paper_win_rate,
                "total_pnl": round(paper_total_pnl, 2),
                "today_pnl": round(today_paper_pnl, 2),
                "running_pnl": round(running_paper_pnl, 2),
                "invested": round(
                    sum(float(t.entry_price) * t.quantity for t in paper_open), 2
                ),
            },
            "stats": {
                "total": live_wins + live_losses,
                "wins": live_wins,
                "losses": live_losses,
                "win_rate": live_win_rate,
                "total_pnl": round(live_total_pnl, 2),
                "daily_pnl": float(profile.daily_pnl),
                "daily_pnl_abs": abs(float(profile.daily_pnl)),
                "running_pnl": round(sum(float(t.pnl or 0) for t in live_open), 2),
                "open_count": len(open_trades),
                "active_deps": active_deps,
            },
            "active_nav": "autotrade",
            "today_signals": _today_signals,
            "setup_steps": setup_steps,
            "setup_done": setup_done,
            "setup_next": setup_next,
            "upstox_ok": _upstox_ok,
            "has_broker": _has_broker,
            "is_live": _is_live,
            "algo_enabled": _algo_enabled,
        },
    )


# ── Settings ──────────────────────────────────────────────────────────────────


@pro_required
def settings_view(request):
    profile = _get_or_create_profile(request.user)

    if request.method == "POST":
        profile.lots_per_trade = max(1, int(request.POST.get("lots", 1)))
        profile.max_open_trades = max(1, min(5, int(request.POST.get("max_trades", 2))))
        profile.daily_loss_limit = max(500, float(request.POST.get("loss_limit", 3000)))
        profile.min_confidence = request.POST.get("confidence", "HIGH")
        _want_paper = request.POST.get("paper_mode") == "1"
        if profile.paper_mode and not _want_paper:
            # Paper → Live only when the account can really trade: active
            # subscription, risk disclosure, connected broker, kill switch off.
            from .services.live_readiness import live_readiness

            _ready, _issues = live_readiness(request.user, profile)
            if not _ready:
                _want_paper = True
                messages.error(
                    request,
                    "Still in Paper mode — before going live: "
                    + " ".join(i["msg"] for i in _issues),
                )
        profile.paper_mode = _want_paper
        profile.max_consecutive_losses = max(
            1, min(10, int(request.POST.get("max_consecutive_losses", 3)))
        )
        profile.max_trades_per_day = max(
            1, min(20, int(request.POST.get("max_trades_per_day", 5)))
        )
        indices_raw = request.POST.getlist("indices")
        profile.indices = ",".join(i.upper() for i in indices_raw if i) or "NIFTY"
        profile.save()
        messages.success(request, "Settings saved successfully.")
        if request.POST.get("return_to") == "my_account":
            return redirect("autotrade:my_account")
        return redirect("autotrade:settings")

    from .services.broker_accounts import account_summary, change_block_reason
    from .services.live_readiness import live_readiness

    _ready, _issues = live_readiness(request.user, profile)
    return render(
        request,
        "autotrade/settings.html",
        {
            "profile": profile,
            "active_nav": "autotrade",
            "account": account_summary(profile),
            "change_block": change_block_reason(request.user),
            "live_ready": _ready,
            "live_issues": _issues,
        },
    )


# ── Upstox OAuth connect (per-user) ──────────────────────────────────────────


@login_required
def connect_upstox(request):
    """
    Redirect user to Upstox OAuth.
    IMPORTANT: redirect_uri MUST match exactly what is registered in Upstox developer app.
    We reuse the platform's existing callback (/marketdata/upstox/callback/) and pass
    a signed state token so the callback stores the token for the initiating user.
    """
    import os
    from urllib.parse import urlencode

    from .services.broker_accounts import connect_block_reason as _cbr

    _why = _cbr(_get_or_create_profile(request.user), "upstox", {})
    if _why:
        messages.error(request, _why)
        return redirect("autotrade:settings")

    api_key = os.environ.get("UPSTOX_API_KEY", "")
    redirect_uri = os.environ.get("UPSTOX_REDIRECT_URI", "")

    if not api_key:
        messages.error(request, "UPSTOX_API_KEY not set in .env — cannot connect.")
        return redirect("autotrade:settings")

    if not redirect_uri:
        messages.error(request, "UPSTOX_REDIRECT_URI not set in .env — cannot connect.")
        return redirect("autotrade:settings")

    # Warn when running locally but redirect_uri points to production — token won't come back here
    current_host = request.get_host().split(":")[0]
    redirect_host = (
        redirect_uri.split("/")[2].split(":")[0] if "://" in redirect_uri else ""
    )
    if current_host in ("127.0.0.1", "localhost") and redirect_host not in (
        "127.0.0.1",
        "localhost",
    ):
        messages.warning(
            request,
            f"⚠️ UPSTOX_REDIRECT_URI points to {redirect_host} (production). "
            "After Upstox login the token will be saved there, not here. "
            "Update UPSTOX_REDIRECT_URI to http://127.0.0.1:8002/marketdata/upstox/callback/ for local dev.",
        )

    # The state is a signed, unpredictable token binding this flow to the
    # authenticated session that initiated it (request.user). A raw
    # `autotrade_{user_id}` state is NOT sent — otherwise the callback would
    # trust an attacker-controllable state param to select the victim account
    # (OAuth callback IDOR / account takeover). We reuse the project's existing
    # django.core.signing pattern (same as Google OAuth).
    import secrets
    from django.core import signing

    oauth_state = signing.dumps(
        {"uid": request.user.id, "nonce": secrets.token_urlsafe(16)},
        salt="upstox-oauth-state",
    )
    request.session["autotrade_oauth_state"] = oauth_state

    url = "https://api.upstox.com/v2/login/authorization/dialog?" + urlencode(
        {
            "response_type": "code",
            "client_id": api_key,
            "redirect_uri": redirect_uri,
            "state": oauth_state,
        }
    )
    return redirect(url)


@login_required
def upstox_callback(request):
    """
    This view is only used if someone somehow hits /autotrade/upstox/callback/ directly.
    The real callback is handled by marketdata/views.py upstox_callback() which validates
    the signed state and stores the token in AutoTradeProfile.
    """
    messages.info(
        request, "Upstox callback received — check your connection status below."
    )
    return redirect("autotrade:settings")


# Secrets wiped on disconnect — the session token AND the stored login
# credentials, so nothing that can trade the account stays on the platform.
_BROKER_SECRET_FIELDS = {
    "kite": ["kite_api_secret"],
    "fyers": ["fyers_app_secret"],
    "angelone": ["angel_one_pin", "angel_one_totp_secret"],
    "icici": ["icici_api_secret"],
}


def _disconnect_broker(request, broker):
    """Disconnect ``broker`` for the signed-in user (see
    services/broker_accounts.py). POST only; refused while a live position is
    open; wipes token + stored secrets; never re-points orders at another
    broker (the old code reset profile.broker to "upstox", silently routing
    live orders to a different account if an Upstox token was still stored)."""
    from .services.broker_accounts import BROKERS, change_block_reason, label

    profile = _get_or_create_profile(request.user)
    why = change_block_reason(request.user)
    if why:
        messages.error(request, why)
        return redirect("autotrade:settings")
    cfg = BROKERS[broker]
    fields = [cfg["token"], cfg["since"]]
    setattr(profile, cfg["token"], "")
    setattr(profile, cfg["since"], None)
    for f in _BROKER_SECRET_FIELDS.get(broker, []):
        setattr(profile, f, "")
        fields.append(f)
    if not profile.paper_mode:
        profile.enabled = False  # live AutoTrade has no broker now
        fields.append("enabled")
    profile.save(update_fields=fields)
    messages.success(request, f"{label(broker)} disconnected. Stored credentials removed.")
    return redirect("autotrade:settings")


@login_required
@require_POST
def disconnect_upstox(request):
    return _disconnect_broker(request, "upstox")

# ── Kite (Zerodha) OAuth ──────────────────────────────────────────────────────


@login_required
def connect_kite(request):
    """Redirect to Kite OAuth login. API key must be entered in settings first."""
    import os
    from urllib.parse import urlencode

    profile = _get_or_create_profile(request.user)

    api_key = request.POST.get("kite_api_key", "").strip() or profile.kite_api_key
    api_secret = (
        request.POST.get("kite_api_secret", "").strip() or profile.kite_api_secret
    )
    from .services.broker_accounts import connect_block_reason as _cbr

    _why = _cbr(profile, "kite", {"kite_api_key": api_key})
    if _why:
        messages.error(request, _why)
        return redirect("autotrade:settings")

    if request.method == "POST":
        if not api_key:
            messages.error(request, "Enter your Kite API key first.")
            return redirect("autotrade:settings")
        profile.kite_api_key = api_key
        profile.kite_api_secret = api_secret
        profile.broker = "kite"
        profile.save(update_fields=["kite_api_key", "kite_api_secret", "broker"])

    if not profile.kite_api_key:
        messages.error(request, "Save your Kite API key in settings before connecting.")
        return redirect("autotrade:settings")

    redirect_uri = request.build_absolute_uri("/autotrade/kite/callback/")
    url = "https://kite.zerodha.com/connect/login?" + urlencode(
        {
            "v": "3",
            "api_key": profile.kite_api_key,
        }
    )
    return redirect(url)


@login_required
def kite_callback(request):
    """Exchange Kite request_token for access_token."""
    request_token = request.GET.get("request_token", "")
    if not request_token:
        messages.error(request, "Kite auth failed — no request token received.")
        return redirect("autotrade:settings")

    profile = _get_or_create_profile(request.user)
    try:
        from kiteconnect import KiteConnect
        import hashlib

        kite = KiteConnect(api_key=profile.kite_api_key)
        data = kite.generate_session(request_token, api_secret=profile.kite_api_secret)
        profile.kite_access_token = data["access_token"]
        profile.kite_connected_at = timezone.now()
        profile.broker = "kite"
        profile.save(update_fields=["kite_access_token", "kite_connected_at", "broker"])
        messages.success(request, "Zerodha Kite account connected successfully!")
    except Exception as e:
        messages.error(request, f"Kite session error: {e}")
    return redirect("autotrade:settings")


@login_required
@require_POST
def disconnect_kite(request):
    return _disconnect_broker(request, "kite")

# ── Dhan connect ──────────────────────────────────────────────────────────────


@login_required
@require_POST
def connect_dhan(request):
    """Dhan uses token-based auth (no OAuth) — user pastes their client ID and token."""
    profile = _get_or_create_profile(request.user)
    client_id = request.POST.get("dhan_client_id", "").strip()
    access_token = request.POST.get("dhan_access_token", "").strip()

    if not client_id or not access_token:
        messages.error(request, "Both Dhan Client ID and Access Token are required.")
        return redirect("autotrade:settings")
    from .services.broker_accounts import connect_block_reason as _cbr

    _why = _cbr(profile, "dhan", {"dhan_client_id": client_id})
    if _why:
        messages.error(request, _why)
        return redirect("autotrade:settings")

    # Validate the token against the Dhan API BEFORE activating the broker —
    # a dead token saved as "connected" would silently block or fail every
    # Dhan order at execution time. On rejection we fail-close: nothing saved.
    if not _validate_dhan_token(client_id, access_token):
        messages.error(
            request,
            "Dhan rejected the token — check the Client ID / Access Token (dhanhq.co → API Access) and try again.",
        )
        return redirect("autotrade:settings")

    profile.dhan_client_id = client_id
    profile.dhan_access_token = access_token
    profile.dhan_connected_at = timezone.now()
    profile.broker = "dhan"
    profile.save(
        update_fields=[
            "dhan_client_id",
            "dhan_access_token",
            "dhan_connected_at",
            "broker",
        ]
    )
    messages.success(
        request, "Dhan account connected! AutoTrade will now use Dhan for orders."
    )
    return redirect("autotrade:settings")


def _validate_dhan_token(client_id: str, access_token: str) -> bool:
    """Ping Dhan's fund-limit endpoint; True only on a successful (200) reply."""
    try:
        from dhanhq import dhanhq, DhanContext

        result = dhanhq(
            DhanContext(client_id=client_id, access_token=access_token)
        ).get_fund_limits()
        return (result or {}).get("status") == "success"
    except Exception as exc:
        logger.warning("Dhan token validation error: %s", exc)
        return False


@login_required
@require_POST
def disconnect_dhan(request):
    return _disconnect_broker(request, "dhan")

# ── Set active broker ─────────────────────────────────────────────────────────


@login_required
@require_POST
def set_active_broker(request):
    """Point orders at a CONNECTED broker. Accepts all six brokers (it used to
    reject Fyers / Angel One / ICICI), refuses a broker with no session, and
    refuses while a live position is open (its exit would go elsewhere).
    Form posts get a redirect + message; AJAX callers keep the JSON reply."""
    from .services.broker_accounts import BROKERS, change_block_reason, is_connected, label

    profile = _get_or_create_profile(request.user)
    broker = request.POST.get("broker", "")
    if broker not in BROKERS:
        err = "Unknown broker."
    elif not is_connected(profile, broker):
        err = f"{label(broker)} is not connected — connect it first."
    elif profile.broker != broker and change_block_reason(request.user):
        err = change_block_reason(request.user)
    else:
        err = ""
    wants_json = request.headers.get("X-Requested-With") == "XMLHttpRequest" or \
        "application/json" in request.headers.get("Accept", "")
    if err:
        if wants_json:
            return JsonResponse({"ok": False, "error": err}, status=400)
        messages.error(request, err)
        return redirect("autotrade:settings")
    profile.broker = broker
    profile.save(update_fields=["broker"])
    if wants_json:
        return JsonResponse({"ok": True, "broker": broker})
    messages.success(request, f"Orders will now go to {label(broker)}.")
    return redirect("autotrade:settings")


# ── Toggle enable/disable ─────────────────────────────────────────────────────


@login_required
@require_POST
def toggle_autotrade(request):
    profile = _get_or_create_profile(request.user)
    if not profile.is_connected and not profile.paper_mode:
        return JsonResponse(
            {"ok": False, "error": "Connect your Upstox account first."}
        )

    profile.enabled = not profile.enabled
    profile.save(update_fields=["enabled"])
    action = "AUTOTRADE_ENABLED" if profile.enabled else "AUTOTRADE_DISABLED"
    from accounts.models import UserAuditLog
    UserAuditLog.log(action, user=request.user, request=request)
    return JsonResponse({"ok": True, "enabled": profile.enabled})


@login_required
@require_POST
def kill_switch_view(request):
    profile = _get_or_create_profile(request.user)
    action = request.POST.get("action", "activate")
    from accounts.models import UserAuditLog
    if action == "activate":
        profile.kill_switch = True
        profile.kill_switch_reason = "Manually activated by user"
        profile.enabled = False
        profile.save(update_fields=["kill_switch", "kill_switch_reason", "enabled"])
        UserAuditLog.log("KILL_SWITCH", user=request.user, request=request,
                         detail={"action": "activate"})
        messages.error(
            request, "Kill switch activated. All AutoTrade activity stopped."
        )
    else:
        profile.kill_switch = False
        profile.kill_switch_reason = ""
        profile.consecutive_losses = 0
        profile.save(
            update_fields=["kill_switch", "kill_switch_reason", "consecutive_losses"]
        )
        messages.success(request, "Kill switch reset. AutoTrade can resume.")
    return redirect("autotrade:settings")


# ── Manual exit ───────────────────────────────────────────────────────────────


@login_required
@require_POST
def manual_exit(request, trade_id):
    try:
        trade = AutoTrade.objects.get(id=trade_id, user=request.user, status="OPEN")
    except AutoTrade.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Trade not found."})

    exit_ok, exit_reason = _manual_exit_allowed_now()
    if not exit_ok:
        return JsonResponse({"ok": False, "error": exit_reason}, status=400)

    if trade.paper_trade:
        from .tasks import _ltp_from_cache

        ltp = _ltp_from_cache(trade.index, trade.strike, trade.option_type)
        if not ltp:
            return JsonResponse(
                {"ok": False, "error": "Live price unavailable. Exit was not completed."},
                status=409,
            )
        exit_price = float(ltp)
    else:
        try:
            from .tasks import _execute_live_market_exit, _ltp_for_trade

            ltp = _ltp_for_trade(trade)
            if not ltp:
                return JsonResponse(
                    {"ok": False, "error": "Live price unavailable. Exit was not completed."},
                    status=409,
                )
            exit_price = float(ltp)
            _execute_live_market_exit(trade, exit_price)
        except Exception as exc:
            return JsonResponse({"ok": False, "error": str(exc)})

    # P&L consistency: any confirmed T1 half already sits in trade.pnl; close
    # only the remaining open quantity (remaining_open_qty handles partial T1
    # fills precisely, not just the floor-half rule).
    if trade.paper_trade:
        from .services.paper_fill import exit_fill

        exit_price = exit_fill(exit_price, {}, "MANUAL") or exit_price     # sells at the bid
    remaining_qty = trade.remaining_open_qty()
    pnl = round(float(trade.pnl) + (exit_price - float(trade.entry_price)) * remaining_qty, 2)
    trade.status = "CLOSED"
    trade.exit_price = exit_price
    trade.exit_reason = "MANUAL"
    trade.pnl = pnl
    trade.closed_at = timezone.now()
    trade.apply_net_pnl()      # manual closes left net_pnl NULL/0 (₹30,175 hidden, 30 Sep–9 Oct)
    trade.save()

    # Restore virtual balance for paper trades
    if trade.paper_trade:
        try:
            profile = _get_or_create_profile(request.user)
            cost = float(trade.entry_price) * trade.quantity
            profile.virtual_balance = round(
                float(profile.virtual_balance) + cost + pnl, 2
            )
            profile.daily_pnl = round(float(profile.daily_pnl) + pnl, 2)
            profile.save(update_fields=["virtual_balance", "daily_pnl"])
        except Exception:
            pass

    return JsonResponse({"ok": True, "pnl": pnl, "exit_price": exit_price})


# ── Live Positions Cockpit ─────────────────────────────────────────────────────


def _strategy_label_from_ref(signal_ref: str) -> str:
    """Human label for the strategy that opened a trade, from its signal_ref.

    Thin wrapper — the ref formats are parsed in signal_tracking so the P&L
    book, the journal and the signal panel all agree on one taxonomy.
    """
    from .signal_tracking import engine_label_from_ref

    return engine_label_from_ref(signal_ref)


def _group_key_from_trade(t):
    # Only aggregate rows whose exact contract identity is known to match.
    # Legacy rows without either identity stay separate; same strike/type can
    # refer to different expiries and must never be presented as one position.
    contract_identity = (
        str(t.instrument_token or ""),
        str(t.expiry or ""),
    )
    if not any(contract_identity):
        contract_identity = ("unverified-row", str(t.pk))
    return (
        t.index,
        int(t.strike),
        str(t.option_type).upper(),
        contract_identity,
        bool(t.paper_trade),
        t.product_type or "MIS",
    )


def _group_open_trade_objects(trades):
    """Present same-contract open rows as one broker-style net position."""
    grouped = {}
    for t in trades:
        grouped.setdefault(_group_key_from_trade(t), []).append(t)

    out = []
    for rows in grouped.values():
        primary = rows[0]
        qty = sum(int(r.remaining_open_qty()) for r in rows)
        if qty <= 0:
            out.append(primary)
            continue

        primary.member_ids = ",".join(str(r.id) for r in rows)
        primary.member_count = len(rows)
        primary.lots = sum(int(r.lots or 0) for r in rows)
        primary.quantity = qty
        primary.entry_price = round(
            sum(float(r.entry_price or 0) * int(r.remaining_open_qty()) for r in rows) / qty,
            2,
        )
        primary.sl_price = round(
            sum(float(r.trailing_sl_price or r.sl_price or 0) * int(r.remaining_open_qty()) for r in rows) / qty,
            2,
        )
        primary.target_price = round(
            sum(float(r.target_price or 0) * int(r.remaining_open_qty()) for r in rows) / qty,
            2,
        )
        primary.target2_price = round(
            sum(float(getattr(r, "target2_price", None) or float(r.target_price or 0) * 1.25) * int(r.remaining_open_qty()) for r in rows) / qty,
            2,
        )
        live_ltps = [getattr(r, "live_ltp", None) for r in rows]
        primary.live_ltp = next((v for v in live_ltps if v is not None), None)
        pnl_vals = [getattr(r, "live_pnl_rs", None) for r in rows]
        if all(v is not None for v in pnl_vals):
            primary.live_pnl_rs = round(sum(float(v) for v in pnl_vals), 2)
            primary.live_pnl_pts = (
                round(float(primary.live_ltp) - float(primary.entry_price), 2)
                if primary.live_ltp is not None
                else None
            )
            primary.live_pnl_pct = (
                round(primary.live_pnl_pts / float(primary.entry_price) * 100, 2)
                if primary.live_pnl_pts is not None and float(primary.entry_price)
                else None
            )
            primary.is_profit = primary.live_pnl_rs >= 0
        else:
            primary.live_pnl_rs = primary.live_pnl_pts = primary.live_pnl_pct = None
            primary.is_profit = False

        primary.half_exited = any(bool(getattr(r, "half_exited", False)) for r in rows)
        trailing = [float(r.trailing_sl_price) for r in rows if r.trailing_sl_price]
        primary.trailing_sl_price = max(trailing) if trailing else None
        strategy_label = getattr(primary, "strategy_label", None) or _strategy_label_from_ref(primary.signal_ref)
        primary.strategy_label = strategy_label if len(rows) == 1 else f"{strategy_label} · {len(rows)} orders"
        span = float(primary.target2_price or 0) - float(primary.sl_price or 0)
        bar_ltp = 0 if primary.live_ltp is None else float(primary.live_ltp)
        if span > 0:
            primary.span_pct = round(min(100, max(0, (bar_ltp - float(primary.sl_price)) / span * 100)), 1)
            primary.entry_pos = round(min(100, max(0, (float(primary.entry_price) - float(primary.sl_price)) / span * 100)), 1)
            primary.t1_pos = round(min(100, max(0, (float(primary.target_price) - float(primary.sl_price)) / span * 100)), 1)
        else:
            primary.span_pct, primary.entry_pos, primary.t1_pos = 0, 0, 100
        out.append(primary)
    return out


def _position_group_key(p):
    contract_identity = (
        str(p.get("instrument_token") or ""),
        str(p.get("expiry") or ""),
    )
    if not any(contract_identity):
        contract_identity = ("unverified-row", str(p["id"]))
    return (
        p["index"],
        int(p["strike"]),
        str(p["option_type"]).upper(),
        contract_identity,
        bool(p["paper_trade"]),
        p.get("product_type") or "MIS",
    )


def _group_position_dicts(positions):
    grouped = {}
    for p in positions:
        grouped.setdefault(_position_group_key(p), []).append(p)

    out = []
    for rows in grouped.values():
        primary = dict(rows[0])
        qty = sum(int(r.get("quantity") or 0) for r in rows)
        if qty <= 0:
            out.append(primary)
            continue
        primary["member_ids"] = [int(r["id"]) for r in rows]
        primary["member_count"] = len(rows)
        primary["lots"] = sum(int(r.get("lots") or 0) for r in rows)
        primary["quantity"] = qty
        primary["entry_price"] = round(sum(float(r["entry_price"]) * int(r["quantity"]) for r in rows) / qty, 2)
        primary["sl_price"] = round(sum(float(r["sl_price"]) * int(r["quantity"]) for r in rows) / qty, 2)
        primary["target_price"] = round(sum(float(r["target_price"]) * int(r["quantity"]) for r in rows) / qty, 2)
        primary["target2_price"] = round(sum(float(r["target2_price"]) * int(r["quantity"]) for r in rows) / qty, 2)
        primary["ltp"] = next((r.get("ltp") for r in rows if r.get("ltp") is not None), None)
        if all(r.get("pnl_rs") is not None for r in rows):
            primary["pnl_rs"] = round(sum(float(r["pnl_rs"]) for r in rows), 2)
            primary["pnl_pts"] = round(float(primary["ltp"]) - primary["entry_price"], 2) if primary["ltp"] is not None else None
            primary["pnl_pct"] = round(primary["pnl_pts"] / primary["entry_price"] * 100, 2) if primary["pnl_pts"] is not None and primary["entry_price"] else None
        else:
            primary["pnl_rs"] = primary["pnl_pts"] = primary["pnl_pct"] = None
        primary["is_profit"] = primary["pnl_rs"] is not None and primary["pnl_rs"] >= 0
        primary["half_exited"] = any(bool(r.get("half_exited")) for r in rows)
        trails = [float(r["trailing_sl"]) for r in rows if r.get("trailing_sl")]
        primary["trailing_sl"] = max(trails) if trails else None
        primary["strategy_label"] = primary["strategy_label"] if len(rows) == 1 else f"{primary['strategy_label']} · {len(rows)} orders"
        primary["greeks"] = {
            "delta": round(sum((r.get("greeks") or {}).get("delta", 0) or 0 for r in rows), 3),
            "theta": round(sum((r.get("greeks") or {}).get("theta", 0) or 0 for r in rows), 2),
            "vega": round(sum((r.get("greeks") or {}).get("vega", 0) or 0 for r in rows), 2),
        }
        primary["greeks_available"] = all(r.get("greeks_available") for r in rows)
        out.append(primary)
    return out


def _trade_row(t, ltp=None):
    """One trade in the shared trade-table format (P&L Book, Orders, Open
    Trades): opened / contract / qty / buy / closed / sell / spent /
    received / P&L / status. Open trades are marked to ``ltp`` when a genuine
    quote is given (P&L includes any T1 half already booked)."""
    import pytz as _pz

    ist = _pz.timezone("Asia/Kolkata")
    entry = float(t.entry_price or 0)
    qty = t.quantity or 0
    spent = round(entry * qty, 2)
    is_open = t.status == "OPEN"
    if is_open:
        pnl = (
            round((float(ltp) - entry) * t.remaining_open_qty() + float(t.pnl or 0), 2)
            if ltp else None
        )
        received = None
        sell = round(float(ltp), 2) if ltp else None
    else:
        pnl = round(float(t.pnl or 0), 2)
        received = round(spent + pnl, 2)
        sell = float(t.exit_price) if t.exit_price is not None else None
    return {
        "id": t.pk,
        "entry_time": t.created_at.astimezone(ist).strftime("%d %b %H:%M") if t.created_at else "—",
        "exit_time": t.closed_at.astimezone(ist).strftime("%d %b %H:%M") if t.closed_at else "",
        "entry_day": t.created_at.astimezone(ist).date() if t.created_at else None,
        "contract": f"{t.index} {t.strike} {t.option_type}",
        "contract_base": f"{t.index} {t.strike}",   # the side shows as its own badge
        "option_type": t.option_type,
        "paper": t.paper_trade,
        "strategy": _strategy_label_from_ref(t.signal_ref),
        "qty": qty,
        "entry_price": entry,
        "exit_price": sell,
        "spent": spent,
        "received": received,
        "pnl": pnl,
        "pnl_pct": round(pnl / spent * 100, 1) if (pnl is not None and spent) else None,
        "is_open": is_open,
        "status_label": "Open" if is_open else (t.exit_reason or t.status.title()),
        # Best open profit the trade reached (monitor's max_favorable_ltp), so a
        # closed row shows what was on the table vs what was banked.
        "peak_pnl": (
            round((float(t.max_favorable_ltp) - entry) * qty)
            if (not is_open and t.max_favorable_ltp and float(t.max_favorable_ltp) > entry and qty)
            else None
        ),
        "legs": [],
    }


def _with_trade_money(trades):
    """Attach spent / received (₹) to closed trades for the history tables:
    spent = entry × qty; received = spent + realised P&L (a T1 half sold
    earlier is already inside pnl)."""
    for t in trades:
        t.spent_rs = round(float(t.entry_price or 0) * (t.quantity or 0), 2)
        t.received_rs = round(t.spent_rs + float(t.pnl or 0), 2)
    return trades


@login_required
@ensure_csrf_cookie
def positions_page(request):
    import pytz

    _IST = pytz.timezone("Asia/Kolkata")
    profile = _get_or_create_profile(request.user)

    open_qs = AutoTrade.objects.filter(user=request.user, status="OPEN").select_related(
        "user", "deployment"
    ).order_by("-created_at")
    open_rows = list(open_qs)
    closed_qs = AutoTrade.objects.filter(user=request.user, status="CLOSED").select_related(
        "user"
    ).order_by("-closed_at")[:15]

    try:
        from .tasks import _ltp_for_trade

        for t in open_rows:
            ltp = _ltp_for_trade(t)
            _quote_meta = getattr(t, "_last_quote_meta", {})
            entry = float(t.entry_price)
            sl = float(t.trailing_sl_price or t.sl_price)
            # The position card edits and plots the stop currently enforced by
            # the monitor/broker, not the original pre-trail stop.
            t.sl_price = sl
            tgt = float(t.target_price)
            tgt2 = float(getattr(t, "target2_price", None) or (tgt * 1.25))
            # Provenance (same canonical pipeline as api_live_positions) —
            # synthetic/missing quotes are never labelled LIVE.
            _prov_ltp, _prov_status, _prov_source, _prov_age = _position_provenance(
                t, ltp=ltp, quote_meta=_quote_meta
            )
            t.quote_status = _prov_status or "UNAVAILABLE"
            t.quote_source = _prov_source or ""
            t.quote_age_s = _prov_age
            if ltp:
                ltp = float(ltp)
                pnl_pts = round(ltp - entry, 2)
                pnl_rs = round(pnl_pts * t.remaining_open_qty(), 2)
                pnl_pct = round(pnl_pts / entry * 100, 2) if entry else 0
                t1_dist = tgt - entry
                progress = (
                    int(min(100, max(-100, (ltp - entry) / t1_dist * 100)))
                    if t1_dist
                    else 0
                )
                sl_dist_pct = round((ltp - sl) / sl * 100, 1) if sl else 0
                t1_dist_pct = round((tgt - ltp) / ltp * 100, 1) if ltp else 0
                t.live_ltp = round(ltp, 2)
                t.live_pnl_pts = pnl_pts
                t.live_pnl_rs = pnl_rs
                t.live_pnl_pct = pnl_pct
                t.is_profit = pnl_rs >= 0
            else:
                # No genuine quote → show honest "LTP unavailable", never
                # fabricate entry as a live mark (matches the React UI).
                t.live_ltp = None
                t.live_pnl_pts = None
                t.live_pnl_rs = None
                t.live_pnl_pct = None
                progress = sl_dist_pct = t1_dist_pct = 0
                t.is_profit = False
            t.live_progress = progress
            t.sl_dist_pct = sl_dist_pct
            t.t1_dist_pct = t1_dist_pct
            t.target2_price = tgt2
            t.created_ist = (
                t.created_at.astimezone(_IST).strftime("%H:%M IST")
                if t.created_at
                else ""
            )
            # Cash out for the whole position, and what the still-open qty is
            # worth at the live mark (None without a genuine quote).
            t.spent_rs = round(entry * (t.quantity or 0), 2)
            t.value_now_rs = (
                round(t.live_ltp * t.remaining_open_qty(), 2) if t.live_ltp is not None else None
            )
            t.strategy_label = _strategy_label_from_ref(t.signal_ref)
            # Two-sided progress: position of LTP/entry/T1 on the SL→T2 span,
            # so the bar shows the whole risk range instead of only entry→T1.
            _span = tgt2 - sl
            _bar_ltp = 0 if t.live_ltp is None else t.live_ltp
            if _span > 0:
                t.span_pct = round(min(100, max(0, (_bar_ltp - sl) / _span * 100)), 1)
                t.entry_pos = round(min(100, max(0, (entry - sl) / _span * 100)), 1)
                t.t1_pos = round(min(100, max(0, (tgt - sl) / _span * 100)), 1)
            else:
                t.span_pct, t.entry_pos, t.t1_pos = 0, 0, 100
    except Exception:
        for t in open_rows:
            t.live_ltp = None
            t.live_pnl_rs = t.live_pnl_pts = t.live_pnl_pct = None
            t.live_progress = 0
            t.sl_dist_pct = t.t1_dist_pct = 0
            t.is_profit = False
            t.quote_status = "UNAVAILABLE"
            t.quote_source = ""
            t.quote_age_s = None
            t.target2_price = float(t.target_price) * 1.25
            t.created_ist = ""
            t.strategy_label = _strategy_label_from_ref(t.signal_ref)
            t.span_pct, t.entry_pos, t.t1_pos = 0, 0, 100

    grouped_open_trades = _group_open_trade_objects(open_rows)
    total_invested = sum(
        float(t.entry_price) * t.remaining_open_qty() for t in open_rows
    )

    # Running P&L must be the TRUE day number: booked (closed trades today +
    # T1 partials already banked on open trades) + unrealized on what's still
    # held. It previously showed only open-trade unrealized, while "Booked"
    # read profile.daily_pnl which partial bookings never touch — the two
    # KPIs didn't reconcile with the position cards.
    _pp_today = timezone.localdate()
    booked_closed = sum(
        float(t.pnl or 0)
        for t in AutoTrade.objects.filter(
            user=request.user, status="CLOSED", closed_at__date=_pp_today
        )
    )
    booked_partials = sum(
        float(t.pnl or 0) for t in open_rows if getattr(t, "half_exited", False)
    )
    booked_today = round(booked_closed + booked_partials, 2)

    rough_known = all(getattr(t, "live_ltp", None) is not None for t in open_rows) if open_rows else True
    if rough_known:
        unreal = 0.0
        for t in open_rows:
            _rem = t.remaining_open_qty()
            _ltp = float(getattr(t, "live_ltp", 0) or t.entry_price)
            unreal += (_ltp - float(t.entry_price)) * _rem
        total_pnl_rs = round(booked_today + unreal, 2)
        total_pnl_pct = (
            round(total_pnl_rs / total_invested * 100, 2) if total_invested else 0
        )
    else:
        # One or more positions have no genuine quote → don't report a
        # fabricated portfolio number (same policy as the JSON API).
        unreal = None
        total_pnl_rs = None
        total_pnl_pct = None
    _log_positions_pnl_summary(
        request.user.pk,
        open_count=len(open_rows),
        invested=total_invested,
        booked=booked_today,
        unrealized=unreal,
        total=total_pnl_rs,
        missing_ids=[t.pk for t in open_rows if t.live_ltp is None],
    )

    # mode
    broker_connected = bool(
        (profile.broker == "upstox" and profile.upstox_access_token)
        or (profile.broker == "kite" and profile.kite_access_token)
        or (profile.broker == "dhan" and profile.dhan_access_token)
    )
    _has_live_open = any(not t.paper_trade for t in open_rows)
    _has_paper_open = any(t.paper_trade for t in open_rows)
    if _has_live_open and _has_paper_open:
        _mode = "mixed"
    elif _has_live_open:
        _mode = "live"
    elif _has_paper_open:
        _mode = "paper"
    elif profile.enabled and broker_connected:
        _mode = "paper" if profile.paper_mode else "live"
    else:
        _mode = "manual"

    return render(
        request,
        "autotrade/positions.html",
        {
            "active_nav": "positions",
            "profile": profile,
            "open_trades": grouped_open_trades,
            "closed_trades": _with_trade_money(list(closed_qs)),
            "closed_trade_groups": [
                {"day": None, "label": "", "is_today": False, "pnl": None,
                 "trades": [_trade_row(t) for t in closed_qs]}
            ] if closed_qs else [],
            "summary": {
                "total_invested": round(total_invested, 2),
                "total_pnl_rs": round(total_pnl_rs, 2) if total_pnl_rs is not None else None,
                "total_pnl_pct": total_pnl_pct,
                "open_count": len(grouped_open_trades),
                "paper_count": sum(1 for t in grouped_open_trades if t.paper_trade),
                "live_count": sum(1 for t in grouped_open_trades if not t.paper_trade),
                "today_pnl": booked_today,
            },
            "mode": _mode,
            "perf": _positions_performance(request),
            "broker_card": _broker_card_enabled(profile),
        },
    )


def _broker_card_enabled(profile):
    try:
        from .services.broker_account import is_connected

        return is_connected(profile)
    except Exception:
        return False


def _positions_performance(request):
    """Closed-trade performance + lessons for the Open Trades page
    (services/performance.py). ``?period=today|7d|30d``; never breaks the page."""
    try:
        from .services.performance import compute

        return compute(request.user, request.GET.get("period", "7d"))
    except Exception as exc:
        logger.warning("positions performance failed: %s", exc)
        return None


_PSTATE_NORM = {
    "VALIDATING": "WORKING",
    "SUBMITTING": "WORKING",
    "ACCEPTED": "WORKING",
    "PARTIALLY_FILLED": "PARTIAL",
    "PARTIAL": "PARTIAL",
    "FILLED": "FILLED",
    "UNKNOWN": "UNKNOWN",
    "REJECTED": "REJECTED",
    "CANCELLED": "CANCELLED",
    "FAILED": "FAILED",
}


def _norm_order_state(raw: str) -> str:
    return _PSTATE_NORM.get(str(raw or "").upper(), str(raw or "FILLED").upper())


@login_required
def orders_page(request):
    """Orders ledger — every executed order leg (entry, T1 book, final exit)
    for the user's auto-trades, with broker order ids, fills and P&L."""
    from datetime import timedelta

    import pytz

    _IST = pytz.timezone("Asia/Kolkata")
    _today = timezone.localdate()

    status_f = (request.GET.get("status") or "").strip().lower()
    mode_f = (request.GET.get("mode") or "").strip().lower()
    scope_f = (request.GET.get("scope") or "").strip().lower()
    q = (request.GET.get("q") or "").strip().lower()

    trades = list(
        AutoTrade.objects.filter(user=request.user)
        .select_related("user", "deployment")
        .order_by("-created_at")[:80]
    )

    # Live marks for OPEN trades — genuinely live quotes only (same policy as
    # positions). A missing quote never fabricates a number.
    ltp_by_trade, prov_by_trade = {}, {}
    try:
        from .tasks import _ltp_for_trade

        for t in trades:
            if t.status == "OPEN":
                ltp_by_trade[t.pk] = _ltp_for_trade(t)
                prov_by_trade[t.pk] = _position_provenance(
                    t,
                    ltp=ltp_by_trade[t.pk],
                    quote_meta=getattr(t, "_last_quote_meta", {}),
                )
    except Exception:
        pass

    def _ist(time_iso):
        if not time_iso:
            return "", "", "", ""
        ist = time_iso.astimezone(_IST)
        return (
            ist.strftime("%Y-%m-%d %H:%M:%S"),
            ist.strftime("%d %b,%H:%M"),
            ist.strftime("%Y-%m-%d"),
            ist.strftime("%a, %d %b %Y"),
        )

    rows = []
    for t in trades:
        entry = float(t.entry_price)
        qty = t.quantity
        fmt = f"{t.index} {t.strike} {t.option_type}"
        is_open = t.status == "OPEN"
        prov = (prov_by_trade.get(t.pk) or (None, "UNAVAILABLE", "", None))
        ltpx = ltp_by_trade.get(t.pk)

        # ── ENTRY order leg (BUY) ─────────────────────────────────────────
        et = t.entry_quote_observed_at or t.created_at
        state = t.execution_state or ("FILLED" if t.status in ("OPEN", "CLOSED") else t.status)
        unreal = None
        if is_open and ltpx:
            unreal = round((float(ltpx) - entry) * t.remaining_open_qty(), 2)
        iso, short, day_key, day_label = _ist(et)
        rows.append({
            "kind": "ENTRY", "side": "BUY", "sort_time": et,
            "time_iso": iso, "time_short": short, "day_key": day_key,
            "day_label": day_label, "is_short": bool(day_key and et.astimezone(_IST).date() == _today),
            "instrument": fmt, "strike": t.strike, "expiry": t.expiry or "",
            "expiry_label": (t.expiry or "").strftime("%d %b %y") if t.expiry else "—",
            "qty": qty, "fill_qty": t.fill_qty_actual,
            "price": entry, "ltp": round(float(ltpx), 2) if is_open and ltpx else None,
            "prov_status": prov[1], "state": _norm_order_state(state),
            "order_id": t.buy_order_id, "trade_id": t.pk,
            "paper": t.paper_trade, "trade_status": t.status,
            "exit_reason": "", "pnl_rs": None, "unreal_rs": unreal,
            "strategy": _strategy_label_from_ref(t.signal_ref),
            "sl_price": float(t.sl_price) if t.sl_price else None,
            "tgt_price": float(t.target_price) if t.target_price else None,
            "is_expiry_day": bool(t.expiry and day_key == t.expiry.isoformat()),
        })

        # ── T1 partial exit leg (SELL half / broker-confirmed fill) ───────
        has_t1 = bool(t.t1_exit_state or t.t1_exit_order_id or t.half_exited)
        if has_t1:
            t1qty = t.t1_exit_fill_qty_actual or (qty // 2)
            t1px = (
                float(t.t1_exit_fill_price_actual)
                if t.t1_exit_fill_price_actual is not None
                else None
            )
            t1pnl = None
            if t1px is not None and t.t1_exit_fill_qty_actual:
                t1pnl = round((t1px - entry) * t.t1_exit_fill_qty_actual, 2)
            elif t.half_exited and t1qty > 0:
                # Legacy paper T1 fills were booked into AutoTrade.pnl but did
                # not persist their own fill fields. Recover that leg from the
                # aggregate: for a closed trade, subtract the final-leg P&L.
                t1pnl = float(t.pnl or 0)
                if t.status == "CLOSED" and t.exit_price is not None:
                    t1pnl -= (
                        float(t.exit_price) - entry
                    ) * t.remaining_open_qty()
                t1pnl = round(t1pnl, 2)
                t1px = round(entry + t1pnl / t1qty, 2)
            t1st = t.t1_exit_state or (
                "FILLED"
                if (t.t1_exit_fill_qty_actual and t1px is not None) or t.half_exited
                else "UNKNOWN"
            )
            # Older paper T1 bookings never stored their time — show it as
            # unknown (sorted just after the entry), never as the entry time.
            t1_time_known = t.t1_exit_submitted_at is not None
            t1time = t.t1_exit_submitted_at or (t.created_at + timedelta(seconds=1))
            iso1, short1, day_key1, day_label1 = _ist(t1time)
            rows.append({
                "kind": "EXIT_T1", "side": "SELL", "sort_time": t1time,
                "time_iso": iso1, "time_short": short1, "day_key": day_key1,
                "day_label": day_label1, "is_short": bool(day_key1 and t1time.astimezone(_IST).date() == _today),
                "instrument": fmt, "strike": t.strike, "expiry": t.expiry or "",
                "expiry_label": (t.expiry or "").strftime("%d %b %y") if t.expiry else "—",
                "qty": t1qty,
                "fill_qty": t.t1_exit_fill_qty_actual or (t1qty if t.half_exited else None),
                "price": t1px, "ltp": None, "prov_status": "",
                "state": _norm_order_state(t1st), "order_id": t.t1_exit_order_id,
                "trade_id": t.pk, "paper": t.paper_trade, "trade_status": t.status,
                "exit_reason": "T1 BOOK", "pnl_rs": t1pnl, "unreal_rs": None,
                "time_unknown": not t1_time_known,
                "strategy": _strategy_label_from_ref(t.signal_ref),
                "sl_price": float(t.sl_price) if t.sl_price else None,
                "tgt_price": float(t.target_price) if t.target_price else None,
                "is_expiry_day": bool(t.expiry and day_key1 == t.expiry.isoformat()),
            })

        # ── Final exit order leg (SELL remaining) ─────────────────────────
        if t.status == "CLOSED":
            exqty = t.remaining_open_qty() if has_t1 else t.quantity
            exqty = max(int(exqty), 1)
            expx = float(t.exit_price) if t.exit_price else None
            expnl = round((expx - entry) * exqty, 2) if expx is not None else None
            etime = t.closed_at or t.created_at
            iso2, short2, day_key2, day_label2 = _ist(etime)
            reason = t.exit_reason or "EXIT"
            rows.append({
                "kind": "EXIT", "side": "SELL", "sort_time": etime,
                "time_iso": iso2, "time_short": short2, "day_key": day_key2,
                "day_label": day_label2, "is_short": bool(day_key2 and etime.astimezone(_IST).date() == _today),
                "instrument": fmt, "strike": t.strike, "expiry": t.expiry or "",
                "expiry_label": (t.expiry or "").strftime("%d %b %y") if t.expiry else "—",
                "qty": exqty, "fill_qty": exqty,
                "price": expx, "ltp": None, "prov_status": "",
                "state": "FILLED", "order_id": t.sl_order_id or t.buy_order_id,
                "trade_id": t.pk, "paper": t.paper_trade, "trade_status": t.status,
                "exit_reason": reason, "pnl_rs": expnl, "unreal_rs": None,
                "strategy": _strategy_label_from_ref(t.signal_ref),
                "sl_price": float(t.sl_price) if t.sl_price else None,
                "tgt_price": float(t.target_price) if t.target_price else None,
                "is_expiry_day": bool(t.expiry and day_key2 == t.expiry.isoformat()),
            })

    # ── Money per leg and per trade ───────────────────────────────────────
    # amount = cash that leg moved (BUY paid / SELL received). Trade totals:
    # spent = entry × qty; received = spent + realised P&L (includes a T1
    # half already sold). Open trades have no "received" yet.
    _trade_money = {}
    for t in trades:
        _sp = round(float(t.entry_price or 0) * (t.quantity or 0), 2)
        _et = t.created_at.astimezone(_IST).strftime("%d %b %H:%M") if t.created_at else "—"
        _xt = t.closed_at.astimezone(_IST).strftime("%d %b %H:%M") if t.closed_at else "—"
        _trade_money[t.pk] = {
            "trade_spent": _sp,
            "trade_received": round(_sp + float(t.pnl or 0), 2) if t.status == "CLOSED" else None,
            "trade_pnl": round(float(t.pnl or 0), 2) if t.status == "CLOSED" else None,
            "trade_entry_time": _et,
            "trade_exit_time": _xt,
        }
    for r in rows:
        _q = r["fill_qty"] if r["fill_qty"] is not None else r["qty"]
        r["amount"] = round(float(r["price"]) * _q, 2) if r["price"] and _q else None
        # Signed cash flow: money out on BUY, money in on SELL.
        r["amount_signed"] = (
            None if r["amount"] is None else (-r["amount"] if r["side"] == "BUY" else r["amount"])
        )
        r.update(_trade_money.get(r["trade_id"], {}))

    # ── Filters ───────────────────────────────────────────────────────────
    if status_f == "open":
        rows = [r for r in rows if r["trade_status"] == "OPEN"]
    elif status_f == "closed":
        rows = [r for r in rows if r["trade_status"] == "CLOSED"]
    if mode_f == "paper":
        rows = [r for r in rows if r["paper"]]
    elif mode_f == "live":
        rows = [r for r in rows if not r["paper"]]
    if scope_f == "today":
        rows = [r for r in rows if r["is_short"]]
    if q:
        rows = [
            r for r in rows
            if q in r["instrument"].lower()
            or q in str(r["order_id"]).lower()
            or q in r["strategy"].lower()
        ]

    rows.sort(
        key=lambda r: (r["sort_time"] is None, r["sort_time"] or timezone.now()),
        reverse=True,
    )

    day_groups = []
    for row in rows:
        if not day_groups or day_groups[-1]["day_key"] != row["day_key"]:
            day_groups.append({
                "day_key": row["day_key"],
                "label": "Today" if row["is_short"] else row["day_label"],
                "is_today": row["is_short"],
                "orders": [],
                "booked_pnl": 0,
                "booked_legs": 0,
            })
        group = day_groups[-1]
        group["orders"].append(row)
        if row["pnl_rs"] is not None:
            group["booked_pnl"] += row["pnl_rs"]
            group["booked_legs"] += 1
    for group in day_groups:
        group["booked_pnl"] = round(group["booked_pnl"], 2)

    # ── Trade view: one row per trade, same columns as the P&L Book; each
    # trade carries its order legs (entry / T1 / exit) as expandable detail.
    _legs_by_trade = {}
    for r in rows:
        _legs_by_trade.setdefault(r["trade_id"], []).append(r)
    trade_groups = []
    for t in trades:  # newest first
        legs = _legs_by_trade.get(t.pk)
        if not legs:
            continue  # every leg filtered out
        tr = _trade_row(t, ltp_by_trade.get(t.pk))
        tr["legs"] = sorted(legs, key=lambda r: r["sort_time"] or timezone.now())
        day = tr["entry_day"]
        if not trade_groups or trade_groups[-1]["day"] != day:
            trade_groups.append({
                "day": day,
                "label": "Today" if day == _today else (day.strftime("%a, %d %b %Y") if day else "—"),
                "is_today": day == _today,
                "trades": [],
                "pnl": 0.0,
            })
        trade_groups[-1]["trades"].append(tr)
        if tr["pnl"] is not None and not tr["is_open"]:
            trade_groups[-1]["pnl"] += tr["pnl"]
    for g in trade_groups:
        g["pnl"] = round(g["pnl"], 2)

    # ── KPIs ──────────────────────────────────────────────────────────────
    today_rows = [r for r in rows if r["is_short"]]
    filled_today = sum(1 for r in today_rows if r["state"] == "FILLED")
    booked_pnl = sum(r["pnl_rs"] or 0 for r in rows if r["pnl_rs"] is not None)
    unreal_pnl = sum(r["unreal_rs"] or 0 for r in rows if r["unreal_rs"] is not None)
    booked_today = sum(r["pnl_rs"] or 0 for r in today_rows if r["pnl_rs"] is not None)
    working = [r for r in rows if r["state"] in ("WORKING", "PARTIAL", "UNKNOWN")]
    open_orders = [r for r in rows if r["trade_status"] == "OPEN"]
    filled = [r for r in rows if r["state"] == "FILLED"]
    paper_open = sum(1 for r in open_orders if r["paper"])
    live_open = len(open_orders) - paper_open
    invested = sum(
        float(t.entry_price) * t.remaining_open_qty()
        for t in trades if t.status == "OPEN"
    )

    _open_now = [t for t in trades if t.status == "OPEN"]
    if _open_now and all(t.paper_trade for t in _open_now):
        _mode = "paper"
    elif _open_now and not any(t.paper_trade for t in _open_now):
        _mode = "live"
    else:
        _mode = "mixed"

    return render(
        request,
        "autotrade/orders.html",
        {
            "active_nav": "orders",
            "orders": rows,
            "day_groups": day_groups,
            "trade_groups": trade_groups,
            "trade_count": len(trades),
            "filters": {
                "status": status_f, "mode": mode_f, "scope": scope_f, "q": q,
            },
            "kpis": {
                "total": len(rows),
                "open": len(open_orders),
                "working": len(working),
                "filled": len(filled),
                "filled_today": filled_today,
                "booked_today": round(booked_today, 2),
                "booked_pnl": round(booked_pnl, 2),
                "unreal_pnl": round(unreal_pnl, 2),
                "net_pnl": round(booked_pnl + unreal_pnl, 2),
                "invested": round(invested, 2),
                "paper_open": paper_open,
                "live_open": live_open,
            },
            "mode": _mode,
        },
    )


def _position_provenance(trade, *, ltp=None, quote_meta=None):
    """(ltp, quote_status, quote_source, quote_age_s) for one position.

    Canonical liveprice:{instrument} first; genuine data_cache chain second.
    Synthetic / missing / stale data is never labelled LIVE and returns a
    safe (None, STATUS, source, None) tuple — positions may not fabricate LTP.
    """
    if ltp is not None:
        return (
            float(ltp),
            "LIVE",
            str((quote_meta or {}).get("source") or (quote_meta or {}).get("data_source") or "verified feed"),
            round(float(quote_meta["age_s"]), 2)
            if (quote_meta or {}).get("age_s") is not None
            else None,
        )

    if quote_meta is None:
        # Direct helper callers may request a status probe. Position refresh
        # callers pass quote_meta (even when empty) to prevent a second read
        # from showing LIVE after the accepted-price lookup failed.
        try:
            instrument_key = trade.instrument_token
            if not instrument_key:
                from .services.instrument_lookup import get_instrument_key

                instrument_key, _ = get_instrument_key(
                    trade.index, trade.strike, trade.option_type
                )
            if instrument_key:
                from .services.quote_gate import get_live_quote

                dec = get_live_quote(instrument_key, trade.index)
                if dec.allowed:
                    return (
                        dec.ltp,
                        "LIVE",
                        dec.source,
                        round(dec.age_s, 2) if dec.age_s is not None else None,
                    )
        except Exception:
            pass
    try:
        from optionchain import data_cache as dc

        cached = dc.get(trade.index) or {}
        if str(cached.get("source") or "").lower() == "synthetic":
            return None, "SYNTHETIC", "synthetic", None
        age = dc.get_age(trade.index)
        source = str(cached.get("source") or "").lower()
        if not cached or age is None or float(age) > 180:
            return (
                None,
                "STALE" if cached and age is not None else "UNAVAILABLE",
                source or "",
                round(float(age), 2) if age is not None else None,
            )
        if source not in {"upstox", "angelone"}:
            return None, "SYNTHETIC" if source == "synthetic" else "UNAVAILABLE", source, round(float(age), 2)
        chain = cached.get("chain") or {}
        row = (chain or {}).get(trade.strike) or {}
        row_key = row.get(
            "call_instrument_key"
            if str(trade.option_type).upper() == "CE"
            else "put_instrument_key"
        )
        if trade.instrument_token and row_key != trade.instrument_token:
            return None, "UNAVAILABLE", source, round(float(age), 2)
        key = "ce" if str(trade.option_type).upper() == "CE" else "pe"
        # No quote was accepted by _ltp_and_quote for this refresh. A second
        # cache read must not make the card say LIVE while its displayed LTP
        # (and P&L) are unavailable.
        if row.get(key):
            return None, "UNAVAILABLE", source or "", round(float(age), 2)
    except Exception:
        pass
    return None, "UNAVAILABLE", "", None


@login_required
def api_live_positions(request):
    import pytz

    _IST = pytz.timezone("Asia/Kolkata")
    open_qs = AutoTrade.objects.filter(user=request.user, status="OPEN").order_by(
        "-created_at"
    )

    try:
        from .tasks import _ltp_for_trade

        positions = []
        for t in open_qs:
            ltp = _ltp_for_trade(t)
            _quote_meta = getattr(t, "_last_quote_meta", {})
            entry = float(t.entry_price)
            sl = float(t.trailing_sl_price or t.sl_price)
            tgt = float(t.target_price)
            tgt2 = float(getattr(t, "target2_price", None) or (tgt * 1.25))
            is_stale = not ltp  # no genuine quote → stale, NOT entry/0 fabricated
            if ltp:
                ltp = float(ltp)
                pnl_pts = round(ltp - entry, 2)
                pnl_rs = round(pnl_pts * t.remaining_open_qty(), 2)
                pnl_pct = round(pnl_pts / entry * 100, 2) if entry else 0
                t1_dist = tgt - entry
                progress = (
                    int(min(100, max(-100, (ltp - entry) / t1_dist * 100)))
                    if t1_dist
                    else 0
                )
                sl_dist_pct = round((ltp - sl) / sl * 100, 1) if sl else 0
                t1_dist_pct = round((tgt - ltp) / ltp * 100, 1) if ltp else 0
            else:
                ltp = None
                pnl_pts = pnl_rs = pnl_pct = progress = sl_dist_pct = t1_dist_pct = None
            # Compute quick BS Greeks for this position
            _greeks = {}
            _greeks_available = False
            try:
                import math as _m
                from scipy.stats import norm as _norm
                from optionchain import data_cache as _dc

                _market = _dc.get(t.index) or {}
                _market_age = _dc.get_age(t.index)
                _S = float(_market.get("spot") or 0)
                _T = (
                    max((t.expiry - timezone.localdate()).days / 365, 1 / 365)
                    if t.expiry
                    else 0
                )
                _sigma = float(_market.get("vix") or 15) / 100
                _K = float(t.strike)
                _r = 0.07
                if _market_age is not None and float(_market_age) <= 180 and _T > 0 and _S > 0 and _K > 0 and _sigma > 0:
                    _d1 = (_m.log(_S/_K) + (_r + 0.5*_sigma**2)*_T) / (_sigma*_m.sqrt(_T))
                    _d2 = _d1 - _sigma*_m.sqrt(_T)
                    _delta = _norm.cdf(_d1) if t.option_type == "CE" else -_norm.cdf(-_d1)
                    _gamma = _norm.pdf(_d1) / (_S * _sigma * _m.sqrt(_T))
                    _theta = (-(_S * _norm.pdf(_d1) * _sigma) / (2 * _m.sqrt(_T)) - _r * _K * _m.exp(-_r*_T) * (_norm.cdf(_d2) if t.option_type=="CE" else _norm.cdf(-_d2))) / 365
                    _vega = _S * _norm.pdf(_d1) * _m.sqrt(_T) / 100
                    _sign = 1 if getattr(t, "direction", "BUY") != "SELL" else -1
                    _greeks = {
                        "delta": round(_delta * _sign * t.remaining_open_qty(), 3),
                        "gamma": round(_gamma * _sign * t.remaining_open_qty(), 4),
                        "theta": round(_theta * _sign * t.remaining_open_qty(), 2),
                        "vega": round(_vega * _sign * t.remaining_open_qty(), 2),
                    }
                    _greeks_available = True
            except Exception:
                pass

            _prov_ltp, _prov_status, _prov_source, _prov_age = _position_provenance(
                t, ltp=ltp, quote_meta=_quote_meta
            )
            positions.append(
                {
                    "id": t.id,
                    "index": t.index,
                    "strike": t.strike,
                    "option_type": t.option_type,
                    "expiry": t.expiry.isoformat() if t.expiry else "",
                    "instrument_token": t.instrument_token or "",
                    "lots": t.lots,
                    "lot_size": t.lot_size,
                    "quantity": t.remaining_open_qty(),
                    "original_quantity": t.quantity,
                    "entry_price": entry,
                    "ltp": round(ltp, 2) if ltp is not None else None,
                    "is_stale": is_stale,
                    "quote_status": _prov_status,
                    "quote_source": _prov_source,
                    "quote_age_s": _prov_age,
                    "sl_price": float(t.trailing_sl_price or t.sl_price),
                    "target_price": tgt,
                    "target2_price": round(tgt2, 2),
                    "pnl_pts": pnl_pts,
                    "pnl_rs": pnl_rs,
                    "pnl_pct": pnl_pct,
                    "paper_trade": t.paper_trade,
                    "status": t.status,
                    "created_at": (
                        t.created_at.astimezone(_IST).strftime("%H:%M IST")
                        if t.created_at
                        else ""
                    ),
                    "is_profit": pnl_rs is not None and pnl_rs >= 0,
                    "progress_pct": progress,
                    "sl_distance_pct": sl_dist_pct,
                    "t1_distance_pct": t1_dist_pct,
                    "greeks": _greeks,
                    "greeks_available": _greeks_available,
                    "product_type": t.product_type or "MIS",
                    "half_exited": bool(t.half_exited),
                    "trailing_sl": (
                        float(t.trailing_sl_price) if t.trailing_sl_price else None
                    ),
                    "strategy_label": _strategy_label_from_ref(t.signal_ref),
                }
            )
    except Exception:
        logger.exception("Could not build live positions for user %s", request.user.pk)
        return JsonResponse(
            {"ok": False, "error": "Positions refresh failed; existing display was preserved."},
            status=503,
        )

    positions = _group_position_dicts(positions)

    # Compute portfolio-level Greeks
    _greeks_known = all(p.get("greeks_available") for p in positions)
    net_delta = round(sum(p.get("greeks", {}).get("delta", 0) or 0 for p in positions), 3) if _greeks_known else None
    net_theta = round(sum(p.get("greeks", {}).get("theta", 0) or 0 for p in positions), 2) if _greeks_known else None
    net_vega = round(sum(p.get("greeks", {}).get("vega", 0) or 0 for p in positions), 2) if _greeks_known else None

    profile = _get_or_create_profile(request.user)
    total_invested = sum(p["entry_price"] * p["quantity"] for p in positions)

    # True running P&L (same math as positions_page): booked today (closed
    # trades + T1 partials banked on open trades) + unrealized on the
    # remaining open quantity. Each position's pnl_rs already uses that
    # remaining quantity, so do not scale it again here.
    _api_today = timezone.localdate()
    _booked = sum(
        float(t.pnl or 0)
        for t in AutoTrade.objects.filter(
            user=request.user, status="CLOSED", closed_at__date=_api_today
        )
    ) + sum(
        float(t.pnl or 0)
        for t in AutoTrade.objects.filter(
            user=request.user, status="OPEN", half_exited=True
        )
    )
    _known_unreal = all(p["pnl_rs"] is not None for p in positions)
    _unreal = (
        sum(p["pnl_rs"] for p in positions if p["pnl_rs"] is not None)
        if _known_unreal
        else None
    )
    total_pnl_rs = round(_booked + _unreal, 2) if _unreal is not None else None
    _log_positions_pnl_summary(
        request.user.pk,
        open_count=len(positions),
        invested=total_invested,
        booked=_booked,
        unrealized=_unreal,
        total=total_pnl_rs,
        missing_ids=[p["id"] for p in positions if p["pnl_rs"] is None],
    )
    return JsonResponse(
        {
            "positions": positions,
            "summary": {
                "total_invested": round(total_invested, 2),
                "total_pnl_rs": round(total_pnl_rs, 2) if total_pnl_rs is not None else None,
                "total_pnl_pct": (
                    round(total_pnl_rs / total_invested * 100, 2)
                    if total_pnl_rs is not None and total_invested
                    else None
                ),
                "open_count": len(positions),
                "paper_count": sum(1 for p in positions if p["paper_trade"]),
                "live_count": sum(1 for p in positions if not p["paper_trade"]),
                "today_pnl": round(_booked, 2),
            },
            "portfolio": {
                "total_pnl_inr": round(total_pnl_rs, 2) if total_pnl_rs is not None else None,
                "net_delta": net_delta,
                "net_theta": net_theta,
                "net_vega": net_vega,
                "open_count": len(positions),
            },
        }
    )


@login_required
@require_POST
def update_sl(request, trade_id):
    import json
    import math

    try:
        data = json.loads(request.body)
        new_sl = float(data.get("sl", 0))
        trade = AutoTrade.objects.get(id=trade_id, user=request.user, status="OPEN")
        if not math.isfinite(new_sl) or new_sl <= 0:
            return JsonResponse({"ok": False, "error": "Invalid SL"}, status=400)
        old_sl = float(trade.trailing_sl_price or trade.sl_price)
        if new_sl >= float(trade.target_price or 0):
            return JsonResponse(
                {"ok": False, "error": "Stop loss must be below the target."},
                status=400,
            )

        if not trade.paper_trade:
            profile = _get_or_create_profile(request.user)
            from .services.broker_adapter import get_broker_adapter

            adapter = get_broker_adapter(profile)
            old_order_id = trade.sl_order_id
            if old_order_id and not adapter.cancel_order(old_order_id):
                return JsonResponse(
                    {"ok": False, "error": "Existing broker stop could not be cancelled; no change made."},
                    status=502,
                )

            remaining_qty = trade.remaining_open_qty()
            product = trade.product_type or "MIS"
            try:
                new_order_id = adapter.place_sl_sell(
                    trade.instrument_token,
                    remaining_qty,
                    new_sl,
                    round(new_sl * 0.97, 2),
                    product=product,
                )
                if not new_order_id:
                    raise RuntimeError("Broker returned no stop-order ID")
            except Exception as place_error:
                restored_order_id = ""
                if old_order_id:
                    try:
                        restored_order_id = adapter.place_sl_sell(
                            trade.instrument_token,
                            remaining_qty,
                            old_sl,
                            round(old_sl * 0.97, 2),
                            product=product,
                        ) or ""
                    except Exception:
                        logger.exception("Could not restore old SL for trade %s", trade.pk)
                if old_order_id:
                    trade.sl_order_id = restored_order_id
                    trade.sl_verified = bool(restored_order_id)
                    if not restored_order_id:
                        trade.notes = (trade.notes or "") + " | SL REPLACEMENT FAILED; broker stop restore failed; software SL fallback active"
                    trade.save(update_fields=["sl_order_id", "sl_verified", "notes"])
                return JsonResponse(
                    {
                        "ok": False,
                        "error": (
                            "New broker stop was rejected; prior stop was restored."
                            if restored_order_id
                            else "New broker stop failed; verify position protection immediately."
                        ),
                        "detail": str(place_error)[:160],
                    },
                    status=502,
                )

            sl_field = "trailing_sl_price" if trade.trailing_sl_price else "sl_price"
            setattr(trade, sl_field, new_sl)
            trade.sl_order_id = str(new_order_id)
            trade.sl_verified = True
            trade.save(
                update_fields=[sl_field, "sl_order_id", "sl_verified"]
            )
        else:
            sl_field = "trailing_sl_price" if trade.trailing_sl_price else "sl_price"
            setattr(trade, sl_field, new_sl)
            trade.save(update_fields=[sl_field])
        return JsonResponse({"ok": True, "new_sl": new_sl, "old_sl": old_sl})
    except AutoTrade.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Trade not found"})
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)})


@login_required
@require_POST
def update_target(request, trade_id):
    import json

    try:
        data = json.loads(request.body)
        new_target = float(data.get("target", 0))
        trade = AutoTrade.objects.get(id=trade_id, user=request.user, status="OPEN")
        if new_target <= 0:
            return JsonResponse({"ok": False, "error": "Invalid target"})
        old_target = float(trade.target_price)
        trade.target_price = new_target
        trade.save(update_fields=["target_price"])
        return JsonResponse(
            {"ok": True, "new_target": new_target, "old_target": old_target}
        )
    except AutoTrade.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Trade not found"})
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)})


@login_required
@require_POST
def average_position(request, trade_id):
    """Buy more of an open option position and fold it into the same row."""
    import json

    try:
        data = json.loads(request.body or "{}")
    except Exception:
        data = {}

    try:
        add_lots = max(1, min(10, int(data.get("lots") or 1)))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid lot count."}, status=400)

    try:
        trade = AutoTrade.objects.get(id=trade_id, user=request.user, status="OPEN")
    except AutoTrade.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Trade not found."}, status=404)

    if trade.half_exited or trade.t1_exit_fill_qty_actual:
        return JsonResponse(
            {
                "ok": False,
                "error": "Averaging is disabled after partial/T1 exit. Open a fresh position instead.",
            },
            status=400,
        )

    lot_size = int(trade.lot_size or 0)
    if lot_size <= 0:
        return JsonResponse({"ok": False, "error": "Lot size missing for this position."}, status=400)
    add_qty = add_lots * lot_size

    try:
        from .tasks import _ltp_for_trade

        fill_price = float(_ltp_for_trade(trade) or trade.entry_price)
    except Exception:
        fill_price = float(trade.entry_price)

    if fill_price <= 0:
        return JsonResponse({"ok": False, "error": "Live price unavailable."}, status=400)

    profile = _get_or_create_profile(request.user)
    order_id = ""
    cost = round(fill_price * add_qty, 2)

    if trade.paper_trade:
        vbal = float(profile.virtual_balance)
        if vbal < cost:
            return JsonResponse(
                {"ok": False, "error": f"Insufficient virtual balance ₹{vbal:,.0f}. Need ₹{cost:,.0f}."},
                status=400,
            )
        profile.virtual_balance = round(vbal - cost, 2)
        profile.save(update_fields=["virtual_balance"])
    else:
        if not profile.upstox_access_token:
            return JsonResponse({"ok": False, "error": "Upstox not connected."}, status=400)
        instrument_key = trade.instrument_token
        if not instrument_key:
            from .services.instrument_lookup import get_instrument_key

            instrument_key, _lot = get_instrument_key(trade.index, trade.strike, trade.option_type)
        if not instrument_key:
            return JsonResponse({"ok": False, "error": "Instrument token unavailable."}, status=400)

        from .services.upstox_orders import UpstoxOrderService

        svc = UpstoxOrderService(profile.upstox_access_token)
        result = svc.place_market_buy(
            instrument_key,
            add_qty,
            product="D" if trade.product_type == "NRML" else "I",
        )
        if result.get("status") != "success":
            err = result.get("errors") or result.get("message", "Order failed")
            return JsonResponse({"ok": False, "error": str(err)}, status=502)
        order_id = result.get("order_id") or result.get("data", {}).get("order_id") or ""

    old_qty = int(trade.quantity or 0)
    old_entry = float(trade.entry_price or 0)
    old_sl = float(trade.sl_price or 0)
    old_target = float(trade.target_price or 0)
    new_qty = old_qty + add_qty
    new_entry = round(((old_entry * old_qty) + (fill_price * add_qty)) / new_qty, 2)

    sl_pct = max(0.01, (old_entry - old_sl) / old_entry) if old_entry and old_sl else 0.25
    target_pct = max(0.01, (old_target - old_entry) / old_entry) if old_entry and old_target else 0.35

    trade.lots = int(trade.lots or 0) + add_lots
    trade.quantity = new_qty
    trade.entry_price = new_entry
    trade.sl_price = round(new_entry * (1 - sl_pct), 2)
    trade.target_price = round(new_entry * (1 + target_pct), 2)
    trade.notes = (
        (trade.notes or "").rstrip()
        + f"\nAveraged +{add_lots} lot(s) @ ₹{fill_price:.2f}"
        + (f" | order_id={order_id}" if order_id else "")
    ).strip()
    trade.save(update_fields=["lots", "quantity", "entry_price", "sl_price", "target_price", "notes"])

    return JsonResponse(
        {
            "ok": True,
            "trade_id": trade.id,
            "lots": trade.lots,
            "quantity": trade.quantity,
            "add_lots": add_lots,
            "add_qty": add_qty,
            "fill_price": fill_price,
            "entry_price": float(trade.entry_price),
            "sl_price": float(trade.sl_price),
            "target_price": float(trade.target_price),
            "message": f"Averaged {trade.index} {trade.strike}{trade.option_type}: +{add_lots} lot @ ₹{fill_price:.2f}",
        }
    )


# ── API: list recent trades (for dashboard polling) ───────────────────────────


@login_required
def api_trades(request):
    trades = AutoTrade.objects.filter(user=request.user).order_by("-created_at")[:30]
    return JsonResponse(
        {
            "trades": [
                {
                    "id": t.id,
                    "index": t.index,
                    "strike": t.strike,
                    "type": t.option_type,
                    "lots": t.lots,
                    "entry": float(t.entry_price),
                    "sl": float(t.sl_price),
                    "target": float(t.target_price),
                    "exit": float(t.exit_price) if t.exit_price else None,
                    "pnl": float(t.pnl),
                    "status": t.status,
                    "exit_reason": t.exit_reason,
                    "paper": t.paper_trade,
                    "created": t.created_at.strftime("%d %b %H:%M"),
                }
                for t in trades
            ]
        }
    )


# ── Portfolio page ─────────────────────────────────────────────────────────────


@pro_required
def portfolio_page(request):
    from .models import StrategyDeployment, AutoTrade
    from .analytics import get_portfolio_summary
    import pytz

    _IST = pytz.timezone("Asia/Kolkata")
    paper = request.session.get("trading_mode", "VIRTUAL") == "VIRTUAL"
    summary = get_portfolio_summary(request.user, paper_mode=paper)
    deployments = StrategyDeployment.objects.filter(user=request.user, paper_mode=paper)

    # Open positions across BOTH deployments and standalone trades — the badge
    # counts positions, not deployment configs (deployments|length counted rows
    # that may hold no open trade at all).
    position_count = AutoTrade.objects.filter(
        user=request.user, paper_trade=paper, status="OPEN"
    ).count()

    # Standalone open trades (quick-execute, not linked to any deployment)
    standalone_open = list(
        AutoTrade.objects.filter(
            user=request.user, paper_trade=paper, status="OPEN", deployment__isnull=True
        ).order_by("-created_at")
    )

    # Attach live P&L to each standalone trade
    try:
        from .tasks import _ltp_from_cache

        for t in standalone_open:
            ltp = _ltp_from_cache(t.index, t.strike, t.option_type)
            if ltp and t.entry_price:
                t.live_ltp = round(float(ltp), 2)
                # Mark only what is still open — a T1 partial already booked
                # its half into t.pnl, and using t.quantity re-counted it.
                open_qty = t.remaining_open_qty()
                t.live_pnl = round((float(ltp) - float(t.entry_price)) * open_qty, 2)
                t.live_cost = round(float(t.entry_price) * open_qty, 2)
                t.live_pnl_pct = round(
                    (float(ltp) - float(t.entry_price)) / float(t.entry_price) * 100, 2
                )
            else:
                # No quote → we do NOT know this position's P&L. Rendering 0
                # claimed a flat position that may be deeply underwater.
                t.live_ltp = None
                t.live_pnl = None
                t.live_cost = None
                t.live_pnl_pct = None
    except Exception:
        for t in standalone_open:
            t.live_ltp = None
            t.live_pnl = None
            t.live_cost = None
            t.live_pnl_pct = None

    # ── P&L attribution (last 30 days of closed trades) ─────────────────
    # Answers the three questions a headline number can't: which ENGINE
    # earned it, which EXIT TYPE captured/lost it, and on which DAYS.
    import datetime as _dt

    _cutoff = timezone.now() - _dt.timedelta(days=30)
    closed_30d = list(
        AutoTrade.objects.filter(
            user=request.user, paper_trade=paper, status="CLOSED",
            closed_at__gte=_cutoff,
        ).order_by("closed_at")
    )

    engine_pnl, exit_pnl, daily = {}, {}, {}
    for t in closed_30d:
        # net, not gross — the KPI strip above is net, so attribution must agree
        pnl = float(t.net_pnl_value() or 0)
        eng = _strategy_label_from_ref(t.signal_ref)
        e = engine_pnl.setdefault(eng, {"label": eng, "pnl": 0.0, "trades": 0, "wins": 0})
        e["pnl"] += pnl
        e["trades"] += 1
        e["wins"] += 1 if pnl > 0 else 0
        code = (t.exit_reason or "MANUAL").upper()
        x = exit_pnl.setdefault(code, {"code": code, "pnl": 0.0, "trades": 0})
        x["pnl"] += pnl
        x["trades"] += 1
        dk = t.closed_at.astimezone(_IST).date()
        daily[dk] = daily.get(dk, 0.0) + pnl

    engine_attribution = sorted(engine_pnl.values(), key=lambda x: -x["pnl"])
    for e in engine_attribution:
        e["pnl"] = round(e["pnl"], 0)
        e["win_rate"] = round(e["wins"] / e["trades"] * 100) if e["trades"] else 0
    exit_attribution = sorted(exit_pnl.values(), key=lambda x: -x["pnl"])
    for x in exit_attribution:
        x["pnl"] = round(x["pnl"], 0)

    # Daily LEDGER (newest first): only days with activity — date, trades,
    # W/L, booked ₹, and running cumulative ₹ over the 30-day window.
    _day_rows = {}
    for t in closed_30d:
        dk = t.closed_at.astimezone(_IST).date()
        r = _day_rows.setdefault(dk, {"date": dk, "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0})
        r["trades"] += 1
        pnl = float(t.net_pnl_value() or 0)
        r["pnl"] += pnl
        if pnl > 0:
            r["wins"] += 1
        elif pnl < 0:
            r["losses"] += 1
    _cum = 0.0
    daily_ledger = []
    for dk in sorted(_day_rows.keys()):
        r = _day_rows[dk]
        _cum += r["pnl"]
        r["cum"] = round(_cum, 0)
        r["pnl"] = round(r["pnl"], 0)
        r["date_str"] = dk.strftime("%a %d %b")
        daily_ledger.append(r)
    daily_ledger.reverse()

    _wins_30d = sum(1 for t in closed_30d if float(t.net_pnl_value() or 0) > 0)
    _losses_30d = sum(1 for t in closed_30d if float(t.net_pnl_value() or 0) < 0)
    stats_30d = {
        "trades": len(closed_30d),
        "wins": _wins_30d,
        "losses": _losses_30d,
        "win_rate": round(_wins_30d / max(_wins_30d + _losses_30d, 1) * 100),
        "total_pnl": round(sum(float(t.net_pnl_value() or 0) for t in closed_30d), 0),
    }

    # Signals fired vs traded for this user's own indices (no user FK exists on
    # TradeSignal, so scope by the profile's index list or it credits them with
    # signals they never trade).
    from .signal_tracking import get_signal_coverage, get_signal_performance

    profile = _get_or_create_profile(request.user)
    signal_performance = get_signal_performance(request.user, paper_mode=paper, days=30)
    signal_coverage = get_signal_coverage(
        request.user,
        paper_mode=paper,
        days=30,
        indices=getattr(profile, "indices", "") or "",
    )

    return render(
        request,
        "autotrade/portfolio.html",
        {
            "active_nav": "portfolio",
            "summary": summary,
            "deployments": deployments,
            "standalone_open": standalone_open,
            "paper_mode": paper,
            "mode_label": "VIRTUAL" if paper else "LIVE",
            "profile": profile,
            "engine_attribution": engine_attribution,
            "exit_attribution": exit_attribution,
            "daily_ledger": daily_ledger[:14],
            "stats_30d": stats_30d,
            "closed_30d_count": len(closed_30d),
            "signal_coverage": signal_coverage,
            "signal_performance": signal_performance,
            "position_count": position_count,
        },
    )


@pro_required
def strategy_detail(request, dep_id):
    from .models import StrategyDeployment
    import pytz, datetime

    try:
        dep = StrategyDeployment.objects.get(id=dep_id, user=request.user)
    except StrategyDeployment.DoesNotExist:
        from django.http import Http404

        raise Http404

    _IST = pytz.timezone("Asia/Kolkata")
    today = timezone.now().astimezone(_IST).date()
    open_trades = list(dep.open_trades())
    closed_today = list(dep.trades.filter(status="CLOSED", closed_at__date=today))
    today_pnl = dep.today_pnl()
    running_pnl = dep.running_pnl()
    capital = float(dep.capital_deployed) or 1
    gross_pct = round((today_pnl + running_pnl) / capital * 100, 2) if capital else 0

    return render(
        request,
        "autotrade/strategy_detail.html",
        {
            "active_nav": "portfolio",
            "dep": dep,
            "open_trades": open_trades,
            "closed_today": closed_today,
            "today_pnl": round(today_pnl, 2),
            "running_pnl": round(running_pnl, 2),
            "gross_pct": gross_pct,
            "capital": round(capital, 2),
        },
    )


# ── Deploy New Strategy ────────────────────────────────────────────────────────


@login_required
def deploy_strategy(request):
    from .models import StrategyDeployment

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        strategy_type = request.POST.get("strategy_type", "CE_BUY")
        index = request.POST.get("index", "NIFTY").upper()
        multiplier = int(request.POST.get("multiplier", 1))
        capital = request.POST.get("capital_per_lot", 0)
        paper = request.POST.get("paper_mode", "on") == "on"

        if not name:
            messages.error(request, "Strategy name is required.")
            return redirect("autotrade:deploy_strategy")

        dep = StrategyDeployment.objects.create(
            user=request.user,
            name=name,
            strategy_type=strategy_type,
            index=index,
            multiplier=multiplier,
            capital_per_lot=capital or 0,
            paper_mode=paper,
            state="WAITING",
        )
        messages.success(request, f'Strategy "{dep.name}" deployed successfully.')
        return redirect("autotrade:portfolio")

    return render(
        request,
        "autotrade/deploy_strategy.html",
        {
            "active_nav": "portfolio",
            "strategy_types": [
                ("CE_BUY", "Option Buy CE (Bullish)"),
                ("PE_BUY", "Option Buy PE (Bearish)"),
                ("STRADDLE", "Short Straddle"),
                ("STRANGLE", "Short Strangle"),
                ("FUTURES_L", "Futures Long"),
                ("FUTURES_S", "Futures Short"),
                ("CUSTOM", "Custom"),
            ],
            "indices": ["NIFTY", "BANKNIFTY", "SENSEX"],
        },
    )


# ── Pre-Built Algos ───────────────────────────────────────────────────────────


@pro_required
def prebuilt_overview(request):
    from .models import PreBuiltAlgo

    featured = list(PreBuiltAlgo.objects.filter(is_active=True, is_featured=True)[:3])
    # Ensure we always have the 3 featured slots
    highest_wr = PreBuiltAlgo.objects.filter(
        is_active=True, is_highest_win_rate=True
    ).first()
    most_dep = PreBuiltAlgo.objects.filter(
        is_active=True, is_most_deployed=True
    ).first()
    most_profit = PreBuiltAlgo.objects.filter(
        is_active=True, is_most_profitable=True
    ).first()

    recommended_individual = list(
        PreBuiltAlgo.objects.filter(
            is_active=True, is_recommended=True, algo_type="INDIVIDUAL"
        )[:3]
    )
    recommended_bundled = list(
        PreBuiltAlgo.objects.filter(
            is_active=True, is_recommended=True, algo_type="BUNDLED"
        )[:3]
    )
    recommended_algofolio = list(
        PreBuiltAlgo.objects.filter(
            is_active=True, is_recommended=True, algo_type="ALGOFOLIO"
        )[:3]
    )

    individual_algos = list(
        PreBuiltAlgo.objects.filter(is_active=True, algo_type="INDIVIDUAL")[:6]
    )
    bundled_algos = list(
        PreBuiltAlgo.objects.filter(is_active=True, algo_type="BUNDLED")[:6]
    )

    return render(
        request,
        "autotrade/prebuilt_overview.html",
        {
            "active_nav": "prebuilt_overview",
            "highest_wr": highest_wr,
            "most_dep": most_dep,
            "most_profit": most_profit,
            "recommended_individual": recommended_individual,
            "recommended_bundled": recommended_bundled,
            "recommended_algofolio": recommended_algofolio,
            "individual_algos": individual_algos,
            "bundled_algos": bundled_algos,
        },
    )


@pro_required
def prebuilt_individual(request):
    from .models import PreBuiltAlgo

    cat_filter = request.GET.get("cat", "")
    capital_filter = request.GET.get("capital", "")
    beginner_filter = request.GET.get("beginner", "")
    qs = PreBuiltAlgo.objects.filter(is_active=True, algo_type="INDIVIDUAL")
    if cat_filter:
        qs = qs.filter(category=cat_filter)
    if beginner_filter == "1":
        qs = qs.filter(beginner_score__gte=4)
    CAPITAL_RANGES = {
        "20000": (0, 20000),
        "30000": (0, 30000),
        "50000": (0, 50000),
        "100000": (0, 100000),
        "200000": (0, 200000),
        "500000": (0, 500000),
    }
    if capital_filter and capital_filter in CAPITAL_RANGES:
        lo, hi = CAPITAL_RANGES[capital_filter]
        qs = qs.filter(min_investment__gte=lo, min_investment__lte=hi)
    qs = qs.order_by("sort_order")
    categories = [
        ("", "All"),
        ("INDEX_OPTIONS_BUY", "Index Options Buying"),
        ("INDEX_OPTIONS_SELL", "Index Options Selling"),
        ("STOCK_OPTIONS_BUY", "Stock Options Buying"),
        ("STOCK_OPTIONS_SELL", "Stock Options Selling"),
        ("INDEX_FUTURES", "Index Futures"),
        ("STOCK_FUTURES", "Stock Futures"),
        ("EQUITY", "Equity Futures"),
    ]
    capital_options = [
        ("", "Any Capital"),
        ("20000", "Under ₹20,000"),
        ("30000", "Under ₹30,000"),
        ("50000", "Under ₹50,000"),
        ("100000", "Under ₹1,00,000"),
        ("200000", "Under ₹2,00,000"),
        ("500000", "Under ₹5,00,000"),
    ]
    return render(
        request,
        "autotrade/prebuilt_algos_list.html",
        {
            "active_nav": "prebuilt_individual",
            "algo_type": "INDIVIDUAL",
            "page_title": "Individual Algos",
            "page_banner": "Powerful Individual Algos",
            "page_sub": "From ₹20,000 starters to institutional multi-lot strategies",
            "algos": list(qs),
            "categories": categories,
            "cat_filter": cat_filter,
            "capital_options": capital_options,
            "capital_filter": capital_filter,
            "beginner_filter": beginner_filter,
        },
    )


@pro_required
def prebuilt_bundled(request):
    from .models import PreBuiltAlgo

    cat_filter = request.GET.get("cat", "")
    qs = PreBuiltAlgo.objects.filter(
        is_active=True, algo_type__in=["BUNDLED", "ALGOFOLIO"]
    )
    if cat_filter:
        qs = qs.filter(category=cat_filter)
    categories = [
        ("", "All"),
        ("INDEX_OPTIONS_BUY", "Index Options Buying"),
        ("INDEX_OPTIONS_SELL", "Index Options Selling"),
        ("INDEX_FUTURES", "Index Futures"),
        ("STOCK_FUTURES", "Stock Futures"),
    ]
    return render(
        request,
        "autotrade/prebuilt_algos_list.html",
        {
            "active_nav": "prebuilt_bundled",
            "algo_type": "BUNDLED",
            "page_title": "Bundled Algos",
            "page_banner": "Powerful Bundled Algos",
            "page_sub": "Multi-Strategy Bundles for Diversified Returns",
            "algos": list(qs),
            "categories": categories,
            "cat_filter": cat_filter,
        },
    )


@login_required
def prebuilt_detail(request, slug):
    from .models import PreBuiltAlgo
    from django.shortcuts import get_object_or_404

    algo = get_object_or_404(PreBuiltAlgo, slug=slug, is_active=True)
    profile = _get_or_create_profile(request.user)
    components = list(algo.components.select_related("sub_algo").all())
    paper = request.session.get("trading_mode", "VIRTUAL") == "VIRTUAL"

    # Check if user already deployed this algo
    from .models import StrategyDeployment

    user_deployment = StrategyDeployment.objects.filter(
        user=request.user, algo=algo
    ).first()

    glossary_terms = [
        (
            "ATM (At-The-Money)",
            "The option strike price closest to the current index spot price. e.g., if NIFTY is at 23,450, the ATM strike is 23,450 CE or PE.",
        ),
        (
            "CE (Call Option)",
            "Buy CE if you think market will go UP. Profits when index rises above strike + premium paid.",
        ),
        (
            "PE (Put Option)",
            "Buy PE if you think market will go DOWN. Profits when index falls below strike − premium paid.",
        ),
        (
            "Premium",
            "The price you pay to buy an option. e.g., ₹120 premium × 65 lot size = ₹7,800 per lot. This is your maximum loss.",
        ),
        (
            "SL (Stop Loss)",
            "Auto-exit trigger if option falls 25% from buy price. e.g., bought at ₹100 → SL fires at ₹75.",
        ),
        (
            "T1 / T2 (Targets)",
            "T1 = +35% profit target (book 50% here). T2 = +65% profit target (exit remaining 50%).",
        ),
        (
            "VIX (India VIX)",
            "Volatility Index — measures market fear. VIX < 15 = calm (good for buying). VIX > 20 = choppy (avoid buying options).",
        ),
        (
            "PCR (Put-Call Ratio)",
            "Ratio of PE to CE open interest. PCR < 0.8 = bullish. PCR > 1.2 = bearish. Extreme values = contrarian signal.",
        ),
        (
            "OI (Open Interest)",
            "Number of active option contracts. Rising OI with rising price = strong trend. Falling OI = unwinding.",
        ),
        (
            "Lot Size",
            "One lot = 65 shares (NIFTY), 15 shares (BANKNIFTY), 10 shares (SENSEX). Minimum trade = 1 lot.",
        ),
        (
            "Expiry",
            "Date when option expires worthless if not in profit. NIFTY expires every Tuesday. SENSEX every Thursday.",
        ),
        (
            "MIS / Intraday",
            "All F&O orders are MIS (Margin Intraday Square-off) — auto-closed at 3:20 PM. Cannot hold overnight.",
        ),
    ]

    return render(
        request,
        "autotrade/prebuilt_detail.html",
        {
            "active_nav": "prebuilt_overview",
            "algo": algo,
            "components": components,
            "profile": profile,
            "paper_mode": paper,
            "user_deployment": user_deployment,
            "glossary_terms": glossary_terms,
        },
    )


@login_required
@require_POST
def prebuilt_deploy(request, slug):
    """AJAX deploy of a pre-built algo — returns JSON."""
    import json
    from .models import PreBuiltAlgo, StrategyDeployment
    from django.shortcuts import get_object_or_404

    algo = get_object_or_404(PreBuiltAlgo, slug=slug, is_active=True)
    data = json.loads(request.body or "{}")
    multiplier = max(1, int(data.get("multiplier", 1)))
    order_type = data.get("order_type", "VIRTUAL")  # LIVE or VIRTUAL
    paper = order_type == "VIRTUAL"

    _CATEGORY_TO_STYPE = {
        "INDEX_OPTIONS_BUY":  "CE_BUY",
        "INDEX_OPTIONS_SELL": "STRADDLE",
        "STOCK_OPTIONS_BUY":  "CE_BUY",
        "STOCK_OPTIONS_SELL": "STRADDLE",
        "INDEX_FUTURES":      "FUTURES_L",
        "STOCK_FUTURES":      "FUTURES_L",
        "EQUITY":             "FUTURES_L",
    }
    strategy_type = _CATEGORY_TO_STYPE.get(algo.category, "CE_BUY")
    # Multi-index algos are stored "A,B" or "A/B/C" ("NIFTY/SENSEX/BANKNIFTY"
    # overflowed the 20-char index column → 500 on Deploy).
    dep_index = re.split(r"[,/]", algo.index or "NIFTY")[0].strip().upper() or "NIFTY"

    dep = StrategyDeployment.objects.create(
        user=request.user,
        algo=algo,
        name=algo.name,
        strategy_type=strategy_type,
        strategy_plugin=algo.strategy_plugin or "",
        index=dep_index,
        multiplier=multiplier,
        capital_per_lot=float(algo.min_investment),
        paper_mode=paper,
        state="WAITING",
        # Must match the bot's own index — the model default (NIFTY_FUT)
        # silently bound SENSEX bots to NIFTY futures.
        futures_instrument=f"{dep_index}_FUT",
    )
    return JsonResponse(
        {
            "ok": True,
            "dep_id": dep.id,
            "name": dep.name,
            "mode": "VIRTUAL" if paper else "LIVE",
            "redirect": f"/autotrade/strategy/{dep.id}/",
        }
    )


# ── My Algos ──────────────────────────────────────────────────────────────────


@login_required
def my_algos(request):
    from .models import StrategyDeployment
    from .analytics import compute_strategy_analytics
    import pytz, datetime

    _IST = pytz.timezone("Asia/Kolkata")
    today = timezone.now().astimezone(_IST).date()
    paper = request.session.get("trading_mode", "VIRTUAL") == "VIRTUAL"

    deployments = StrategyDeployment.objects.filter(
        user=request.user, paper_mode=paper
    ).select_related("algo")

    dep_list = []
    total_pnl = 0
    total_trades = 0
    running_count = 0
    for dep in deployments:
        today_pnl = dep.today_pnl()
        running_pnl = dep.running_pnl()
        capital = float(dep.capital_deployed) or 1
        net_pct = round((today_pnl + running_pnl) / capital * 100, 2) if capital else 0
        trade_count = dep.trades.count()
        total_pnl += today_pnl + running_pnl
        total_trades += trade_count
        if dep.state == "RUNNING":
            running_count += 1
        dep_list.append(
            {
                "id": dep.id,
                "algo_name": dep.algo.name if dep.algo else dep.name,
                "algo_slug": dep.algo.slug if dep.algo else None,
                "algo_risk": dep.algo.risk_level if dep.algo else None,
                "status": dep.state,
                "today_pnl": round(today_pnl, 2),
                "running_pnl": round(running_pnl, 2),
                "net_pct": net_pct,
                "multiplier": dep.multiplier,
                "trade_count": trade_count,
                "created_at": (
                    dep.deployed_at.strftime("%d %b %Y") if dep.deployed_at else "—"
                ),
                "order_type": "LIVE" if not dep.paper_mode else "VIRTUAL",
                # Last plugin evaluation (written by futures_runner every 5 min)
                # — shows WHY a WAITING bot is waiting instead of dead silence.
                "last_eval": cache.get(f"dep_status:{dep.id}"),
            }
        )

    return render(
        request,
        "autotrade/my_algos.html",
        {
            "active_nav": "my_algos",
            "deployments": dep_list,
            "running_count": running_count,
            "total_pnl": round(total_pnl, 2),
            "total_trades": total_trades,
            "paper_mode": paper,
            # Bots that exist only in the OTHER mode. Without this the empty
            # state claims "No Algos Deployed Yet" when the user simply has all
            # their bots in the other (e.g. paper vs live) bucket.
            "other_mode_count": StrategyDeployment.objects.filter(
                user=request.user, paper_mode=not paper
            ).count(),
            "other_mode_label": "Live" if paper else "Virtual",
        },
    )


# ── Strategy Builder ──────────────────────────────────────────────────────────


@login_required
def strategy_builder(request):
    from marketdata.indicators import INDICATOR_CATALOG, INDICATOR_CATEGORIES

    # Group indicators by category
    catalog_by_category = {}
    for key, meta in INDICATOR_CATALOG.items():
        cat = meta["category"]
        catalog_by_category.setdefault(cat, []).append(
            {"key": key, "name": meta["name"], "default_period": meta["default_period"]}
        )

    # Load existing strategies for the user
    from strategy.models import Strategy
    my_strategies = Strategy.objects.filter(user=request.user).order_by("-updated_at")[:10]

    return render(
        request,
        "autotrade/strategy_builder.html",
        {
            "active_nav": "strategy_builder",
            "indicator_catalog": INDICATOR_CATALOG,
            "indicator_categories": INDICATOR_CATEGORIES,
            "catalog_by_category": catalog_by_category,
            "my_strategies": my_strategies,
            "instruments": [
                "NIFTY_FUT", "BANKNIFTY_FUT", "SENSEX_FUT", "FINNIFTY_FUT",
                "NIFTY_OPT", "BANKNIFTY_OPT", "SENSEX_OPT",
            ],
        },
    )


# ── My Account ────────────────────────────────────────────────────────────────


_SOURCE_BLURB = {
    "TREND": "Master engine — OI, PCR, RSI, EMA and sniper scores combined.",
    "SMARTMONEY": "SMC: order blocks, liquidity sweeps, CVD / GEX positioning.",
    "VOLPROFILE": "Volume profile: POC / value-area rejections and breakouts.",
    "SCALP": "Quick 5-minute momentum scalps (15-minute hold).",
    "OCCHAIN": "Option-chain OI build-up / unwinding at key strikes.",
    "NIGHTPLAN": "3 PM overnight-hold plan (NRML, exits next day).",
}


def _signal_source_rows(profile):
    """Each engine with its live 30-day record — the same numbers the engine
    auto-weighting uses to gate execution (weight 0 = auto-blocked)."""
    from .models import SIGNAL_SOURCE_CHOICES
    from .services.engine_weights import get_engine_weight

    chosen = set(profile.source_list())
    rows = []
    for key, label in SIGNAL_SOURCE_CHOICES:
        w = get_engine_weight(key)
        rows.append(
            {
                "key": key,
                "label": label,
                "blurb": _SOURCE_BLURB.get(key, ""),
                "checked": key in chosen,
                "win_rate": w.get("win_rate"),
                "decided": w.get("decided", 0),
                "weight": w.get("weight", 1.0),
                "blocked": float(w.get("weight", 1.0)) <= 0,
                "reason": w.get("reason", ""),
            }
        )
    return rows


def _typical_sl_pct(index):
    """Median SL distance (% below entry_lo) of the last 30 days' signals for
    ``index`` — what a trade actually risks, not a worst-case guess."""
    import datetime as _dt
    import statistics

    from django.utils import timezone

    from accounts.models import TradeSignal

    from .services.buyer_protection import DEFAULT_SL_PCT

    try:
        rows = TradeSignal.objects.filter(
            index=index,
            direction__in=["CE", "PE"],
            generated_at__gte=timezone.now() - _dt.timedelta(days=30),
        ).values_list("entry_lo", "stop_loss")
        pcts = [(lo - sl) / lo * 100 for lo, sl in rows if lo and sl and 0 < sl < lo]
        if len(pcts) >= 5:
            return round(min(max(statistics.median(pcts), 8.0), 30.0), 1)
    except Exception:
        pass
    return DEFAULT_SL_PCT


def _lot_recommendations(profile, capital):
    """Per-index lot recommendation for ``capital`` at the live ATM premium
    (off-hours: VIX-based estimate)."""
    import datetime as _dt

    from marketdata.harmonics_engine import _atm_premium_estimate
    from marketdata.models import get_index_config
    from optionchain import data_cache

    from .services.buyer_protection import recommend_lots

    rows = []
    for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
        cfg = get_index_config(idx)
        lot_size = int(cfg.get("lot_size") or 0)
        dc = data_cache.get(idx) or {}
        legs = [float(dc.get(k) or 0) for k in ("atm_ce", "atm_pe")]
        legs = [x for x in legs if x > 0]
        try:
            _fresh = float(data_cache.get_age(idx)) <= 300
        except Exception:
            _fresh = False
        premium, live = (sum(legs) / len(legs), _fresh) if legs else (0.0, False)
        if not premium:
            spot = float(dc.get("spot") or 0)
            dte = 5
            try:
                dte = max((_dt.date.fromisoformat(str(dc.get("expiry"))[:10]) - _dt.date.today()).days, 1)
            except Exception:
                pass
            premium = _atm_premium_estimate(spot, float(dc.get("vix") or 15), dte) if spot else 0.0
        sl_pct = _typical_sl_pct(idx)
        rec = recommend_lots(
            capital, profile.risk_per_trade_pct, profile.max_open_trades,
            premium, lot_size, sl_pct,
        )
        # Smallest capital that funds one lot under both limits.
        _risk_pct = float(profile.risk_per_trade_pct or 2) or 2.0
        needs = max(
            rec["risk_per_lot"] * 100 / _risk_pct,
            rec["cost_per_lot"] * 1.25 * max(int(profile.max_open_trades or 1), 1),
        )
        rows.append(
            {
                "index": idx,
                "lot_size": lot_size,
                "premium": round(premium, 1),
                "live": live,
                "sl_pct": sl_pct,
                "needs_capital": int(-(-needs // 1000) * 1000),
                "selected": idx in profile.index_list(),
                **rec,
            }
        )
    return rows


@login_required
def my_account(request):
    from decimal import Decimal, InvalidOperation

    from accounts.models import UserProfile

    profile = _get_or_create_profile(request.user)
    user_profile = UserProfile.objects.filter(user=request.user).first()
    # "What if" capital from the calculator (?capital=) — display only.
    capital = float(profile.trading_capital or 0)
    try:
        if request.GET.get("capital"):
            capital = max(float(Decimal(request.GET["capital"])), 0.0)
    except (InvalidOperation, ValueError):
        pass
    return render(
        request,
        "autotrade/my_account.html",
        {
            "active_nav": "my_account",
            "profile": profile,
            "user_profile": user_profile,
            "source_rows": _signal_source_rows(profile),
            "notif_rows": _notification_rows(user_profile),
            "calc_capital": int(capital),
            "lot_recs": _lot_recommendations(profile, capital) if capital > 0 else [],
            "goal_rows": _goal_calc_rows(profile),
            "goal": {
                "target": int(profile.effective_daily_target()),
                "custom": profile.target_is_custom,
                "system_target": int(profile.system_daily_target()),
                "system_loss": int(profile.system_daily_loss_limit()),
                "loss": int(profile.daily_loss_limit),
                "pnl": float(profile.daily_pnl or 0) if profile.pnl_reset_date == timezone.now().date() else 0.0,
                "reached": profile.target_reached() if profile.pnl_reset_date == timezone.now().date() else False,
            },
        },
    )


_NOTIFICATION_PREFS = [
    ("notify_signals", "Trade Signals", "Telegram alert when a new signal fires, plus its SL / target hits"),
    ("notify_telegram", "Telegram Alerts", "Master switch — off silences every non-critical Telegram message"),
    ("notify_morning_digest", "Morning Digest Email", "Daily signal overview email at 9 AM (Pro)"),
    ("notify_order_alerts", "AutoTrade Order Alerts", "Pop-up on every page and a Telegram message when your own trade opens or closes"),
]


def _notification_rows(user_profile):
    return [
        {"name": f, "label": label, "help": help_, "on": getattr(user_profile, f, True) if user_profile else True}
        for f, label, help_ in _NOTIFICATION_PREFS
    ]


@login_required
@require_POST
def notifications_update(request):
    """Trader Profile → Notifications. Unchecked boxes are absent from POST."""
    from django.core.cache import cache

    from accounts.models import UserProfile
    from accounts.telegram_service import MUTED_CACHE_KEY

    up, _ = UserProfile.objects.get_or_create(user=request.user)
    fields = [f for f, _, _ in _NOTIFICATION_PREFS]
    for f in fields:
        setattr(up, f, request.POST.get(f) == "1")
    up.save(update_fields=fields)
    cache.delete(MUTED_CACHE_KEY)  # broadcasts pick the change up immediately
    messages.success(request, "Notification settings saved.")
    return redirect("autotrade:my_account")


@login_required
@require_POST
def trading_prefs_update(request):
    """Signal-source selection + position sizing (trader-profile page)."""
    from decimal import Decimal, InvalidOperation

    from .models import SIGNAL_SOURCE_CHOICES

    profile = _get_or_create_profile(request.user)
    valid = {k for k, _ in SIGNAL_SOURCE_CHOICES}
    picked = [s.upper() for s in request.POST.getlist("signal_sources") if s.upper() in valid]
    if not picked:
        messages.error(request, "Pick at least one signal source.")
        return redirect("autotrade:my_account")

    sizing = request.POST.get("sizing_mode", "FIXED").upper()
    sizing = sizing if sizing in ("FIXED", "CAPITAL") else "FIXED"
    try:
        capital = Decimal(request.POST.get("trading_capital") or "0")
        risk = Decimal(request.POST.get("risk_per_trade_pct") or "2")
    except InvalidOperation:
        messages.error(request, "Capital and risk % must be numbers.")
        return redirect("autotrade:my_account")
    capital = max(Decimal("0"), min(capital, Decimal("100000000")))
    risk = max(Decimal("0.5"), min(risk, Decimal("5")))
    if sizing == "CAPITAL" and capital < Decimal("5000"):
        messages.error(request, "Capital-based sizing needs a trading capital of at least ₹5,000.")
        return redirect("autotrade:my_account")

    profile.signal_sources = ",".join(k for k, _ in SIGNAL_SOURCE_CHOICES if k in picked)
    profile.sizing_mode = sizing
    profile.trading_capital = capital
    profile.risk_per_trade_pct = risk
    profile.save(
        update_fields=[
            "signal_sources", "sizing_mode", "trading_capital", "risk_per_trade_pct", "updated_at",
        ]
    )
    messages.success(request, "Signal sources and sizing saved.")
    return redirect("autotrade:my_account")


def _goal_calc_rows(profile):
    """Per-index numbers the daily goal/loss calculator needs: what one trade
    of the user's configured size earns at T1 (+35%) or loses at its stop."""
    capital = float(profile.trading_capital or 0) or 100000.0
    rows = []
    for r in _lot_recommendations(profile, capital):
        if r["index"] not in profile.index_list() or not r.get("lot_size") or not r.get("premium"):
            continue
        lots = r["lots"] if profile.sizing_mode == "CAPITAL" and r.get("lots") else max(int(profile.lots_per_trade or 1), 1)
        qty = lots * r["lot_size"]
        rows.append({
            "index": r["index"], "lots": lots, "qty": qty, "premium": r["premium"],
            "sl_pct": r["sl_pct"], "t1_pct": 35.0,
            "win": round(r["premium"] * 0.35 * qty, 0),
            "loss": round(r["premium"] * r["sl_pct"] / 100 * qty, 0),
        })
    return rows


@login_required
@require_POST
def daily_goal_update(request):
    """Trader Profile → Daily goal & loss limit. ``action=reset`` returns both
    to the platform defaults. Only ever touches the caller's own profile."""
    from decimal import Decimal, InvalidOperation

    profile = _get_or_create_profile(request.user)
    today = timezone.now().date()
    if request.POST.get("action") == "reset":
        profile.daily_profit_target = None
        profile.daily_loss_limit = Decimal(str(profile.system_daily_loss_limit()))
        fields = ["daily_profit_target", "daily_loss_limit", "updated_at"]
        _g = profile.system_daily_target()
        messages.success(
            request,
            "Reset to system default: "
            + (f"goal ₹{_g:,.0f}" if _g else "no daily cap (signal targets & stop loss)")
            + f", daily loss limit ₹{profile.system_daily_loss_limit():,.0f}.",
        )
    else:
        raw_target = (request.POST.get("daily_target") or "").strip()
        try:
            target = Decimal(raw_target) if raw_target else None   # blank = system default
            loss = Decimal(request.POST.get("daily_loss") or "")
        except InvalidOperation:
            messages.error(request, "Daily goal and loss limit must be numbers.")
            return redirect("autotrade:my_account")
        if target is not None and not (Decimal("100") <= target <= Decimal("1000000")):
            messages.error(request, "Daily goal must be between ₹100 and ₹10,00,000 (or blank for the system default).")
            return redirect("autotrade:my_account")
        if not (Decimal("500") <= loss <= Decimal("1000000")):
            messages.error(request, "Daily loss limit must be between ₹500 and ₹10,00,000.")
            return redirect("autotrade:my_account")
        profile.daily_profit_target = target
        profile.daily_loss_limit = loss
        fields = ["daily_profit_target", "daily_loss_limit", "updated_at"]
        messages.success(
            request,
            (f"Saved: stop for the day at +₹{target:,.0f} or −₹{loss:,.0f}." if target is not None
             else f"Saved: system default goal (signal targets), stop for the day at −₹{loss:,.0f}."),
        )
    # A goal raised above today's P&L un-latches the stop; a lower one keeps it.
    profile.reset_daily_pnl_if_needed()
    if profile.target_reached_on == today and float(profile.daily_pnl) < profile.effective_daily_target():
        profile.target_reached_on = None
        fields.append("target_reached_on")
    profile.save(update_fields=fields)
    return redirect("autotrade:my_account")


@login_required
@require_POST
def account_update(request):
    user = request.user
    first = request.POST.get("first_name", "").strip()
    last = request.POST.get("last_name", "").strip()
    if first:
        user.first_name = first
    if last:
        user.last_name = last
    user.save(update_fields=["first_name", "last_name"])

    raw_phone = request.POST.get("phone", "").strip()
    if raw_phone or "phone" in request.POST:
        from accounts.models import UserProfile
        from accounts.views import _normalize_in_phone

        phone = _normalize_in_phone(raw_phone)
        if raw_phone and not phone:
            messages.error(request, "Enter a valid 10-digit Indian mobile number.")
            return redirect("autotrade:my_account")
        up, _ = UserProfile.objects.get_or_create(user=user)
        if (up.phone or "") != phone:
            up.phone = phone or None
            up.phone_verified = False  # a changed number must be re-verified
            up.save(update_fields=["phone", "phone_verified"])
    messages.success(request, "Profile updated.")
    return redirect("autotrade:my_account")


# ── Contact Us ────────────────────────────────────────────────────────────────


@login_required
def contact_us(request):
    return render(
        request,
        "autotrade/contact_us.html",
        {
            "active_nav": "contact_us",
        },
    )


# ── FAQ ───────────────────────────────────────────────────────────────────────


@login_required
def faq(request):
    faqs = {
        "Account Setup & Token Validation": [
            (
                "Why does my dashboard say 'Disconnected' in red?",
                "Your broker token has expired. Go to My Account → Broker Connection and reconnect your Upstox account. Tokens expire every 24 hours and need to be refreshed daily before market hours.",
            ),
            (
                "What is the 'Refresh Margin' option?",
                "This fetches your current available margin from Upstox in real-time. Click the ↻ Refresh button in the broker bar on the Portfolio page to update.",
            ),
            (
                "How do I view my broker login details?",
                "Go to My Account → Broker Connection section. Your connected broker and token expiry details are shown there.",
            ),
            (
                "Do I need to log in every day to generate a token?",
                "Yes, Upstox requires daily OAuth token refresh. You need to reconnect via My Account → Broker Connection each morning before 9:15 AM.",
            ),
            (
                "What is 'Regenerate Token' and when do I use it?",
                "Use the Connect Upstox button in My Account or the AutoTrade Settings page to generate a fresh OAuth token after the previous one expires.",
            ),
            (
                "What happens if I forget to log in?",
                "If you miss the daily token refresh, AutoTrade will not be able to place live orders. Virtual/Paper trading will continue to work normally.",
            ),
        ],
        "Deployed Algos & Strategy Status": [
            (
                "What do LIVE, WAITING, PAUSED and STOPPED mean?",
                "WAITING: Strategy is active but no position is open yet. LIVE/RUNNING: An open position exists. PAUSED: Strategy skips signals for today. STOPPED: Strategy is permanently deactivated.",
            ),
            (
                "Can I restart a stopped strategy?",
                "No — once stopped, a strategy cannot be restarted. You need to deploy a new strategy. Use the Restart Trades button (available in My Algos) for PAUSED strategies only.",
            ),
            (
                "Why can't I stop a strategy while it shows LIVE?",
                "You must square off all open positions before stopping a strategy. The 'Active Position Detected' modal will guide you.",
            ),
            (
                "What is 'Investment Multiplier'?",
                "It scales the minimum investment. A 3x multiplier means the strategy deploys 3× the minimum capital, taking proportionally larger positions.",
            ),
        ],
        "Virtual Trading (Paper Trading)": [
            (
                "What is Virtual Trading?",
                "Virtual trading simulates real algo trading without using real money. All signals, orders, and P&L are computed but no actual Upstox orders are placed.",
            ),
            (
                "How do I switch between Virtual and Live mode?",
                "Use the Trading Mode toggle in the Portfolio page header or the sidebar Trading Mode card. Switching reloads your portfolio to show the selected mode's data.",
            ),
            (
                "Does Virtual mode use real market prices?",
                "Yes — virtual trades use live market prices for entry/exit simulation. The P&L reflects what would have happened in real trading.",
            ),
        ],
        "Trader Controls & Risk Management": [
            (
                "What is the Master Square Off button?",
                "It immediately closes ALL open positions across ALL strategies. Use it only in emergencies as it cannot be undone.",
            ),
            (
                "What is the Daily Loss Limit?",
                "AutoTrade stops placing new orders for the day when your combined losses exceed this limit (default ₹3,000). Set it in AutoTrade Settings.",
            ),
            (
                "What happens at 3:15 PM?",
                "The EOD Force-Close task automatically squares off all open F&O positions at 3:15 PM — before Upstox's 3:25 PM auto square-off (F&O itself trades until 3:40 PM). F&O positions cannot be held overnight as MIS products.",
            ),
        ],
        "Algo Strategies & Robots": [
            (
                "What is a Pre-Built Algo?",
                "Pre-built algos are ready-to-deploy algorithmic strategies created by TradeAssist Pro. They have backtested performance statistics and can be deployed instantly.",
            ),
            (
                "What is a Bundled Algo?",
                "A bundled algo combines multiple individual strategies into one deployment. Capital is split across component algos according to their weight allocation.",
            ),
            (
                "How is the win rate calculated?",
                "Win rate = (Winning trades / Total closed trades) × 100. A trade is a win if it exits at profit (Target hit) and a loss if it exits at SL or with negative P&L.",
            ),
        ],
        "Strategy Builder & Code": [
            (
                "What is Strategy Builder 1.0?",
                "Strategy Builder 1.0 is the current available builder for creating custom algo strategies. The next-generation builder with Indicator-based, Time-based, Pine Script, and AI builders is coming soon.",
            ),
            (
                "When will the new Strategy Builder be available?",
                "The next-generation Strategy Builder is currently under development. Stay tuned for updates via Telegram alerts.",
            ),
        ],
    }
    # Convert dict → list of category objects for template
    icons = ["🔑", "🤖", "📄", "🛡️", "⚡", "🔨"]
    faq_categories = []
    for idx, (cat_name, questions) in enumerate(faqs.items()):
        cat_id = cat_name.lower().replace(" ", "-").replace("&", "and")
        faq_categories.append(
            {
                "id": cat_id,
                "name": cat_name,
                "icon": icons[idx % len(icons)],
                "questions": [{"q": q, "a": a} for q, a in questions],
            }
        )

    return render(
        request,
        "autotrade/faq.html",
        {
            "active_nav": "faq",
            "faq_categories": faq_categories,
        },
    )


# ── Multi-Leg Strategy Builder ────────────────────────────────────────────────

@login_required
def multi_leg_builder(request):
    """Multi-leg options strategy builder page."""
    from .models import MultiLegStrategy
    strategies = MultiLegStrategy.objects.filter(user=request.user).prefetch_related("legs")[:20]

    # Next expiry for default
    try:
        from optionchain.services import next_expiry
        nifty_expiry = next_expiry("NIFTY").strftime("%Y-%m-%d")
        sensex_expiry = next_expiry("SENSEX").strftime("%Y-%m-%d")
    except Exception:
        import datetime
        nifty_expiry = sensex_expiry = (datetime.date.today() + datetime.timedelta(days=7)).strftime("%Y-%m-%d")

    # ATM strikes
    atm_strikes = {}
    try:
        from optionchain import data_cache
        for idx, step in (("NIFTY", 50), ("SENSEX", 100), ("BANKNIFTY", 100)):
            d = data_cache.get(idx)
            if d:
                atm_strikes[idx] = d.get("atm", 0)
    except Exception:
        pass

    return render(request, "autotrade/multi_leg.html", {
        "active_nav": "multi_leg",
        "strategies": strategies,
        "nifty_expiry": nifty_expiry,
        "sensex_expiry": sensex_expiry,
        "atm_strikes": atm_strikes,
    })


@login_required
def api_multi_leg_create(request):
    """Create or update a multi-leg strategy."""
    import json
    from django.http import JsonResponse
    from .models import MultiLegStrategy, MultiLegPosition
    import datetime

    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST required"}, status=405)

    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)

    strategy_id = data.get("id")
    if strategy_id:
        try:
            strat = MultiLegStrategy.objects.get(id=strategy_id, user=request.user)
            strat.legs.all().delete()
        except MultiLegStrategy.DoesNotExist:
            return JsonResponse({"ok": False, "error": "Not found"}, status=404)
    else:
        strat = MultiLegStrategy(user=request.user)

    strat.name = data.get("name", "My Strategy")
    strat.index = data.get("index", "NIFTY")
    strat.template = data.get("template", "custom")
    strat.paper_mode = data.get("paper_mode", True)
    strat.status = "draft"
    strat.save()

    LOT_MAP = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}
    lot_size = LOT_MAP.get(strat.index, 65)

    # Create legs
    legs_data = data.get("legs", [])
    net_premium = 0
    for i, leg_d in enumerate(legs_data, 1):
        expiry_str = leg_d.get("expiry", "")
        try:
            expiry = datetime.date.fromisoformat(expiry_str)
        except Exception:
            expiry = None
        leg = MultiLegPosition(
            strategy=strat,
            leg_number=i,
            option_type=leg_d.get("type", "CE").upper(),
            action=leg_d.get("action", "BUY").upper(),
            strike=int(leg_d.get("strike", 0)),
            expiry=expiry,
            lots=int(leg_d.get("lots", 1)),
            premium=float(leg_d.get("premium", 0)) or None,
        )

        # Compute Greeks via BS
        try:
            from optionchain.services import _bs_greeks, RISK_FREE_RATE
            from optionchain import data_cache
            import math

            d_cache = data_cache.get(strat.index)
            spot = d_cache["spot"] if d_cache else 0
            vix = d_cache.get("vix", 15) if d_cache else 15
            sigma = float(vix) / 100 * 0.78
            if expiry:
                dte = max((expiry - datetime.date.today()).days, 0.5)
            else:
                dte = 7
            T = dte / 365
            g = _bs_greeks(spot, leg.strike, T, RISK_FREE_RATE, sigma)
            if leg.option_type == "CE":
                leg.delta = g["ce_delta"]
                leg.theta = g.get("ce_theta", 0)
            else:
                leg.delta = g["pe_delta"]
                leg.theta = g.get("pe_theta", 0)
            leg.gamma = g.get("gamma", 0)
            leg.vega = g.get("vega", 0)
            if leg.action == "SELL":
                leg.delta = -leg.delta if leg.delta else None
        except Exception:
            pass

        leg.save()
        prem = leg.premium or 0
        sign = 1 if leg.action == "BUY" else -1
        net_premium += sign * prem * leg.lots * lot_size

    strat.net_premium = round(net_premium)
    strat.save(update_fields=["net_premium"])

    return JsonResponse({"ok": True, "id": strat.id, "net_premium": strat.net_premium})


@login_required
def api_multi_leg_deploy(request, strategy_id):
    """Deploy all legs of a strategy — place orders sequentially."""
    import json
    from django.http import JsonResponse
    from .models import MultiLegStrategy
    from django.utils import timezone

    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST required"}, status=405)

    # Same gates as every other execution path (this endpoint predated the
    # hardening and was an ungated back door for live orders):
    # market hours for BOTH modes (off-hours paper fills at stale prices
    # poison stats), full live-readiness for real orders.
    from .api_views import _entries_allowed_now

    _mh_ok, _mh_reason = _entries_allowed_now()
    if not _mh_ok:
        return JsonResponse({"ok": False, "error": _mh_reason}, status=400)

    try:
        strat = MultiLegStrategy.objects.get(id=strategy_id, user=request.user)
    except MultiLegStrategy.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Strategy not found"}, status=404)

    if strat.status == "deployed":
        return JsonResponse({"ok": False, "error": "Already deployed"})

    if not strat.paper_mode:
        from .models import AutoTradeProfile
        from .services.live_readiness import live_readiness

        _profile = AutoTradeProfile.objects.filter(user=request.user).first()
        if _profile is None:
            return JsonResponse({"ok": False, "error": "No trading profile — set up AutoTrade first."}, status=400)
        _ready, _issues = live_readiness(request.user, _profile)
        if not _ready:
            return JsonResponse(
                {"ok": False, "error": _issues[0]["msg"], "step": _issues[0]["step"], "issues": _issues},
                status=400,
            )

    results = []
    all_ok = True

    for leg in strat.legs.all():
        if strat.paper_mode:
            # Paper mode: simulate fill at current market premium
            leg.fill_price = leg.premium
            leg.order_id = f"PAPER-{leg.id}"
            leg.save(update_fields=["fill_price", "order_id"])
            results.append({"leg": leg.leg_number, "ok": True, "order_id": leg.order_id, "paper": True})
        else:
            # Live mode: place via active broker
            try:
                from autotrade.services.upstox_orders import place_option_order
                from autotrade.models import AutoTradeProfile
                profile = AutoTradeProfile.objects.get(user=request.user)
                LOT_MAP = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}
                lot_size = LOT_MAP.get(strat.index, 65)
                qty = leg.lots * lot_size
                order_id = place_option_order(
                    profile=profile,
                    index=strat.index,
                    strike=leg.strike,
                    option_type=leg.option_type,
                    action=leg.action,
                    quantity=qty,
                    expiry=leg.expiry,
                )
                leg.order_id = order_id or ""
                leg.save(update_fields=["order_id"])
                results.append({"leg": leg.leg_number, "ok": True, "order_id": order_id})
            except Exception as e:
                results.append({"leg": leg.leg_number, "ok": False, "error": str(e)})
                all_ok = False

    if all_ok or strat.paper_mode:
        strat.status = "deployed"
        strat.deployed_at = timezone.now()
        strat.save(update_fields=["status", "deployed_at"])

    return JsonResponse({"ok": all_ok, "results": results, "strategy_id": strat.id})


@login_required
def api_multi_leg_delete(request, strategy_id):
    """Delete a draft strategy."""
    from django.http import JsonResponse
    from .models import MultiLegStrategy

    try:
        strat = MultiLegStrategy.objects.get(id=strategy_id, user=request.user, status="draft")
        strat.delete()
        return JsonResponse({"ok": True})
    except MultiLegStrategy.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Not found or already deployed"}, status=404)


@login_required
def api_multi_leg_greeks(request):
    """Return live Greeks for a set of legs. GET with legs= param (same format as payoff API)."""
    from django.http import JsonResponse
    import datetime

    legs_raw = request.GET.get("legs", "")
    index = request.GET.get("index", "NIFTY").upper()

    try:
        from optionchain.services import _bs_greeks, RISK_FREE_RATE
        from optionchain import data_cache

        d_cache = data_cache.get(index)
        spot = float(d_cache["spot"]) if d_cache else 0
        vix = float(d_cache.get("vix", 15)) if d_cache else 15
        sigma = vix / 100 * 0.78

        leg_results = []
        net_delta = net_gamma = net_theta = net_vega = 0

        for raw in legs_raw.split(","):
            parts = raw.strip().split(":")
            if len(parts) != 5:
                continue
            opt_type, strike, premium, lots, action = parts
            strike = int(strike)
            lots = int(lots)
            expiry_str = request.GET.get("expiry", "")
            try:
                expiry = datetime.date.fromisoformat(expiry_str)
                dte = max((expiry - datetime.date.today()).days, 0.5)
            except Exception:
                dte = 7
            T = dte / 365
            g = _bs_greeks(spot, strike, T, RISK_FREE_RATE, sigma)

            if opt_type.upper() == "CE":
                delta = round(g["ce_delta"] * lots, 4)
                theta = round((g.get("ce_theta", 0) or 0) * lots, 2)
            else:
                delta = round(g["pe_delta"] * lots, 4)
                theta = round((g.get("pe_theta", 0) or 0) * lots, 2)

            gamma = round((g.get("gamma", 0) or 0) * lots, 6)
            vega = round((g.get("vega", 0) or 0) * lots, 2)

            sign = 1 if action.upper() == "BUY" else -1
            delta *= sign
            theta *= sign
            gamma *= sign
            vega *= sign

            net_delta += delta
            net_gamma += gamma
            net_theta += theta
            net_vega += vega

            leg_results.append({
                "leg": raw.strip(),
                "delta": round(delta, 4),
                "gamma": round(gamma, 6),
                "theta": round(theta, 2),
                "vega": round(vega, 2),
            })

        return JsonResponse({
            "legs": leg_results,
            "net": {
                "delta": round(net_delta, 4),
                "gamma": round(net_gamma, 6),
                "theta": round(net_theta, 2),
                "vega": round(net_vega, 2),
            },
            "spot": spot,
        })
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


@login_required
def algo_leaderboard(request):
    from autotrade.models import AlgoLeaderboardEntry
    index_filter = request.GET.get("index", "")
    entries = AlgoLeaderboardEntry.objects.all()
    if index_filter:
        entries = entries.filter(index=index_filter)
    return render(request, "autotrade/leaderboard.html", {
        "entries": entries,
        "active_nav": "leaderboard",
        "index_filter": index_filter,
        "page_title": "Algo Leaderboard",
    })


# ── Fyers OAuth2 ─────────────────────────────────────────────────────────────

@login_required
def connect_fyers(request):
    """Initiate Fyers OAuth2 flow."""
    profile, _ = AutoTradeProfile.objects.get_or_create(user=request.user)
    app_id = profile.fyers_app_id or request.POST.get("app_id", "")
    app_secret = request.POST.get("app_secret", "")
    from .services.broker_accounts import connect_block_reason as _cbr

    _why = _cbr(profile, "fyers", {"fyers_app_id": app_id})
    if _why:
        messages.error(request, _why)
        return redirect("autotrade:settings")
    if request.method == "POST":
        if app_id:
            profile.fyers_app_id = app_id
        if app_secret:
            profile.fyers_app_secret = app_secret
        profile.save()
        try:
            from fyers_apiv3 import fyersModel
            session = fyersModel.SessionModel(
                client_id=profile.fyers_app_id,
                secret_key=profile.fyers_app_secret,
                redirect_uri=request.build_absolute_uri("/autotrade/fyers/callback/"),
                response_type="code",
                grant_type="authorization_code",
            )
            auth_url = session.generate_authcode()
            return redirect(auth_url)
        except Exception as e:
            messages.error(request, f"Fyers auth error: {e}")
    return render(request, "autotrade/settings.html", {"profile": profile, "broker_tab": "fyers"})


@login_required
def fyers_callback(request):
    """Handle Fyers OAuth2 callback."""
    auth_code = request.GET.get("auth_code", "")
    if not auth_code:
        messages.error(request, "Fyers auth failed — no auth code received.")
        return redirect("/autotrade/broker-setup/")
    profile = AutoTradeProfile.objects.get(user=request.user)
    try:
        from fyers_apiv3 import fyersModel
        session = fyersModel.SessionModel(
            client_id=profile.fyers_app_id,
            secret_key=profile.fyers_app_secret,
            redirect_uri=request.build_absolute_uri("/autotrade/fyers/callback/"),
            response_type="code",
            grant_type="authorization_code",
        )
        session.set_token(auth_code)
        response = session.generate_token()
        access_token = response.get("access_token", "")
        if access_token:
            profile.fyers_access_token = f"{profile.fyers_app_id}:{access_token}"
            profile.fyers_connected_at = timezone.now()
            profile.broker = "fyers"
            profile.save()
            messages.success(request, "✅ Fyers connected successfully!")
        else:
            messages.error(request, f"Fyers token error: {response}")
    except Exception as e:
        messages.error(request, f"Fyers callback error: {e}")
    return redirect("/autotrade/broker-setup/")


# ── Angel One ────────────────────────────────────────────────────────────────

@login_required
def connect_angel_one(request):
    """Generate Angel One session using SmartAPI credentials + TOTP."""
    profile, _ = AutoTradeProfile.objects.get_or_create(user=request.user)
    from .services.broker_accounts import connect_block_reason as _cbr

    _why = _cbr(profile, "angelone", {"angel_one_api_key": request.POST.get("api_key", ""), "angel_one_client_id": request.POST.get("client_id", "")})
    if _why:
        messages.error(request, _why)
        return redirect("autotrade:settings")
    if request.method == "POST":
        profile.angel_one_api_key = request.POST.get("api_key", "").strip()
        profile.angel_one_client_id = request.POST.get("client_id", "").strip()
        profile.angel_one_pin = request.POST.get("mpin", "").strip()
        profile.angel_one_totp_secret = request.POST.get("totp_secret", "").strip()
        profile.save()
        try:
            from SmartApi import SmartConnect
            import pyotp
            obj = SmartConnect(api_key=profile.angel_one_api_key)
            totp = pyotp.TOTP(profile.angel_one_totp_secret).now()
            data = obj.generateSession(profile.angel_one_client_id, profile.angel_one_pin, totp)
            jwt_token = data.get("data", {}).get("jwtToken", "")
            if jwt_token:
                profile.angel_one_access_token = jwt_token
                profile.angel_one_connected_at = timezone.now()
                profile.broker = "angelone"
                profile.save()
                messages.success(request, "✅ Angel One connected successfully!")
            else:
                messages.error(request, f"Angel One login failed: {data.get('message','Unknown error')}")
        except Exception as e:
            messages.error(request, f"Angel One error: {e}")
    return redirect("/autotrade/broker-setup/")


@login_required
@require_POST
def disconnect_angel_one(request):
    return _disconnect_broker(request, "angelone")

# ── ICICI Breeze ─────────────────────────────────────────────────────────────

@login_required
def connect_icici(request):
    """Save ICICI Breeze credentials and redirect to ICICI auth."""
    profile, _ = AutoTradeProfile.objects.get_or_create(user=request.user)
    from .services.broker_accounts import connect_block_reason as _cbr

    _why = _cbr(profile, "icici", {"icici_api_key": request.POST.get("api_key", "")})
    if _why:
        messages.error(request, _why)
        return redirect("autotrade:settings")
    if request.method == "POST":
        profile.icici_api_key = request.POST.get("api_key", "").strip()
        profile.icici_api_secret = request.POST.get("api_secret", "").strip()
        profile.save()
        try:
            from breeze_connect import BreezeConnect
            breeze = BreezeConnect(api_key=profile.icici_api_key)
            auth_url = breeze.customer_detail.get("login_url", "")
            if auth_url:
                return redirect(auth_url)
        except Exception as e:
            messages.error(request, f"ICICI Breeze error: {e}")
    return redirect("/autotrade/broker-setup/")


@login_required
def icici_callback(request):
    """Handle ICICI Breeze session token callback."""
    session_token = request.GET.get("apisession", "") or request.GET.get("session_token", "")
    if not session_token:
        messages.error(request, "ICICI session token not received.")
        return redirect("/autotrade/broker-setup/")
    profile = AutoTradeProfile.objects.get(user=request.user)
    try:
        from breeze_connect import BreezeConnect
        breeze = BreezeConnect(api_key=profile.icici_api_key)
        breeze.generate_session(api_secret=profile.icici_api_secret, session_token=session_token)
        profile.icici_access_token = session_token
        profile.icici_connected_at = timezone.now()
        profile.broker = "icici"
        profile.save()
        messages.success(request, "✅ ICICI Breeze connected successfully!")
    except Exception as e:
        messages.error(request, f"ICICI callback error: {e}")
    return redirect("/autotrade/broker-setup/")


@login_required
@require_POST
def disconnect_icici(request):
    return _disconnect_broker(request, "icici")

@login_required
@require_POST
def disconnect_fyers(request):
    return _disconnect_broker(request, "fyers")

# ── Fund Manager Mode ─────────────────────────────────────────────────────────

@login_required
def fund_manager_dashboard(request):
    """Fund manager dashboard — manage multiple client accounts."""
    from autotrade.models import FundManagerProfile, ManagedClient, FundTrade
    from django.http import JsonResponse

    # Visiting this page must never create an execution-capable role.
    fm_profile = FundManagerProfile.objects.filter(user=request.user).first()
    if fm_profile is None:
        return render(request, "autotrade/fund_manager.html", {
            "active_nav": "fund_manager",
            "page_title": "Fund Manager",
            "fm_profile": None,
            "clients": [],
            "recent_trades": [],
            "total_aum": 0,
            "total_pnl": 0,
            "client_count": 0,
        })
    clients = fm_profile.managed_clients.filter(is_active=True)
    recent_trades = fm_profile.fund_trades.order_by("-created_at")[:20]
    total_aum = sum(float(c.allocated_capital) for c in clients)
    total_pnl = sum(float(c.realised_pnl) for c in clients)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add_client":
            ManagedClient.objects.create(
                fund_manager=fm_profile,
                client_name=request.POST.get("client_name", ""),
                client_email=request.POST.get("client_email", ""),
                broker=request.POST.get("broker", "upstox"),
                # A manager-supplied broker token is never stored: there is no
                # ownership/consent contract for it. Execution uses the client
                # user's own connected AutoTradeProfile only.
                broker_access_token="",
                broker_client_id="",
                allocated_capital=float(request.POST.get("capital", 100000)),
                risk_multiplier=float(request.POST.get("risk_multiplier", 1.0)),
            )
            messages.success(request, "Client account added.")
        elif action == "remove_client":
            client_id = request.POST.get("client_id")
            ManagedClient.objects.filter(id=client_id, fund_manager=fm_profile).update(is_active=False, status="terminated")
            messages.success(request, "Client removed.")
        elif action == "update_profile":
            fm_profile.display_name = request.POST.get("display_name", fm_profile.display_name)
            fm_profile.sebi_ra_number = request.POST.get("sebi_ra", fm_profile.sebi_ra_number)
            fm_profile.save()
            messages.success(request, "Profile updated.")
        return redirect("/autotrade/fund-manager/")

    context = {
        "active_nav": "fund_manager",
        "page_title": "Fund Manager",
        "fm_profile": fm_profile,
        "clients": clients,
        "recent_trades": recent_trades,
        "total_aum": total_aum,
        "total_pnl": total_pnl,
        "client_count": clients.count(),
    }
    return render(request, "autotrade/fund_manager.html", context)


@login_required
def api_fund_execute(request):
    """Execute one validated TradeSignal across a fund manager's clients.

    Fail-closed boundary (see autotrade/services/fund_authorization.py):
    authorization -> explicit signal identity -> canonical signal validation
    -> per-client readiness / guards / quote / idempotency -> broker order,
    with the stop-loss taken from that SAME signal.  No latest-signal lookup.
    """
    from autotrade.models import FundManagerProfile, FundTrade
    from django.http import JsonResponse
    if request.method != "POST":
        return JsonResponse({"error": "POST only"}, status=405)

    from autotrade.services.fund_authorization import fund_live_execution_authorized

    fm_profile = FundManagerProfile.objects.filter(user=request.user, is_active=True).first()
    if fm_profile is None:
        return JsonResponse({"ok": False, "error": "Fund-manager authorization required."}, status=403)
    _auth_ok, _auth_reason = fund_live_execution_authorized(request.user, fm_profile)
    if not _auth_ok:
        return JsonResponse({"ok": False, "error": _auth_reason}, status=403)

    from accounts.models import TradeSignal
    from .api_views import _entries_allowed_now
    from .services.signal_entry import validate_signal_entry, InvalidSignalEntry

    _mh_ok, _mh_reason = _entries_allowed_now()
    if not _mh_ok:
        return JsonResponse({"ok": False, "error": _mh_reason}, status=400)

    try:
        signal_id = int(request.POST.get("signal_id") or 0)
        lots_ref = int(request.POST.get("lots", 1))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid parameters."}, status=400)
    if signal_id <= 0 or lots_ref < 1:
        return JsonResponse({"ok": False, "error": "An explicit signal_id is required."}, status=400)

    signal = TradeSignal.objects.filter(pk=signal_id).first()
    if signal is None:
        return JsonResponse({"ok": False, "error": "Signal not found."}, status=404)
    # Existing source contract: only the primary (TREND) signal path is an
    # execution authority; secondary engines (incl. NEWS) are evidence only.
    if signal.strategy_source != "TREND" or signal.direction not in ("CE", "PE"):
        return JsonResponse(
            {"ok": False, "error": "Signal is not an execution-authorized source."}, status=403
        )
    index, direction, strike = signal.index, signal.direction, int(signal.strike or 0)
    try:
        validate_signal_entry(signal, source=signal.strategy_source, index=index,
                              strike=strike, side=direction)
    except InvalidSignalEntry as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=409)
    if not signal.stop_loss or float(signal.stop_loss) <= 0:
        return JsonResponse({"ok": False, "error": "Signal has no stop-loss."}, status=409)

    from autotrade.services.execution_guard import pre_trade_gate
    from autotrade.services.buyer_protection import pre_trade_checks
    from autotrade.services.live_readiness import live_readiness
    from autotrade.services.broker_adapter import get_broker_adapter
    from autotrade.services.instrument_lookup import get_instrument_key
    from autotrade.services.quote_gate import claim_idempotency, get_live_quote
    from marketdata.models import get_index_config

    try:
        _eg_ok, _eg_reason = pre_trade_gate(index, paper_trade=False)
    except Exception as exc:
        return JsonResponse({"ok": False, "error": f"execution guard error (fail-closed): {exc}"}, status=400)
    if not _eg_ok:
        return JsonResponse({"ok": False, "error": f"execution guard: {_eg_reason}"}, status=400)

    instrument_key = signal.instrument_key or get_instrument_key(index, strike, direction)[0]
    if not instrument_key:
        return JsonResponse({"ok": False, "error": "instrument key not found"}, status=400)
    quote = get_live_quote(instrument_key, index)
    if not quote.allowed:
        return JsonResponse({"ok": False, "error": "live execution quote unavailable"}, status=409)
    try:
        validate_signal_entry(signal, source=signal.strategy_source, index=index,
                              strike=strike, side=direction, ltp=quote.ltp)
        _bp_ok, _bp_reason = pre_trade_checks(index, strike, direction, quote.ltp, float(signal.entry_hi or 0) or None)
    except InvalidSignalEntry as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=409)
    except Exception as exc:
        return JsonResponse({"ok": False, "error": f"buyer guard error (fail-closed): {exc}"}, status=400)
    if not _bp_ok:
        return JsonResponse({"ok": False, "error": f"buyer guard: {_bp_reason}"}, status=409)

    lot_size = signal.lot_size or get_index_config(index)["lot_size"]
    clients = list(fm_profile.managed_clients.filter(is_active=True, status="active").select_related("client_user"))
    fund_trade = FundTrade.objects.create(
        fund_manager=fm_profile, signal_ref=signal,
        index=index, direction=direction, strike=strike,
        lots_reference=lots_ref, clients_total=len(clients),
    )

    filled = 0
    errors = []
    for client in clients:
        try:
            # Ownership: only the client user's OWN connected broker profile is
            # used — never a manager-supplied token.
            client_user = client.client_user
            profile = getattr(client_user, "autotrade_profile", None) if client_user else None
            if profile is None:
                raise RuntimeError("client has no linked user/broker profile")
            _ready, _issues = live_readiness(client_user, profile)
            if not _ready:
                raise RuntimeError(_issues[0]["msg"] if _issues else "not ready")
            _ct_ok, _ct_reason = profile.can_trade()
            if not _ct_ok:
                raise RuntimeError(_ct_reason)
            if index.upper() not in profile.index_list():
                raise RuntimeError("index not enabled for client")
            if not claim_idempotency(str(client_user.id), f"FUND:{signal.id}:{client.id}"):
                raise RuntimeError("duplicate execution request")

            qty = max(1, int(lots_ref * client.risk_multiplier)) * lot_size
            adapter = get_broker_adapter(profile)
            buy_order_id = adapter.place_market_buy(instrument_key, qty)
            if not buy_order_id:
                raise RuntimeError("market buy returned empty order_id")
            filled += 1
            # Stop-loss from the SAME validated signal that authorized the buy.
            sl_trigger = float(signal.stop_loss)
            try:
                adapter.place_sl_sell(instrument_key, qty, sl_trigger, round(sl_trigger * 0.97, 2))
            except Exception as sl_exc:
                errors.append(f"{client.client_name}: BUY placed but SL FAILED: {sl_exc}")
        except Exception as e:
            errors.append(f"{client.client_name}: {e}")

    fund_trade.clients_filled = filled
    fund_trade.status = "complete" if clients and filled == len(clients) else ("partial" if filled > 0 else "failed")
    fund_trade.save()

    return JsonResponse({
        "ok": True,
        "fund_trade_id": fund_trade.id,
        "filled": filled,
        "total": len(clients),
        "errors": errors,
    })


# ── Trade Journal API ──────────────────────────────────────────────────────────

@login_required
@require_POST
def journal_save(request):
    """
    POST /autotrade/journal/save/
    Create or update a TradeNote for a given AutoTrade.
    Body (JSON): { trade_id, setup_notes, execution_notes, lessons,
                   emotion_at_entry, emotion_at_exit, mistake_type,
                   trade_grade, tags, planned_entry, planned_sl, planned_target }
    """
    import json
    from .models import AutoTrade, TradeNote

    try:
        body = json.loads(request.body)
    except Exception:
        return JsonResponse({"error": "invalid JSON"}, status=400)

    trade_id = body.get("trade_id")
    try:
        trade = AutoTrade.objects.get(pk=trade_id, user=request.user)
    except AutoTrade.DoesNotExist:
        return JsonResponse({"error": "trade not found"}, status=404)

    ALLOWED = {
        "setup_notes", "execution_notes", "lessons",
        "emotion_at_entry", "emotion_at_exit", "mistake_type",
        "trade_grade", "tags", "planned_entry", "planned_sl", "planned_target",
    }
    fields = {k: v for k, v in body.items() if k in ALLOWED}

    note, created = TradeNote.objects.get_or_create(
        trade=trade,
        defaults={"user": request.user, **fields},
    )
    if not created:
        for k, v in fields.items():
            setattr(note, k, v)
        note.save(update_fields=list(fields.keys()) + ["updated_at"])

    return JsonResponse({"ok": True, "created": created, "note_id": note.pk})


@login_required
def journal_get(request, trade_id):
    """GET /autotrade/journal/<trade_id>/ — fetch journal for a trade."""
    from .models import AutoTrade, TradeNote

    try:
        trade = AutoTrade.objects.get(pk=trade_id, user=request.user)
    except AutoTrade.DoesNotExist:
        return JsonResponse({"error": "trade not found"}, status=404)

    try:
        note = trade.journal
        return JsonResponse({
            "ok": True,
            "note": {
                "setup_notes": note.setup_notes,
                "execution_notes": note.execution_notes,
                "lessons": note.lessons,
                "emotion_at_entry": note.emotion_at_entry,
                "emotion_at_exit": note.emotion_at_exit,
                "mistake_type": note.mistake_type,
                "trade_grade": note.trade_grade,
                "tags": note.tags,
                "planned_entry": float(note.planned_entry) if note.planned_entry else None,
                "planned_sl": float(note.planned_sl) if note.planned_sl else None,
                "planned_target": float(note.planned_target) if note.planned_target else None,
                "updated_at": note.updated_at.isoformat(),
            }
        })
    except TradeNote.DoesNotExist:
        return JsonResponse({"ok": True, "note": None})


@login_required
def journal_page(request):
    """GET /autotrade/journal/page/ — HTML trade journal view."""
    from .models import TradeNote, AutoTrade
    from django.core.paginator import Paginator

    grade   = request.GET.get("grade", "")
    mistake = request.GET.get("mistake", "")
    outcome = request.GET.get("outcome", "")

    qs = TradeNote.objects.filter(user=request.user).select_related("trade")
    if grade:
        qs = qs.filter(trade_grade=grade)
    if mistake:
        qs = qs.filter(mistake_type=mistake)
    if outcome:
        qs = qs.filter(trade__status=outcome)

    paginator = Paginator(qs.order_by("-created_at"), 20)
    page_obj  = paginator.get_page(request.GET.get("page", 1))

    # Aggregate stats
    all_notes = TradeNote.objects.filter(user=request.user)
    total     = all_notes.count()
    grade_a_b = all_notes.filter(trade_grade__in=("A", "B")).count()
    common_mistake = (
        all_notes.exclude(mistake_type="none")
        .values_list("mistake_type", flat=True)
        .order_by()
        .distinct()
        .first()
    ) or "none"

    return render(request, "autotrade/journal.html", {
        "page_obj": page_obj,
        "total": total,
        "grade_a_b": grade_a_b,
        "grade_a_b_pct": round(grade_a_b / total * 100) if total else 0,
        "common_mistake": common_mistake,
        "grade_filter": grade,
        "mistake_filter": mistake,
        "outcome_filter": outcome,
        "grade_choices": TradeNote.GRADE_CHOICES,
        "mistake_choices": TradeNote.MISTAKE_CHOICES,
    })


@login_required
def journal_list(request):
    """GET /autotrade/journal/ — paginated journal list for this user."""
    from .models import TradeNote

    page = int(request.GET.get("page", 1))
    per_page = 20
    offset = (page - 1) * per_page
    grade = request.GET.get("grade", "")
    mistake = request.GET.get("mistake", "")

    qs = TradeNote.objects.filter(user=request.user).select_related("trade")
    if grade:
        qs = qs.filter(trade_grade=grade)
    if mistake:
        qs = qs.filter(mistake_type=mistake)
    total = qs.count()
    notes = list(qs.order_by("-created_at")[offset: offset + per_page])

    return JsonResponse({
        "ok": True,
        "total": total,
        "page": page,
        "results": [
            {
                "note_id": n.pk,
                "trade_id": n.trade_id,
                "index": n.trade.index,
                "option_type": n.trade.option_type,
                "strike": n.trade.strike,
                "trade_grade": n.trade_grade,
                "mistake_type": n.mistake_type,
                "tags": n.tag_list,
                "created_at": n.created_at.isoformat(),
            }
            for n in notes
        ],
    })


# ── Portfolio Greeks ───────────────────────────────────────────────────────────

@login_required
def api_portfolio_greeks(request):
    """
    GET /autotrade/api/portfolio-greeks/
    Aggregate Δ/Θ/ν/γ across all OPEN positions for the current user.
    Uses live spot + VIX from option chain cache. Returns per-position breakdown
    plus net portfolio Greek values.
    """
    from .models import AutoTrade
    import datetime
    import math

    open_trades = AutoTrade.objects.filter(user=request.user, status="OPEN").select_related("user")
    if not open_trades.exists():
        return JsonResponse({"ok": True, "positions": [], "net": {"delta": 0, "theta": 0, "vega": 0, "gamma": 0}})

    try:
        from optionchain.services import _bs_greeks
        from optionchain import data_cache
    except ImportError:
        return JsonResponse({"error": "optionchain.services unavailable"}, status=503)

    positions = []
    net = {"delta": 0.0, "theta": 0.0, "vega": 0.0, "gamma": 0.0}

    for trade in open_trades:
        try:
            d_cache = data_cache.get(trade.index)
            spot = float(d_cache["spot"]) if d_cache and d_cache.get("spot") else 0
            vix = float(d_cache.get("vix", 15)) if d_cache else 15
        except Exception:
            spot, vix = 0, 15

        sigma = (vix / 100) * 0.78  # approximate realized vol from IV
        entry = float(trade.entry_price)
        strike = float(trade.strike)

        # Days to expiry: approximate from signal validity or default 5 days
        try:
            from accounts.models import TradeSignal
            if trade.signal_ref and trade.signal_ref.startswith("TradePlan:"):
                dte = 3
            else:
                dte = 3
        except Exception:
            dte = 3

        T = max(dte, 0.5) / 365.0

        greeks = {}
        if spot > 0:
            try:
                greeks = _bs_greeks(
                    S=spot, K=strike, T=T, sigma=sigma,
                    opt=trade.option_type,
                )
            except Exception:
                pass

        qty = trade.quantity  # lots × lot_size
        delta = greeks.get("delta", 0) * qty
        theta = greeks.get("theta", 0) * qty
        vega = greeks.get("vega", 0) * qty
        gamma = greeks.get("gamma", 0) * qty

        net["delta"] += delta
        net["theta"] += theta
        net["vega"] += vega
        net["gamma"] += gamma

        positions.append({
            "trade_id": trade.pk,
            "index": trade.index,
            "strike": trade.strike,
            "option_type": trade.option_type,
            "qty": qty,
            "entry_price": entry,
            "spot": spot,
            "sigma": round(sigma, 4),
            "dte": dte,
            "greeks": {
                "delta": round(delta, 4),
                "theta": round(theta, 2),
                "vega": round(vega, 2),
                "gamma": round(gamma, 6),
            },
        })

    return JsonResponse({
        "ok": True,
        "positions": positions,
        "net": {
            "delta": round(net["delta"], 4),
            "theta": round(net["theta"], 2),
            "vega": round(net["vega"], 2),
            "gamma": round(net["gamma"], 6),
        },
        "interpretation": {
            "delta_usd": round(net["delta"] * 1.0, 2),
            "theta_day": round(net["theta"], 2),
            "vega_1pct_iv": round(net["vega"] * 0.01, 2),
        },
    })


@login_required
def trade_explain(request, trade_id):
    """
    GET /autotrade/trade/<trade_id>/explain/

    Returns an AI-generated explanation for why the trade won, lost, or expired.
    Works for both paper and live trades. Rate-limited to 1 call per trade
    (result cached in Redis for 24 hours).
    """
    from autotrade.models import AutoTrade
    from django.core.cache import cache

    try:
        trade = AutoTrade.objects.get(pk=trade_id, user=request.user)
    except AutoTrade.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Trade not found"}, status=404)

    cache_key = f"trade_explain:{trade.pk}"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse({"ok": True, "explanation": cached, "cached": True})

    trade_dict = {
        "index": trade.index,
        "option_type": trade.option_type,
        "strike": trade.strike,
        "entry_price": trade.entry_price,
        "exit_price": trade.exit_price,
        "sl_price": trade.sl_price,
        "pnl": float(trade.pnl or 0),
        "pnl_pct": float(trade.pnl_pct if hasattr(trade, "pnl_pct") else 0),
        "outcome": trade.status,
        "exit_reason": trade.exit_reason or "",
        "created_at": str(trade.created_at),
    }

    try:
        from marketdata.services.ai_provider import explain_trade
        explanation = explain_trade(trade_dict)
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=500)

    cache.set(cache_key, explanation, timeout=86400)  # 24-hour cache
    return JsonResponse({"ok": True, "explanation": explanation, "cached": False})


@login_required
def api_mtm_chart(request):
    """
    GET /autotrade/api/mtm-chart/
    Returns today's intraday cumulative P&L points for Chart.js.
    Each closed trade contributes its pnl at close time.
    Open positions contribute current unrealised P&L (live LTP from cache).
    Response: {points: [{t, pnl}], realised, unrealised, total}
    """
    from django.utils import timezone
    from django.core.cache import cache
    from autotrade.models import AutoTrade
    import pytz
    import json

    ist = pytz.timezone("Asia/Kolkata")
    now = timezone.now().astimezone(ist)
    today = now.date()

    user = request.user

    # Closed trades today — sorted by close time
    closed = (
        AutoTrade.objects.filter(
            user=user,
            status="CLOSED",
            closed_at__date=today,
        )
        .order_by("closed_at")
        .values("closed_at", "pnl")
    )

    points = []
    running = 0.0
    realised = 0.0
    for t in closed:
        running += float(t["pnl"] or 0)
        realised = running
        points.append({
            "t": t["closed_at"].astimezone(ist).strftime("%H:%M"),
            "pnl": round(running, 2),
        })

    # Open positions — get unrealised via cached LTP
    open_trades = AutoTrade.objects.filter(
        user=user,
        status="OPEN",
        entry_price__isnull=False,
    )
    unrealised = 0.0
    for ot in open_trades:
        ltp_key = f"ltp:{ot.instrument_token}"
        ltp = cache.get(ltp_key) or float(ot.entry_price)
        qty = ot.quantity or 0
        pnl = (ltp - float(ot.entry_price)) * qty
        if ot.option_type == "PE":
            pass  # long PE loses when spot rises — ltp reflects premium, not direction
        unrealised += pnl

    if open_trades.exists():
        points.append({
            "t": now.strftime("%H:%M"),
            "pnl": round(realised + unrealised, 2),
            "is_live": True,
        })

    return JsonResponse({
        "points": points,
        "realised": round(realised, 2),
        "unrealised": round(unrealised, 2),
        "total": round(realised + unrealised, 2),
        "date": str(today),
    })


# ── Futures War Room ──────────────────────────────────────────────────────────

@login_required
def futures_war_room(request):
    """
    Futures trading cockpit. Shows:
    - Open FuturesPosition records (live MTM)
    - Strategy deployment status (which plugins are running)
    - Today's closed futures trades P&L
    - Available strategy plugins
    """
    from autotrade.models import FuturesPosition, StrategyDeployment, AutoTradeProfile
    from autotrade.futures_config import FUTURES_CONFIG
    from django.utils import timezone
    import pytz

    today = timezone.now().astimezone(pytz.timezone("Asia/Kolkata")).date()

    try:
        profile = request.user.autotrade_profile
    except AutoTradeProfile.DoesNotExist:
        profile = None

    open_positions = (
        FuturesPosition.objects.filter(user=request.user, status="OPEN")
        .order_by("-opened_at")
    )

    today_closed = (
        FuturesPosition.objects.filter(
            user=request.user, status__in=["CLOSED", "ROLLED"],
            closed_at__date=today,
        )
        .order_by("-closed_at")
    )

    active_deployments = (
        StrategyDeployment.objects.filter(
            user=request.user,
            strategy_type__in=["FUTURES_L", "FUTURES_S", "CUSTOM"],
            state__in=["WAITING", "RUNNING"],
        )
        .order_by("-deployed_at")
    )

    # Today P&L summary
    realized_pnl = sum(float(p.realized_pnl or 0) for p in today_closed)
    unrealized_pnl = sum(float(p.unrealized_pnl or 0) for p in open_positions)
    total_pnl = realized_pnl + unrealized_pnl

    # Available plugins
    available_plugins = [
        {"name": "Opening Range Breakout", "slug": "opening_range_breakout", "desc": "Breakout above/below 9:15–9:30 range with volume confirm"},
        {"name": "VWAP Cross", "slug": "vwap_cross", "desc": "Buy above VWAP / Sell below VWAP with RSI confirmation"},
        {"name": "Wyckoff", "slug": "wyckoff", "desc": "Accumulation/Distribution phases — Spring, SOS, LPS signals"},
        {"name": "Smart Money", "slug": "smart_money", "desc": "CVD, OB, FVG-based institutional footprint signals"},
    ]

    ctx = {
        "open_positions": open_positions,
        "today_closed": today_closed,
        "active_deployments": active_deployments,
        "available_plugins": available_plugins,
        "futures_config": FUTURES_CONFIG,
        "profile": profile,
        "realized_pnl": realized_pnl,
        "unrealized_pnl": unrealized_pnl,
        "total_pnl": total_pnl,
        "futures_enabled": profile.futures_enabled if profile else False,
        "futures_paper_mode": profile.futures_paper_mode if profile else True,
        "page_title": "Futures War Room",
    }
    return render(request, "autotrade/futures_war_room.html", ctx)


@login_required
def api_futures_positions(request):
    """JSON: current open FuturesPositions with live MTM."""
    from autotrade.models import FuturesPosition
    from autotrade.services.futures_orders import get_futures_ltp

    positions = list(
        FuturesPosition.objects.filter(user=request.user, status="OPEN")
        .order_by("-opened_at")
    )

    data = []
    for pos in positions:
        ltp = get_futures_ltp(pos.instrument, instrument_key=pos.instrument_key or "")
        entry = float(pos.entry_price)
        ltp = float(ltp) if ltp else entry
        diff = ltp - entry
        dm = 1 if pos.direction == "LONG" else -1
        unrealized = round(diff * dm * pos.quantity, 2)
        pnl_pct = round(diff * dm / entry * 100, 2) if entry else 0

        data.append({
            "id": pos.id,
            "instrument": pos.instrument,
            "direction": pos.direction,
            "lots": pos.lots,
            "lot_size": pos.lot_size,
            "entry_price": entry,
            "sl_price": float(pos.sl_price),
            "target_price": float(pos.target_price),
            "ltp": round(ltp, 2),
            "unrealized_pnl": unrealized,
            "pnl_pct": pnl_pct,
            "margin_used": float(pos.margin_used or 0),
            "strategy_name": pos.strategy_name,
            "paper_trade": pos.paper_trade,
            "opened_at": pos.opened_at.strftime("%H:%M:%S"),
            "expiry": str(pos.expiry) if pos.expiry else "",
        })

    return JsonResponse({"positions": data, "count": len(data)})


@login_required
def api_futures_close(request, pos_id):
    """POST: manually close a FuturesPosition."""
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    from autotrade.models import FuturesPosition
    from autotrade.services.futures_executor import close_futures_position

    try:
        pos = FuturesPosition.objects.get(id=pos_id, user=request.user, status="OPEN")
    except FuturesPosition.DoesNotExist:
        return JsonResponse({"error": "Position not found"}, status=404)

    success = close_futures_position(pos, exit_reason="MANUAL")
    return JsonResponse({"success": success, "pos_id": pos_id})


def _nse_session_open():
    """(is_open, reason) — weekday, not an NSE holiday, 9:15–15:30 IST."""
    import datetime as _dt

    import pytz
    from marketdata.expiry_calendar import is_nse_holiday

    now = _dt.datetime.now(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5 or is_nse_holiday(now.date()):
        return False, "NSE is closed today (weekend / exchange holiday)."
    if not ((9, 15) <= (now.hour, now.minute) <= (15, 30)):
        return False, "Market is closed — orders are accepted 9:15 AM to 3:30 PM IST."
    return True, ""


@login_required
@require_POST
def api_scanner_futures_order(request):
    """Stock Scanner order ticket → PAPER stock-futures position.

    Goes through the canonical futures executor (kill switch, daily loss
    limit, max open positions, one-per-instrument-per-day) with
    force_paper=True, so it can never reach the broker. LIVE is rejected
    here on purpose until paper fills have been verified in market hours.
    """
    import json

    try:
        body = json.loads(request.body or b"{}")
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid request"}, status=400)

    if (body.get("mode") or "PAPER").upper() != "PAPER":
        return JsonResponse(
            {"ok": False, "error": "Live trading from the Stock Scanner is not enabled yet — use Paper."},
            status=403,
        )

    sym = (body.get("symbol") or "").upper().strip()
    side = (body.get("direction") or "").upper()
    try:
        lots = int(body.get("lots", 1))
        sl_pct = abs(float(body.get("sl_pct")))
        tgt_pct = abs(float(body.get("target_pct")))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Lots, SL % and target % must be numbers"}, status=400)
    if side not in ("LONG", "SHORT"):
        return JsonResponse({"ok": False, "error": "Direction must be LONG or SHORT"}, status=400)
    if not 1 <= lots <= 10:
        return JsonResponse({"ok": False, "error": "Lots must be between 1 and 10"}, status=400)
    if not (0.2 <= sl_pct <= 10 and 0.2 <= tgt_pct <= 20):
        return JsonResponse({"ok": False, "error": "SL must be 0.2–10% and target 0.2–20%"}, status=400)

    _open, _why = _nse_session_open()
    if not _open:
        return JsonResponse({"ok": False, "error": _why}, status=400)

    from marketdata.stock_signal_engine import _fo_stock_master

    meta = _fo_stock_master().get(sym)
    if not meta or not meta.get("fut_key"):
        return JsonResponse({"ok": False, "error": f"No near-month future found for {sym}"}, status=400)

    profile = AutoTradeProfile.objects.filter(user=request.user).first()
    if not profile:
        return JsonResponse({"ok": False, "error": "No trading profile — open AutoTrade settings once to create it."}, status=400)

    instrument = f"{sym}_FUT"
    from autotrade.services.futures_orders import get_futures_ltp

    ltp = get_futures_ltp(instrument, instrument_key=meta["fut_key"])
    if not ltp or ltp <= 0:
        return JsonResponse({"ok": False, "error": f"No live price for {sym} futures — check the Upstox connection."}, status=400)
    ltp = float(ltp)
    if side == "LONG":
        sl, tgt = ltp * (1 - sl_pct / 100), ltp * (1 + tgt_pct / 100)
    else:
        sl, tgt = ltp * (1 + sl_pct / 100), ltp * (1 - tgt_pct / 100)

    from strategy.base import SignalResult
    from autotrade.services.futures_executor import execute_futures_signal

    signal = SignalResult(
        direction="BUY" if side == "LONG" else "SELL",
        index=sym,
        entry_price=round(ltp, 2),
        stop_loss=round(sl, 2),
        targets=[round(tgt, 2)],
        confidence=100,  # manual order — the automation confidence gate does not apply
        rationale=f"Stock Scanner manual paper {side} {sym}",
        meta={"futures_instrument": instrument, "source": "stock_scanner"},
    )
    ok, msg, pos_id = execute_futures_signal(
        signal, request.user, profile,
        override_lots=lots,
        force_paper=True,
        lot_size_override=meta["lot"],
        instrument_key_override=meta["fut_key"],
        expiry_override=meta.get("expiry"),
    )
    if not ok:
        return JsonResponse({"ok": False, "error": msg}, status=400)
    return JsonResponse({
        "ok": True,
        "mode": "PAPER",
        "position_id": pos_id,
        "message": f"PAPER {side} {sym} FUT · {lots} lot × {meta['lot']} @ ₹{ltp:,.2f} · SL ₹{sl:,.2f} · Target ₹{tgt:,.2f}",
    })



@login_required
def api_futures_deploy(request):
    """POST: deploy a strategy plugin as a StrategyDeployment."""
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    import json
    from autotrade.models import StrategyDeployment

    try:
        body = json.loads(request.body)
    except Exception:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    plugin = body.get("plugin", "").strip()
    instrument = body.get("instrument", "NIFTY_FUT").strip()
    lots = int(body.get("lots", 1))
    paper = body.get("paper", True)

    if not plugin:
        return JsonResponse({"error": "plugin required"}, status=400)

    dep = StrategyDeployment.objects.create(
        user=request.user,
        name=f"{plugin.upper()}|{instrument}|{lots}L",
        strategy_type="FUTURES_L",
        index=instrument.replace("_FUT", ""),
        multiplier=lots,
        state="WAITING",
        paper_mode=paper,
        strategy_plugin=plugin,
        futures_instrument=instrument,
        futures_lots=lots,
    )

    return JsonResponse({
        "success": True,
        "deployment_id": dep.id,
        "name": dep.name,
        "state": dep.state,
    })


@login_required
def futures_marketplace(request):
    """Browse published futures strategy listings."""
    from autotrade.models import StrategyListing, StrategySubscription

    listings = StrategyListing.objects.filter(
        status="active", is_approved=True
    ).select_related("creator").order_by("-total_subscribers", "-avg_monthly_pnl_pct")

    my_sub_listing_ids = set(
        StrategySubscription.objects.filter(
            subscriber=request.user, status__in=("active", "paused")
        ).values_list("listing_id", flat=True)
    )

    return render(request, "autotrade/futures_marketplace.html", {
        "listings": listings,
        "my_sub_listing_ids": my_sub_listing_ids,
        "active_nav": "futures_marketplace",
        "page_title": "Futures Strategy Marketplace",
    })


@login_required
def futures_creator_dashboard(request):
    """Creator dashboard — publish strategies, see subscribers and revenue."""
    from autotrade.models import StrategyListing, StrategyDeployment, StrategyRevenue
    from django.db.models import Sum

    my_listings = StrategyListing.objects.filter(creator=request.user).order_by("-created_at")
    my_deployments = StrategyDeployment.objects.filter(
        user=request.user,
        strategy_type__in=["FUTURES_L", "FUTURES_S", "CUSTOM"],
    ).exclude(listing__isnull=False)  # exclude already-published ones

    total_revenue = StrategyRevenue.objects.filter(
        listing__creator=request.user
    ).aggregate(t=Sum("creator_share"))["t"] or 0

    return render(request, "autotrade/futures_creator.html", {
        "my_listings": my_listings,
        "my_deployments": my_deployments,
        "total_revenue": total_revenue,
        "active_nav": "futures_creator",
        "page_title": "Creator Dashboard",
    })


@login_required
def api_futures_publish(request):
    """POST: publish a StrategyDeployment to the marketplace as a StrategyListing."""
    import json
    from autotrade.models import StrategyDeployment, StrategyListing

    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)
    try:
        body = json.loads(request.body)
    except Exception:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    dep_id = body.get("deployment_id")
    if not dep_id:
        return JsonResponse({"error": "deployment_id required"}, status=400)

    dep = StrategyDeployment.objects.filter(id=dep_id, user=request.user).first()
    if not dep:
        return JsonResponse({"error": "Deployment not found"}, status=404)

    if hasattr(dep, "listing"):
        return JsonResponse({"error": "Already published"}, status=400)

    listing = StrategyListing.objects.create(
        creator=request.user,
        deployment=dep,
        title=body.get("title", dep.name),
        tagline=body.get("tagline", ""),
        description=body.get("description", ""),
        instrument=dep.futures_instrument or "NIFTY_FUT",
        monthly_price=body.get("monthly_price", 0),
        min_capital=body.get("min_capital", 50000),
        status="active",
    )

    return JsonResponse({
        "success": True,
        "listing_id": listing.id,
        "title": listing.title,
    })


@login_required
def api_futures_subscribe(request, listing_id):
    """POST: subscribe to a strategy listing."""
    import json
    from autotrade.models import StrategyListing, StrategySubscription

    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    listing = StrategyListing.objects.filter(
        id=listing_id, status="active", is_approved=True
    ).first()
    if not listing:
        return JsonResponse({"error": "Listing not found"}, status=404)

    if listing.creator == request.user:
        return JsonResponse({"error": "Cannot subscribe to your own listing"}, status=400)

    try:
        body = json.loads(request.body) if request.body else {}
    except Exception:
        body = {}

    sub, created = StrategySubscription.objects.get_or_create(
        subscriber=request.user,
        listing=listing,
        defaults={
            "paper_mode": body.get("paper_mode", True),
            "risk_multiplier": float(body.get("risk_multiplier", 1.0)),
            "max_capital": float(body.get("max_capital", 50000)),
        },
    )
    if not created:
        sub.status = "active"
        sub.save(update_fields=["status", "updated_at"])

    # Update subscriber count
    listing.total_subscribers = StrategySubscription.objects.filter(
        listing=listing, status="active"
    ).count()
    listing.save(update_fields=["total_subscribers"])

    return JsonResponse({"success": True, "created": created, "sub_id": sub.id})


@login_required
def api_futures_unsubscribe(request, sub_id):
    """POST: cancel a strategy subscription."""
    from autotrade.models import StrategySubscription

    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    sub = StrategySubscription.objects.filter(
        id=sub_id, subscriber=request.user
    ).first()
    if not sub:
        return JsonResponse({"error": "Subscription not found"}, status=404)

    sub.status = "cancelled"
    sub.save(update_fields=["status", "updated_at"])

    sub.listing.total_subscribers = StrategySubscription.objects.filter(
        listing=sub.listing, status="active"
    ).count()
    sub.listing.save(update_fields=["total_subscribers"])

    return JsonResponse({"success": True})


@login_required
def api_futures_instruments(request):
    """GET: return all tradeable instruments grouped by category for the war room deploy form."""
    from autotrade.futures_config import get_all_instruments, is_instrument_trading_now

    categories = get_all_instruments()
    # Annotate each instrument with live trading status
    for cat_list in categories.values():
        for item in cat_list:
            item["trading_now"] = is_instrument_trading_now(item["key"])

    return JsonResponse({"categories": categories})


# ── Phase 4: PMS Audit Trail ──────────────────────────────────────────────────

@login_required
def pms_audit_trail(request):
    """
    PMS-compliant futures audit trail.
    Shows all FuturesAuditLog events; admin sees all users, regular user sees own events.
    Supports CSV export via ?export=csv.
    """
    from autotrade.models import FuturesAuditLog

    qs = FuturesAuditLog.objects.select_related("user", "position")
    if not request.user.is_staff:
        qs = qs.filter(user=request.user)

    # Filters
    event_type = request.GET.get("event_type", "")
    instrument = request.GET.get("instrument", "")
    date_from = request.GET.get("date_from", "")
    date_to = request.GET.get("date_to", "")

    if event_type:
        qs = qs.filter(event_type=event_type)
    if instrument:
        qs = qs.filter(instrument__icontains=instrument)
    if date_from:
        qs = qs.filter(timestamp__date__gte=date_from)
    if date_to:
        qs = qs.filter(timestamp__date__lte=date_to)

    # CSV export
    if request.GET.get("export") == "csv":
        import csv
        from django.http import HttpResponse
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="futures_audit.csv"'
        writer = csv.writer(response)
        writer.writerow(["Timestamp", "Event", "User", "Instrument", "Direction",
                         "Lots", "Price", "Paper", "Detail"])
        for row in qs[:10000]:
            writer.writerow([
                row.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                row.event_type,
                row.user.username if row.user else "",
                row.instrument,
                row.direction,
                row.lots,
                row.price,
                row.is_paper,
                row.detail,
            ])
        return response

    events = qs[:500]
    event_types = [e[0] for e in FuturesAuditLog.EVENT_CHOICES]

    return render(request, "autotrade/pms_audit.html", {
        "active_nav": "pms_audit",
        "page_title": "PMS Audit Trail",
        "events": events,
        "event_types": event_types,
        "filter_event_type": event_type,
        "filter_instrument": instrument,
        "filter_date_from": date_from,
        "filter_date_to": date_to,
        "total_events": qs.count(),
    })


# ── Phase 4: White-Label Tenant Setup ─────────────────────────────────────────

@login_required
def white_label_setup(request):
    """
    Broker white-label setup page.
    Allows a broker to configure their brand, referral code, and see attributed clients.
    """
    from autotrade.models import BrokerTenant, TenantClient

    tenant, created = BrokerTenant.objects.get_or_create(
        user=request.user,
        defaults={
            "name": request.user.get_full_name() or request.user.username,
            "referral_code": f"REF{request.user.id:04d}",
        },
    )

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "update_brand":
            tenant.name = request.POST.get("name", tenant.name)
            tenant.tagline = request.POST.get("tagline", tenant.tagline)
            tenant.logo_url = request.POST.get("logo_url", tenant.logo_url)
            tenant.primary_color = request.POST.get("primary_color", tenant.primary_color) or "#3B82F6"
            tenant.sebi_registration = request.POST.get("sebi_registration", tenant.sebi_registration)
            tenant.client_revenue_pct = int(request.POST.get("client_revenue_pct", tenant.client_revenue_pct))
            tenant.save()
            messages.success(request, "Brand settings saved.")
        return redirect("/autotrade/white-label/")

    clients = TenantClient.objects.filter(tenant=tenant).select_related("user")
    signup_url = f"{request.scheme}://{request.get_host()}/accounts/signup/?ref={tenant.referral_code}"

    return render(request, "autotrade/white_label.html", {
        "active_nav": "white_label",
        "page_title": "White-Label Setup",
        "tenant": tenant,
        "clients": clients,
        "signup_url": signup_url,
    })


# ── Phase 4: Managed Algo ─────────────────────────────────────────────────────

@login_required
def managed_algo_dashboard(request):
    """
    Managed Algo dashboard for fund managers.
    Subscribe all ManagedClients to a StrategyListing with one click.
    """
    from autotrade.models import (
        FundManagerProfile, ManagedClient, ManagedAlgoConfig,
        StrategyListing, StrategySubscription,
    )

    fm_profile = FundManagerProfile.objects.filter(user=request.user).first()
    if fm_profile is None:
        return JsonResponse({"error": "Fund-manager profile required."}, status=403)

    if request.method == "POST" and request.content_type == "application/json":
        import json
        data = json.loads(request.body)
        action = data.get("action")

        if action == "start_managed_algo":
            listing_id = data.get("listing_id")
            perf_fee = int(data.get("performance_fee_pct", 20))
            try:
                listing = StrategyListing.objects.get(id=listing_id, status="active", is_approved=True)
            except StrategyListing.DoesNotExist:
                return JsonResponse({"error": "Listing not found or not approved"}, status=404)

            cfg, created = ManagedAlgoConfig.objects.get_or_create(
                fund_manager=fm_profile, listing=listing,
                defaults={"performance_fee_pct": perf_fee},
            )
            if not created:
                cfg.status = "active"
                cfg.performance_fee_pct = perf_fee
                cfg.save(update_fields=["status", "performance_fee_pct"])

            # Auto-subscribe all active managed clients to this listing
            clients = fm_profile.managed_clients.filter(is_active=True, status="active")
            subscribed = 0
            for client in clients:
                if client.client_user:
                    sub, sub_created = StrategySubscription.objects.get_or_create(
                        subscriber=client.client_user,
                        listing=listing,
                        defaults={
                            "status": "active",
                            "risk_multiplier": client.risk_multiplier,
                            "max_capital": float(client.allocated_capital),
                            "paper_mode": True,
                        },
                    )
                    if not sub_created and sub.status == "cancelled":
                        sub.status = "active"
                        sub.save(update_fields=["status"])
                    if sub_created:
                        subscribed += 1

            listing.total_subscribers = StrategySubscription.objects.filter(
                listing=listing, status="active"
            ).count()
            listing.save(update_fields=["total_subscribers"])

            # Write audit event
            try:
                from autotrade.services.futures_audit import write_audit_event
                write_audit_event(
                    "MANAGED_START", user=request.user,
                    instrument=listing.instrument,
                    detail={"listing_id": listing_id, "clients_subscribed": subscribed,
                            "perf_fee_pct": perf_fee},
                )
            except Exception:
                pass

            return JsonResponse({
                "success": True,
                "subscribed": subscribed,
                "config_id": cfg.id,
                "message": f"Managed algo started. {subscribed} new client subscriptions created.",
            })

        if action == "stop_managed_algo":
            config_id = data.get("config_id")
            cfg = ManagedAlgoConfig.objects.filter(id=config_id, fund_manager=fm_profile).first()
            if not cfg:
                return JsonResponse({"error": "Config not found"}, status=404)
            cfg.status = "stopped"
            from django.utils import timezone
            cfg.stopped_at = timezone.now()
            cfg.save(update_fields=["status", "stopped_at"])
            try:
                from autotrade.services.futures_audit import write_audit_event
                write_audit_event(
                    "MANAGED_STOP", user=request.user,
                    instrument=cfg.listing.instrument,
                    detail={"config_id": config_id, "listing_id": cfg.listing_id},
                )
            except Exception:
                pass
            return JsonResponse({"success": True})

        return JsonResponse({"error": "unknown action"}, status=400)

    my_configs = ManagedAlgoConfig.objects.filter(
        fund_manager=fm_profile
    ).select_related("listing").order_by("-started_at")

    available_listings = StrategyListing.objects.filter(
        status="active", is_approved=True
    ).order_by("-win_rate")

    clients = fm_profile.managed_clients.filter(is_active=True)
    total_aum = sum(float(c.allocated_capital) for c in clients)

    return render(request, "autotrade/managed_algo.html", {
        "active_nav": "managed_algo",
        "page_title": "Managed Algo",
        "fm_profile": fm_profile,
        "my_configs": my_configs,
        "available_listings": available_listings,
        "clients": clients,
        "total_aum": total_aum,
    })


# ── Phase 5: Portfolio Optimizer ──────────────────────────────────────────────

@login_required
def portfolio_optimizer_view(request):
    """Portfolio optimizer — Kelly sizing, drawdown guard, correlation risk, ML weights."""
    from autotrade.models import PortfolioOptConfig, MLFeatureWeight
    from autotrade.services.portfolio_optimizer import get_portfolio_health

    cfg, _ = PortfolioOptConfig.objects.get_or_create(user=request.user)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "update_config":
            cfg.kelly_fraction = float(request.POST.get("kelly_fraction", 0.25))
            cfg.max_drawdown_pct = float(request.POST.get("max_drawdown_pct", 15.0))
            cfg.drawdown_halt_pct = float(request.POST.get("drawdown_halt_pct", 25.0))
            cfg.max_corr_positions = int(request.POST.get("max_corr_positions", 3))
            cfg.reference_capital = float(request.POST.get("reference_capital", 100000))
            cfg.enabled = request.POST.get("enabled") == "on"
            cfg.save()
            messages.success(request, "Optimizer settings saved.")
        return redirect("/autotrade/portfolio-optimizer/")

    health = get_portfolio_health(request.user)

    # ML feature weights overview
    ml_weights = MLFeatureWeight.objects.filter(
        index="NIFTY"
    ).order_by("feature_name", "bucket")[:50]

    # Weight stats for dashboard
    total_weights = MLFeatureWeight.objects.filter(index="NIFTY").count()
    last_trained = MLFeatureWeight.objects.filter(
        index="NIFTY"
    ).order_by("-last_trained").values_list("last_trained", flat=True).first()

    return render(request, "autotrade/portfolio_optimizer.html", {
        "active_nav": "portfolio_optimizer",
        "page_title": "Portfolio Optimizer",
        "cfg": cfg,
        "health": health,
        "ml_weights": ml_weights,
        "total_weights": total_weights,
        "last_trained": last_trained,
    })


@login_required
def api_portfolio_optimize(request):
    """GET: return JSON health + Kelly recommendations for AJAX refresh."""
    from autotrade.services.portfolio_optimizer import get_portfolio_health
    health = get_portfolio_health(request.user)
    return JsonResponse(health)


# ── Phase 6: Risk Dashboard + Conditional Orders + Performance Attribution ─────

@login_required
def risk_dashboard(request):
    """
    Advanced Risk Dashboard — VaR, stress scenarios, Greeks, attribution, conditional orders.
    """
    from autotrade.models import ConditionalOrder, PortfolioRiskSnapshot
    from autotrade.services.risk_engine import get_risk_summary
    from autotrade.services.performance_attribution import get_attribution_report

    # Handle conditional order creation
    if request.method == "POST" and request.content_type == "application/json":
        import json
        data = json.loads(request.body)
        action = data.get("action")

        if action == "create_conditional_order":
            from autotrade.models import ConditionalOrder as CO
            from django.utils import timezone
            import datetime

            # Parse optional expiry
            expires_at = None
            if data.get("expires_minutes"):
                expires_at = timezone.now() + datetime.timedelta(minutes=int(data["expires_minutes"]))

            # Parse optional trigger time
            trigger_time = None
            if data.get("trigger_time"):
                try:
                    trigger_time = datetime.time.fromisoformat(data["trigger_time"])
                except ValueError:
                    return JsonResponse({"error": "Invalid trigger_time format (use HH:MM)"}, status=400)

            order = CO.objects.create(
                user=request.user,
                instrument=data.get("instrument", "NIFTY_FUT"),
                direction=data.get("direction", "LONG"),
                lots=int(data.get("lots", 1)),
                trigger_type=data.get("trigger_type", "SPOT_ABOVE"),
                trigger_price=float(data.get("trigger_price", 0)),
                trigger_time=trigger_time,
                paper_mode=data.get("paper_mode", True),
                expires_at=expires_at,
            )
            return JsonResponse({"success": True, "order_id": order.id})

        if action == "cancel_conditional_order":
            order_id = data.get("order_id")
            ConditionalOrder.objects.filter(
                id=order_id, user=request.user, status="pending"
            ).update(status="cancelled")
            return JsonResponse({"success": True})

        return JsonResponse({"error": "unknown action"}, status=400)

    # Risk summary (live)
    risk = get_risk_summary(request.user)

    # Last snapshot for trend comparison
    last_snap = PortfolioRiskSnapshot.objects.filter(user=request.user).first()

    # Performance attribution (30 days)
    period = int(request.GET.get("days", 30))
    attribution = get_attribution_report(request.user, days=period)

    # Conditional orders
    cond_orders = ConditionalOrder.objects.filter(
        user=request.user
    ).order_by("-created_at")[:50]

    # Instrument choices for the create form
    from autotrade.futures_config import ALL_INSTRUMENTS
    instruments = list(ALL_INSTRUMENTS.keys())

    return render(request, "autotrade/risk_dashboard.html", {
        "active_nav": "risk_dashboard",
        "page_title": "Risk Dashboard",
        "risk": risk,
        "last_snap": last_snap,
        "attribution": attribution,
        "cond_orders": cond_orders,
        "instruments": instruments,
        "period": period,
    })


@login_required
def api_risk_summary(request):
    """GET: live risk summary JSON for AJAX refresh."""
    from autotrade.services.risk_engine import get_risk_summary
    return JsonResponse(get_risk_summary(request.user))


@login_required
def api_performance_attribution(request):
    """GET: performance attribution for requested period."""
    from autotrade.services.performance_attribution import get_attribution_report
    days = int(request.GET.get("days", 30))
    return JsonResponse(get_attribution_report(request.user, days=days))


# ── Phase 7: Scalp Scanner ────────────────────────────────────────────────────

@login_required
def scanner_dashboard(request):
    """Multi-instrument live scalp scanner."""
    from autotrade.services.scalp_scanner import get_latest_scan
    from autotrade.models import ScanResult
    from django.utils import timezone

    direction_filter = request.GET.get("dir", "")
    grade_filter = request.GET.get("grade", "")

    results = get_latest_scan(
        min_grade=grade_filter or None,
        direction=direction_filter or None,
    )

    # Last scan time
    last_scan = ScanResult.objects.order_by("-scanned_at").first()

    # Split into actionable vs wait
    actionable = [r for r in results if r["direction"] in ("LONG", "SHORT")]
    waiting = [r for r in results if r["direction"] == "WAIT"]

    return render(request, "autotrade/scanner.html", {
        "active_nav": "scanner",
        "page_title": "Scalp Scanner",
        "actionable": actionable,
        "waiting": waiting,
        "total": len(results),
        "direction_filter": direction_filter,
        "grade_filter": grade_filter,
        "last_scan": last_scan,
    })


@login_required
def api_scanner_results(request):
    """GET: latest scanner results as JSON."""
    from autotrade.services.scalp_scanner import get_latest_scan
    from django.utils.timezone import localtime
    results = get_latest_scan()
    for r in results:
        if r.get("scanned_at"):
            r["scanned_at"] = localtime(r["scanned_at"]).strftime("%H:%M")
    return JsonResponse({"results": results, "count": len(results)})


# ── Phase 7: Smart Alerts ─────────────────────────────────────────────────────

@login_required
def smart_alerts_dashboard(request):
    """Manage user-defined multi-condition alerts."""
    from autotrade.models import SmartAlert
    from autotrade.futures_config import ALL_INSTRUMENTS

    if request.method == "POST" and request.content_type == "application/json":
        import json
        data = json.loads(request.body)
        action = data.get("action")

        if action == "create":
            import datetime as dt
            expires_at = None
            if data.get("expires_days"):
                from django.utils import timezone
                expires_at = timezone.now() + dt.timedelta(days=int(data["expires_days"]))

            SmartAlert.objects.create(
                user=request.user,
                name=data.get("name", "My Alert"),
                instrument=data.get("instrument", "NIFTY").upper(),
                condition_type=data.get("condition_type", "SPOT_CROSS_ABOVE"),
                threshold_value=float(data.get("threshold_value") or 0) or None,
                direction_filter=data.get("direction_filter", ""),
                notify_telegram=data.get("notify_telegram", True),
                notify_email=data.get("notify_email", False),
                notify_webhook=data.get("notify_webhook", False),
                repeat=data.get("repeat", False),
                cooldown_minutes=int(data.get("cooldown_minutes") or 30),
                expires_at=expires_at,
            )
            return JsonResponse({"success": True})

        if action == "pause":
            SmartAlert.objects.filter(id=data["id"], user=request.user, status="active").update(status="paused")
            return JsonResponse({"success": True})

        if action == "resume":
            SmartAlert.objects.filter(id=data["id"], user=request.user, status="paused").update(status="active")
            return JsonResponse({"success": True})

        if action == "delete":
            SmartAlert.objects.filter(id=data["id"], user=request.user).delete()
            return JsonResponse({"success": True})

        return JsonResponse({"error": "unknown action"}, status=400)

    alerts = SmartAlert.objects.filter(user=request.user).order_by("-created_at")[:100]
    instruments = sorted(set(
        ["NIFTY", "BANKNIFTY", "SENSEX"] + list(__import__("autotrade.futures_config", fromlist=["ALL_INSTRUMENTS"]).ALL_INSTRUMENTS.keys())
    ))

    return render(request, "autotrade/smart_alerts.html", {
        "active_nav": "smart_alerts",
        "page_title": "Smart Alerts",
        "alerts": alerts,
        "instruments": instruments,
        "condition_choices": __import__("autotrade.models", fromlist=["SmartAlert"]).SmartAlert.CONDITION_CHOICES,
    })


# ── Phase 7: API Key Management ───────────────────────────────────────────────

@login_required
def api_key_management(request):
    """Create / view / revoke user's Phase 7 API key."""
    from publicapi.models import APIKey

    if request.method == "POST":
        import json
        data = json.loads(request.body) if request.content_type == "application/json" else {}
        action = data.get("action") or request.POST.get("action")

        if action == "create":
            tier = data.get("tier", "free")
            if tier not in ("free", "trader", "pro", "institutional"):
                tier = "free"
            # Only admins can assign institutional
            if tier == "institutional" and not request.user.is_staff:
                tier = "pro"
            key, created = APIKey.objects.get_or_create(
                user=request.user,
                defaults={"tier": tier},
            )
            if not created:
                key.tier = tier
                key.save(update_fields=["tier"])
            return JsonResponse({"success": True, "key": key.key, "tier": key.tier})

        if action == "revoke":
            APIKey.objects.filter(user=request.user).update(is_active=False)
            return JsonResponse({"success": True})

        if action == "regenerate":
            import secrets
            APIKey.objects.filter(user=request.user).update(
                key=f"sk-{secrets.token_urlsafe(40)}", is_active=True
            )
            return JsonResponse({"success": True})

        return JsonResponse({"error": "unknown action"}, status=400)

    # GET
    api_key = None
    try:
        api_key = APIKey.objects.get(user=request.user)
    except APIKey.DoesNotExist:
        pass

    return render(request, "autotrade/api_key_management.html", {
        "active_nav": "api_keys",
        "page_title": "API Key Management",
        "api_key": api_key,
    })


# ── Strategy Guide ──────────────────────────────────────────────────────────
@login_required
def strategy_guide(request):
    """Comprehensive guide to all 51 strategy plugins with clear explanations."""
    from strategy.base import registry
    import strategy.plugins.orb, strategy.plugins.vwap_cross
    import strategy.plugins.wyckoff, strategy.plugins.smart_money
    import strategy.plugins.option_buying, strategy.plugins.short_straddle
    import strategy.plugins.momentum_stock, strategy.plugins.earnings_breakout
    import strategy.plugins.ema_crossover, strategy.plugins.iron_condor
    import strategy.plugins.pcr_momentum, strategy.plugins.ob_strategies
    import strategy.plugins.fut_strategies, strategy.plugins.smc_full_strategies

    # Build structured plugin data
    categories = {
        "option_buying": {"label": "Option Buying", "icon": "fa-arrow-trend-up",
                          "color": "green", "desc": "Buy CE or PE options to profit from directional moves. High reward, defined risk (premium paid is max loss).", "strategies": []},
        "option_selling": {"label": "Option Selling", "icon": "fa-hand-holding-dollar",
                           "color": "amber", "desc": "Sell options to collect premium. Profit from time decay. Requires margin. Risk: unlimited on naked legs.", "strategies": []},
        "futures": {"label": "Futures & Intraday", "icon": "fa-chart-line",
                    "color": "blue", "desc": "Buy or short index/stock futures. Leveraged directional play. Tight stop-losses required.", "strategies": []},
        "smart_money": {"label": "Smart Money (SMC)", "icon": "fa-building-columns",
                        "color": "purple", "desc": "Follow institutional footprints: Order Blocks, Fair Value Gaps, Liquidity sweeps. Advanced precision entries.", "strategies": []},
        "wyckoff": {"label": "Wyckoff Method", "icon": "fa-wave-square",
                    "color": "cyan", "desc": "Read market phases: Accumulation → Markup → Distribution → Markdown. Low frequency, high accuracy.", "strategies": []},
        "other": {"label": "Quantitative / Mixed", "icon": "fa-brain",
                  "color": "orange", "desc": "PCR momentum, earnings plays, stock futures momentum. Quant and hybrid approaches.", "strategies": []},
    }

    backtest_90d = {
        "Gap Fill Reversal": {"win": 70, "return": 174, "trades": 10},
        "VWAP Reclaim Options": {"win": 60, "return": 101, "trades": 5},
        "Trend Day Ride": {"win": 57, "return": 80, "trades": 7},
        "Iron Condor": {"win": 54, "return": 312, "trades": 43},
        "Premium Discount Zone Options (SMC)": {"win": 50, "return": 189, "trades": 34},
        "Short Straddle / Strangle": {"win": 56, "return": 220, "trades": 54},
        "Wyckoff": {"win": 80, "return": 1.4, "trades": 5},
        "Liquidity Sweep Reversal": {"win": 40, "return": 32, "trades": 5},
        "Fair Value Gap Options (SMC)": {"win": 60, "return": 36, "trades": 5},
    }

    for name, cls in sorted(registry._strategies.items()):
        cat = getattr(cls, 'category', '') or 'other'
        if cat not in categories:
            cat = 'other'
        inst = cls()
        bt = backtest_90d.get(name, {})
        categories[cat]["strategies"].append({
            "name": name,
            "description": (inst.__class__.__doc__ or "").strip().split('\n')[0][:120],
            "sl_pct": getattr(cls, 'SL_PCT', 25),
            "t1_pct": getattr(cls, 'T1_PCT', 35),
            "t2_pct": getattr(cls, 'T2_PCT', 65),
            "vix_max": getattr(cls, 'VIX_MAX', 22),
            "time_start": getattr(cls, 'TIME_START', '09:15'),
            "time_end": getattr(cls, 'TIME_END', '15:00'),
            "win_rate": bt.get("win"),
            "total_return": bt.get("return"),
            "trades": bt.get("trades"),
        })

    # Sort: categories with most strategies first; strategies alphabetically
    cat_list = [(k, v) for k, v in categories.items() if v["strategies"]]
    cat_list.sort(key=lambda x: -len(x[1]["strategies"]))

    total_strategies = sum(len(v["strategies"]) for v in categories.values())

    return render(request, "autotrade/strategy_guide.html", {
        "active_nav": "guide",
        "page_title": "Strategy Guide",
        "categories": cat_list,
        "total_strategies": total_strategies,
        "backtest_90d": backtest_90d,
    })


@login_required
def user_admin_guide(request):
    """User & Admin guide — roles, credentials, access matrix, full flow."""
    from django.contrib.auth.models import User
    from autotrade.models import StrategyDeployment

    users_data = []
    for u in User.objects.filter(username__in=["platform_admin", "pro_trader", "free_user"]):
        try:
            sub = u.subscription
            plan = sub.plan
            is_pro = sub.is_pro
        except Exception:
            plan, is_pro = "free", False
        try:
            atp = u.autotrade_profile
            balance = atp.virtual_balance
            paper = atp.paper_mode
        except Exception:
            balance, paper = 0, True
        deploys = StrategyDeployment.objects.filter(user=u).count()
        users_data.append({
            "username": u.username,
            "plan": plan,
            "is_pro": is_pro,
            "balance": balance,
            "paper": paper,
            "deploys": deploys,
            "is_admin": u.is_superuser,
        })

    return render(request, "autotrade/user_admin_guide.html", {
        "active_nav": "user_guide",
        "page_title": "User & Admin Guide",
        "users_data": users_data,
    })


# ── Algo health (staff) — is the algo running, and is it any good? ──────────
@login_required
def algo_health(request):
    if not request.user.is_staff:
        return redirect("/autotrade/")
    from .algo_health import build, replay

    if request.GET.get("refresh") == "replay":
        replay(refresh=True)
        return redirect("algo_health")
    return render(request, "autotrade/algo_health.html", {"h": build()})
