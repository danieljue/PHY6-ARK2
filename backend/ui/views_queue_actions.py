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

from common.src.es_connect import ElasticWrap
from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from download.src import queue_page
from download.src.priority import QUEUE_INDEX, PriorityBump
from download.src.queue_interact import PendingInteract
from ui.src import seatbelt
from ui.views import ERROR_STATES, FILTERS, SORTS, ShellView, _int_param, _query_string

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
    """One entry per option, with the current one marked.

    The queue renders these as <option> elements inside a submit-on-change <select>,
    so a value is all the template needs. The choice still lives here, in Python,
    because a template that does filter arithmetic cannot be tested and the operator's
    complaint was exactly the un-testable screen. `on` marks the current value, which
    the template turns into `selected`.
    """
    current = str(params.get(key) or "")
    return [
        {"value": str(value), "label": label, "on": current == str(value)}
        for value, label in options
    ]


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


#: The widest selection a bulk action accepts: one page's worth. More is refused with
#: a sentence, never clamped -- a clamp would silently act on a subset while claiming
#: to have acted on the whole.
MAX_BULK = queue_page.MAX_PAGE_SIZE


def _dedupe(ids: list) -> list:
    """Duplicate ticks collapse to one row, in the order they were first ticked."""
    seen = []
    for youtube_id in ids:
        if youtube_id and youtube_id not in seen:
            seen.append(youtube_id)
    return seen


def _mget(ids: list) -> dict:
    """The statuses of the queue documents these ids name, as {id: status}.

    Docs the index does not find are absent from the answer. The pending test built
    on this (`status == "pending"`) is deliberately the same predicate
    ``download.tasks._pending_ids`` applies, for the reason documented there:
    stamping an id that never queued, or a stale downloaded doc, would fabricate or
    resurrect work. That function is the single sanctioned definition; this read is
    the same `_mget` with the statuses kept, because `do=download` also needs the
    ignored rows and asking the index twice for one click would be its own defect.
    """
    response, _status = ElasticWrap(f"{QUEUE_INDEX}/_mget").post({"ids": ids})
    docs = response.get("docs", []) if isinstance(response, dict) else []
    return {
        doc["_id"]: (doc.get("_source") or {}).get("status")
        for doc in docs
        if doc.get("found")
    }


def _page_params(carried: dict) -> tuple[dict, str | None]:
    """Validate a POSTed `qs` the way `ui.views._filters` validates the address.

    The same option lists, the same bounds, the same refusals: "move this page to the
    top" re-reads exactly the page the operator was looking at, so a value the queue
    screen would not honour is a message and a redirect, never a 500 and never a
    second parsing vocabulary.
    """
    params = {
        "filter": (carried.get("filter") or "").strip(),
        "q": (carried.get("q") or "").strip(),
        "channel": (carried.get("channel") or "").strip(),
        "vid_type": (carried.get("vid_type") or "").strip(),
        "sort": (carried.get("sort") or "queue").strip(),
        "error": (carried.get("error") or "").strip(),
        "page": _int_param(carried.get("page"), 1, 1, 100_000),
        "size": _int_param(
            carried.get("size"),
            queue_page.DEFAULT_PAGE_SIZE,
            1,
            MAX_BULK,
        ),
    }
    if params["filter"] not in FILTERS:
        return params, f"unknown filter {params['filter']!r} (use pending or ignore)"
    if params["sort"] not in SORTS:
        return params, f"unknown sort {params['sort']!r}"
    if params["error"] not in ERROR_STATES:
        return params, f"unknown error state {params['error']!r} (use 1 or 0)"
    if params["page"] is None or params["size"] is None:
        return params, "page and size must be whole numbers, and size cannot exceed 200"
    return params, None


def _carried_qs(request) -> dict:
    """The POSTed filters, narrowed to the keys the queue screen parses."""
    return {
        key: value
        for key, value in parse_qsl(
            request.POST.get("qs") or "", keep_blank_values=True
        )
        if key in QUEUE_KEYS
    }


class QueueBulkView(ShellView):
    """Act on a selection of queue rows, or on a whole page of them. POST only.

    Three actions, one address. `front` bumps the ticked pending rows above the rest
    of the queue with ``PriorityBump.by_ids(download_now=False)`` -- by_ids gives the
    first id the largest stamp, so the order the operator ticked is the order the
    queue runs. `front-page` ignores the ticking and re-reads the page the operator
    was looking at, so "move all of these" costs no ticking at all. `download` sets
    the ticked rows pending through the same sanctioned write
    (``by_ids(download_now=True)``: status pending, auto_start, message cleared,
    priority stamped -- exactly what the extension click does) and then dispatches
    the one run the application already has, like `QueueDownloadView` does. It never
    says "downloading these videos now": the task runs the pending queue.

    Read-only mode is not exempt: this writes to the queue index and `download` asks
    for network and disk work, so `TA_UI_READ_ONLY` refuses it first, before any
    other check. Each redirect lands back on the queue with the operator's filters
    intact, rebuilt by the same `_back_url` canon the per-row action uses.
    """

    http_method_names = ["post", "options"]

    def post(self, request):
        if seatbelt.read_only():
            return seatbelt.refuse(
                request,
                "ui:queue_bulk",
                {
                    "do": request.POST.get("do", ""),
                    "ids": len(request.POST.getlist("ids")),
                },
            )

        if not request.user.is_staff:
            return HttpResponseForbidden("only an administrator can act on a selection")

        back = _back_url(request)

        action = (request.POST.get("do") or "").strip()
        if action == "front":
            return self._front(request, back)
        if action == "front-page":
            return self._front_page(request, back)
        if action == "download":
            return self._download(request, back)

        messages.error(
            request, "That bulk action asked for something the queue does not do."
        )
        return redirect(back)

    def _front(self, request, back):
        ids = _dedupe(request.POST.getlist("ids"))
        if not ids:
            messages.error(request, "Nothing was ticked, so nothing was moved.")
            return redirect(back)
        if len(ids) > MAX_BULK:
            messages.error(
                request,
                f"A selection is at most {MAX_BULK} rows; this one carries {len(ids)}, "
                "so nothing was moved.",
            )
            return redirect(back)

        statuses = _mget(ids)
        kept = [
            youtube_id for youtube_id in ids if statuses.get(youtube_id) == "pending"
        ]
        if not kept:
            messages.error(
                request, "None of the ticked rows is pending, so nothing was moved."
            )
            return redirect(back)

        # by_ids preserves caller order: the first id gets the largest stamp, so the
        # ticked order becomes the queue order.
        PriorityBump().by_ids(kept, download_now=False)
        note = ""
        if len(kept) < len(ids):
            note = f" {len(kept)} of {len(ids)} — the rest are not pending."
        messages.success(
            request,
            f"Moved {len(kept)} rows to the front, in the order they were ticked.{note}",
        )
        return redirect(back)

    def _front_page(self, request, back):
        params, problem = _page_params(_carried_qs(request))
        if problem:
            messages.error(request, problem)
            return redirect(back)

        error_flag = None if params["error"] == "" else params["error"] == "1"
        try:
            result = queue_page.page_of_queue(
                query_filter=params["filter"] or None,
                channel=params["channel"] or None,
                vid_type=params["vid_type"] or None,
                search=params["q"] or None,
                error=error_flag,
                sort=params["sort"],
                page=params["page"],
                size=params["size"],
            )
        except queue_page.PageRefused as refusal:
            messages.error(
                request,
                f"Could not re-read page {params['page']} of the queue: {refusal}",
            )
            return redirect(back)

        # Displayed order, pending rows only: an ignored or downloaded row on that
        # page is not something a bump can honestly put at the front of the queue.
        ids = [
            row["youtube_id"]
            for row in result["rows"]
            if (row.get("status") or "pending") == "pending"
        ]
        if not ids:
            messages.info(
                request,
                f"Page {params['page']} has no pending rows, so nothing was moved.",
            )
            return redirect(back)

        PriorityBump().by_ids(ids, download_now=False)
        messages.success(
            request,
            f"Moved the {len(ids)} pending rows of page {params['page']} to the "
            "front, in the order they are shown.",
        )
        return redirect(back)

    def _download(self, request, back):
        ids = _dedupe(request.POST.getlist("ids"))
        if not ids:
            messages.error(request, "Nothing was ticked, so nothing was downloaded.")
            return redirect(back)
        if len(ids) > MAX_BULK:
            messages.error(
                request,
                f"A selection is at most {MAX_BULK} rows; this one carries {len(ids)}, "
                "so nothing was downloaded.",
            )
            return redirect(back)

        statuses = _mget(ids)
        allowed = [
            youtube_id
            for youtube_id in ids
            if statuses.get(youtube_id) in ("pending", "ignore")
        ]
        if not allowed:
            messages.error(
                request,
                "None of the ticked rows is pending or ignored, so nothing was "
                "downloaded.",
            )
            return redirect(back)

        # The sanctioned bulk write: status pending, auto_start true, message cleared,
        # priority stamped in ticked order -- the same effect per row the extension's
        # click has, not a hand-rolled loop of per-doc writes.
        PriorityBump().by_ids(allowed, download_now=True)

        from task.src.task_manager import TaskManager  # noqa: PLC0415 - heavy at import
        from task.tasks import (  # noqa: F401, PLC0415 - bound for the dispatch call
            download_pending,
        )

        if TaskManager().is_pending("download_pending"):
            messages.info(
                request,
                "A run is already working, so no second run was started. The ticked "
                "rows are set pending; the live run picks them up as it drains the "
                "queue.",
            )
        else:
            download_pending.delay(force=True)
            messages.success(
                request,
                "The ticked rows are set pending at the front of the queue, and a run "
                "has been asked for; it downloads the pending queue, these rows at "
                "the front.",
            )
        return redirect(back)
