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


@register.filter
def epochdate(value) -> str:
    """`1715376165` -> `2024-05-11`. `date_downloaded` is an epoch int, not an ISO string,
    and Django's `date` filter on an int renders nothing at all -- which looks like a video
    that was never downloaded."""
    from datetime import datetime, timezone

    try:
        stamp = int(value)
    except (TypeError, ValueError):
        return ""
    if stamp <= 0:
        return ""
    return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d")


@register.filter
def spoken(value) -> str:
    """`1234.5` -> `20m 34s`: a transcript position, said rather than formatted as a clock.

    Seconds-only stamps belong in cue links (`1:02:03` is what a URL carries); a summary line
    reads better as `20m 34s`, which is why the two forms are different filters.
    """
    return duration(round(float(value) if value is not None else 0))
