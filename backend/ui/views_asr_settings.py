"""The transcript settings page (/v2/asr/settings/), and the queue numbers beside them.

The owner asked for a real surface, not a stub, so the page is built in three honest
parts. First, the settings the application actually reads at the moment they matter:
the caption-language keys in `downloads` are read per video by `video/src/subtitle.py`
through `AppConfig().config`, which is fetched fresh from the config document
`ta_config/_doc/appsettings` every time a video object is built -- so a change here
takes effect on the next video processed, with no restart. The page writes through
`AppConfig().update_config`, the same write path the settings API uses; no new config
keys were invented.

Second, the knobs the page shows but refuses to turn: the read-only flag in the
environment, the transcription tool's own startup configuration (it is a separate
program), and a module constant. Each names where it lives and says "this takes
effect on the next restart"; none renders an input, because an input that silently
does nothing is worse than a sentence.

The pause between subtitle fetches (`downloads.sleep_subtitles`) used to be on the
refusal list because `download/src/yt_dlp_base.py` hardcoded it. It reads the
configured value now, clamped to 0..30 with a default of 3, so it is a writable
knob like the three above: when the saved value is not what the downloader is
using, the row says so instead of quietly disagreeing with itself.

Third, the queue's own numbers, read in-process with the same functions
`ui/views_asr.py` uses, so the operator sees the effect of a change on the same screen.

The refusals follow the shell's rules: a failed read is a 503 naming the read, an
unparsable value is a 400 naming the value and writes nothing, and read-only mode
(`TA_UI_READ_ONLY`) blocks the write through `ui.src.seatbelt` before anything else.
"""

from __future__ import annotations

import logging
import os
import re

from appsettings.src.config import AppConfig, AppConfigType
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone
from download.src.yt_dlp_base import sleep_subtitles
from ui import views_asr
from ui.src import asrstatus, seatbelt
from ui.views import ShellView

logger = logging.getLogger(__name__)

#: The audit action for this route's writes, and the words the 503 carries.
ACTION = "ui.asr_settings"

#: The keys this page writes, all inside `downloads` in the config document. Each one
#: is read at the moment it matters (the caption keys in `video/src/subtitle.py`, the
#: pause when `YtWrap.build_obs` builds its yt-dlp options), so a change takes effect
#: on the next video processed.
WRITABLE_KEYS = ("subtitle", "subtitle_source", "subtitle_index", "sleep_subtitles")

#: POST keys that are not settings. `csrfmiddlewaretoken` is Django's own.
NON_SETTING_KEYS = frozenset({"csrfmiddlewaretoken"})

#: What a caption-language list may contain: letters, digits, commas, dashes, dots and
#: spaces. This is a language-code list, and refusing punctuation is cheaper than
#: explaining to yt-dlp why it got a shell word.
LANGUAGES = r"^[A-Za-z0-9][A-Za-z0-9,. \-]*$"

_ON = frozenset({"on", "true", "1", "yes"})
_OFF = frozenset({"", "off", "false", "0", "no", "none"})


def config_response() -> AppConfigType:
    """One read of the config document. Split out so a test can replace it."""
    return AppConfig().config


def _coerce(key: str, raw) -> tuple[object, str | None]:
    """A POST value in, the value the config document should carry out.

    Returns (value, None) or (None, refusal). The refusal names the value the browser
    sent, because "invalid input" helps nobody debug a settings form. One validator per
    key, in a table: the branching lives in four small functions instead of one that
    flake8 counts at complexity 15 and a reader has to hold in their head at once.
    """
    validate = _COERCERS.get(key)
    if validate is None:
        return None, f"'{key}' is not a setting this page writes."
    return validate((raw or "").strip(), raw)


def _coerce_languages(text: str, raw) -> tuple[object, str | None]:
    if not text:
        return None, None
    if not re.match(LANGUAGES, text):
        return None, (
            f"'{raw}' is not a list of caption language codes; use comma-separated "
            "codes like en, de, or leave it empty to fetch none."
        )
    return text, None


def _coerce_source(text: str, raw) -> tuple[object, str | None]:
    if not text:
        return None, None
    if text in ("user", "auto"):
        return text, None
    return None, f"'{raw}' is not one of user or auto."


def _coerce_flag(text: str, raw) -> tuple[object, str | None]:
    lowered = text.lower()
    if lowered in _ON:
        return True, None
    if lowered in _OFF:
        return False, None
    return None, f"'{raw}' is not on or off."


def _coerce_seconds(text: str, raw) -> tuple[object, str | None]:
    if not text:
        return None, None
    try:
        number = int(text)
    except ValueError:
        return None, f"'{raw}' is not a whole number of seconds."
    if not 0 <= number <= 30:
        return None, f"'{raw}' is outside 0..30 seconds."
    return number, None


_COERCERS = {
    "subtitle": _coerce_languages,
    "subtitle_source": _coerce_source,
    "subtitle_index": _coerce_flag,
    "sleep_subtitles": _coerce_seconds,
}


def _sleep_row(downloads: dict) -> dict:
    """The pause between subtitle fetches, with the coercion said out loud.

    The downloader clamps and defaults (`sleep_subtitles` in download/src), so a
    saved value that is not a whole number in 0..30 is not what actually runs. The
    row carries both, and a notice when they disagree.
    """
    stored = downloads.get("sleep_subtitles")
    effective = sleep_subtitles(stored)
    notice = None
    if stored is not None:
        try:
            as_int = int(stored)
        except (TypeError, ValueError):
            as_int = None
        if as_int is None or as_int != effective:
            notice = (
                f"The saved value '{stored}' is not what the downloader is using; it "
                f"clamps or falls back to {effective} seconds."
            )
    return {
        "key": "sleep_subtitles",
        "kind": "number",
        "value": "" if stored is None else stored,
        "effective": effective,
        "notice": notice,
        "origin": (
            "config document ta_config/_doc/appsettings, key "
            "downloads.sleep_subtitles"
        ),
        "effect": "The pause in seconds between subtitle requests, read when the "
        "downloader builds its yt-dlp options; 0 to 30, default 3.",
        "new": False,
    }


def _writable_rows(downloads: dict) -> list[dict]:
    """The four live knobs, each with its current value, where it lives, and the one
    sentence about what changing it does."""
    return [
        {
            "key": "subtitle",
            "kind": "text",
            "value": downloads.get("subtitle") or "",
            "origin": "config document ta_config/_doc/appsettings, key downloads.subtitle",
            "effect": "The next downloaded video fetches these caption language tracks; "
            "left empty it fetches none.",
            "new": False,
        },
        {
            "key": "subtitle_source",
            "kind": "select",
            "value": downloads.get("subtitle_source") or "",
            "origin": (
                "config document ta_config/_doc/appsettings, key "
                "downloads.subtitle_source"
            ),
            "effect": "With user the downloader fetches only caption tracks somebody "
            "uploaded; with auto it also takes YouTube's automatic captions when no "
            "uploaded track exists.",
            "new": False,
        },
        {
            "key": "subtitle_index",
            "kind": "checkbox",
            "value": bool(downloads.get("subtitle_index")),
            "origin": (
                "config document ta_config/_doc/appsettings, key "
                "downloads.subtitle_index"
            ),
            "effect": "When on, each fetched track is indexed into ta_subtitle and its "
            "lines become searchable; when off, the file is saved but its words stay "
            "out of search.",
            "new": False,
        },
        _sleep_row(downloads),
    ]


def _read_only_rows(downloads: dict) -> list[dict]:
    """The knobs this page shows and refuses to turn, each with its origin and its
    restart sentence."""
    return [
        {
            "name": seatbelt.FLAG,
            "value": os.environ.get(seatbelt.FLAG) or "(not set)",
            "origin": "the process environment",
            "note": "Setting it turns every removal of the shell off; this takes effect "
            "on the next restart.",
        },
        {
            "name": "The transcription tool's configuration",
            "value": "not readable from this application",
            "origin": "the transcription tool's own startup configuration",
            "note": "The program that drains ta_asr_queue is separate from this "
            "application; its knobs live in its own environment, and a change there "
            "takes effect on the next restart.",
        },
        {
            "name": "Stale-claim threshold",
            "value": f"{asrstatus.STALE_CLAIM_SECONDS // 60} minutes",
            "origin": "the constant STALE_CLAIM_SECONDS in ui/src/asrstatus.py",
            "note": "A claim older than this is reported as a wedged worker on the "
            "queue page; this takes effect on the next restart.",
        },
    ]


class AsrSettingsView(ShellView):
    """Read the transcript settings, change the ones that take effect, and refuse the
    rest out loud.

    `http_method_names` is what the URL policy audit reads at import time. POST is a
    state change that cannot lose a byte: it writes one config document through the
    same `AppConfig().update_config` path the settings API uses.
    """

    http_method_names = ["get", "head", "options", "post"]

    def get(self, request):
        if not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can read the transcript settings"
            )
        return self._page(request, saved=False)

    def post(self, request):
        # The seatbelt is the first thing a POST meets, so read-only mode blocks the
        # write before the values are even looked at -- and the audit line names the
        # flag that did it.
        if seatbelt.read_only():
            return seatbelt.refuse(request, ACTION, {"form": "asr_settings"})

        if not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can change the transcript settings"
            )

        writes: dict = {}
        refusals: list[str] = []
        for key, raw in request.POST.items():
            if key in NON_SETTING_KEYS:
                continue
            value, failure = _coerce(key, raw)
            if failure:
                refusals.append(failure)
            else:
                writes[key] = value
        if refusals:
            return HttpResponseBadRequest("; ".join(refusals))

        AppConfig().update_config({"downloads": writes})
        return redirect("ui:asr_settings")

    def _page(self, request, saved: bool):
        config, config_failure = self._read_config()
        queue_data, queue_failure = views_asr._read(
            "queue (ta_asr_queue)", views_asr.queue_response
        )
        work_data, work_failure = views_asr._read(
            "work left (ta_video)", views_asr.work_response
        )
        failures = [
            message
            for message in (config_failure, queue_failure, work_failure)
            if message
        ]
        if failures:
            response = render(
                request,
                "ui/asr/settings.html",
                {"failure": " ".join(f"{message}." for message in failures)},
            )
            response.status_code = 503
            return response

        queue = asrstatus.shape_queue(queue_data, now=timezone.now())
        downloads = config.get("downloads") or {}

        return render(
            request,
            "ui/asr/settings.html",
            {
                "failure": None,
                "saved": saved,
                "writable": _writable_rows(downloads),
                "read_only": _read_only_rows(downloads),
                "writable_keys": WRITABLE_KEYS,
                "queue_total": queue["total"],
                "rows_by_status": queue["by_status"],
                "oldest_requested": queue["oldest_requested"],
                "work_count": asrstatus.shape_work(work_data)["count"],
            },
        )

    @staticmethod
    def _read_config():
        """One read of the config document, refused with its name when it fails."""
        try:
            return config_response(), None
        except Exception as error:  # a missing document, an unreachable cluster
            logger.warning(f"[ui] asr settings: config read failed: {error}")
            return None, f"The config read (ta_config/_doc/appsettings) failed: {error}"
