"""The batch-curation screen: the preview (GET) and its apply (POST, behind a token).

A `GET /v2/curate/` states, for a selector taken from the querystring, exactly what an
apply would affect -- and changes nothing. The apply half lives at
`POST /v2/curate/apply/`: the same selector in the address, plus a confirmation token the
preview minted for that exact effect, carried in the request body.

BUDGET (counted the way `test_budgets.py` counts reads): the preview makes exactly **one**
read -- one `POST ta_video/_search` carrying the 50-row sample, the top-10 channel
breakdown and the byte totals in a single response. A CEILINGS entry for this screen is
`{"reads": 1}`. The apply route makes **at most one** further read before anything is
written -- the count re-check (`curation.count`, `size: 0`); the reads that list paths for
the move happen inside the confirmed effect, after the token has been proven.

Why the apply answers POST: it moves media out of the library. The quarantine design means
no byte is lost -- every file is renamed into a dated folder beside a manifest of the
original paths -- but "cannot lose a byte" is a claim about the design, not about the verb,
and a GET that moves files can be fired by a browser prefetcher, a link scanner, or anyone
who pastes the URL. `ui.src.policy` keeps such routes in `GATED_NON_SAFE`, which is where
this one is listed; a GET to it is a 405, by the same rule wave 3 applied to download-now.
What stands between a click and the move is still the token -- an HMAC over the normalised
selector and the count, signed with the server key, ten minutes short-lived, refused when
the freshly re-counted total differs -- plus one audit line per attempt, refusals included.

Two refusals are distinct, as everywhere in the shell: an unreachable index is a 503 (an
index that did not answer must never paint like a selector that matched nothing), and a
selector that is empty or nonsense is not a refusal at all -- it means *everything*, and
the page says so.
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from ui.src import curation, destructive, seatbelt
from ui.src.catalog import Unavailable
from ui.views import ShellView, _refused

logger = logging.getLogger(__name__)


def _address(url_name: str, query, extra: dict | None = None) -> str:
    """An address on the shell that keeps the selector, without confirmation plumbing."""
    query = query.copy()
    query.pop(destructive.FIELD_NAME, None)
    query.pop("applied", None)
    for key, value in (extra or {}).items():
        query[key] = value
    qs = query.urlencode()
    return reverse(url_name) + (f"?{qs}" if qs else "")


class CurateView(ShellView):
    """One enumerated preview of a selector. It counts and mints; it cannot move a file."""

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
            {
                "params": params,
                "result": result,
                "apply": self._apply(request, params, result),
                "applied": request.GET.get("applied") == "1",
            },
        )

    def _apply(self, request, params, result) -> dict:
        """The apply affordance: a form carrying the token this preview just minted.

        Offered only when the count is a number: a token binds a count, and a preview that
        says "unknown" has no exact effect to confirm. The selector stays in the address, so
        the form posts to this page's own querystring; the token travels in the body, which
        is the part a prefetcher cannot get at without submitting a form.
        """
        ttl_minutes = destructive.TOKEN_TTL // 60
        total = result.get("total")
        if not total:
            return {"url": "", "token": "", "ttl_minutes": ttl_minutes}
        token = destructive.issue_token(
            curation.ACTION, curation.effect_payload(params, total)
        )
        url = _address("ui:curate_apply", request.GET, {})
        return {"url": url, "token": token, "ttl_minutes": ttl_minutes}


class CurateApplyView(ShellView):
    """Apply a previewed selector: seatbelt, dry run, count re-check, quarantine move.

    Order is the design. The seatbelt before anything else, so read-only mode answers 503
    and reaches no code that could move a file; then the dry run (no token re-previews and
    writes nothing, for free -- no read is spent); then the count re-check, whose fresh
    total is what the token is verified against; then, only then, the effect.
    """

    http_method_names = ["post", "options"]
    PRE_WRITE_READS = 1

    def dispatch(self, request, *args, **kwargs):
        # An anonymous request falls through to `ShellView`, which redirects to the login
        # page. A signed-in non-administrator is refused before anything is read or moved.
        if request.user.is_authenticated and not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can quarantine media from the archive"
            )
        return super().dispatch(request, *args, **kwargs)

    def post(self, request):
        params = curation.parse_selector(request.GET)

        if seatbelt.read_only():
            # Audited inside `seatbelt.refuse`: one line naming the flag, then the 503
            # sentence. No read is made and nothing is written -- the test for this
            # proves the media root was not touched at all.
            blind = curation.effect_payload(params, None)
            return seatbelt.refuse(request, curation.ACTION, blind)

        token = request.POST.get(destructive.FIELD_NAME) or request.headers.get(
            "X-Confirm-Effect"
        )
        if not token:
            # The dry run is the default: re-preview, write nothing, spend no read.
            destructive.audit(
                request,
                curation.ACTION,
                curation.effect_payload(params, None),
                outcome="dry-run",
                detail=(
                    "no confirmation token: the selector was re-previewed and nothing "
                    "was written"
                ),
            )
            return redirect(_address("ui:curate", request.GET))

        try:
            total = curation.count(params)
        except Unavailable as problem:
            logger.warning(f"[ui] curate apply count did not answer: {problem}")
            response = render(
                request, "ui/error.html", {"message": str(problem), "params": {}}
            )
            response.status_code = 503
            return response

        payload = curation.effect_payload(params, total)
        try:
            destructive.verify_token(token, curation.ACTION, payload)
        except destructive.DestructiveRefused as refusal:
            # One audit line, naming the refusal. Nothing has been moved or written; the
            # sentence is the token's own ("expired", "does not match this effect",
            # "not issued by this archive").
            destructive.audit(
                request,
                curation.ACTION,
                payload,
                outcome="refused",
                detail=f"token refused: {refusal}",
            )
            return _refused(request, str(refusal), 400)

        try:
            outcome = curation.quarantine_effect(params)
        except Exception as error:  # a failed move must be recorded, not raised
            destructive.audit(
                request, curation.ACTION, payload, outcome="failed", detail=str(error)
            )
            logger.warning(f"[ui] curate apply failed: {error}")
            messages.error(
                request,
                f"The quarantine did not complete: {error}. Nothing was deleted; the "
                "manifest of what did move is in the quarantine folder.",
            )
            return redirect(_address("ui:curate", request.GET))

        destructive.audit(
            request,
            curation.ACTION,
            payload,
            outcome="done",
            detail=(
                f"token confirmed; {len(outcome['moved'])} media file(s) renamed into "
                f"{outcome['dir']}, manifest at {outcome['manifest']}, "
                f"{len(outcome['skipped'])} skipped; nothing deleted"
            ),
        )
        messages.success(
            request,
            f"{len(outcome['moved'])} media file(s) were moved to {outcome['dir']}, with "
            f"a manifest of the original paths; {len(outcome['skipped'])} skipped. "
            "Nothing was deleted; restoring is a rename back per the manifest.",
        )
        return redirect(_address("ui:curate", request.GET, {"applied": "1"}))
