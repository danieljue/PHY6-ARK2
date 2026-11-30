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
from ui.src import catalog
from ui.src import comments as comment_threads
from ui.src import find
from ui.src import home as home_data
from ui.src import sorting
from ui.src import transcript as transcripts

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
    # None means "use settings.LOGIN_URL", which is now the shell's own /v2/auth/. It used to
    # be the literal "/login": a path served only by the React app's catch-all, so the shell's
    # redirect depended on the interface it is replacing.
    login_url = None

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
    """The front door: the newest downloads, and the reader's own continue-watching.

    Two reads, no third (see `ui.src.home`): one `ta_video` search for the newest
    50 downloads with the channel cardinality riding in the same body, and one
    Redis read of this reader's `{user_id}:progress:*` records. The strip is
    rendered *absent* when Redis answers with nothing -- an empty strip means "no
    positions stored", and a Redis that does not answer is a sentence in the rail,
    not silence that reads as "nothing half-watched".
    """

    def get(self, request):
        # The view toggle is find's `?view=grid|table` gate. The default here is
        # **grid** because posters are served from this archive's own cache
        # (`ui.src.thumbs.serve_url` via the `/v2/thumb/` route): the cost that
        # made thumbnails opt-in everywhere else -- the i.ytimg.com hotlink that
        # told Google who was looking -- now applies only to a video whose file
        # the cache does not have, and the toggle's copy says exactly that. This
        # default is a consequence of the thumb cache landing, not a taste choice.
        try:
            view = sorting.parse_view(request.GET, default="grid")
        except ValueError as refusal:
            return _refused(request, str(refusal), 400)
        try:
            page = home_data.parse_page(request.GET)
        except ValueError as refusal:
            return _refused(request, str(refusal), 400)

        try:
            listing = home_data.recent(page)
        except catalog.Unavailable as refusal:
            # Visible, not swallowed (R5): a home page that did not run must not
            # paint like an archive with nothing in it.
            logger.warning(f"[ui] home refused: {refusal}")
            return _refused(request, str(refusal), 503)

        records, redis_error = home_data.positions(request.user.id)
        strip, strip_error = home_data.continue_rows(records)
        if not strip and not strip_error:
            strip = None

        return render(
            request,
            "ui/home/page.html",
            {
                "view": view,
                "listing": listing,
                "grid_rows": find.grid_rows(listing["rows"]),
                "continue": {
                    "rows": strip or [],
                    # A failed Redis or a failed strip search: the sentence, kept
                    # out of the way of the grid that did answer.
                    "error": redis_error or strip_error,
                },
                "counts": {
                    "videos": listing["total"],
                    "videos_text": catalog.thousands(listing["total"]),
                    "channels": listing["channels_seen"],
                    "channels_text": catalog.thousands(listing["channels_seen"]),
                },
                "prev_qs": _home_qs(view, max(1, listing["page"] - 1)),
                "next_qs": _home_qs(
                    view, listing["page"] + 1 if listing["next_possible"] else None
                ),
                "table_qs": _home_qs("table", 1),
                "grid_qs": _home_qs("grid", 1),
                "page_size": home_data.PAGE_SIZE,
            },
        )


def _home_qs(view: str, page: int | None) -> str:
    """A home address that carries the view and the page, and nothing else.

    The grid is this page's default (a consequence of the thumb cache -- see
    `HomeView.get`), so `view=grid` is left off the way find leaves `view=table`
    off; a page two in the grid state does not quietly fall back to the table,
    and a table page two carries its state with it.
    """
    pairs = []
    if view != "grid":
        pairs.append(f"view={view}")
    if page and page > 1:
        pairs.append(f"page={page}")
    return "&".join(pairs)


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
                # The sortable headings (docs/UI-FIXES.md #3). The queue's sort values
                # already name a direction (`added-newest`), so the widget maps onto
                # them and there is no `dir` parameter to carry.
                "sort_columns": sorting.QUEUE_COLUMNS,
                "sort_now": sorting.legacy_current(
                    params["sort"], sorting.QUEUE_COLUMNS
                ),
                "sort_base_qs": _query_string(params, sort="", page=1),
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


# --- watching and curating (stories A1-A5, B1) -----------------------------------


class VideoView(ShellView):
    """One video: what it is, who made it, and the words with their seconds.

    The transcript is parsed on the server and rendered as finished rows, so following a
    citation, searching inside it and reading it on a phone are all the same GET. The rail
    carries every action and every state; the transcript column never moves while they
    change, which is story A2 and D1 arguing for the same layout.

    The Size fact is measured, not copied from the index: the index records that a file
    was downloaded, the disk records how big it is. Three answers are kept apart on
    purpose -- a size ('612 MB'), 'not on disk' (the archive is incomplete), and
    'unknown' (the file is there but could not be stat-ed). Missing and unmeasured are
    different facts, and a page that says 'unknown' for both hides the gap.
    """

    #: The root the media path is resolved against; the module default is the container's
    #: own archive mount. A seam, and an honest one: the measurement is real either way,
    #: and tests point it at a temporary directory rather than at a fake.
    media_root = None

    @staticmethod
    def _human_size(nbytes: int) -> str:
        """A byte count as a person reads it: 642000000 -> '612 MB' (1024-based).

        Whole numbers below a gigabyte, one decimal from a gigabyte up -- at those
        magnitudes the decimal is the difference between two files, and below them it is
        noise nobody reads.
        """
        units = (
            (1, "B"),
            (1024, "KB"),
            (1024**2, "MB"),
            (1024**3, "GB"),
            (1024**4, "TB"),
        )
        factor, name = units[0]
        for unit_factor, unit_name in units:
            if nbytes >= unit_factor:
                factor, name = unit_factor, unit_name
        value = nbytes / factor
        if factor >= 1024**3:
            return f"{value:.1f} {name}"
        return f"{value:.0f} {name}"

    def _size_stat(self, doc: dict) -> dict:
        """The Size fact: {'text': str, 'bytes': int|None}, measured from the disk."""
        import os

        from common.src.sidecar import media_path

        rel = doc.get("media_url")
        if not rel:
            return {"text": "not on disk", "bytes": None}
        try:
            path = media_path(rel, self.media_root or "/youtube")
            size = os.stat(path).st_size
        except (FileNotFoundError, ValueError):
            # ValueError: the path is outside the root, so the file is not reachable
            # either -- that is a missing file, not a failed measurement.
            return {"text": "not on disk", "bytes": None}
        except OSError:
            return {"text": "unknown", "bytes": None}
        return {"text": self._human_size(size), "bytes": size}

    def get(self, request, video_id):
        try:
            doc = catalog.video(video_id)
        except catalog.NotFound as refusal:
            return _refused(request, str(refusal), 404)
        except catalog.Refused as refusal:
            return _refused(request, str(refusal), 400)

        # `?q=`, `?t=`, `?from=` and `?size=` are the whole interactive surface (stories
        # A1, A3, and the transcript window).
        query = (request.GET.get("q") or "").strip()
        at = _int_param(request.GET.get("t"), None, 0, 86_400)
        if at is None and request.GET.get("t"):
            return _refused(
                request, f"that is not a second: {request.GET.get('t')!r}", 400, doc
            )

        loaded = catalog.load_transcript(doc)
        media_ok = catalog.media_present(doc)
        media_size = self._size_stat(doc)
        cues = transcripts.parse(loaded["text"]) if loaded["text"] else []
        shown = transcripts.search(cues, query) if query else cues

        size = transcripts.clamp_size(request.GET.get("size"))

        # The window: `?t=` wins over `?from=` when both are present, because a deep link
        # from the words screen names one second and the page must contain that cue -- a
        # window that leaves it out would break every citation in the archive. When `?t=`
        # picks the window, the page says so in the statline below.
        window, chose_by_t = transcripts.window_bounds(
            shown, size, transcripts.parse_first(request.GET.get("from")), at
        )
        t_index = transcripts.cue_index_at(shown, at) if at is not None else None

        rows = [
            {
                "seconds": int(cue.start),
                "stamp": cue.stamp,
                "end": transcripts.timestamp(cue.end),
                "text": cue.text,
                "html": transcripts.highlight(cue.text, query) if query else None,
                "current": bool(t_index is not None and i == t_index),
            }
            # start at `window`: the current cue is named by its index in the whole list.
            for i, cue in enumerate(shown[window : window + size], start=window)
        ]

        # The earlier/later links are absent, not inert, at the ends of the transcript.
        nav = {
            "size": size,
            "earlier": window if window > 0 else None,
            "later": window + size + 1 if window + size < len(shown) else None,
        }
        window_shown = {
            "first": window + 1,
            "last": min(len(shown), window + size),
            "total": f"{len(shown):,}",
        }

        # Only ask the queue about a video that has no words: one read instead of two on
        # the 205k pages where the answer is already known.
        if cues or doc["subtitles"]:
            state = {"state": "done"}
        else:
            state = catalog.asr_state(doc["youtube_id"])

        # The thread is read-only and secondary: a failed read is a sentence below the
        # words (R5), never a 500 that takes the transcript with it.
        try:
            comments = comment_threads.thread(video_id)
        except catalog.Refused as refusal:
            comments = {"rows": [], "error": str(refusal)}

        return render(
            request,
            "ui/video/page.html",
            {
                "doc": doc,
                "cues": rows,
                "summary": transcripts.summarise(cues),
                "query": query,
                "at": at,
                "at_stamp": transcripts.timestamp(at) if at is not None else None,
                "nav": nav,
                "window": window_shown,
                "chose_by_t": chose_by_t,
                "transcript_error": loaded["error"],
                "has_track": bool(doc["subtitles"]),
                "playable": media_ok,
                "media_size": media_size,
                "state": state,
                "comments": comments["rows"],
                "comments_error": comments["error"],
                "can_nominate": request.user.is_staff,
                "back_to": request.get_full_path(),
            },
        )


class VideoTranscribeView(ShellView):
    """Ask the GPU tool for a transcript (story A4). The shell's second state change.

    A POST that writes one row into `ta_asr_queue` through the same module the API uses.
    It cannot lose a byte, which is why it is on the policy allow-list without the
    confirmation gate: the gate exists for effects that destroy, and this one only asks.

    The copy is careful on purpose. The request jumps the backlog sweep (the tool merges UI
    requests at the head of its next batch), but it does not run *now* -- and a button that
    says "transcribe now" would be a lie told in the imperative.
    """

    http_method_names = ["post", "options"]

    def post(self, request, video_id):
        if not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can ask for a transcript"
            )

        try:
            doc = catalog.video(video_id)
        except catalog.NotFound as refusal:
            return _refused(request, str(refusal), 404)
        except catalog.Refused as refusal:
            return _refused(request, str(refusal), 400)

        back = redirect("ui:video", video_id=doc["youtube_id"])

        if doc["subtitles"]:
            # Same rule as the API: do not spend GPU hours replacing captions that exist.
            messages.error(request, "That video already has a caption track.")
            return back

        try:
            result = catalog.nominate(
                {
                    "youtube_id": doc["youtube_id"],
                    "title": doc["title"],
                    "channel": {
                        "channel_name": doc["channel_name"],
                        "channel_id": doc["channel_id"],
                    },
                    "player": {"duration": doc["duration"]},
                },
                requested_by="ui",
            )
        except catalog.Refused as refusal:
            messages.error(request, str(refusal))
            return back

        if result.get("created"):
            messages.success(
                request,
                "Nominated. It goes to the front of the next transcription batch, "
                "ahead of the backlog sweep.",
            )
        else:
            messages.info(request, f"That video is already {result.get('status')}.")
        return back


class ChannelView(ShellView):
    """A channel's videos in the archive, newest download first (story B1).

    Two counts and one list, and a filter for the question Tom actually has: which of these
    still has no words. Nothing here claims to know what the channel publishes today --
    the archive can only count what it kept.
    """

    def get(self, request, channel_id):
        needs = (request.GET.get("needs") or "") == "1"
        page = _int_param(request.GET.get("page"), 1, 1, 10_000)
        size = _int_param(request.GET.get("size"), 50, 1, 200)
        if page is None or size is None:
            return _refused(request, "page and size must be whole numbers", 400)
        try:
            view = sorting.parse_view(request.GET)
        except ValueError as refusal:
            return _refused(request, str(refusal), 400)

        # The sortable headings' vocabulary (docs/UI-FIXES.md #3). The default pair is
        # the order this page has always been in; a value outside it is refused by
        # name, the same way find refuses a sort it does not have.
        sort, direction, order_problem = _channel_order(request)
        if order_problem:
            return _refused(request, order_problem, 400)

        try:
            facts = catalog.channel_facts(channel_id)
            listing = catalog.channel(
                channel_id,
                page=page,
                size=size,
                needs_transcript=needs,
                sort=sort,
                direction=direction,
            )
        except catalog.NotFound as refusal:
            return _refused(request, str(refusal), 404)
        except catalog.Refused as refusal:
            return _refused(request, str(refusal), 400)

        name, thumb, initial = _channel_identity(channel_id, listing)

        return render(
            request,
            "ui/channel/page.html",
            {
                "channel_id": channel_id,
                "channel_name": name,
                # The avatar (docs/UI-FIXES.md #4): the URL when the channel document
                # has one, otherwise the initial -- never a broken-image glyph.
                "channel_thumb": thumb,
                "channel_initial": initial,
                "facts": facts,
                "listing": listing,
                "needs": needs,
                "prev_qs": _channel_qs(
                    needs, max(1, listing["page"] - 1), sort, direction, view
                ),
                "next_qs": _channel_qs(
                    needs,
                    min(listing["pages"], listing["page"] + 1),
                    sort,
                    direction,
                    view,
                ),
                # The grid is opt-in and its cost is stated beside the toggle; the
                # grid rows are shaped once so the shared partial does not care which
                # list fed it.
                "view": view,
                "table_qs": _channel_qs(needs, 1, sort, direction, "table"),
                "grid_qs": _channel_qs(needs, 1, sort, direction, "grid"),
                "grid_rows": _channel_grid_rows(listing),
                "sort_columns": sorting.VIDEO_COLUMNS,
                "sort_now": sorting.current(sort, direction),
                "sort_base_qs": _channel_qs(needs, 1, "added", "desc", view),
            },
        )


def _channel_identity(channel_id: str, listing: dict) -> tuple[str, str | None, str]:
    """The name, the avatar URL, and the initial the channel page renders.

    The avatar (docs/UI-FIXES.md #4) is one image, on the channel's own page, and never
    in a list of many -- it is usually YouTube-hosted, like the video thumbnails, so the
    template renders it no-referrer and lazy. The page's facts come from `ta_video` and
    stand on their own, so an avatar read that fails for any reason (unavailable index,
    unreachable cluster) costs the page its image, not its counts or its rows.
    """
    name = channel_id
    for row in listing["rows"]:
        if row.get("channel_name"):
            name = row["channel_name"]
            break

    try:
        doc = catalog.channel_doc(channel_id)
    except Exception as problem:  # noqa: BLE001 - the avatar is decoration
        logger.warning(f"[ui] channel page avatar unknown: {problem}")
        doc = {}
    name = doc.get("channel_name") or name
    thumb = doc.get("thumb_url")
    return name, thumb, (name or channel_id)[:1].upper()


def _channel_order(request) -> tuple[str, str, str | None]:
    """The channel page's `sort`/`dir` pair, validated, or the sentence that refuses it.

    The vocabulary is `catalog.CHANNEL_SORTS`/`CHANNEL_DIRS`; the default pair is the
    order this page has always been in. A value the page cannot honour is refused BY
    NAME with a 400 rather than substituted, the convention `find.parse_params` set.
    """
    sort = (request.GET.get("sort") or "added").strip()
    if sort not in catalog.CHANNEL_SORTS:
        return (
            sort,
            "desc",
            f"unknown sort {sort!r} (use one of {', '.join(catalog.CHANNEL_SORTS)})",
        )
    dir_raw = (request.GET.get("dir") or "").strip()
    direction = dir_raw or catalog.CHANNEL_DEFAULT_DIRS[sort]
    if direction not in catalog.CHANNEL_DIRS:
        return sort, direction, f"unknown direction {dir_raw!r} (use asc or desc)"
    return sort, direction, None


def _channel_qs(needs: bool, page: int, sort: str, direction: str, view: str) -> str:
    """A channel page address that carries its filter, its order and its view, so none
    of them is lost to paging."""
    pairs = []
    if needs:
        pairs.append("needs=1")
    if sort != "added":
        pairs.append(f"sort={sort}")
    if direction != catalog.CHANNEL_DEFAULT_DIRS[sort]:
        pairs.append(f"dir={direction}")
    if view != "table":
        pairs.append(f"view={view}")
    if page != 1:
        pairs.append(f"page={page}")
    return "&".join(pairs)


def _channel_grid_rows(listing: dict) -> list[dict]:
    """The listing's rows shaped for `ui/_grid.html`, only read in the grid state.
    The mapping is `ui.src.find.grid_rows`, the one both grids share: channel rows
    carry the same shape and no `size_text`, which the helper passes through as
    `None`."""
    return find.grid_rows(listing["rows"])


def _refused(request, message: str, status: int, doc: dict | None = None):
    """A refusal that names the value and offers a way back (story C2)."""
    response = render(
        request,
        "ui/error.html",
        {"message": message, "doc": doc, "params": {}},
    )
    response.status_code = status
    return response
