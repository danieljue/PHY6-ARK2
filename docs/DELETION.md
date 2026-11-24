# Deletion contract

Some videos in this archive exist nowhere else. Deletion is therefore **reversible by
construction**, not by policy. This file is the rule; the code enforces it.

## The rule

A deleted media file is **renamed, never unlinked**:

```
<channel>/<id>.mp4   ->   <channel>/<id>.mp4.deleted
```

`os.replace` in the same directory — atomic, no partial state, no cross-device copy, and
the bytes never leave the folder they belong in. Three properties make this work rather
than just being tidy:

1. **The scanner cannot see it.** `_get_downloaded()` counts `endswith(".mp4")`, so a
   quarantined file can never be read back as a downloaded video. This is why no change
   to the scanner was needed.
2. **Re-download still works.** yt-dlp's "already downloaded" check looks for
   `<id>.mp4` exactly.
3. **Undelete keeps the metadata.** Sidecars (`.info.json`, `.vtt`, `.jpg`) are *not*
   touched. The scanner's `prefer_local` path rebuilds the document from `.info.json`
   **without contacting YouTube**, so restore + rescan is a complete undo, offline.

## The single hard delete

`common/src/quarantine.py:purge_quarantined()` is the only function in the codebase
allowed to unlink media, and it refuses any path whose name does not end in
`.deleted`. A bug that hands it a live video raises instead of destroying it — there is a
test asserting the file still exists after the refused purge.

## Operator commands

```sh
/root/quarantine.sh list                        # by channel, with space held
/root/quarantine.sh list --older-than 30
/root/quarantine.sh restore <id|path>           # rename back; refuses to clobber
/root/quarantine.sh purge --older-than 90       # DRY RUN (default)
/root/quarantine.sh purge --older-than 90 --apply
```

Purge refuses with no age, refuses under 7 days without `--force`, and is a dry run
unless `--apply` is passed. `deploy/ops/test-quarantine.sh` proves all of it (15/15),
including "purge left every live video alone".

**Space is not reclaimed by a delete.** That is the deliberate trade: quarantine holds
the bytes until an explicit purge. `purge --older-than N` is the only way space comes
back.

## The paths that delete, and what they now do

| entry point | before | now |
|---|---|---|
| video delete (`video/views.py`) | `os.remove` then ES deletes | quarantine, then ES deletes |
| `delete_media_file` (auto-delete on watched, playlist, scanner) | `os.remove` | quarantine |
| channel delete (`channel/src/index.py`) | `os.remove` **every file in the folder**, then `rmdir` | quarantines `*.mp4`, leaves sidecars, `rmdir` only if genuinely empty |
| subtitle delete (`subtitle.py`) | `os.remove` the `.vtt` | quarantine |
| thumbnail cleanup (`thumbnails.py`) | `os.remove` `.jpg` | **unchanged** — the validator computes orphans as `files - expected`, so a renamed `.jpg.deleted` parses back to the same key and it would re-delete a missing file every run. Regenerable sidecar; left alone deliberately |
| `clear_dl_cache` (`helper.py`) | wipes `/cache/download` | unchanged — cache only, no media |
| backup `.json` / `.zip` sources | `os.remove` | unchanged — `cache/backup` only |

## Guards that stop a deletion before it starts

- **`rescan_filesystem`** refuses when the media directory is empty (a missing bind
  mount reads as an empty folder) or when the delete set exceeds
  `PHY6_SCAN_MAX_DELETE_PCT` (default 20%). Nothing is deleted when it refuses.
- **`run_restore_backup`** validates the archive and counts its documents *before*
  `ElasticIndexWrap().reset()`; `_bulk` rejections now raise instead of being discarded.

## The backstop outside the code

`tank/ta` has a periodic ZFS snapshot task (id 1, daily 03:00, keep 3) plus the manual
restore point `@phy6-baseline-20261124`. Because a delete is a rename, the blocks stay
referenced and a mass quarantine barely grows a snapshot — snapshots only get expensive
if something *unlinks*.

**Take a snapshot before any bulk operation.** `zfs snapshot tank/ta@pre-<what>-<date>`
costs nothing at creation, and it is the only protection that survives a bug in this file.

## Undelete, end to end

```sh
/root/quarantine.sh restore <id>          # file is back at its original path
# then Settings -> Rescan your Filesystem with "prefer local" enabled
```

The scan sees `<id>.mp4` with no index entry, and `_index_from_embed` rebuilds the
document from the sidecar that was never touched.
