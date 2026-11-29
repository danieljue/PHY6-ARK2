"""The playlists screens, server-rendered (work package PLAYLISTS).

Both routes are GET only, and the whole answer is in the HTML: rows, counts, and pager
links that carry the page. Nothing here writes -- playlists are read-only in this shell
by decision (V2-MECE-PLAN), so there is no create, rename, reorder or delete route and
this module is not on the policy's POST allow-list, which `test_policy.py` pins.

Refusals render as sentences, the way the queue and the watch page already do
(story C2): a page number the address cannot honour is a 400 that names the value; an
id the archive does not have is a 404 that names the id; an index that did not answer
is a 503, because "nothing found" and "nothing was searched" are different facts.
"""

from __future__ import annotations

import logging

from django.shortcuts import render
from ui.src import playlists
from ui.src.catalog import NotFound, Refused, Unavailable
from ui.views import ShellView

logger = logging.getLogger(__name__)


class PlaylistsView(ShellView):
    """Every playlist in the archive, by name, with its counts."""

    def get(self, request):
        try:
            page = playlists.parse_page(request.GET)
        except ValueError as refusal:
            return _refused(request, str(refusal), 400)

        try:
            result = playlists.index(page=page)
        except Unavailable as refusal:
            # Visible, not swallowed (R5): a broken index must not paint like
            # "no playlists".
            logger.warning(f"[ui] playlists refused: {refusal}")
            return _page(request, None, error=str(refusal), status=503)

        return _page(request, result)


class PlaylistView(ShellView):
    """One playlist's videos, in playlist order, one window of them per page."""

    def get(self, request, playlist_id):
        try:
            page = playlists.parse_page(request.GET)
        except ValueError as refusal:
            return _refused(request, str(refusal), 400)

        try:
            playlist = playlists.one(playlist_id, page=page)
        except NotFound as refusal:
            return _refused(request, str(refusal), 404)
        except Unavailable as refusal:
            logger.warning(f"[ui] playlist refused: {refusal}")
            return _refused(request, str(refusal), 503)
        except Refused as refusal:
            return _refused(request, str(refusal), 400)

        return _page(request, playlist, template="ui/playlists/page.html")


def _page(request, listing, error=None, status=200, template="ui/playlists/index.html"):
    """One render per state; the pager links carry the page and nothing else."""
    prev_qs = next_qs = ""
    if listing:
        page = listing["page"]
        prev_qs = f"page={max(1, page - 1)}"
        next_qs = f"page={page + 1}"

    response = render(
        request,
        template,
        {
            "listing": listing,
            "error_message": error,
            "page_size": playlists.PAGE_SIZE,
            "prev_qs": prev_qs,
            "next_qs": next_qs,
        },
    )
    if status != 200:
        response.status_code = status
    return response


def _refused(request, message: str, status: int):
    """A refusal that names what was wrong and offers a way back (story C2).

    The shell's `ui/error.html` is reused rather than a second refusal page invented:
    the queue, the watch page and the search screen all teach the same shape.
    """
    response = render(
        request,
        "ui/error.html",
        {"message": message, "doc": None, "params": {}},
    )
    response.status_code = status
    return response
