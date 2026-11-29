"""The search screen (story B2), rendered by the server.

One `GET` returns the whole answer: the rows, the count with its relation ("120" or "at
least 120"), and links that carry the search to the next page. There is nothing to run in
the browser, so a result can be bookmarked, sent to another machine, and reloaded, and it
will be the same list.

The address is the request. It is parsed by `ui.src.find.parse_params`, which refuses a
value it cannot honour by name -- 400 with the offending word in the page -- instead of
quietly substituting a default. And when the index does not answer, the page says so with
a 503 rather than showing an empty table: "nothing matched" and "nothing was searched" are
different facts, and the second one is not a result.
"""

from __future__ import annotations

import logging

from django.shortcuts import render
from ui.src import catalog, find, sorting
from ui.views import ShellView

logger = logging.getLogger(__name__)


class FindView(ShellView):
    """Search the archive: titles, descriptions, tags and channel names."""

    def get(self, request):
        try:
            params = find.parse_params(request.GET)
        except ValueError as refusal:
            # 400, and the sentence names the value. Same shape as the queue's refusal.
            return _refused(request, str(refusal), 400)
        try:
            view = sorting.parse_view(request.GET)
        except ValueError as refusal:
            return _refused(request, str(refusal), 400)

        searching = (
            bool(params["terms"]) or params["has"] != "any" or params["type"] != "any"
        )

        result = None
        if not searching:
            # An empty box is not a failed search: the page explains what can be searched
            # instead of running `match_all` and presenting the newest 50 as "results".
            return _page(request, params, None, searching=False, view=view)

        try:
            result = find.search(params)
        except catalog.Unavailable as refusal:
            # Visible, not swallowed. R5: a broken index must not paint like zero hits.
            logger.warning(f"[ui] find refused: {refusal}")
            return _page(
                request,
                params,
                None,
                searching=True,
                error=str(refusal),
                status=503,
                view=view,
            )

        return _page(request, params, result, searching=True, view=view)


def _page(request, params, result, searching, error=None, status=200, view="table"):
    """One render for every state: results, zero hits, the empty box, and the failure.

    `view` is the `?view=` gate (docs/UI-FIXES.md #5): table by default, grid opt-in.
    The pager and toggle links carry it so a grid page two does not quietly fall back
    to the table.
    """
    prev_qs = next_qs = no_filter_qs = ""
    if result:
        page = result["page"]
        prev_qs = _with_view(find.query_string(params, page=max(1, page - 1)), view)
        next_qs = _with_view(find.query_string(params, page=page + 1), view)
    if params["q"]:
        # Keep the words, drop the narrowing: the next useful action after zero hits.
        no_filter_qs = find.query_string(dict(params, has="any", type="any", page=1))

    # The sortable headings. The address without the sort (page 1 of a fresh order):
    # `query_string` leaves a None sort out, which is what a heading link re-asks.
    base_qs = find.query_string(dict(params, sort=None, page=1))
    now = sorting.legacy_current(params["sort"], sorting.FIND_COLUMNS)
    table_qs = _with_view(base_qs, "table")
    grid_qs = _with_view(base_qs, "grid")

    response = render(
        request,
        "ui/find/page.html",
        {
            "params": params,
            "searching": searching,
            "result": result,
            "error_message": error,
            "sort_choices": find.SORT_CHOICES,
            "sort_label": find.SORTS.get(params["sort"], params["sort"]),
            "has_choices": find.HAS_CHOICES,
            "type_choices": find.TYPE_CHOICES,
            "page_size": find.PAGE_SIZE,
            "prev_qs": prev_qs,
            "next_qs": next_qs,
            "no_filter_qs": no_filter_qs,
            "view": view,
            "table_qs": table_qs,
            "grid_qs": grid_qs,
            "grid_rows": _grid_rows(result),
            "sort_columns": sorting.FIND_COLUMNS,
            "sort_now": now,
            "sort_base_qs": base_qs,
        },
    )
    if status != 200:
        response.status_code = status
    return response


def _with_view(qs: str, view: str) -> str:
    """An address that also names the view. `find.query_string` is not asked for it --
    its grammar is the search -- so it is appended here, and left off in the table
    state (the default) rather than written on every address."""
    if view == "table":
        return qs
    return f"{qs}&view=grid" if qs else "view=grid"


def _grid_rows(result: dict | None) -> list[dict]:
    """The rows the grid prints, shaped once so the shared `_grid.html` partial does
    not care which list fed it. Built only in the grid state; a `None` result (the
    empty box, a failed search) is no grid at all."""
    if not result:
        return []
    shaped = []
    for row in result["rows"]:
        shaped.append(
            {
                "youtube_id": row["youtube_id"],
                "title": row["title"],
                # Only read in the grid state; this is the whole privacy trade
                # (docs/UI-FIXES.md #5) and the page says it beside the toggle.
                "thumb": row.get("vid_thumb_url"),
                "duration": row.get("duration_str")
                or ("length unknown" if not row.get("duration") else None),
                "size_text": row.get("size_text"),
                "date_downloaded": row.get("date_downloaded"),
                "has_transcript": row.get("has_transcript"),
            }
        )
    return shaped


def _refused(request, message: str, status: int):
    """A refusal that names the value and offers a way back (story C2).

    The shell's `ui/error.html` is reused rather than a second refusal page invented: one
    page that says "this address asked for something that does not exist" is enough, and
    the queue already teaches the reader what it looks like.
    """
    response = render(
        request,
        "ui/error.html",
        {"message": message, "doc": None, "params": {}},
    )
    response.status_code = status
    return response
