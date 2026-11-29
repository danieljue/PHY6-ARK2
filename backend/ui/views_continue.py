"""The unfinished screen (story A6): which half-finished things are worth going back to.

One `GET` renders the pile the archive has not marked watched, newest download first, with
the count, a type filter and links that carry that filter to the next page.

The screen is scoped by what `ta_video` actually stores, which is one boolean and a date.
It is *not* "continue watching": there is no position in the index, so the page cannot say
where in a video playback stopped, and it does not imply it can. `ui.src.watchstate` holds
the field inventory this was designed against, read from the live cluster.

Two refusals, the same shape as the rest of the shell:

* a page or type the address asks for and the page cannot honour is a 400 that names the
  value, instead of a silently different list;
* an index that does not answer is a 503 that names it, instead of an empty table. An
  empty table reads as "nothing left" no matter what sentence sits above it.
"""

from __future__ import annotations

import logging

from django.shortcuts import render
from ui.src import catalog, sorting, watchstate
from ui.views import ShellView

logger = logging.getLogger(__name__)


class ContinueView(ShellView):
    """GET /v2/continue/: videos the archive has not marked watched.

    The rail states the same limit the module docstring does: the flag is set by the
    classic UI's watched toggle or by the player's progress report, and it carries no
    playhead, so nothing on this page is a resume position.
    """

    def get(self, request):
        try:
            params = watchstate.parse_params(request.GET)
        except ValueError as refusal:
            return _refused(request, str(refusal), 400)

        try:
            listing = watchstate.search(params)
        except catalog.Unavailable as refusal:
            # Visible, not swallowed (R5): a broken index must not paint like a finished
            # pile, which is the one misreading this screen exists to prevent.
            logger.warning(f"[ui] continue refused: {refusal}")
            return _refused(request, str(refusal), 503)

        usage = None
        if not listing["rows"] and not listing["total"]:
            try:
                usage = watchstate.flag_usage()
            except catalog.Unavailable as refusal:
                # The listing answered and this second question did not. The page stays up
                # -- the listing is real -- but the empty state says unknown rather than
                # choosing between "finished" and "never used", which are not the same.
                logger.warning(f"[ui] continue flag usage unknown: {refusal}")

        no_transcript = listing["no_transcript"]
        return render(
            request,
            "ui/continue/page.html",
            {
                "params": params,
                "listing": listing,
                "usage": usage,
                "kind": watchstate.empty_kind(listing, usage),
                "count_text": watchstate.count_text(
                    listing["total"], listing["relation"]
                ),
                "no_transcript_text": (
                    None if no_transcript is None else f"{no_transcript:,}"
                ),
                "type_choices": watchstate.TYPE_CHOICES,
                "prev_qs": watchstate.query_string(
                    params, page=max(1, listing["page"] - 1)
                ),
                "next_qs": watchstate.query_string(params, page=listing["page"] + 1),
                "first_qs": watchstate.query_string(params, page=1),
                # The sortable headings (docs/UI-FIXES.md #3); the base is the pile with
                # its order and page taken out, which is what a heading link re-asks.
                "sort_columns": sorting.CONTINUE_COLUMNS,
                "sort_now": sorting.current(params["sort"], params["dir"]),
                "sort_base_qs": watchstate.query_string(
                    dict(
                        params,
                        sort=watchstate.DEFAULT_SORT,
                        dir=watchstate.DEFAULT_DIRS[watchstate.DEFAULT_SORT],
                        page=1,
                    )
                ),
            },
        )


def _refused(request, message: str, status: int):
    """A refusal that names the value and offers a way back (story C2).

    `ui/error.html` is reused rather than a second refusal page invented: one page that
    says "this address asked for something this page cannot do" is enough, and the queue
    already teaches the reader what it looks like.
    """
    response = render(
        request,
        "ui/error.html",
        {"message": message, "doc": None, "params": {}},
    )
    response.status_code = status
    return response
