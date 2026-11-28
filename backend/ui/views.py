"""The shell: server-rendered pages with no client-side JavaScript.

P1 scope, deliberately narrow: a frame, a read-only queue, and the scheduler switch.
Every page here is a `GET` that renders HTML and finishes. There is no bundle, no
hydration, no store and no fetch -- the browser receives finished rows, so first paint is
the response and nothing can shift once it has been painted.

The views are class-based for one specific reason: `http_method_names` is the only place
Django records what a view will actually answer, and `ui.src.policy` audits that attribute
when the URLconf loads. A function view hides its methods inside a decorator closure, so
the audit could only guess -- and a policy check that guesses is worse than none, because
it reports safety it did not verify.

Two rules this file follows rather than invents:

* no query building (R2) -- the queue comes from `download.src.queue_page`, which the
  JSON endpoint's query grammar and sort orders also come from;
* a failure is visible (R5) -- an unreachable index renders a line saying so, never an
  empty list that reads like "there is nothing waiting".
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.views import View
from download.src import queue_page
from download.src.auto import auto_download_enabled, set_auto_download

logger = logging.getLogger(__name__)

FILTERS = ("", "pending", "ignore")
SORTS = (
    "queue",
    "priority",
    "added-newest",
    "added-oldest",
    "published-newest",
    "published-oldest",
    "length-longest",
    "length-shortest",
    "title",
    "channel",
)
ERROR_STATES = ("", "1", "0")


class ShellView(View):
    """Every page of the shell: signed in, GET only unless a subclass says otherwise."""

    http_method_names = ["get", "head", "options"]
    login_url = "/login"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), self.login_url)
        return super().dispatch(request, *args, **kwargs)


def _int_param(raw, default, low, high):
    if raw in (None, ""):
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if low <= value <= high else None


def _filters(request) -> tuple[dict, str | None]:
    """Read the query string into a validated filter set, or say what is wrong with it.

    Every list state lives in the URL (no session, no client store): a filtered queue can
    be bookmarked, sent to another machine, or reloaded without a re-render deciding to
    forget it. A value the page cannot honour is refused out loud rather than quietly
    replaced by a default, because a URL that says `sort=nonsense` and shows a different
    order is the same class of lie as a button that reports a task it never started.
    """
    params = {
        "filter": (request.GET.get("filter") or "").strip(),
        "q": (request.GET.get("q") or "").strip(),
        "channel": (request.GET.get("channel") or "").strip(),
        "vid_type": (request.GET.get("vid_type") or "").strip(),
        "sort": (request.GET.get("sort") or "queue").strip(),
        "error": (request.GET.get("error") or "").strip(),
        "page": _int_param(request.GET.get("page"), 1, 1, 100_000),
        "size": _int_param(
            request.GET.get("size"),
            queue_page.DEFAULT_PAGE_SIZE,
            1,
            queue_page.MAX_PAGE_SIZE,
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


def _query_string(params: dict, **overrides) -> str:
    """The filter set as a query string, with the given keys replaced."""
    merged = {**params, **overrides}
    parts = []
    for key, value in merged.items():
        if value in (None, "", []):
            continue
        if key == "sort" and value == "queue":
            continue
        if key == "size" and value == queue_page.DEFAULT_PAGE_SIZE:
            continue
        if key == "page" and value == 1:
            continue
        parts.append(f"{key}={value}")
    return "&".join(parts)


class HomeView(ShellView):
    """The shell's front door. One real screen exists, so it points at it."""

    def get(self, request):
        return redirect("ui:queue")


class QueueView(ShellView):
    """One page of the queue, rendered by the server."""

    def get(self, request):
        params, problem = _filters(request)
        if problem:
            response = render(
                request, "ui/error.html", {"message": problem, "params": params}
            )
            return HttpResponseBadRequest(response)

        error_flag = None if params["error"] == "" else params["error"] == "1"
        error_message = None
        page = {
            "rows": [],
            "total": 0,
            "page": params["page"],
            "size": params["size"],
            "pages": 1,
        }
        try:
            page = queue_page.page_of_queue(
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
            # Visible, not swallowed: an empty list and a broken index must not look alike.
            error_message = str(refusal)
            logger.warning(f"[ui] queue page refused: {refusal}")

        row_range = (0, 0)
        if page["rows"]:
            first = (page["page"] - 1) * page["size"] + 1
            row_range = (first, first + len(page["rows"]) - 1)

        return render(
            request,
            "ui/queue/page.html",
            {
                "params": params,
                "page": page,
                "row_range": row_range,
                "error_message": error_message,
                "counts": queue_page.queue_counts(),
                "auto_enabled": auto_download_enabled(),
                "can_flip": request.user.is_staff,
                "sorts": SORTS,
                "prev_qs": _query_string(params, page=max(1, page["page"] - 1)),
                "next_qs": _query_string(
                    params, page=min(page["pages"], page["page"] + 1)
                ),
                "self_qs": _query_string(params),
            },
        )


class QueueAutoView(ShellView):
    """Flip the scheduler switch. The shell's only state change in P1.

    A form POST, not a fetch: it works with JavaScript disabled, it carries the CSRF token
    Django already issued, and it redirects back to the page that asked -- so a reload can
    never re-submit it. `post` only; this class is the single entry in the policy's
    allow-list, and `ui.src.policy` fails the app if a second one appears unnamed.
    """

    http_method_names = ["post", "options"]

    def post(self, request):
        if not request.user.is_staff:
            return HttpResponseForbidden("only an administrator can change this")

        wanted = (request.POST.get("enabled") or "").strip()
        if wanted not in ("on", "off"):
            messages.error(request, "That switch asked for a value it does not have.")
            return redirect("ui:queue")

        enabled = wanted == "on"
        try:
            set_auto_download(enabled)
        except (ValueError, KeyError, TypeError) as error:
            logger.warning(f"[ui] could not save the switch: {error}")
            messages.error(request, f"The archive did not take that change: {error}")
            return redirect("ui:queue")

        if enabled:
            # Turning it on means "resume", so ask for a run now rather than waiting for
            # the next beat. `force` because the flag just set would otherwise gate it.
            from task.tasks import download_pending

            download_pending.delay(force=True)
            messages.success(
                request, "Automatic downloads are on, and a run has started."
            )
        else:
            messages.success(
                request,
                "Automatic downloads are off. Nothing starts on its own; Start still works.",
            )

        return redirect("ui:queue")
