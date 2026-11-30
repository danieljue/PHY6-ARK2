"""`GET /v2/thumb/<id>.jpg` and `/v2/thumb/channel/<id>_<kind>.jpg` -- the archive's
own poster cache, served read-only.

`ui.src.thumbs` owns the path arithmetic and both id guards; these views never see an
id that failed its alphabet, so no caller input is ever joined into a path here. A bad
id, an unknown artwork kind, or an absent file answers 404 with one sentence naming
which -- a missing poster is the normal state of a partial archive, not an error page,
so there is no error markup and no index read anywhere in the request.

Both views are signed-in pages (like every screen of the shell) with no staff
requirement: these are posters, not secrets.
"""

from __future__ import annotations

from django.http import FileResponse, HttpResponse
from ui.src import thumbs
from ui.views import ShellView

JPEG = "image/jpeg"
#: One week, private, immutable: the URL carries the id, the file it names does not
#: change (a redownload writes a new poster only under a new file), and the browser
#: must not share the URL's existence with a shared cache.
CACHE_CONTROL = "private, max-age=604800, immutable"


def _jpeg(path: str) -> FileResponse:
    response = FileResponse(open(path, "rb"), content_type=JPEG)
    response["Cache-Control"] = CACHE_CONTROL
    return response


def _not_found(what: str, value: str) -> HttpResponse:
    return HttpResponse(
        f"404 not found: no {what} for {value} in the thumbnail cache.\n",
        content_type="text/plain",
        status=404,
    )


class ThumbView(ShellView):
    """One video poster, byte-for-byte the file the downloader cached."""

    def get(self, request, video_id: str):
        path = thumbs.video_path(video_id)
        if path is None:
            return _not_found("poster", video_id)
        return _jpeg(path)


class ChannelThumbView(ShellView):
    """One channel artwork file; the kind is part of the URL's own shape."""

    def get(self, request, channel_id: str, kind: str):
        path = thumbs.channel_path(channel_id, kind)
        if path is None:
            return _not_found(f"{kind} artwork", channel_id)
        return _jpeg(path)
