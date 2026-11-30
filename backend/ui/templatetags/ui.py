"""Template filters, so the templates stay dumb (R3).

A template that computes is a template that cannot be tested, and the arithmetic is
always the same three cases: seconds, minutes, hours.
"""

from django import template
from django.utils.safestring import mark_safe
from ui.src import seatbelt, sorting, thumbs, timecode

register = template.Library()


@register.simple_tag
def sort_th(columns, now, base_qs, key: str) -> str:
    """One `<th>` of a list table: sortable where the server can sort it.

    Built once, here, because seven hand-written sort-link blocks would drift within a
    month (docs/UI-FIXES.md #3). `columns` is the page's column spec (`ui.src.sorting`),
    `now` the column and direction currently sorted or `None`, and `base_qs` the page's
    address without the sort, the direction and the page number. The sorted column shows
    its arrow and carries `aria-sort`; the others carry nothing; a column with no
    server-side order renders a plain label, never a link that does nothing.
    """
    column = (columns or {}).get(key)
    if column is None:
        raise ValueError(f"no such column in the page's sort spec: {key!r}")
    return mark_safe(sorting.th_html(key, column, now, base_qs))


@register.simple_tag
def read_only() -> bool:
    """The seatbelt's flag, read per call like every other reader of it.

    A page that offers an action has to be able to decline to offer it: the flag is read
    here at render time, not captured, so a test can set it in-process and an operator's
    container gets the truth rather than the environment the worker started with.
    """
    return seatbelt.read_only()


@register.simple_tag
def thumb_src(row) -> str:
    """The URL a grid poster renders, one rule for every seam that builds one.

    `row` is a shaped grid row (the grids pass rows) or a bare id string; either way
    `ui.src.thumbs.serve_url` answers the archive's own `/v2/thumb/...` URL when the
    cache has the file, else the i.ytimg.com hotlink (the honest fallback), else ""
    when there is no id -- the template's no-thumb branch takes that.

    This tag stats one file per row (`os.path.exists` inside `serve_url`), which is
    fine at 50 rows a page -- and it is exactly why the row shapers, not the view,
    carry the cost: the view must stay one price whether or not the grid is drawn.
    """
    if isinstance(row, str):
        return thumbs.serve_url(row)
    return thumbs.serve_url((row or {}).get("youtube_id"))


@register.simple_tag
def channel_thumb_src(channel_id, kind: str = "thumb", fallback=None) -> str:
    """The channel page's artwork URL, same one rule as `thumb_src`: the cached file
    when it exists, else the document's own hotlink (`fallback`), else "".
    """
    return thumbs.channel_art_url(channel_id, kind=kind, fallback=fallback)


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
    """`1715376165` -> `2024-05-10`. `date_downloaded` is an epoch int, not an ISO string,
    and Django's `date` filter on an int renders nothing at all -- which looks like a video
    that was never downloaded.

    Two units reach here, and being wrong about which one is not subtle: a document field is
    epoch *seconds*, an Elasticsearch `max`/`min` aggregation on a date field is epoch
    *milliseconds*. Passing milliseconds through as seconds does not fail quietly -- it
    renders the year 56656, and before this filter tolerated both, it raised a ValueError
    that turned the channel index into a 500. The threshold is the one boundary both units
    agree on: nothing archived before 1973 is in seconds that large, and nothing plausible in
    milliseconds is that small.
    """
    from datetime import datetime, timezone

    try:
        stamp = int(value)
    except (TypeError, ValueError):
        return ""
    if stamp <= 0:
        return ""
    if stamp > 100_000_000_000:  # milliseconds: ~1973 in seconds is 1e11
        stamp //= 1000
    try:
        return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


@register.filter
def linkify(value) -> str:
    """Comment or description text as HTML: timecodes seek, URLs open, words escaped.

    The escaping happens inside `ui.src.timecode.linkify`, which returns the result
    already marked safe -- so this filter must not wrap it again, and the template
    needs no `|safe`. Running `linebreaksbr` after it is fine: it leaves safe data
    alone and only adds the `<br>` elements.
    """
    return timecode.linkify(value)


@register.filter
def spoken(value) -> str:
    """`1234.5` -> `20m 34s`: a transcript position, said rather than formatted as a clock.

    Seconds-only stamps belong in cue links (`1:02:03` is what a URL carries); a summary line
    reads better as `20m 34s`, which is why the two forms are different filters.
    """
    return duration(round(float(value) if value is not None else 0))
