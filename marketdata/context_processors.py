"""Global context processor — injects market session into every template."""
from .market_utils import get_market_session


def market_session(request):
    """Adds `market_session` dict to every template context."""
    try:
        return {"market_session": get_market_session()}
    except Exception:
        return {"market_session": {
            "status": "CLOSED", "label": "Market Closed",
            "emoji": "🔴", "color": "--red",
            "reason": "", "is_live": False, "session_pct": 0,
        }}


def upstox_status(request):
    """Injects upstox_authenticated + data_source_label into every template."""
    try:
        from optionchain.upstox import is_authenticated
        auth = is_authenticated()
        if auth:
            from optionchain.data_cache import get as _dc_get
            _src = (_dc_get("NIFTY") or {}).get("source", "upstox")
            label = "UPSTOX LIVE" if _src == "upstox" else "ANGEL ONE" if _src == "angelone" else "SYNTHETIC"
        else:
            label = "SYNTHETIC"
        return {
            "upstox_authenticated": auth,
            "data_source_label": label,
        }
    except Exception:
        return {"upstox_authenticated": False, "data_source_label": "UNKNOWN"}
