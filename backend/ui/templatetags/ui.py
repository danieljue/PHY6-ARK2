"""Template filters, so the templates stay dumb (R3).

A template that computes is a template that cannot be tested, and the arithmetic is
always the same three cases: seconds, minutes, hours.
"""

from django import template

register = template.Library()


@register.filter
def duration(value) -> str:
    """`3321` -> `55m 21s`. Unknown or zero length is an em dash, never `0s`."""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return "—"
    if seconds <= 0:
        return "—"
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


@register.filter
def shortcount(value) -> str:
    """`238279` -> `238.3k`. Counts this large are read as magnitude, not as digits."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "?"
    if number < 1000:
        return str(number)
    if number < 1_000_000:
        return f"{number / 1000:.1f}k"
    return f"{number / 1_000_000:.1f}M"
