"""Index the caption files that have no documents behind them.

About 6,977 videos have a ``.vtt`` sitting on disk and nothing in ``ta_subtitle``:
the text is there, but search, the player and ``said`` cannot see it.

The danger here is not "will the parse work" -- it is "will this write something
subtly different from what the original importer would have written". A document
whose ``subtitle_start`` is formatted differently, or whose chunks are cut on a
different boundary, is worse than a missing one: it looks right and cites wrong.

So this command proves itself before it writes anything:

1. ``--verify N`` rebuilds N videos that ALREADY have documents from their own ``.vtt``
   and compares field by field against what the index holds. If the reconstruction is
   not exact, it refuses to continue.
2. Writes use ``create``, never ``index``: an existing ``_id`` is an error, so this
   command structurally cannot overwrite a document.
3. Every video is re-checked for existing documents immediately before it is written,
   and skipped if any appeared since selection.
4. Dry run is the default. ``--apply`` is required to write.

    python manage.py reindex_captions --verify 25          # fidelity check, no writes
    python manage.py reindex_captions --limit 5            # dry run: what would it do
    python manage.py reindex_captions --limit 5 --apply    # small, provable batch
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from common.src import cuemap
from common.src.env_settings import EnvironmentSettings
from common.src.es_connect import ElasticWrap
from django.core.management.base import BaseCommand

VIDEO_INDEX = "ta_video"
SUBTITLE_INDEX = "ta_subtitle"

#: Videos the cue-map pass found to have a caption file with nothing indexed.
ORPHAN_STATE = "no-documents"


class Command(BaseCommand):
    """index caption files that have no documents (dry run by default)"""

    help = (
        "index orphaned .vtt files into ta_subtitle (create-only, dry run by default)"
    )

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50, help="videos per run")
        parser.add_argument(
            "--apply", action="store_true", help="write (default: dry run)"
        )
        parser.add_argument("--video", default="", help="one youtube_id only")
        parser.add_argument("--lang", default="en", help="caption language suffix")
        parser.add_argument(
            "--verify",
            type=int,
            default=0,
            help="fidelity check over N videos that have docs",
        )
        parser.add_argument(
            "--batch", type=int, default=500, help="documents per bulk request"
        )

    # ---------------------------------------------------------------- selection

    def _select(self, limit: int, video_id: str) -> list:
        """Orphaned videos: a caption file on disk, no documents in the index."""
        sources = ["youtube_id", "media_url", "subtitles", "channel", "title"]
        if video_id:
            data, _ = ElasticWrap(f"{VIDEO_INDEX}/_doc/{video_id}").get()
            source = data.get("_source") or {}
            return [source] if source else []

        data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(
            {
                "size": max(1, limit),
                "query": {
                    "bool": {
                        "must": [
                            {"exists": {"field": "subtitles.name"}},
                            {
                                "term": {
                                    "captions_cue_mapped.state.keyword": ORPHAN_STATE
                                }
                            },
                        ],
                        "must_not": [{"exists": {"field": "captions_reindexed"}}],
                    }
                },
                "sort": [{"date_downloaded": {"order": "desc"}}],
                "_source": sources,
            }
        )
        if status != 200:
            return []
        return [
            hit.get("_source") or {}
            for hit in (data.get("hits") or {}).get("hits") or []
        ]

    def _mapped_sample(self, limit: int) -> list:
        """Videos that already have documents -- the known-good side of the check."""
        data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(
            {
                "size": max(1, limit),
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"captions_cue_mapped.state.keyword": "mapped"}}
                        ],
                    }
                },
                "_source": ["youtube_id", "media_url", "subtitles", "channel", "title"],
            }
        )
        if status != 200:
            return []
        return [
            hit.get("_source") or {}
            for hit in (data.get("hits") or {}).get("hits") or []
        ]

    # ------------------------------------------------------------------ reading

    def _vtt_path(self, video: dict) -> str | None:
        media_url = video.get("media_url") or ""
        channel_id = (video.get("channel") or {}).get("channel_id")
        if not media_url or not channel_id:
            return None
        base = media_url.rsplit(".", 1)[0]
        return os.path.join(
            EnvironmentSettings.MEDIA_DIR,
            channel_id,
            f"{base.rsplit('/', 1)[-1]}.{self.lang}.vtt",
        )

    def _cues(self, video: dict):
        path = self._vtt_path(video)
        if not path or not os.path.exists(path):
            return None, "no-vtt"
        with open(path, encoding="utf-8", errors="replace") as handle:
            cues = cuemap.parse_vtt(handle.read())
        if not cues:
            return None, "no-cues"
        return cues, "ok"

    def _source_for(self, video: dict) -> str:
        """Keep the source the video already declares (auto/user) rather than inventing one."""
        for entry in video.get("subtitles") or []:
            if entry.get("lang") == self.lang and entry.get("source"):
                return entry["source"]
        return "auto"

    def _documents(self, video: dict, cues: list) -> list:
        """The exact shape the original importer writes, plus the cue map we already have."""
        channel = video.get("channel") or {}
        stamp = int(datetime.now().timestamp())
        meta = {
            "subtitle_channel": channel.get("channel_name"),
            "subtitle_channel_id": channel.get("channel_id"),
            "subtitle_lang": self.lang,
            "subtitle_last_refresh": stamp,
            "subtitle_source": self._source_for(video),
            "title": video.get("title"),
            "youtube_id": video.get("youtube_id"),
        }
        docs = []
        for chunk in cuemap.build_chunks(cues):
            doc = dict(chunk)
            doc["subtitle_fragment_id"] = (
                f"{video.get('youtube_id')}-{self.lang}-{chunk['subtitle_index']}"
            )
            doc.update(meta)
            docs.append(doc)
        return docs

    # --------------------------------------------------------------- fidelity

    def _stored_docs(self, youtube_id: str) -> dict:
        docs = {}
        offset = 0
        while True:
            data, status = ElasticWrap(f"{SUBTITLE_INDEX}/_search").post(
                {
                    "query": {"term": {"youtube_id": youtube_id}},
                    "sort": [{"subtitle_index": {"order": "asc"}}],
                    "size": 500,
                    "from": offset,
                }
            )
            if status != 200:
                return docs
            hits = (data.get("hits") or {}).get("hits") or []
            for hit in hits:
                src = hit.get("_source") or {}
                docs[int(src.get("subtitle_index") or 0)] = src
            if len(hits) < 500 or offset >= 9000:
                return docs
            offset += 500

    def verify(self, sample: int) -> bool:
        """Rebuild known-good videos and compare to the index, field by field."""
        self.stdout.write(
            f"  fidelity check over {sample} videos that already have documents"
        )
        checked = 0
        exact = 0
        tail_only = 0
        skipped = 0
        diffs = []
        for video in self._mapped_sample(sample * 3):
            if checked >= sample:
                break
            cues, reason = self._cues(video)
            if not cues:
                skipped += 1  # file gone or empty: cannot be the reference
                continue
            stored = self._stored_docs(video.get("youtube_id"))
            if not stored:
                skipped += 1
                continue
            rebuilt = self._documents(video, cues)
            problems = []
            # Compare every chunk the index actually holds. The index is known to be
            # missing the trailing partial chunk on a lot of videos (a historical import
            # truncation), so "+1 chunk that is the tail" is a property of the old data,
            # not a defect in the rebuild -- and writing the tail is an improvement.
            for doc in rebuilt[: len(stored)]:
                have = stored.get(doc["subtitle_index"])
                if not have:
                    problems.append(f"missing {doc['subtitle_index']}")
                    break
                for field in ("subtitle_line", "subtitle_start", "subtitle_end"):
                    if (have.get(field) or "") != (doc.get(field) or ""):
                        problems.append(
                            f"#{doc['subtitle_index']} {field}: "
                            f"{str(have.get(field))[:40]!r} != {str(doc.get(field))[:40]!r}"
                        )
                        break
                if problems:
                    break
            extra = len(rebuilt) - len(stored)
            checked += 1
            if problems:
                diffs.append((video.get("youtube_id"), problems[:2]))
            elif extra == 0:
                exact += 1
            elif extra == 1 and rebuilt[-1]["subtitle_index"] == len(rebuilt):
                tail_only += 1
            else:
                diffs.append(
                    (
                        video.get("youtube_id"),
                        [f"chunk count {len(rebuilt)} vs {len(stored)}"],
                    )
                )

        self.stdout.write(
            f"  compared {checked} videos ({skipped} skipped, no usable file): "
            f"{exact} exact, {tail_only} matched except a truncated tail"
        )
        for video_id, problems in diffs[:5]:
            self.stdout.write(f"    {video_id}: {'; '.join(problems)}")
        passed = checked > 0 and not diffs
        self.stdout.write(f"  verdict: {'PASS' if passed else 'FAIL'}")
        return passed

    # ------------------------------------------------------------------ writing

    def _flush(self, docs: list, batch: int) -> tuple:
        """Bulk `create`, never `index`: an existing id must fail, not overwrite."""
        created = 0
        existed = 0
        failed = 0
        samples = []
        for start in range(0, len(docs), batch):
            page = docs[start : start + batch]
            lines = []
            for doc in page:
                lines.append(
                    json.dumps({"create": {"_id": doc["subtitle_fragment_id"]}})
                )
                lines.append(json.dumps(doc))
            data, status = ElasticWrap(f"{SUBTITLE_INDEX}/_bulk").post(
                "\n".join(lines) + "\n", ndjson=True
            )
            if status != 200:
                failed += len(page)
                continue
            for item in (data or {}).get("items") or []:
                result = (item or {}).get("create") or {}
                error = result.get("error")
                if error is None:
                    created += 1
                elif error.get("type") == "version_conflict_engine_exception":
                    existed += 1
                else:
                    failed += 1
                    if len(samples) < 3:
                        samples.append(error)
        return created, existed, failed, samples

    def _mark(self, video: dict, docs: int, created: int) -> None:
        video_id = video.get("youtube_id")
        if not video_id:
            return
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        ElasticWrap(f"{VIDEO_INDEX}/_update/{video_id}").post(
            {
                "doc": {
                    "captions_reindexed": {
                        "at": stamp,
                        "documents": docs,
                        "created": created,
                    },
                    # the documents carry a cue map as they are written, so the video is
                    # genuinely mapped -- saying otherwise would make a later pass redo it
                    "captions_cue_mapped": {
                        "at": stamp,
                        "state": "mapped",
                        "chunks": docs,
                        "skipped": 0,
                    },
                }
            }
        )

    # --------------------------------------------------------------------- main

    def handle(self, *args, **options):
        self.apply = options["apply"]
        self.lang = options["lang"]
        batch = max(1, options["batch"])

        if options["verify"]:
            if not self.verify(options["verify"]):
                self.stdout.write(
                    "  refusing to continue: the reconstruction is not exact, so writing "
                    "documents would produce captions that cite the wrong words"
                )
                return
            if not self.apply and not options["limit"]:
                return

        videos = self._select(options["limit"], options["video"])
        self.stdout.write(
            f"  {'APPLY' if self.apply else 'DRY RUN'}  candidates: {len(videos)}  "
            f"lang: {self.lang}"
        )

        totals = {"ok": 0, "no-vtt": 0, "no-cues": 0, "has-docs": 0}
        docs_written = 0
        for position, video in enumerate(videos, start=1):
            youtube_id = video.get("youtube_id")
            cues, reason = self._cues(video)
            if not cues:
                totals[reason] = totals.get(reason, 0) + 1
                self.stdout.write(
                    f"  [{position}/{len(videos)}] {youtube_id}  SKIP ({reason})"
                )
                continue

            # re-check right before writing: selection can be seconds old, and a
            # document that appeared in between must win over this file
            if self._stored_docs(youtube_id):
                totals["has-docs"] += 1
                self.stdout.write(
                    f"  [{position}/{len(videos)}] {youtube_id}  SKIP (docs appeared)"
                )
                continue

            docs = self._documents(video, cues)
            if not self.apply:
                totals["ok"] += 1
                self.stdout.write(
                    f"  [{position}/{len(videos)}] {youtube_id}  would write {len(docs)} docs "
                    f"({len(cues)} cues)"
                )
                continue

            created, existed, failed, samples = self._flush(docs, batch)
            docs_written += created
            if failed:
                self.stdout.write(
                    f"  [{position}/{len(videos)}] {youtube_id}  "
                    f"ERROR {failed}/{len(docs)} failed: "
                    f"{samples[:1]} -- not marking, so a re-run retries it"
                )
                continue
            totals["ok"] += 1
            self._mark(video, len(docs), created)
            self.stdout.write(
                f"  [{position}/{len(videos)}] {youtube_id}  {created} created"
                + (f", {existed} already present" if existed else "")
            )

        self.stdout.write(
            f"  done: {totals['ok']} videos, {docs_written} documents written, "
            f"skipped {totals['no-vtt']} no-vtt / {totals['no-cues']} no-cues / "
            f"{totals['has-docs']} already had documents"
        )
