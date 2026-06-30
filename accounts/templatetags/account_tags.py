from django import template

register = template.Library()


@register.filter
def get_item(d, key):
    return d.get(key, {})


@register.filter
def split(value, delimiter=","):
    return str(value).split(delimiter)


@register.filter
def mul(value, arg):
    try:
        return float(value) * float(arg)
    except (ValueError, TypeError):
        return 0


@register.filter
def div(value, arg):
    try:
        return float(value) / float(arg)
    except (ValueError, TypeError, ZeroDivisionError):
        return 0


@register.filter
def abs_val(value):
    try:
        return abs(float(value))
    except (ValueError, TypeError):
        return value


@register.filter
def replace(value, arg):
    """Usage: {{ value|replace:"old:new" }} or {{ value|replace:"_: " }}"""
    try:
        parts = arg.split(":", 1)
        if len(parts) == 2:
            return str(value).replace(parts[0], parts[1])
        return str(value)
    except Exception:
        return value
