"""
Functionality:
- reversible deletion: move a media file aside by renaming it, never unlink it
"""

import logging

import os

logger = logging.getLogger(__name__)

#: A "deleted" media file is RENAMED, never removed. Three properties make this work:
#:
#: 1. The filesystem scanner counts only ``*.mp4`` (appsettings/src/filesystem.py
#:    ``_get_downloaded``), so ``<id>.mp4.deleted`` is invisible to it and a quarantined
#:    file can never be mistaken for a downloaded one.
#: 2. yt-dlp's "already downloaded" check looks for ``<id>.mp4`` exactly, so a
#:    quarantine does not block a deliberate re-download.
#: 3. rename(2) inside one directory is atomic: no partial state, no cross-device copy,
#:    and the bytes never leave the folder they belong in. Undelete is a rename back.
#:
#: Sidecars (.info.json, .vtt, .jpg) are deliberately left in place: the scanner's
#: prefer_local path rebuilds the document from .info.json without touching YouTube,
#: so restoring a file and rescanning recovers the metadata too.
QUARANTINE_SUFFIX = ".deleted"


def quarantine_media_file(file_path: str) -> str:
    """Rename a media file out of the way. Returns the quarantine path, or "".

    Idempotent: calling it twice returns the same path instead of raising, so a retried
    task cannot fail on an already-quarantined file. Returns "" when neither the file
    nor a quarantine copy exists - the caller decides what that means.
    """
    if not file_path:
        return ""
    quarantined = file_path + QUARANTINE_SUFFIX
    if os.path.exists(file_path):
        os.replace(file_path, quarantined)
        return quarantined
    if os.path.exists(quarantined):
        return quarantined
    return ""


def restore_quarantined_file(file_path: str) -> str:
    """Undo quarantine_media_file(). Returns the restored path, or "" if nothing to do."""
    if not file_path:
        return ""
    quarantined = file_path + QUARANTINE_SUFFIX
    if os.path.exists(quarantined):
        os.replace(quarantined, file_path)
        return file_path
    return ""


def quarantine_folder_media(folder_path: str) -> int:
    """Quarantine every *.mp4 directly inside a channel folder. Returns the count.

    Used by ChannelDelete. Only *.mp4 is touched: sidecars and thumbnails stay where
    they are, which (a) keeps an undelete able to rebuild metadata offline and (b)
    means the folder is not emptied, so a code path cannot quietly rmdir the last
    trace of a channel.
    """
    if not folder_path or not os.path.isdir(folder_path):
        return 0
    count = 0
    for name in sorted(os.listdir(folder_path)):
        if not name.endswith(".mp4"):
            continue
        if quarantine_media_file(os.path.join(folder_path, name)):
            count += 1
    return count


def purge_quarantined(file_path: str) -> bool:
    """Hard-delete a file that is ALREADY quarantined. The only way media bytes go away.

    Refuses any path whose name does not end in the quarantine suffix, so a bug that
    passes a live video path here fails loudly instead of destroying a file that may
    exist nowhere else in the world.
    """
    if not file_path or not file_path.endswith(QUARANTINE_SUFFIX):
        raise ValueError(
            f"refusing to purge {file_path!r}: not a quarantined file "
            f"(expected a name ending in {QUARANTINE_SUFFIX})"
        )
    try:
        os.remove(file_path)
        return True
    except FileNotFoundError:
        return False
