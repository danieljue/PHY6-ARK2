"""The words screen, rendered by the server: a video, a second, and the line said there.

Three reads stand behind this page and each one fails differently on purpose:

* the ladder read (`ta_subtitle`) is the page's reason to exist, so a failure is a 503
  naming the caption index rather than an empty table that reads like "nobody said it";
* a `video=` scope is resolved against `ta_video` first, so a mistyped id is a 404 naming
  it instead of a page that says the video never says anything;
* the coverage read is secondary: when it fails the page still answers, and the line says
  the count is unknown instead of printing a zero.

The rung that answered travels to the template with the rows. A phrase match and a match on
"any of the words" are different claims, and the page says which one it is making.
"""

from __future__ import annotations

import logging

from django.shortcuts import render
from ui.src import catalog, words
from ui.views import ShellView

logger = logging.getLogger(__name__)


class WordsView(ShellView):
    """Search every caption in the archive for a phrase, and show where it was said."""

    # Declared, not inherited by accident: `ui.src.policy` audits this attribute when the
    # URLconf loads, and a route that answers a verb the policy does not name fails there.
    http_method_names = ["get", "head", "options"]

    def get(self, request):
        try:
            params = words.parse_params(request.GET)
        except ValueError as refusal:
            return _refused(request, str(refusal), 400)

        # An empty q is the landing state, not a refusal: the page says what it is,
        # what it covers, and offers phrases that actually run when followed.
        if not params["q"]:
            return _landing(request, params)

        doc, refused = _scoped_video(params)
        if refused:
            return refused
        return _results(request, params, doc)


def _scoped_video(params: dict) -> tuple[dict | None, object | None]:
    """A `video=` scope resolved against `ta_video`, or the response that refuses it.

    A mistyped id is a 404 naming it, an unreachable index a 503 -- either way the
    refusal comes back instead of a page that says the video never says anything.
    """
    if not params["video"]:
        return None, None
    try:
        return catalog.video(params["video"]), None
    except catalog.NotFound as refusal:
        return None, _refused(None, str(refusal), 404)
    except catalog.Unavailable as refusal:
        logger.warning(f"[ui] words scope read failed: {refusal}")
        return None, _refused(str(refusal), 503)
    except catalog.Refused as refusal:
        return None, _refused(str(refusal), 400)


def _results(request, params: dict, doc: dict | None):
    """The ladder read, the coverage read, and one page of moments."""
    try:
        result = words.search(params)
    except words.Unavailable as refusal:
        # Visible, not swallowed: a caption index that did not answer is not a phrase
        # nobody said, and an empty table would paint them the same.
        logger.warning(f"[ui] words search did not answer: {refusal}")
        return _refused(request, str(refusal), 503)

    coverage, coverage_error = words.coverage_of(params)

    # Paging stays on the rung that answered: a list whose second page was found by a
    # looser match than its first is two answers wearing one page. The address carries
    # the rung, so the next page asks the same question; `ladder_qs` drops the pin.
    paging = {**params, "relax": params["relax"] or (result["rung"] or "")}

    return render(
        request,
        "ui/words/page.html",
        {
            "params": params,
            "result": result,
            "scope": words.scope(params, doc),
            "choices": words.CHOICES,
            "coverage": coverage,
            "coverage_error": coverage_error,
            "page_size": words.PAGE_SIZE,
            "deepest": words.MAX_PAGE,
            "window_text": f"{words.WINDOW:,}",
            "prev_qs": words.address(paging, page=max(1, params["page"] - 1)),
            "next_qs": words.address(paging, page=params["page"] + 1),
            "first_qs": words.address(paging, page=1),
            "wider_qs": words.address(
                dict(params, channel="", video="", lang=""), page=1
            ),
            "clear_qs": words.address(
                dict(params, channel="", video="", lang="", relax=""), page=1
            ),
            "ladder_qs": words.address(dict(params, relax=""), page=1),
        },
    )


def _landing(request, params: dict):
    """The page with nothing searched yet: what it is, what it reaches, phrases to try.

    The only read is the coverage one, and its failure does not stop the page -- the
    landing says the count is unknown rather than printing a zero.
    """
    coverage, coverage_error = words.coverage_of(params)
    return render(
        request,
        "ui/words/page.html",
        {
            "params": params,
            "result": None,
            "scope": words.scope(params),
            "choices": words.CHOICES,
            "coverage": coverage,
            "coverage_error": coverage_error,
            "examples": [
                {"text": text, "qs": words.address(params, q=text)}
                for text in words.EXAMPLES
            ],
        },
    )


def _refused(request, message: str, status: int):
    """A refusal that names the value and offers a way back (same page as every screen)."""
    response = render(
        request,
        "ui/error.html",
        {"message": message, "doc": None, "params": {}},
    )
    response.status_code = status
    return response
