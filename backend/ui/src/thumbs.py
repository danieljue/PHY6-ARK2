"""The archive's own thumbnail cache, addressed as URLs.

`download/src/thumbnails.py` is the single writer of this cache: on every download it
caches each video's poster at `<CACHE_DIR>/videos/<first char>/<youtube_id>.jpg` and
each channel's artwork at `<CACHE_DIR>/channels/<channel_id>_<thumb|banner|tvart>.jpg`.
This module only reads it -- the two path joins below are mirrored from
`ThumbManagerBase` so the shapes can never drift apart silently.

The owner's decision (handover §10 item 3): the shell serves these files instead of
hotlinking `i.ytimg.com`, which is what put every grid reader's IP into Google's logs.
The hotlink stays, as the honest fallback for a file the cache does not have.

Traversal is not a property of the ids here, it is a property of what ever reaches a
path join: no id does until it has passed its alphabet guard, and the guard is the
`^[A-Za-z0-9_-]{1,32}$` / `^UC[A-Za-z0-9_-]{20,24}$` the routes' converter would not
apply. `/`, `.`, `..` and `%2e%2e` are all outside both alphabets, so a bad id never
joins a path at all -- the functions answer None first and `os.path.exists` is never
called with anything a caller chose.
"""

import os
import re

from common.src.env_settings import EnvironmentSettings

CACHE_DIR = EnvironmentSettings.CACHE_DIR
# Mirrored from download/src/thumbnails.py (ThumbManagerBase) -- that module is the
# single writer; do not import it here, it drags the downloader with it.
VIDEO_DIR = os.path.join(CACHE_DIR, "videos")
CHANNEL_DIR = os.path.join(CACHE_DIR, "channels")

#: One alphabet for a YouTube video id: letters, digits, underscore, dash; 11 chars in
#: practice, 32 as a ceiling so a pasted blob can never be a filename.
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

#: A channel id is a YouTube `UC` id: the prefix plus 22 more characters of the same
#: alphabet (20--24 for safety, the archive has held only 24-char ids).
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{20,24}$")

#: The three artwork files the downloader writes per channel. Anything else is a 404,
#: never a filename built from caller input.
CHANNEL_KINDS = frozenset({"thumb", "banner", "tvart"})

HOTLINK = "https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"


def video_path(video_id: str) -> str | None:
    """The cached poster's path, or None: bad id, or the file is simply absent."""
    if not video_id or not VIDEO_ID_RE.match(video_id):
        return None
    path = os.path.join(VIDEO_DIR, video_id[0], f"{video_id}.jpg")
    if not os.path.isfile(path):
        return None
    return path


def channel_path(channel_id: str, kind: str) -> str | None:
    """The cached channel artwork's path, or None: bad id, unknown kind, absent file."""
    if kind not in CHANNEL_KINDS or not CHANNEL_ID_RE.match(channel_id or ""):
        return None
    path = os.path.join(CHANNEL_DIR, f"{channel_id}_{kind}.jpg")
    if not os.path.isfile(path):
        return None
    return path


def serve_url(video_id, fallback=None) -> str:
    """The URL a grid row renders, the one rule every thumb seam calls.

    Local `/v2/thumb/...` when the cache has the file; else the `fallback` the video
    document carried (its own hotlink, exactly what the grid rendered before); else the
    canonical mqdefault hotlink; else "" when the row has no valid id -- the template's
    no-thumb branch answers that, because a row with no id has nothing to link to.
    """
    if not video_id or not VIDEO_ID_RE.match(str(video_id)):
        return ""
    if video_path(str(video_id)) is not None:
        return f"/v2/thumb/{video_id}.jpg"
    return fallback or HOTLINK.format(video_id=video_id)


def channel_art_url(channel_id, kind: str = "thumb", fallback=None) -> str:
    """The channel page's artwork URL, same one rule: the cached file when it exists,
    else the `fallback` the channel document carried (its own hotlink), else "" -- the
    template's no-thumb branch (the initial letter) answers that.
    """
    if (
        not channel_id
        or not CHANNEL_ID_RE.match(str(channel_id))
        or kind not in CHANNEL_KINDS
    ):
        return ""
    if channel_path(str(channel_id), kind) is not None:
        return f"/v2/thumb/channel/{channel_id}_{kind}.jpg"
    return fallback or ""
