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
from ui.src import catalog, find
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

        searching = (
            bool(params["terms"]) or params["has"] != "any" or params["type"] != "any"
        )

        result = None
        if not searching:
            # An empty box is not a failed search: the page explains what can be searched
            # instead of running `match_all` and presenting the newest 50 as "results".
            return _page(request, params, None, searching=False)

        try:
            result = find.search(params)
        except catalog.Unavailable as refusal:
            # Visible, not swallowed. R5: a broken index must not paint like zero hits.
            logger.warning(f"[ui] find refused: {refusal}")
            return _page(
                request, params, None, searching=True, error=str(refusal), status=503
            )

        return _page(request, params, result, searching=True)


def _page(request, params, result, searching, error=None, status=200):
    """One render for every state: results, zero hits, the empty box, and the failure."""
    prev_qs = next_qs = no_filter_qs = ""
    if result:
        page = result["page"]
        prev_qs = find.query_string(params, page=max(1, page - 1))
        next_qs = find.query_string(params, page=page + 1)
    if params["q"]:
        # Keep the words, drop the narrowing: the next useful action after zero hits.
        no_filter_qs = find.query_string(dict(params, has="any", type="any", page=1))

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
        },
    )
    if status != 200:
        response.status_code = status
    return response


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
