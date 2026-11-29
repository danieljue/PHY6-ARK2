"""The transcript as a file, not a page (stories A2, A3, taken out of the browser).

`GET /v2/video/<id>/transcript.vtt|srt|txt`. The document is built from the same parse the
watch page renders -- `ui.src.transcript.parse` over `catalog.load_transcript` -- so a
download cannot contain a cue the page did not show, or a start time a citation would miss.

The states a person can hit, each named out loud:

* the video is not in the archive -> 404, the index's own sentence;
* the video has no caption track, or its track parses to nothing -> 404 with "no transcript
  has been generated for this video yet". Not an empty file: an empty `.vtt` looks like a
  transcript and is one;
* the caption file named in the index is missing or unreadable -> 503, the read named. The
  index says the words exist; the disk disagreed, and that is a service failure, not a
  transcript;
* the index itself did not answer -> 503.

Three formats share one view and one table (`transcript_export.FORMATS`); the route module
mounts one named path per format, so `reverse("ui:transcript_vtt", ...)` never builds a URL
string by hand. Every response says what it is (`Content-Type`), what to save it as
(`Content-Disposition: attachment`) and what not to guess about it
(`X-Content-Type-Options: nosniff`).
"""

from __future__ import annotations

import logging

from django.http import HttpResponse
from django.shortcuts import render
from ui.src import catalog
from ui.src import transcript as transcripts
from ui.src import transcript_export
from ui.views import ShellView

logger = logging.getLogger(__name__)

#: The sentence the empty-transcript 404 must carry, in the words the request says. A test
#: matches this rather than a synonym, because paraphrase is how the fact erodes.
NO_TRANSCRIPT = "no transcript has been generated for this video yet"


class TranscriptFileView(ShellView):
    """One video's cues as VTT, SRT or plain text. Read-only, signed in, GET only."""

    def get(self, request, video_id: str, fmt: str):
        content_type, ext = transcript_export.FORMATS[fmt]

        try:
            doc = catalog.video(video_id)
        except catalog.NotFound as refusal:
            return _refused(request, str(refusal), 404)
        except catalog.Unavailable as refusal:
            logger.warning(f"[ui] transcript export refused: {refusal}")
            return _refused(request, str(refusal), 503)
        except catalog.Refused as refusal:
            return _refused(request, str(refusal), 400)

        if not doc["subtitles"]:
            return _refused(request, NO_TRANSCRIPT, 404)

        loaded = catalog.load_transcript(doc)
        if loaded["error"]:
            # The index described a track the disk cannot honour. That is an unavailable
            # read, not an empty transcript -- R5, again: a failure must not look like data.
            logger.warning(f"[ui] transcript export refused: {loaded['error']}")
            return _refused(request, loaded["error"], 503)

        cues = transcripts.parse(loaded["text"])
        if not cues:
            return _refused(request, NO_TRANSCRIPT, 404)

        body = transcript_export.build(cues, fmt)
        response = HttpResponse(body, content_type=content_type)
        response["Content-Disposition"] = (
            f'attachment; filename="{doc["youtube_id"]}.{ext}"'
        )
        response["X-Content-Type-Options"] = "nosniff"
        return response


def _refused(request, message: str, status: int) -> HttpResponse:
    """A refusal through the shell's one error page, same shape as every other screen."""
    response = render(
        request,
        "ui/error.html",
        {"message": message, "doc": None, "params": {}},
    )
    response.status_code = status
    return response
