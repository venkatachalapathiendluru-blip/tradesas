"""
Public API v1 — token-authenticated REST endpoints for external consumers.
Auth: Authorization: Bearer <api_token>
Docs: /api/v1/
"""
import datetime
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST
from django.utils import timezone
from django_ratelimit.decorators import ratelimit


def _authenticate(request):
    """
    Validate Bearer token. Supports two token systems:
    1. publicapi.APIKey (Phase 7) — preferred, rate-limited per plan tier
    2. accounts.APIToken (legacy) — still accepted for backwards compatibility
    Returns (user, api_key_or_None, error_response_or_None).
    """
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None, None, JsonResponse({"error": "Missing Authorization: Bearer <token>"}, status=401)
    token_key = auth.split(" ", 1)[1].strip()

    # Phase 7: APIKey system
    try:
        from publicapi.models import APIKey
        api_key = APIKey.objects.select_related("user").get(key=token_key, is_active=True)
        if api_key.is_rate_limited:
            return None, None, JsonResponse({
                "error": "Rate limit exceeded",
                "requests_today": api_key.requests_today,
                "daily_limit": api_key.daily_limit,
                "tier": api_key.tier,
                "reset": "midnight IST",
            }, status=429)
        api_key.record_request()
        return api_key.user, api_key, None
    except Exception:
        pass

    # Legacy: accounts.APIToken
    try:
        from accounts.models import APIToken
        tok = APIToken.objects.select_related("user").get(key=token_key, is_active=True)
        return tok.user, None, None
    except Exception:
        return None, None, JsonResponse({"error": "Invalid or inactive API token"}, status=403)


def api_docs(request):
    docs = {
        "version": "1.1",
        "base_url": "/api/v1/",
        "auth": "Authorization: Bearer <your_api_key>",
        "get_key": "Login → /autotrade/api-keys/ or POST /api/v1/keys/create/",
        "rate_limits": {
            "free": "100 requests/day",
            "trader": "1,000 requests/day",
            "pro": "10,000 requests/day",
            "institutional": "Unlimited",
        },
        "endpoints": {
            "GET /api/v1/":                         "This documentation",
            "GET /api/v1/signals/":                 "Latest trade signals (NIFTY/SENSEX/BANKNIFTY)",
            "GET /api/v1/market/snapshot/":         "Current VIX, PCR, spot prices for all indices",
            "GET /api/v1/option-chain/":            "Option chain summary (requires Upstox auth)",
            "GET /api/v1/backtest/":                "Latest backtest results",
            "GET /api/v1/events/":                  "Upcoming high-impact market events",
            "GET /api/v1/scanner/":                 "Live multi-instrument scalp scanner results [Phase 7]",
            "GET /api/v1/futures/positions/":       "Your open futures positions [Pro+]",
            "GET /api/v1/risk/":                    "Portfolio risk summary (VaR, Greeks) [Institutional]",
            "GET /api/v1/token/":                   "Your API key info and usage stats",
        },
    }
    return JsonResponse(docs)


@ratelimit(key="ip", rate="60/h", method="GET", block=True)
@require_GET
def api_signals(request):
    user, _api_key, err = _authenticate(request)
    if err:
        return err
    from accounts.models import TradeSignal
    from accounts.telegram_access import is_entitled
    from django.utils import timezone as _tz
    import datetime as _dt

    index = request.GET.get("index", "").upper()
    try:
        limit = max(1, min(int(request.GET.get("limit", 20)), 100))
    except (TypeError, ValueError):
        limit = 20
    qs = TradeSignal.objects.order_by("-generated_at")
    # Live signals are the paid product. Free / lapsed keys still work, but only see
    # signals at least 24h old (enough to evaluate the track record, useless to trade).
    delayed = not is_entitled(user)
    if delayed:
        qs = qs.filter(generated_at__lte=_tz.now() - _dt.timedelta(hours=24))
    if index in ("NIFTY", "SENSEX", "BANKNIFTY"):
        qs = qs.filter(index=index)
    # Optional, additive filter; default remains all sources.
    src = request.GET.get("strategy_source", "").upper()
    if src in dict(TradeSignal.STRATEGY_SOURCE_CHOICES):
        qs = qs.filter(strategy_source=src)
    signals = []
    for s in qs[:limit]:
        signals.append({
            "id": s.id,
            "index": s.index,
            "direction": s.direction,
            "strategy_source": s.strategy_source,
            "signal_type": s.signal_type,
            "confidence_score": s.confidence_score,
            "spot": float(s.spot) if s.spot else None,
            "strike": s.strike,
            "entry_lo": float(s.entry_lo) if s.entry_lo else None,
            "entry_hi": float(s.entry_hi) if s.entry_hi else None,
            "stop_loss": float(s.stop_loss) if s.stop_loss else None,
            "target1": float(s.target1) if s.target1 else None,
            "target2": float(s.target2) if s.target2 else None,
            "outcome": s.outcome,
            "pnl_pct": float(s.pnl_pct) if s.pnl_pct else None,
            "generated_at": s.generated_at.isoformat(),
        })
    body = {"signals": signals, "count": len(signals)}
    if delayed:
        body["delayed_24h"] = True
        body["note"] = "Free and lapsed keys see signals older than 24 hours. Upgrade for live signals."
    return JsonResponse(body)


@ratelimit(key="ip", rate="120/h", method="GET", block=True)
@require_GET
def api_market_snapshot(request):
    user, _api_key, err = _authenticate(request)
    if err:
        return err
    from django.core.cache import cache
    from marketdata.models_indicators import VIXIndicator
    vix_row = VIXIndicator.objects.order_by("-date").first()
    snapshot = {}
    for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
        # data_cache blob has spot/pcr/max_pain/atm — the old
        # "signal_unified_{idx}" Redis key was never written by anything.
        try:
            from optionchain.data_cache import get as _dc_get

            cached = _dc_get(idx) or {}
        except Exception:
            cached = {}
        snapshot[idx] = {
            "spot": cached.get("spot"),
            "change_pct": cached.get("change_pct"),
            "pcr": cached.get("pcr"),
            "vix": float(vix_row.vix_value) if vix_row else None,
            "max_pain": cached.get("max_pain"),
            "atm": cached.get("atm"),
        }
    return JsonResponse({"market": snapshot, "timestamp": timezone.now().isoformat()})


@ratelimit(key="ip", rate="30/h", method="GET", block=True)
@require_GET
def api_option_chain(request):
    user, _api_key, err = _authenticate(request)
    if err:
        return err
    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        return JsonResponse({"error": "Invalid index. Use NIFTY, SENSEX, or BANKNIFTY"}, status=400)
    from django.core.cache import cache
    cached = cache.get(f"oc:{index}")
    if not cached:
        return JsonResponse({"error": "No option chain data — Upstox auth required"}, status=503)
    strikes = [
        {
            "strike": s.get("strike"),
            "ce_ltp": s.get("ce_ltp"), "ce_oi": s.get("ce_oi"),
            "pe_ltp": s.get("pe_ltp"), "pe_oi": s.get("pe_oi"),
            "is_atm": s.get("strike") == cached.get("atm"),
        }
        for s in cached.get("strikes", [])
    ]
    return JsonResponse({
        "index": index, "atm": cached.get("atm"),
        "pcr": cached.get("pcr"), "max_pain": cached.get("max_pain"),
        "expiry": str(cached.get("expiry", "")),
        "strikes": strikes, "updated_at": timezone.now().isoformat(),
    })


@require_GET
def api_backtest(request):
    user, _api_key, err = _authenticate(request)
    if err:
        return err
    from marketdata.models import BacktestRun
    index = request.GET.get("index", "").upper()
    qs = BacktestRun.objects.filter(status="DONE").order_by("-run_date")
    if index in ("NIFTY", "SENSEX", "BANKNIFTY"):
        qs = qs.filter(index=index)
    return JsonResponse({
        "results": [
            {
                "index": r.index, "period_days": r.period_days,
                "run_date": r.run_date.strftime("%Y-%m-%d") if r.run_date else None,
                "total_trades": r.total_trades, "wins": r.wins, "losses": r.losses,
                "accuracy_pct": float(r.accuracy_pct) if r.accuracy_pct else None,
                "total_pnl_pct": float(r.total_pnl_pct) if r.total_pnl_pct else None,
                "data_quality": r.data_quality,
            }
            for r in qs[:10]
        ]
    })


@require_GET
def api_events(request):
    user, _api_key, err = _authenticate(request)
    if err:
        return err
    from accounts.models import MarketEvent
    days = min(int(request.GET.get("days", 30)), 90)
    today = timezone.now().date()
    events = MarketEvent.objects.filter(
        date__range=[today, today + datetime.timedelta(days=days)]
    ).order_by("date")
    return JsonResponse({
        "events": [
            {
                "date": e.date.strftime("%Y-%m-%d"),
                "title": e.title, "event_type": e.event_type,
                "severity": e.severity, "expected_bias": e.expected_bias,
                "days_away": (e.date - today).days,
            }
            for e in events
        ]
    })


# ── Token Management API ───────────────────────────────────────────────────────

def api_token_info(request):
    """
    GET /api/v1/token/ — get your own API token info (requires session login, not Bearer).
    POST /api/v1/token/rotate/ — regenerate the token secret.
    DELETE /api/v1/token/revoke/ — deactivate token.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Login required"}, status=401)

    from accounts.models import APIToken
    token, _ = APIToken.objects.get_or_create(user=request.user)

    if request.method == "GET":
        return JsonResponse({
            "token": token.key,
            "scope": token.scope,
            "is_active": token.is_active,
            "created_at": token.created_at.isoformat(),
            "last_used": token.last_used.isoformat() if token.last_used else None,
            "expires_at": token.expires_at.isoformat() if token.expires_at else None,
            "docs": "/api/v1/",
            "usage": "Authorization: Bearer <token>",
        })

    if request.method == "POST":
        # Rotate: generate a new key
        import secrets
        token.key = secrets.token_urlsafe(40)
        token.is_active = True
        token.save(update_fields=["key", "is_active"])
        return JsonResponse({"ok": True, "new_token": token.key, "message": "Token rotated. Update your integrations."})

    if request.method == "DELETE":
        token.is_active = False
        token.save(update_fields=["is_active"])
        return JsonResponse({"ok": True, "message": "Token revoked."})

    return JsonResponse({"error": "Method not allowed"}, status=405)


# ── Phase 7: New public API endpoints ─────────────────────────────────────────

@require_GET
def api_scanner(request):
    """GET /api/v1/scanner/ — live scalp scanner results (all instruments)."""
    user, _api_key, err = _authenticate(request)
    if err:
        return err
    from autotrade.services.scalp_scanner import get_latest_scan
    min_grade = request.GET.get("min_grade", "")
    direction = request.GET.get("direction", "")
    results = get_latest_scan(
        min_grade=min_grade or None,
        direction=direction.upper() or None,
    )
    for r in results:
        if r.get("scanned_at"):
            r["scanned_at"] = r["scanned_at"].isoformat()
    return JsonResponse({
        "scanner": results,
        "count": len(results),
        "actionable": sum(1 for r in results if r["direction"] in ("LONG", "SHORT")),
    })


@require_GET
def api_futures_positions(request):
    """GET /api/v1/futures/positions/ — caller's open futures positions [Pro+]."""
    user, api_key, err = _authenticate(request)
    if err:
        return err
    if api_key and api_key.tier == "free":
        return JsonResponse({"error": "Futures positions require Trader plan or above"}, status=403)
    from autotrade.models import FuturesPosition
    positions = FuturesPosition.objects.filter(user=user, status="OPEN").values(
        "id", "instrument", "direction", "lots", "lot_size",
        "entry_price", "unrealized_pnl", "strategy_name", "created_at",
    )
    data = []
    for p in positions:
        p["created_at"] = p["created_at"].isoformat()
        data.append(p)
    return JsonResponse({"positions": data, "count": len(data)})


@require_GET
def api_risk_summary(request):
    """GET /api/v1/risk/ — portfolio risk summary [Institutional]."""
    user, api_key, err = _authenticate(request)
    if err:
        return err
    if api_key and api_key.tier not in ("institutional", "pro"):
        return JsonResponse({"error": "Risk summary requires Pro or Institutional plan"}, status=403)
    from autotrade.services.risk_engine import get_risk_summary
    return JsonResponse(get_risk_summary(user))


@require_GET
def api_key_info(request):
    """GET /api/v1/keys/ — your API key usage stats (session auth OR Bearer)."""
    if not request.user.is_authenticated:
        # Try Bearer
        user, api_key, err = _authenticate(request)
        if err:
            return err
    else:
        user = request.user
        api_key = None
        try:
            from publicapi.models import APIKey
            api_key = APIKey.objects.get(user=user)
        except Exception:
            pass

    if not api_key:
        return JsonResponse({"message": "No Phase 7 API key found. Create one via /autotrade/api-keys/"})

    return JsonResponse({
        "tier": api_key.tier,
        "daily_limit": api_key.daily_limit,
        "requests_today": api_key.requests_today,
        "requests_remaining": max(0, api_key.daily_limit - api_key.requests_today),
        "requests_total": api_key.requests_total,
        "is_rate_limited": api_key.is_rate_limited,
        "last_used_at": api_key.last_used_at.isoformat() if api_key.last_used_at else None,
        "key_prefix": api_key.key[:12] + "…",
    })
