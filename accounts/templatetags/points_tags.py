"""Points display for templates: {% load points_tags %}

    {% pts t.entry_price t.exit_price %}            → +55 pts (green) / −20 pts (red)
    {% sig_pts s.entry_lo s.entry_hi s.target1 %}   → points from the signal's planned entry
    {% pts_val entry price %}                       → number only (for sums / data attributes)

Same arithmetic as accounts.signal_pnl (entry = range midpoint for signals).
"""
from django import template
from django.utils.html import format_html

from accounts.signal_pnl import fmt_points, points, signal_points

register = template.Library()


def _span(p):
    if p is None:
        return ""
    color = "#22c55e" if p > 0 else ("#ef4444" if p < 0 else "inherit")
    return format_html('<span class="pts" style="color:{};font-weight:700;white-space:nowrap">{}</span>',
                       color, fmt_points(p))


@register.simple_tag
def pts(entry, price):
    return _span(points(entry, price))


@register.simple_tag
def sig_pts(entry_lo, entry_hi, price):
    return _span(signal_points(entry_lo, entry_hi, price))


@register.simple_tag
def pts_val(entry, price):
    p = points(entry, price)
    return "" if p is None else p


@register.filter
def points_text(value):
    """Format a precomputed points number: {{ total_points|points_text }}."""
    try:
        return fmt_points(float(value))
    except (TypeError, ValueError):
        return ""
