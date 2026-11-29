"""The batch-curation preview (story: the write feature's read-only half).

A `GET /v2/curate/` that states, for a selector taken from the querystring, exactly what a
future delete/keep/archive action would affect -- and changes nothing. There is no POST
route here, no task dispatch, no index write and no file touch: the write half does not
exist yet, and when it does it will sit behind a confirmation token, not behind this view.

BUDGET (counted the way `test_budgets.py` counts reads): this page makes exactly **one**
read -- one `POST ta_video/_search` carrying the 50-row sample, the top-10 channel
breakdown and the byte totals in a single response. A CEILINGS entry for this screen
would be `{"reads": 1}`. The count is asserted in `ui/tests/test_src/test_curate.py`.

Two refusals are distinct, as everywhere in the shell: an unreachable index is a 503 (an
index that did not answer must never paint like a selector that matched nothing), and a
selector that is empty or nonsense is not a refusal at all -- it means *everything*, and
the page says so.
"""

from __future__ import annotations

import logging

from django.shortcuts import render
from ui.src import curation
from ui.src.catalog import Unavailable
from ui.views import ShellView

logger = logging.getLogger(__name__)


class CurateView(ShellView):
    """One enumerated preview of a selector. GET only; it cannot write."""

    #: The reads this page makes: one search. Kept as a named constant so the number the
    #: tests assert and the number the docstring states cannot drift apart.
    READS = 1

    def get(self, request):
        # Never raises: an unusable value is ignored with a sentence, not a 500.
        params = curation.parse_selector(request.GET)
        try:
            result = curation.fetch(params)
        except Unavailable as problem:
            logger.warning(f"[ui] curate index did not answer: {problem}")
            response = render(
                request, "ui/error.html", {"message": str(problem), "params": {}}
            )
            response.status_code = 503
            return response

        return render(
            request,
            "ui/curate/page.html",
            {"params": params, "result": result},
        )
