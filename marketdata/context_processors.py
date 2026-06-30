"""Global context processor — injects market session into every template."""

from .market_utils import get_market_session


def market_session(request):
    """Adds `market_session` dict to every template context."""
    try:
        return {"market_session": get_market_session()}
    except Exception:
        return {
            "market_session": {
                "status": "CLOSED",
                "label": "Market Closed",
                "emoji": "🔴",
                "color": "--red",
                "reason": "",
                "is_live": False,
                "session_pct": 0,
            }
        }


def upstox_status(request):
    """Injects upstox_authenticated + data_source_label into every template."""
    try:
        from optionchain.upstox import is_authenticated

        auth = is_authenticated()
        if auth:
            from optionchain.data_cache import get as _dc_get

            _src = (_dc_get("NIFTY") or {}).get("source", "upstox")
            label = (
                "UPSTOX LIVE"
                if _src == "upstox"
                else "ANGEL ONE" if _src == "angelone" else "SYNTHETIC"
            )
        else:
            label = "SYNTHETIC"
        return {
            "upstox_authenticated": auth,
            "data_source_label": label,
        }
    except Exception:
        return {"upstox_authenticated": False, "data_source_label": "UNKNOWN"}


def header_ticker(request):
    """Injects hdr_nifty / hdr_sensex dicts for instant header chip rendering."""
    try:
        from optionchain.data_cache import get as _dc_get

        out = {}
        for idx in ("NIFTY", "SENSEX"):
            data = _dc_get(idx) or {}
            spot = data.get("spot") or data.get("ltp")
            prev = data.get("prev_close") or data.get("close")
            if spot:
                pct = round((spot - prev) / prev * 100, 2) if prev else 0
                out[f"hdr_{idx.lower()}"] = {"spot": round(spot, 2), "pct": pct}
        return out
    except Exception:
        return {}


_LOCKED_NAV = [
    "Trade Terminal",
    "Option Chain",
    "Signal Log",
    "Swing Brief",
    "Risk Gauge",
    "Stock Scanner",
    "Sniper Levels",
    "Index Pulse",
    "P&L Book",
    "AutoTrade",
    "Algo Vault",
    "News Flow",
    "Market Intel",
    "Candle Scanner",
    "Reversal Signals",
    "Strategy Lab",
    "Price Alerts",
    "Broker Setup",
    "Subscription",
]


def demo_user(request):
    """Injects is_demo flag — demo account sees only Daily Setup."""
    is_demo = request.user.is_authenticated and request.user.username == "demo"
    return {
        "is_demo": is_demo,
        "locked_nav_items": _LOCKED_NAV if is_demo else [],
    }


def risk_agreement(request):
    """Injects risk_agreed bool so base_trading.html can show disclaimer modal."""
    if not request.user.is_authenticated:
        return {"risk_agreed": True}  # not logged in — no modal needed
    try:
        return {"risk_agreed": bool(request.user.profile.risk_agreed_at)}
    except Exception:
        return {"risk_agreed": True}  # safety fallback
