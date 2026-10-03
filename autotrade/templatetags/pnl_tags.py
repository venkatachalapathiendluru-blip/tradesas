"""Rupee formatting for the P&L book.

The page had nine copies of ``{% if x >= 0 %}+{% endif %}₹{{ x }}``, which
renders a loss as "₹-1384" — the sign lands after the currency mark. The
inr filter keeps the sign in front and is the only place the format is
decided.
"""
from django import template

register = template.Library()


@register.filter
def inr(value, places=0):
    """Format a P&L number as a rupee amount with the sign in front.

    ``+18522`` -> "+\u20b918,522", ``-1384.4`` -> "\u2212\u20b91,384".
    """
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "\u2014"
    if n >= 0:
        return "+\u20b9{:,.{p}f}".format(n, p=int(places))
    # U+2212 MINUS SIGN, not a hyphen — it aligns with digit width in the
    # monospace numerals and does not read as a separator.
    return "\u2212\u20b9{:,.{p}f}".format(-n, p=int(places))


@register.filter
def rupees(value):
    """Unsigned rupee amount with Indian digit grouping: 129252.75 -> "₹1,29,253".
    For money that is not a profit/loss (invested, received, balances)."""
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return "—"
    sign = "-" if n < 0 else ""
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return f"{sign}₹{s}"
