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
    """Validate Bearer token, return (user, None) or (None, error_response)."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None, JsonResponse({"error": "Missing Authorization: Bearer <token>"}, status=401)
    token_key = auth.split(" ", 1)[1].strip()
    try:
        from accounts.models import APIToken
        tok = APIToken.objects.select_related("user").get(key=token_key, is_active=True)
        return tok.user, None
    except Exception:
        return None, JsonResponse({"error": "Invalid or inactive API token"}, status=403)


def api_docs(request):
    docs = {
        "version": "1.0",
        "base_url": "/api/v1/",
        "auth": "Authorization: Bearer <your_api_token>",
        "get_token": "Login → Profile → API Token",
        "endpoints": {
            "GET /api/v1/signals/": "Latest trade signals (NIFTY/SENSEX/BANKNIFTY)",
            "GET /api/v1/signals/?index=NIFTY&limit=10": "Filtered signals",
            "GET /api/v1/market/snapshot/": "Current VIX, PCR, spot prices",
            "GET /api/v1/option-chain/?index=NIFTY": "Option chain summary",
            "GET /api/v1/backtest/?index=NIFTY": "Latest backtest results",
            "GET /api/v1/events/": "Upcoming high-impact market events",
        },
        "rate_limits": {"signals": "60/hr", "market": "120/hr", "option_chain": "30/hr"},
    }
    return JsonResponse(docs)


@ratelimit(key="ip", rate="60/h", method="GET", block=True)
@require_GET
def api_signals(request):
    user, err = _authenticate(request)
    if err:
        return err
    from accounts.models import TradeSignal
    index = request.GET.get("index", "").upper()
    limit = min(int(request.GET.get("limit", 20)), 100)
    qs = TradeSignal.objects.order_by("-generated_at")
    if index in ("NIFTY", "SENSEX", "BANKNIFTY"):
        qs = qs.filter(index=index)
    signals = []
    for s in qs[:limit]:
        signals.append({
            "id": s.id,
            "index": s.index,
            "direction": s.direction,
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
    return JsonResponse({"signals": signals, "count": len(signals)})


@ratelimit(key="ip", rate="120/h", method="GET", block=True)
@require_GET
def api_market_snapshot(request):
    user, err = _authenticate(request)
    if err:
        return err
    from django.core.cache import cache
    from marketdata.models_indicators import VIXIndicator
    vix_row = VIXIndicator.objects.order_by("-date").first()
    snapshot = {}
    for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
        cached = cache.get(f"signal_unified_{idx}") or {}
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
    user, err = _authenticate(request)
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
    user, err = _authenticate(request)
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
    user, err = _authenticate(request)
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
