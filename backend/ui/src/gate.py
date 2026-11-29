"""The two removals the shell may make, and the words that describe them.

This module is the *content* of a confirmation: what the operator is shown, and the two
calls that actually change the archive. It holds no token logic and no policy -- the token
is `ui.src.destructive`, the route is `ui.src.policy` -- because a preview that mints its
own confirmation is a preview that can be persuaded to.

Two rules decided here rather than in the views:

**Reuse the archive's own paths.** `ignore` is `download.src.queue_interact.PendingInteract`,
the same class `POST /api/download/<id>/` uses; `delete` is
`video.src.index.YoutubeVideo.delete_media_file`, the same call `DELETE /api/video/<id>/`
makes. Neither is reimplemented here. A second writer of `ta_download.status` would be a
second definition of what "ignore" means, and a hand-rolled `os.remove` would be a delete
that skips the quarantine rename the rest of the codebase depends on.

**The payload is the id and nothing else.** Title, channel and file path are *description*,
not identity: a video retitled between the preview and the click is the same video, and a
confirmation that expires because somebody fixed a typo is a gate that teaches people to
click twice. The one thing that must never change is which row moves, and that is the id.
"""

from __future__ import annotations

import logging
import os

from common.src.env_settings import EnvironmentSettings
from common.src.es_connect import ElasticWrap
from common.src.quarantine import QUARANTINE_SUFFIX
from common.src.sidecar import media_path
from ui.src import catalog
from ui.src.catalog import NotFound, Refused, Unavailable

logger = logging.getLogger(__name__)

#: The names the token is signed over. `queue.ignore` mirrors the API's own wording; these
#: strings are the only thing standing between an "ignore" confirmation and a "delete"
#: one, so they are constants, not literals at the call site.
ACTION_IGNORE = "queue.ignore"
ACTION_DELETE = "video.delete"

QUEUE_INDEX = "ta_download"

#: What each effect does, in the words the preview shows. Kept here rather than in the
#: template so a test can assert that the page and the effect agree on the sentence.
IGNORE_EFFECT = (
    "This video stops being downloaded. Its row stays in the queue and is marked ignore, "
    "so the downloader skips it from now on. No file is removed, and nothing already in "
    "the archive is touched."
)

DELETE_EFFECT = (
    "This video leaves the archive. Its media file is renamed to end in .deleted, never "
    "unlinked, and its index entry, subtitles and comments are deleted. The bytes stay on "
    "disk until an explicit purge."
)


def payload(video_id: str) -> dict:
    """What the token is bound to: exactly one row, named by its id."""
    return {"video_id": (video_id or "").strip()}


# --- what the preview shows -------------------------------------------------------


def queue_row(video_id: str) -> dict:
    """One row of the download queue, shaped for a preview of "stop downloading this".

    Read through the queue's own index, with the same field names `queue_page` renders, so
    the row on the preview is the row on the queue page. The id is validated first: it
    becomes an Elasticsearch path, and `ID_SAFE` is where the archive already draws that
    line (`ui.src.catalog`).
    """
    video_id = _require_id(video_id)
    data, status = ElasticWrap(f"{QUEUE_INDEX}/_doc/{video_id}").get()
    if status == 404:
        raise NotFound(
            f"the download queue has no row for {video_id}: it may have been downloaded "
            "or removed already, so there is nothing here to ignore"
        )
    if status != 200:
        raise Unavailable(
            f"the queue index did not answer for {video_id} (status {status})"
        )

    doc = (data or {}).get("_source") or {}
    return {
        "video_id": doc.get("youtube_id") or video_id,
        "title": doc.get("title") or "(no title)",
        "channel_name": doc.get("channel_name") or "(unknown channel)",
        "channel_id": doc.get("channel_id") or "",
        "status": doc.get("status") or "(unknown)",
        "vid_type": doc.get("vid_type") or "videos",
    }


def archived_video(video_id: str) -> dict:
    """One archived video, plus exactly which file on disk a delete would move.

    The path is built by `media_path`, which refuses anything that escapes the media root,
    because `media_url` is YouTube-shaped input. `present` is a separate fact from `path`:
    an index entry whose file is missing is a different situation, and the preview says so
    instead of promising to remove a file that is not there.
    """
    doc = catalog.video(video_id)
    rel = doc.get("media_url") or ""
    path = ""
    path_error = ""
    if rel:
        try:
            path = media_path(rel, EnvironmentSettings.MEDIA_DIR)
        except ValueError as error:
            path_error = str(error)

    return {
        "video_id": doc["youtube_id"],
        "title": doc["title"],
        "channel_name": doc["channel_name"],
        "channel_id": doc["channel_id"] or "",
        "status": "archived",
        "relative_path": rel,
        "path": path,
        "quarantine_path": (path + QUARANTINE_SUFFIX) if path else "",
        "path_error": path_error,
        "present": bool(path) and os.path.isfile(path),
    }


def _require_id(value: str) -> str:
    value = (value or "").strip()
    if not catalog.ID_SAFE.match(value):
        raise Refused(f"that is not a video identifier: {value!r}")
    return value


# --- what the POST does ------------------------------------------------------------
#
# The views call these through the module (`gate.ignore_effect(...)`), never by imported
# name, so a test can replace them and be certain no test ever reaches a real deletion.


def ignore_effect(video_id: str) -> None:
    """Mark one queue row ignore, through the API's own interactor.

    `PendingInteract.update_status` is what `POST /api/download/<id>/ {"status": "ignore"}`
    calls: an `_update` on the row's `status` field, with `refresh=true` so the queue page
    reflects it on the next load. Nothing is deleted and no file is touched.

    Imported inside the function because `download.src` pulls in the strategy tree, which
    the shell has no other reason to load at URLconf time.
    """
    from download.src.queue_interact import PendingInteract

    video_id = _require_id(video_id)
    logger.info(f"[ui] gate: {video_id}: mark download row ignore")
    PendingInteract(video_id, "ignore").update_status()


def delete_effect(video_id: str) -> None:
    """Quarantine then unindex one archived video, through the API's own delete.

    `YoutubeVideo.delete_media_file` is what `DELETE /api/video/<id>/` calls. It renames
    `<channel>/<id>.mp4` to `<channel>/<id>.mp4.deleted` (via `common.src.quarantine`),
    then removes the document, subtitle rows and comments.

    The path is re-derived here and checked against the media root *before* the call, so a
    document whose `media_url` points outside `/youtube` is refused rather than handed to
    the quarantiner. That check is belt and braces -- `delete_media_file` would join the
    same path -- but it is the difference between a refusal and a rename somewhere else on
    the volume.
    """
    from video.src.index import YoutubeVideo

    video_id = _require_id(video_id)
    # Refuses a video that is not there, before anything moves.
    doc = catalog.video(video_id)

    rel = doc.get("media_url") or ""
    if rel:
        from ui.src.destructive import assert_within

        root = EnvironmentSettings.MEDIA_DIR
        assert_within(media_path(rel, root), root)

    logger.info(f"[ui] gate: {video_id}: delete archived video")
    YoutubeVideo(video_id).delete_media_file()
