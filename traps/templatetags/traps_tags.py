from django import template

register = template.Library()


@register.filter
def replace(value, arg):
    """Replace all occurrences of arg[0] with arg[1]. Usage: {{ val|replace:"_: " }}"""
    try:
        old, new = arg.split(":", 1)
        return str(value).replace(old, new)
    except (ValueError, AttributeError):
        return value
