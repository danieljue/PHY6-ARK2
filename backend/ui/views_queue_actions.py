"""Download now, per row -- the queue's third state change, and a small one.

The mechanism, stated so no one has to rediscover it: this view does not own a
downloader. It writes the row's status through `PendingInteract.update_status()`, the
same per-item write `download.views.DownloadApiView.post` uses, and then dispatches the
one download task the application already has, `task.tasks.download_pending`, with
``force=True`` -- exactly what `task.views.TaskNameListView._start_kwargs` does for the
Start button. That is the sanctioned path: `force=True` is the argument a person's
request carries, and it is the only way a run starts while `auto_download_enabled()` is
off. Because the task runs the *pending queue*, the honest sentence is "a run has been
asked for; it downloads the pending queue, this row among them" -- never "downloading
this video now".

An ignored row is set back to pending first, which is what un-ignoring is; the message
says so, and the button's title says so before the click, so the operator is not
surprised by a row that changed under them.

A run already in flight is not joined by a second one: `TaskManager().is_pending`
answers from evidence (it clears abandoned records before it reads), and when the answer
is yes this view changes only the row and says so rather than starting a second
downloader over the same queue and the same files.

Read-only mode is not exempt: this writes to disk and to the network, so
`TA_UI_READ_ONLY` refuses it with the same 503 sentence every other writing route uses.
"""

from __future__ import annotations

from urllib.parse import parse_qsl

from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from download.src.queue_interact import PendingInteract
from ui.src import seatbelt
from ui.views import ShellView, _query_string

#: The query-string keys a "back to where I was" address may carry. Anything else in a
#: POSTed `qs` field is dropped, so the redirect can never carry a key the queue screen
#: does not parse.
QUEUE_KEYS = ("filter", "q", "channel", "vid_type", "sort", "error", "page", "size")

#: Statuses a "Download now" makes sense on. Anything else is refused with a sentence,
#: not silently written.
STARTABLE = ("pending", "ignore")

FILTER_OPTIONS = (("", "all"), ("pending", "pending"), ("ignore", "ignored"))
ERROR_OPTIONS = (("", "any"), ("1", "with errors"), ("0", "clean only"))


def chip_list(params: dict, key: str, options) -> list[dict]:
    """One anchor per option: the current query string with that one key replaced.

    The arithmetic lives here, in Python, because a template that builds query strings
    cannot be tested and the operator's complaint was exactly the un-testable screen.
    The active option carries `aria-current` so a screen reader and a stylesheet can both
    find it without JavaScript.
    """
    base = reverse("ui:queue")
    current = str(params.get(key) or "")
    chips = []
    for value, label in options:
        value = str(value)
        qs = _query_string(params, **{key: value})
        chips.append(
            {
                "value": value,
                "label": label,
                "url": f"{base}?{qs}" if qs else base,
                "on": current == value,
            }
        )
    return chips


def download_action_url(video_id: str) -> str:
    """The POST address for one row's Download now.

    Falls back to the literal path when this module is not wired into the URLconf yet,
    so a template never raises NoReverseMatch while the integrator's include is pending:
    an unwired address 404s loudly instead of a page that fails to render.
    """
    try:
        return reverse("ui:queue_download", args=[video_id])
    except NoReverseMatch:
        pass
    try:
        return reverse("queue_download", args=[video_id])
    except NoReverseMatch:
        return f"/v2/queue/{video_id}/download/"


def _back_url(request) -> str:
    """Where the POST redirects: the queue with the operator's filters intact.

    The filters ride in a hidden `qs` field because a POST has no query string of its
    own. Only keys the queue screen parses survive, and the same canon (_query_string)
    that renders the page's own links rebuilds the address, so a reload cannot re-post
    and cannot land the operator somewhere else than they were.
    """
    carried = {
        key: value
        for key, value in parse_qsl(
            request.POST.get("qs") or "", keep_blank_values=True
        )
        if key in QUEUE_KEYS
    }
    qs = _query_string(carried)
    base = reverse("ui:queue")
    return f"{base}?{qs}" if qs else base


def _not_found(request, video_id: str):
    """A row the queue does not have: said out loud, with a way back."""
    response = render(
        request,
        "ui/error.html",
        {
            "message": f"no queue row with id {video_id!r}",
            "params": {},
        },
    )
    response.status_code = 404
    return response


class QueueDownloadView(ShellView):
    """Start one grab now, even while the automatic switch is OFF. POST only.

    Same shape as `QueueAutoView`: a form POST, not a fetch, so it works with scripting
    off, carries the CSRF token Django already issued, and redirects (302) so a reload
    cannot re-submit it. The POST route is named `queue_download`; the integrator adds it
    to `ui.src.policy.ALLOWED_NON_SAFE` and to the closed route set.
    """

    http_method_names = ["post", "options"]

    def post(self, request, video_id):
        if seatbelt.read_only():
            return seatbelt.refuse(
                request, "ui.queue_download", {"youtube_id": video_id}
            )

        if not request.user.is_staff:
            return HttpResponseForbidden("only an administrator can start a download")

        from task.src.task_manager import TaskManager  # noqa: PLC0415 - heavy at import
        from task.tasks import (  # noqa: F401, PLC0415 - bound for the dispatch call
            download_pending,
        )

        back = _back_url(request)

        row, status_code = PendingInteract(video_id).get_item()
        if status_code == 404 or not row:
            return _not_found(request, video_id)

        status = (row.get("status") or "pending").strip()
        if status not in STARTABLE:
            messages.error(
                request,
                f"Download now works on pending or ignored rows; this one is {status!r}.",
            )
            return redirect(back)

        # The mechanism, in two sanctioned steps: the per-item status write the API's
        # POST /api/download/<video_id>/ already uses, then the one run the app already
        # has, forced the way task.views forces Start. No second downloader lives here.
        PendingInteract(video_id, "pending").update_status()

        if TaskManager().is_pending("download_pending"):
            messages.info(
                request,
                "A run is already working, so no second run was started. "
                "This row is set back to pending; use Start when the run finishes "
                "if it did not pick this one up.",
            )
        else:
            download_pending.delay(force=True)
            if status == "ignore":
                messages.success(
                    request,
                    "This row was un-ignored and a download run has been asked for. "
                    "The run downloads the pending queue, this row among them.",
                )
            else:
                messages.success(
                    request,
                    "A download run has been asked for. The run downloads the pending "
                    "queue, this row among them.",
                )

        return redirect(back)
