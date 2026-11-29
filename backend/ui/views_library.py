"""The channel index screen: what is here, and which channels eat the GPUs (B1/B3).

A read-only page over one aggregation. `ui.src.library` owns the query and the shaping;
this module owns the address, the page arithmetic and what a refusal looks like.

Two refusals have their own status codes because they are different facts:

* 400 -- the address asked for a sort or a page this page does not have; the message names
  the value, because "something went wrong" teaches nothing about a typo in a URL;
* 503 -- the index did not answer. Never a 200 with no rows: an unreachable index and an
  archive with no channels must not paint the same picture.
"""

from __future__ import annotations

import logging

from django.shortcuts import render
from ui.src import library, sorting
from ui.src.catalog import Unavailable
from ui.views import ShellView

logger = logging.getLogger(__name__)


class LibraryView(ShellView):
    """Every channel the archive kept, one page of 50, with the transcript split."""

    def get(self, request):
        try:
            params = library.parse_params(request.GET)
        except ValueError as problem:
            return _refused(request, str(problem), 400)

        try:
            totals = library.fetch(
                sort=params["sort"],
                needs=params["needs"],
                page=params["page"],
                direction=params["dir"],
            )
        except Unavailable as problem:
            logger.warning(f"[ui] library index did not answer: {problem}")
            return _refused(request, str(problem), 503)

        windowed = library.uses_window(params["sort"], params["needs"])
        rows = totals["rows"]
        if params["needs"]:
            # The filter is applied to the ordered buckets, not to a page of them: see
            # `uses_window`. Every channel it removes is still in the counts in the rail.
            rows = [row for row in rows if row["needs_work"]]

        counted = _counted(totals, rows, params, windowed)
        pages = max(1, -(-counted // library.PAGE_SIZE))
        start = (params["page"] - 1) * library.PAGE_SIZE
        # Always cut the page here: the aggregation answered with buckets up to the end of
        # this page (see `library.body`), never with a slice of its own.
        shown = rows[start : start + library.PAGE_SIZE]

        page = {
            "rows": shown,
            "page": params["page"],
            "pages": pages,
            "total": counted,
        }
        return render(
            request,
            "ui/library/page.html",
            {
                "params": params,
                "page": page,
                "totals": totals,
                "sorts": library.SORT_LABELS,
                "windowed": windowed,
                "window": library.MAX_BUCKETS,
                "beyond": params["page"] > pages,
                "all_qs": _query(params, needs=False, page=1),
                "needs_qs": _query(params, needs=True, page=1),
                "prev_qs": _query(params, page=max(1, page["page"] - 1)),
                "next_qs": _query(params, page=min(pages, page["page"] + 1)),
                # The sortable headings (docs/UI-FIXES.md #3); the base is this page's
                # address with the sort, the direction and the page taken out.
                "sort_columns": sorting.LIBRARY_COLUMNS,
                "sort_now": sorting.current(params["sort"], params["dir"]),
                "sort_base_qs": _query(
                    params, sort=library.DEFAULT_SORT, dir=None, page=1
                ),
            },
        )


def _counted(totals: dict, rows: list, params: dict, windowed: bool) -> int:
    """How many channels the pager is counting, in the same sense the rows are listed.

    With `needs` it is the channels that need work (the page hides the rest); with a
    windowed order it is what the window holds, because that is all this list can reach;
    otherwise it is the archive's distinct channel count.
    """
    if params["needs"] or (windowed and params["sort"] == "name"):
        return len(rows)
    return totals["total_channels"] or 0


def _query(params: dict, **overrides) -> str:
    """The address of this list with some keys replaced, defaults left out.

    The direction rides on the address only when it is not the one the sort already
    means, so a bare default order stays bare.
    """
    merged = {**params, **overrides}
    parts = []
    if merged.get("needs"):
        parts.append("needs=1")
    if merged.get("sort") and merged["sort"] != library.DEFAULT_SORT:
        parts.append(f"sort={merged['sort']}")
    direction = merged.get("dir")
    if direction and direction != library.DEFAULT_DIRS.get(
        merged.get("sort") or library.DEFAULT_SORT
    ):
        parts.append(f"dir={direction}")
    if merged.get("page", 1) != 1:
        parts.append(f"page={merged['page']}")
    return "&".join(parts)


def _refused(request, message: str, status: int):
    """A refusal that names what could not be done, with the status that says which."""
    response = render(
        request,
        "ui/error.html",
        {"message": message, "params": {}},
    )
    response.status_code = status
    return response
