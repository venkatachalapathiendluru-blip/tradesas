# marketdata/templatetags/dict_extras.py
from django import template

register = template.Library()


@register.filter(name="get_item")
@register.filter
def dict_get(d, key):
    """Safely get a key from a dict in templates"""
    if d is None:
        return None
    return d.get(key)


@register.filter
def humanize_enum(value):
    """Convert SNAKE_CASE → Title Case with spaces.  MILD_BEARISH → Mildly Bearish"""
    _MAP = {
        "BULLISH": "Bullish",
        "MILD_BULLISH": "Mildly Bullish",
        "NEUTRAL": "Neutral",
        "SIDEWAYS": "Sideways",
        "MILD_BEARISH": "Mildly Bearish",
        "BEARISH": "Bearish",
        "BUY_CE": "Buy CALL",
        "BUY_PE": "Buy PUT",
        "WAIT": "Wait",
        "HIGH": "High",
        "LOW": "Low",
        "MODERATE": "Moderate",
        "TREND_BULLISH": "Trending Bullish",
        "TREND_BEARISH": "Trending Bearish",
        "HIGH_VOLATILITY": "High Volatility",
        "EXPIRY_TRAP": "Expiry Trap",
        "THETA_CRUSH": "Theta Crush",
    }
    if not value:
        return "—"
    return _MAP.get(str(value).upper(), str(value).replace("_", " ").title())
