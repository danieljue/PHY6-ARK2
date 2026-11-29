"""Sortable column headings, built once and called by every list table.

Seven hand-written sort-link blocks would drift within a month, so the widget lives here
and in one template tag (`templatetags/ui.py: sort_th`). A page's view hands the tag three
context values:

* `sort_columns` -- that page's column spec, one dict per `<th>`, keyed by column. A
  column with no `links` entry renders a plain label: a link that does nothing is worse
  than a label, so a column the server cannot sort stays text (docs/UI-FIXES.md #3).
* `sort_now` -- `{"key": ..., "dir": "asc"|"desc"}` for the column currently sorted, or
  `None`. Only the sorted `<th>` carries `aria-sort`; the others carry nothing.
* `base_qs` -- the page's address with the sort, the direction and the page number taken
  out. The tag appends the column's own `sort=`/`dir=` values, so a heading link re-asks
  the same filtered list in a different order and lands on page 1 of it.

Each link entry maps a direction to the query parameters that produce it. Pages whose
data module takes `sort=<key>&dir=<asc|desc>` build those entries with `toggled()`.
`find` and the queue keep their existing sort vocabularies (whose values already name a
direction: `newest`, `added-oldest`, ...), so their specs map directions onto those
values instead of inventing a second mechanism.

`parse_view` is the `?view=` gate for the thumbnail grid (docs/UI-FIXES.md #5): table by
default, grid only when the address asks, and anything else refused by name rather than
quietly rendered as the table.
"""

from __future__ import annotations

import html
from urllib.parse import urlencode

DIRS = ("asc", "desc")

#: `aria-sort` does not speak the URL's vocabulary. It takes `ascending` and `descending`;
#: `asc` and `desc` are not in the ARIA 1.2 value list and are silently dropped by assistive
#: technology, so the attribute would fail the only reader it exists for while looking right
#: in the HTML. The address keeps the short form; the attribute gets the long one.
ARIA_ORDER = {"asc": "ascending", "desc": "descending"}

#: The `?view=` values a video list accepts. Table is the default and grid is opt-in:
#: every thumbnail points at i.ytimg.com, so rendering one tells Google the reader's IP
#: and which video they are looking at. That cost is stated on the page, not here.
VIEWS = ("table", "grid")


def parse_view(query, key: str = "view", default: str = "table") -> str:
    """The `?view=` parameter as a validated choice, or `ValueError` naming the value.

    `query` is anything with `.get` -- a `QueryDict` in the view, a plain dict in a test.
    The default is table, so a page that carries no `view` asks nothing of the outside.
    """
    raw = query.get(key)
    raw = "" if raw is None else str(raw).strip()
    if not raw:
        return default
    if raw not in VIEWS:
        raise ValueError(f"unknown view {raw!r} (use table or grid)")
    return raw


def toggled(key: str, label: str, cls: str = "", default: str = "desc") -> dict:
    """A column whose data module honours `sort=<key>&dir=<asc|desc>` in both directions.

    `default` is the direction a reader gets when they click the heading while no sort is
    active: biggest first for a number, A-Z for a name. Both are conventions the pages
    already state in their sort selects.
    """
    if default not in DIRS:
        raise ValueError(f"unknown default direction {default!r}")
    return {
        "label": label,
        "class": cls,
        "default": default,
        "links": {
            "asc": {"sort": key, "dir": "asc"},
            "desc": {"sort": key, "dir": "desc"},
        },
    }


def legacy_current(sort_value, columns: dict) -> dict | None:
    """Which column and direction a page's legacy sort value names, or `None`.

    Pages whose sort values already carry a direction (`newest`, `length-shortest`) do
    not get a `dir` parameter: their vocabulary is the mechanism. This maps a value back
    onto the column so the widget can mark it active and offer the other direction.
    """
    for key, column in columns.items():
        for direction, params in (column.get("links") or {}).items():
            if params.get("sort") == sort_value:
                return {"key": key, "dir": direction}
    return None


def _href(base_qs: str, params: dict) -> str:
    """`?base&sort=...&dir=...`, with the pieces the page does not carry left out."""
    pairs = [base_qs, urlencode(sorted(params.items()))]
    return "?" + "&".join(part for part in pairs if part)


def th_html(key: str, column: dict, now: dict | None, base_qs: str) -> str:
    """One `<th>`: a link when the column can be sorted, a label when it cannot.

    The sorted column shows the arrow of the direction it is in and carries
    `aria-sort` -- and nothing else on the table does. When the column is sorted and the
    other direction exists, the link toggles to it; when the data module only ever
    answers in one direction (`find` sorts `duration` longest first and nothing else),
    the arrow stays but the link goes away rather than pointing at a value that would be
    refused.
    """
    label = html.escape(column.get("label") or "")
    cls = column.get("class") or ""
    links = column.get("links") or {}

    # A page identifies the sorted column in one of two ways, and both are legitimate:
    # `legacy_current` maps a direction-baked address value back onto the column id
    # (`newest` -> `added`), while `current` passes the value straight through (`size`,
    # which is not the column id `videos`). Comparing only the first way was the bug: the
    # library and channels headings reordered the list and then showed no arrow, because
    # "size" is not "videos". Accept either name for the same column.
    mine = {p.get("sort") for p in links.values() if isinstance(p, dict)}
    active = None
    if now and (now.get("key") == key or (mine and now.get("key") in mine)):
        active = now.get("dir") if now.get("dir") in DIRS else None

    if not links:
        # Not sortable: a plain label, never a link that does nothing.
        attr = f' class="{html.escape(cls)}"' if cls else ""
        return f"<th{attr}>{label}</th>"

    if active:
        other = "asc" if active == "desc" else "desc"
        glyph = "▲" if active == "asc" else "▼"
        arrow = f'<span class="sort-arrow" aria-hidden="true">{glyph}</span>'
        if other in links:
            href = html.escape(_href(base_qs, links[other]))
            inner = f'<a href="{href}">{label} {arrow}</a>'
        else:
            # One-directional column, already sorted its only way: the arrow stays, the
            # link does not, because the value it would carry is one the page refuses.
            inner = f"{label} {arrow}"
        aria = ARIA_ORDER[active]
        attr = (
            f' class="{html.escape(cls)}" aria-sort="{aria}"'
            if cls
            else (f' aria-sort="{aria}"')
        )
        return f"<th{attr}>{inner}</th>"

    default = column.get("default") or ("desc" if "desc" in links else "asc")
    href = html.escape(_href(base_qs, links[default]))
    attr = f' class="{html.escape(cls)}"' if cls else ""
    # A sortable heading that is not the current order has to look sortable. Muting the
    # label to match the old non-sortable ones made every link invisible: the reader could
    # not tell which headings had an order behind them, so nothing on the page advertised
    # that it could be reordered at all. The pair of small arrows is the convention.
    hint = '<span class="sort-hint" aria-hidden="true">\u2195</span>'
    return f'<th{attr}><a href="{href}">{label} {hint}</a></th>'


def current(sort: str, direction: str) -> dict:
    """`sort_now` for a page whose data module takes `sort=<key>&dir=<direction>`."""
    return {"key": sort, "dir": direction}


# --- the column specs, one per list table ---------------------------------------------
#
# A spec is keyed by column; keys are what a view's `sort_now` and a template's
# `{% sort_th ... %}` call name. Classes are the width/behaviour classes the tables
# already use (`col-len` nowrap, `col-status` badge column, ...).

#: find (docs/UI-FIXES.md #3). Its sort vocabulary is fixed in `ui.src.find` and is not
#: touched: the Added column toggles through the two values that mean asc and desc
#: (`oldest`/`newest`), and Length/Size link to the single direction that module
#: computes (longest/biggest first). Title, Channel and Words get no link: relevance is
#: what a title column is ordered by there, and the channel name and the transcript
#: badge have no sort the module offers.
FIND_COLUMNS = {
    "words": {"label": "Words", "class": "col-status"},
    "title": {"label": "Title", "class": "col-title"},
    "channel": {"label": "Channel", "class": "col-channel"},
    "duration": {
        "label": "Length",
        "class": "col-len",
        "default": "desc",
        "links": {"desc": {"sort": "duration"}},
    },
    "size": {
        "label": "Size",
        "class": "col-len",
        "default": "desc",
        "links": {"desc": {"sort": "size"}},
    },
    "added": {
        "label": "Added",
        "class": "col-added",
        "default": "desc",
        "links": {"asc": {"sort": "oldest"}, "desc": {"sort": "newest"}},
    },
}

#: The download queue. Its sort values (`added-newest`, `length-shortest`, ...) already
#: name a direction, so the widget maps directions onto them and emits no `dir` param.
QUEUE_COLUMNS = {
    "status": {"label": "Status", "class": "col-status"},
    "title": {
        "label": "Title",
        "class": "col-title",
        "default": "asc",
        "links": {"asc": {"sort": "title"}},
    },
    "channel": {
        "label": "Channel",
        "class": "col-channel",
        "default": "asc",
        "links": {"asc": {"sort": "channel"}},
    },
    "length": {
        "label": "Length",
        "class": "col-len",
        "default": "desc",
        "links": {
            "asc": {"sort": "length-shortest"},
            "desc": {"sort": "length-longest"},
        },
    },
    "added": {
        "label": "Added",
        "class": "col-added",
        "default": "desc",
        "links": {"asc": {"sort": "added-oldest"}, "desc": {"sort": "added-newest"}},
    },
    "start": {"label": "Start"},
}

#: The library (channels the archive kept). Channel name stays a label: this page's
#: `sort=name` is a windowed order the aggregation cannot express, and linking a
#: heading to an order the page cannot honestly serve would be the link that does
#: nothing the spec rules out. Transcript and State have no order at all.
LIBRARY_COLUMNS = {
    "channel": {"label": "Channel", "class": "col-title"},
    "videos": toggled("size", "Videos", cls="col-len", default="desc"),
    "bytes": toggled("biggest", "Bytes", cls="col-len", default="desc"),
    "with": {"label": "Transcript", "class": "col-len"},
    "without": toggled("needs", "Without", cls="col-len", default="desc"),
    "needs": {"label": "Needs a transcript", "class": "col-len"},
    "state": {"label": "State", "class": "col-len"},
}

#: The channels index. All three of its sorts toggle.
CHANNELS_COLUMNS = {
    "channel": toggled("name", "Channel", cls="col-title", default="asc"),
    "subs": toggled("subs", "Subscribers", cls="col-len", default="desc"),
    "videos": toggled("videos", "Videos here", cls="col-len", default="desc"),
    "refreshed": {"label": "Last refreshed", "class": "col-added"},
}

#: A channel's videos (channel page). Title and Words stay labels: a title sort would
#: need a keyword subfield this page does not ask for, and the Words column is a badge,
#: not an order.
VIDEO_COLUMNS = {
    "title": {"label": "Title", "class": "col-title"},
    "length": toggled("length", "Length", cls="col-len", default="desc"),
    "words": {"label": "Words", "class": "col-len"},
    "added": toggled("added", "Added", cls="col-added", default="desc"),
}

#: Unfinished (continue). Title and Channel stay labels -- the pile is one `must_not`
#: search, and neither column has an order the index is asked for. Length and Archived
#: are the two orders `ui.src.watchstate` honours.
CONTINUE_COLUMNS = {
    "title": {"label": "Title", "class": "col-title"},
    "channel": {"label": "Channel", "class": "col-channel"},
    "length": toggled("length", "Length", cls="col-len", default="desc"),
    "added": toggled("added", "Archived", cls="col-added", default="desc"),
    "words": {"label": "Words", "class": "col-status"},
}
