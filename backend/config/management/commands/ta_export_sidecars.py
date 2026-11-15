"""
Export the Elasticsearch metadata to self-describing files inside the media tree.

Why: this archive has 237k mp4 files and **zero** sidecar metadata - Elasticsearch is
the only copy of titles, tags, descriptions and channel data. One bad index restore and
the library becomes 45 TB of unnamed video. This writes the same data next to the media
so the archive is restorable from the filesystem alone.

Layout written (yt-dlp conventions, so future tools can read it directly):

    /youtube/<channel_id>/<youtube_id>.info.json      full ta_video document
    /youtube/<channel_id>/_channel.info.json          ta_channel document
    /youtube/_playlists.json                          all ta_playlist documents

Each file is the raw ES `_source` plus a `_phy6_sidecar` provenance block, so nothing
is lost and nothing has to be guessed later. Nothing is ever deleted or overwritten
with anything but the same document, and files whose content already matches are skipped.

usage:
    python manage.py ta_export_sidecars --what videos --limit 3 --dry-run
    python manage.py ta_export_sidecars --what all
"""

import json
import os
import time

from django.core.management.base import BaseCommand

from common.src.es_connect import ElasticWrap

SCHEMA = 1
PAGE = 1000
MEDIA_ROOT = "/youtube"
STATE_PATH = "/cache/backup/phy6_sidecar_export.json"

# stable sort key per index (all keyword fields in the TA mappings)
SORT_KEYS = {
    "ta_video": "youtube_id",
    "ta_channel": "channel_id",
    "ta_playlist": "playlist_id",
}


def serialize(doc: dict, index: str) -> bytes:
    """document + provenance, deterministic ordering so re-runs are byte-stable"""
    payload = dict(doc)
    payload["_phy6_sidecar"] = {
        "schema": SCHEMA,
        "source_index": index,
        "source_app": "phy6-ark2",
        "note": "exported from the TubeArchivist Elasticsearch index; restore source of truth",
    }
    return json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False).encode("utf-8")


class Command(BaseCommand):
    help = "Export ES metadata into .info.json sidecars next to the media files"

    def add_arguments(self, parser):
        parser.add_argument("--what", default="videos",
                            choices=["videos", "channels", "playlists", "all"])
        parser.add_argument("--limit", type=int, default=0, help="stop after N documents")
        parser.add_argument("--dry-run", action="store_true", help="print targets, write nothing")
        parser.add_argument("--media-root", default=MEDIA_ROOT)
        parser.add_argument("--resume", action="store_true",
                            help="continue from the last sort key recorded in the state file")
        parser.add_argument("--verbose-every", type=int, default=5000)

    def handle(self, *args, **options):
        self.media_root = options["media_root"]
        self.dry_run = options["dry_run"]
        what = options["what"]
        targets = ["ta_video", "ta_channel", "ta_playlist"] if what == "all" else [f"ta_{what[:-1]}"]
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)

        grand = {"written": 0, "skipped": 0, "missing_media": 0, "errors": 0}
        for index in targets:
            counts = self.export_index(
                index,
                limit=options["limit"],
                resume=options["resume"],
                verbose_every=options["verbose_every"],
            )
            for k, v in counts.items():
                grand[k] += v
            print(f"[{index}] {counts}", flush=True)

        print(f"[done] {grand}", flush=True)

    # ------------------------------------------------------------------ internals
    def export_index(self, index: str, limit: int, resume: bool, verbose_every: int) -> dict:
        sort_key = SORT_KEYS[index]
        counts = {"written": 0, "skipped": 0, "missing_media": 0, "errors": 0}
        search_after = None

        state = self.load_state(index)
        if resume and state.get("last_sort"):
            search_after = [state["last_sort"]]
            print(f"[{index}] resuming after {search_after}", flush=True)

        seen = 0
        started = time.time()
        while True:
            body = {
                "size": PAGE,
                "sort": [{sort_key: "asc"}],
                "query": {"match_all": {}},
                "_source": True,
            }
            if search_after:
                body["search_after"] = search_after

            data, status = ElasticWrap(f"{index}/_search").post(body)
            if status != 200:
                print(f"[{index}] ES error {status}: {str(data)[:300]}", flush=True)
                counts["errors"] += 1
                break
            hits = data.get("hits", {}).get("hits", [])
            if not hits:
                break

            for hit in hits:
                doc = hit["_source"]
                seen += 1
                target = self.target_path(index, doc)
                if target is None:
                    counts["missing_media"] += 1
                else:
                    try:
                        self.write_doc(target, serialize(doc, index), counts)
                    except OSError as exc:
                        counts["errors"] += 1
                        print(f"[{index}] write failed {target}: {exc}", flush=True)

                if verbose_every and seen % verbose_every == 0:
                    rate = seen / max(time.time() - started, 1)
                    print(f"[{index}] {seen} docs, {rate:.0f}/s, "
                          f"written={counts['written']} skipped={counts['skipped']}", flush=True)

                if limit and seen >= limit:
                    break

            search_after = hits[-1]["sort"]
            self.save_state(index, {"last_sort": search_after[0], "seen": seen, **counts})

            if limit and seen >= limit:
                print(f"[{index}] limit {limit} reached", flush=True)
                break
            if len(hits) < PAGE:
                break

        self.save_state(index, {"last_sort": None, "seen": seen, "complete": True, **counts})
        return counts

    def target_path(self, index: str, doc: dict):
        if index == "ta_video":
            media_url = doc.get("media_url")
            if not media_url:
                return None
            rel = media_url[:-4] + ".info.json" if media_url.endswith(".mp4") else media_url + ".info.json"
            return os.path.join(self.media_root, rel)

        if index == "ta_channel":
            channel_id = doc.get("channel_id")
            if not channel_id:
                return None
            channel_dir = os.path.join(self.media_root, channel_id)
            if not os.path.isdir(channel_dir):
                return None  # channel with no archived media
            return os.path.join(channel_dir, "_channel.info.json")

        if index == "ta_playlist":
            playlist_id = doc.get("playlist_id")
            if not playlist_id:
                return None
            # one file per playlist: a single shared file meant every export
            # overwrote the previous one (2,741 of 2,742 playlists were lost)
            return os.path.join(self.media_root, "_playlists", f"{playlist_id}.info.json")

        return None

    def write_doc(self, path: str, blob: bytes, counts: dict) -> None:
        if self.dry_run:
            print(f"[dry-run] would write {path} ({len(blob)} B)", flush=True)
            counts["written"] += 1
            return

        # same bytes already there -> nothing to do (idempotent re-runs)
        try:
            with open(path, "rb") as existing:
                if existing.read() == blob:
                    counts["skipped"] += 1
                    return
        except FileNotFoundError:
            pass

        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as handle:
            handle.write(blob)
        os.replace(tmp, path)
        counts["written"] += 1

    def load_state(self, index: str) -> dict:
        try:
            with open(STATE_PATH, encoding="utf-8") as handle:
                return json.load(handle).get(index, {})
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save_state(self, index: str, payload: dict) -> None:
        if self.dry_run:
            return
        try:
            with open(STATE_PATH, encoding="utf-8") as handle:
                state = json.load(handle)
        except (FileNotFoundError, json.JSONDecodeError):
            state = {}
        state[index] = {**payload, "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=1)
        os.replace(tmp, STATE_PATH)
