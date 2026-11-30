"""`GET /v2/logs/`: the durable log, read in the tail, staff only and read only.

One read: `common.logs.tail_log` over the rotating file `LOG_FILE` (default
`/cache/logs/ta.log`, `TA_LOG_FILE` overrides). The helper owns the path and the
rotation arithmetic; this view adds none of either -- no path parameter, no
subprocess, no docker socket. A page that cannot read says so with a 503 that
names the read; the helper's "no log file yet" line is not that failure, it is
what the log looks like before the first line is ever written, and it renders
as the empty state.

The query string is the whole interface, all of it server-side:

    lines   tail size, whitelisted to 100/500/2000, default 500
    q       case-insensitive substring over the tail
    level   all, warning, or error (ERROR/CRITICAL/Traceback)
    follow  0, 5 or 15 -- a `<meta http-equiv="refresh">`, not a timer

Auto-refresh is the meta tag because the shell loads no script: the browser
re-fetches the same URL with the same query, so the filters survive the refresh
by living in the address. There is no copy button because a copy button cannot
exist without script -- the text is a `pre`, selectable as it is.

Filtering happens in Python over the tail the helper returned, which is the
only copy of the lines that exists; an unmatched line is not hidden from the
count, the count is the match count.
"""

from __future__ import annotations

import logging

from common.logs import tail_log
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import render
from ui.views import ShellView

logger = logging.getLogger(__name__)

TEMPLATE = "ui/logs/page.html"

#: The tail sizes the page offers. Anything else is the default, and the page
#: prints the size it actually used -- a URL asking for 300 lines that shows
#: 500 must not be able to pretend otherwise.
LINE_CHOICES = (100, 500, 2000)
DEFAULT_LINES = 500

FOLLOW_CHOICES = (0, 5, 15)
DEFAULT_FOLLOW = 0

#: `error` covers the two logging levels and a traceback, which arrives as
#: body lines of a message the reader already asked to see.
ERROR_WORDS = ("ERROR", "CRITICAL", "Traceback")


def read_tail(num_lines: int) -> str:
    """The one read this page makes: the tail of the durable log, newest last.

    Lives here as a function, not inline, for the reason `views_status` keeps
    its reads as functions: a test replaces it and the view runs for real.
    """
    return tail_log(num_lines)


def _level_of(line: str) -> str | None:
    """The level word of one log line, or None when the line has none.

    The format is `asctime LEVEL name message`, where asctime itself contains
    one space ("2026-11-29 23:00:00,123"), so the level is the third field --
    not the first, which is what a naive split would hand back.
    """
    fields = line.split(" ", 3)
    if len(fields) < 3:
        return None
    return fields[2]


def _matches(line: str, q: str, level: str) -> bool:
    """Whether one line survives the current filters."""
    if q and q.lower() not in line.lower():
        return False
    if level == "warning":
        return _level_of(line) == "WARNING"
    if level == "error":
        return any(word in line for word in ERROR_WORDS)
    return True


def _int_choice(raw: str | None, choices: tuple[int, ...], default: int) -> int:
    """A whitelisted integer, or the default. The page prints what it used."""
    try:
        value = int(raw or "")
    except ValueError:
        return default
    return value if value in choices else default


class LogsView(ShellView):
    """The log tail. Staff only, GET only, one file read, nothing written."""

    http_method_names = ["get", "head", "options"]

    def dispatch(self, request, *args, **kwargs):
        # The same two lines `views_status` draws: anonymous goes to the login
        # page, a signed-in non-administrator is refused before any read.
        if request.user.is_authenticated and not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can read the archive's log"
            )
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        lines = _int_choice(request.GET.get("lines"), LINE_CHOICES, DEFAULT_LINES)
        q = (request.GET.get("q") or "").strip()
        level = request.GET.get("level") or "all"
        if level not in ("all", "warning", "error"):
            return HttpResponseBadRequest(
                f"unknown level {level!r} (use all, warning or error)"
            )
        follow = _int_choice(request.GET.get("follow"), FOLLOW_CHOICES, DEFAULT_FOLLOW)

        raw = read_tail(lines)

        # `tail_log` answers every failure in words, so the words are the
        # contract: a missing file is the empty state, anything else it could
        # not read is a 503 naming the read -- never an empty page that
        # looks like a clean log.
        empty_state = raw.startswith("(no log file yet")
        if not empty_state and raw.startswith("(cannot read "):
            logger.warning(f"[ui] logs page: the log read failed: {raw.strip()}")
            return render(
                request,
                TEMPLATE,
                {
                    "failure": f"The log read failed: {raw.strip()}",
                    "empty_state": False,
                    "rows": [],
                    "total": 0,
                    "matched": 0,
                    "shown": 0,
                    "requested_lines": lines,
                    "line_choices": LINE_CHOICES,
                    "follow_choices": FOLLOW_CHOICES,
                    "q": q,
                    "level": level,
                    "follow": follow,
                    "filtered": bool(q) or level != "all",
                },
                status=503,
            )

        available = [line for line in raw.splitlines() if line.strip()] if raw else []
        # The tail asks for `lines`; the file may hold fewer. Saying "the last
        # 500 lines" over a 40-line file would be exactly the lie the page is
        # forbidden to tell, so the shown count is the smaller of the two.
        shown = min(lines, len(available))
        rows = [
            {"text": line, "level": _level_of(line)}
            for line in available
            if _matches(line, q, level)
        ]

        return render(
            request,
            TEMPLATE,
            {
                "failure": None,
                "empty_state": empty_state,
                "rows": rows,
                "total": len(available),
                "matched": len(rows),
                "shown": shown,
                "requested_lines": lines,
                "line_choices": LINE_CHOICES,
                "follow_choices": FOLLOW_CHOICES,
                "q": q,
                "level": level,
                "follow": follow,
                "filtered": bool(q) or level != "all",
            },
        )
