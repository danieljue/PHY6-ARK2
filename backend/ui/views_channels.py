"""The channel index (work package CHANNELS), rendered by the server.

One `GET` returns the whole answer: the rows, the count, the sort, and pager links
that carry the sort and the page number in the address. Nothing runs in the browser,
so the list can be bookmarked and reloaded unchanged.

The three states stay three states, on purpose: rows, an empty archive (a sentence,
never a bare table), and an index that did not answer (503 -- "nothing was searched"
is not a result). The shape follows `views_find.py`, which the shell already owns.
"""

from __future__ import annotations

import logging

from django.shortcuts import render
from ui.src import catalog, channels, sorting
from ui.views import ShellView

logger = logging.getLogger(__name__)


class ChannelsView(ShellView):
    """Browse every channel the archive keeps."""

    def get(self, request):
        try:
            params = channels.parse_params(request.GET)
        except ValueError as refusal:
            # 400, and the sentence names the value. Same shape as find's refusal.
            return _refused(request, str(refusal))

        try:
            result = channels.search(params)
        except catalog.Unavailable as refusal:
            # Visible, not swallowed: an index that did not answer is not an archive
            # with no channels, and the page must never paint the second as the first.
            logger.warning(f"[ui] channels refused: {refusal}")
            return _page(request, params, None, error=str(refusal), status=503)

        return _page(request, params, result)


def _page(request, params, result, error=None, status=200):
    """One render for every state: rows, the empty archive, and the failure."""
    prev_qs = next_qs = ""
    if result:
        page = result["page"]
        prev_qs = channels.query_string(params, page=max(1, page - 1))
        next_qs = channels.query_string(params, page=page + 1)

    # The sortable headings (docs/UI-FIXES.md #3). `base_qs` is this page's address with
    # the sort, the direction and the page taken out -- what a heading link re-asks for
    # its own order, from page 1.
    base_qs = channels.query_string({"page": 1})
    response = render(
        request,
        "ui/channels/page.html",
        {
            "params": params,
            "result": result,
            "error_message": error,
            "sort_choices": channels.SORT_CHOICES,
            "sort_label": channels.SORTS.get(params["sort"], params["sort"]),
            "page_size": channels.PAGE_SIZE,
            "prev_qs": prev_qs,
            "next_qs": next_qs,
            "sort_columns": sorting.CHANNELS_COLUMNS,
            "sort_now": sorting.current(
                params["sort"],
                params["dir"] or channels.DEFAULT_DIRS[params["sort"]],
            ),
            "sort_base_qs": base_qs,
        },
    )
    if status != 200:
        response.status_code = status
    return response


def _refused(request, message: str):
    """A refusal that names the value, reusing the shell's one refusal page."""
    response = render(
        request,
        "ui/error.html",
        {"message": message, "doc": None, "params": {}},
    )
    response.status_code = 400
    return response
