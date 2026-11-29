"""The maintenance actions: three effects, each of which can only ever add output.

Nothing here deletes, moves or overwrites anything in the archive. The rule holds by
construction, action by action:

* **process imports** -- the import folder is scanned *read-only* (a listing, grouped by
  base name, exactly the matching `appsettings.src.manual.ImportFolderScanner` does, minus
  the processing). What the POST adds is one job record: the existing `manual_import`
  celery task, the same one the API's settings page has always run. The worker then does
  the standard import on its own schedule; this page neither converts nor moves a file.

* **re-sync metadata** -- the index is read for documents whose refresh timestamp is
  behind, and their ids are pushed onto the three re-synchronisation queues in redis,
  through `appsettings.src.reindex.ReindexPopulate`, the same populator the nightly
  `check_reindex` task uses. Queue entries only: the refresh that follows is the worker's
  usual behaviour, and no file, no index document and no byte of media is touched by the
  request itself.

* **write a backup** -- `appsettings.src.backup.ElasticBackup` dumps every index to
  ndjson parts and packs them into one zip whose name carries a timestamp and the reason
  ``manual``. The reason matters: rotation deletes old ``auto`` packs, and ``manual`` is
  deliberately not it. A pack is never written over an existing one
  (`zip_it` refuses a name that exists), so this is strictly a new file.

Each action is POST-only, staff-only, and consults `ui.src.seatbelt` before anything
else, so a read-only archive answers 503 and no code below it runs. Every run is audited
through `ui.src.destructive.audit` -- refusals and failures included -- for the same
reason the gate audits its own.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime

from appsettings.src.backup import ElasticBackup
from appsettings.src.manual import ImportFolderScanner
from appsettings.src.reindex import ReindexBase, ReindexPopulate
from common.src.ta_redis import RedisQueue

logger = logging.getLogger(__name__)

#: The reason stamped into the backup filename, and therefore into its manifest. NOT
#: "auto": rotation deletes the oldest ``auto`` packs, and a button a person pressed
#: must never trigger a delete -- this package's whole rule is that it only adds.
BACKUP_REASON = "manual"

#: The action names the audit and the seatbelt record. One per POST route, and the same
#: constants the views use, so the audit line and the refuser always agree.
ACTION_IMPORTS = "ui.settings_imports"
ACTION_RESYNC = "ui.settings_resync"
ACTION_BACKUP = "ui.settings_backup"


# --- previews: what an action would do, before anyone presses it ------------------------


def import_folder() -> str:
    """Where the import folder lives."""
    return ImportFolderScanner.IMPORT_DIR


def imports_preview() -> dict:
    """The import folder as it is right now, read-only, with a sentence if it is not."""
    folder = import_folder()
    try:
        scanner = ImportFolderScanner()
        all_files = scanner.get_all_files()
        # `match_files` groups a listing; it writes nothing and starts no conversion.
        scanner.match_files(all_files)
        videos = []
        for entry in scanner.to_import:
            # A template dict answers False for a missing media file; keep it a string.
            media = str(entry.get("media") or "")
            video_id = ""
            if media:
                video_id = ImportFolderScanner._extract_id_from_filename(media) or ""
            videos.append(
                {"media": os.path.basename(media), "video_id": video_id or "-"}
            )
    except OSError as error:
        return {"folder": folder, "count": 0, "videos": [], "error": str(error)}
    return {"folder": folder, "count": len(videos), "videos": videos, "error": ""}


def resync_preview() -> dict:
    """How many documents are already waiting in the three re-sync queues."""
    queued = {}
    total = 0
    error = ""
    for name, config in ReindexBase.REINDEX_CONFIG.items():
        try:
            count = RedisQueue(queue_name=config["queue_name"]).length()
        except Exception as error:  # redis down: the page still renders
            queued[name] = None
            error = str(error)
            continue
        queued[name] = count
        total += count or 0
    return {"queued": queued, "total": total, "error": error}


def backup_folder() -> str:
    """Where backup packs are written."""
    return ElasticBackup.BACKUP_DIR


def backup_preview() -> dict:
    """The destination a backup would get, and how many packs exist already."""
    folder = backup_folder()
    try:
        existing = sorted(
            name
            for name in os.listdir(folder)
            if name.startswith("ta_") and name.endswith(".zip")
        )
    except OSError:
        existing = []
    next_name = (
        f"ta_backup-{datetime.now().strftime('%Y%m%dT%H%M%S')}-{BACKUP_REASON}.zip"
    )
    return {
        "folder": folder,
        "next_name": next_name,
        "existing": existing,
        "count": len(existing),
        "error": "",
    }


# --- the actions themselves -------------------------------------------------------------


def process_imports() -> dict:
    """Create the import job record for what the folder currently holds.

    The scan is read-only; the one additive effect is the celery message that asks the
    worker to run `manual_import`, the same task the API has always run. Returns the
    number of importable videos the folder held and the job's id.
    """
    found = imports_preview()
    if found["error"]:
        raise RuntimeError(f"the import folder could not be read: {found['error']}")
    if not found["count"]:
        return {"found": 0, "queued": None, "folder": found["folder"]}

    # Imported here, as `ui/views.py` does for its task, so a shell page that never
    # dispatches does not carry the celery task graph at import time.
    from task.tasks import manual_import

    # `delay` is celery's bound method; getattr keeps the import lazy without lying.
    dispatch = getattr(manual_import, "delay")
    result = dispatch(ignore_error=False, prefer_local=False)
    return {
        "found": found["count"],
        "queued": getattr(result, "id", None),
        "folder": found["folder"],
    }


def resync_metadata() -> dict:
    """Queue every document whose metadata is behind for a re-read.

    `ReindexPopulate` is the same populator the nightly task uses: it reads the index for
    recent and outdated active documents and pushes their ids onto the redis queues. This
    function counts the queues before and after, so the answer names what was added.
    """
    before = _queue_lengths()
    handler = ReindexPopulate()
    handler.get_interval()
    handler.add_recent()
    handler.add_outdated()
    after = _queue_lengths()

    queued = {name: max(0, after[name] - before[name]) for name in after}
    return {
        "queued": queued,
        "total": sum(queued.values()),
        "interval_days": handler.interval,
    }


def _queue_lengths() -> dict:
    """The three re-sync queues' lengths, as ints (an unreadable queue counts as 0)."""
    lengths = {}
    for name, config in ReindexBase.REINDEX_CONFIG.items():
        try:
            lengths[name] = RedisQueue(queue_name=config["queue_name"]).length() or 0
        except Exception:
            lengths[name] = 0
    return lengths


def write_backup() -> dict:
    """Write one new backup pack and name where it went.

    `ElasticBackup` refuses to write over an existing filename, and the ``manual``
    reason keeps rotation out of the picture, so the effect on the disk is one new file
    (plus the temporary ndjson parts it packs and removes on its way out).
    """
    backup = ElasticBackup(task=False)
    # The reason is stamped into the filename and into the manifest. NOT "auto":
    # rotation deletes the oldest "auto" packs, and this action only ever adds.
    backup.reason = BACKUP_REASON
    backup.backup_all_indexes()
    filename = f"ta_backup-{backup.timestamp}-{BACKUP_REASON}.zip"
    path = os.path.join(ElasticBackup.BACKUP_DIR, filename)
    if not os.path.isfile(path):
        raise RuntimeError(f"the backup run finished but wrote no file at {path}")
    return {"filename": filename, "path": path, "folder": ElasticBackup.BACKUP_DIR}
