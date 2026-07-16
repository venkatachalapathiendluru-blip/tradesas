from django.shortcuts import redirect
from django.core.cache import cache
from marketdata.free_live_data import get_multi_quotes


def get_cached_market_data():
    """Fetch market data with caching to reduce API calls"""
    cache_key = "dashboard_market_data"
    cached_data = cache.get(cache_key)

    if cached_data:
        return cached_data

    quotes = get_multi_quotes(["NIFTY", "SENSEX"])
    market_data = {}
    for name, quote in quotes.items():
        market_data[name] = {
            "price": quote.get("price", 0),
            "change": quote.get("change", 0),
            "change_pct": quote.get("change_pct", 0),
            "direction": quote.get("direction", "neutral"),
            "source": quote.get("source", "none"),
        }

    # Cache for 1 minute
    cache.set(cache_key, market_data, 60)
    return market_data


def dashboard(request):
    if request.user.is_authenticated:
        # Straight to the final URL — /marketdata/daily-setup/ is itself a
        # permanent redirect to /marketdata/war-room/, so pointing there
        # cost every dashboard visit an extra round trip.
        return redirect("/marketdata/war-room/")
    return redirect("/login/")
