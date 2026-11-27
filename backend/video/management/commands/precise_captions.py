"""Add per-cue positions to caption documents that already exist.

Run it:  python manage.py precise_captions --limit 50 --apply

Each caption document holds five cues and knows only where the first one starts, so a
citation points at the chunk rather than the sentence -- up to a minute early. This
reads the .vtt that sits beside the video (the per-cue truth), rebuilds the chunk, checks
that the rebuilt text equals the text already indexed, and then writes two arrays onto
the document: ``cue_starts`` (milliseconds) and ``cue_offsets`` (character positions).

Nothing is deleted and no text is duplicated, so ``said`` keeps matching phrases across
cue boundaries while citations land on the right second.

A document whose rebuilt text does not match is skipped and counted. That is the whole
safety property: offsets are only written where they demonstrably describe stored text.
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


class Command(BaseCommand):
    """write cue maps onto existing caption documents"""

    help = "add per-cue start times and text offsets to caption chunks (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50, help="videos per run")
        parser.add_argument(
            "--apply", action="store_true", help="write (default: dry run)"
        )
        parser.add_argument("--video", default="", help="one youtube_id only")
        parser.add_argument("--lang", default="en", help="caption language suffix")
        parser.add_argument(
            "--refresh",
            action="store_true",
            help="also rewrite documents that already have a map",
        )
        parser.add_argument(
            "--remap",
            action="store_true",
            help="include videos already marked as mapped",
        )
        parser.add_argument(
            "--status", action="store_true", help="report progress and exit"
        )
        parser.add_argument(
            "--json", action="store_true", help="status as JSON, for a dashboard"
        )

    def handle(self, *args, **options):
        self.json_status = options.get("json", False)
        if options["status"]:
            self._status()
            return

        self.remap = options["remap"]
        self.media_dir = EnvironmentSettings().MEDIA_DIR
        self.apply = options["apply"]
        self.refresh = options["refresh"]
        self.lang = options["lang"]

        videos = self._videos(options["limit"], options["video"])
        counts = {"videos": 0, "docs": 0, "matched": 0, "mismatched": 0, "skipped": 0}

        for video in videos:
            counts["videos"] += 1
            result = self._one(video)
            for key in ("matched", "mismatched", "skipped"):
                counts[key] += result.get(key, 0)
            counts["docs"] += result.get("updated", 0)
            self.stdout.flush()
            self.stdout.write(
                f"  {video['youtube_id']}  cues={result.get('cues', 0):>4} "
                f"matched={result.get('matched', 0):>3} "
                f"mismatched={result.get('mismatched', 0):>3} "
                f"written={result.get('updated', 0):>3}{result.get('note', '')}"
            )

        self.stdout.write(
            f"\n{'APPLIED' if self.apply else 'DRY RUN'}: {counts['videos']} videos, "
            f"{counts['matched']} chunks matched, {counts['mismatched']} mismatched, "
            f"{counts['docs']} documents written"
        )

    def _status(self) -> None:
        """How much of the caption layer has a cue map, without changing anything."""

        def count(index: str, body: dict) -> int:
            data, status = ElasticWrap(f"{index}/_count").post(body)
            return (data or {}).get("count", 0) if status == 200 else 0

        total = count(VIDEO_INDEX, {"query": {"exists": {"field": "subtitles.name"}}})
        mapped = count(
            VIDEO_INDEX, {"query": {"exists": {"field": "captions_cue_mapped"}}}
        )
        documents = count(
            SUBTITLE_INDEX, {"query": {"exists": {"field": "cue_starts"}}}
        )

        if self.json_status:
            self.stdout.write(
                json.dumps(
                    {
                        "captioned_videos": total,
                        "mapped_videos": mapped,
                        "remaining_videos": total - mapped,
                        "mapped_documents": documents,
                        "at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                    }
                )
            )
            return

        self.stdout.write(
            f"  captioned videos : {total:,}\n"
            f"  cue-mapped       : {mapped:,}  ({mapped / max(total, 1) * 100:.1f}%)\n"
            f"  remaining        : {total - mapped:,}\n"
            f"  mapped documents : {documents:,}"
        )

    # --- helpers ---------------------------------------------------------
    def _videos(self, limit: int, video_id: str) -> list:
        """Videos that still need mapping, newest first (or exactly one, if asked).

        IndexPaginate walks *every* page, so passing it a size does not limit anything --
        a 100-video run mapped 108,027 documents before anyone noticed. Search directly
        and take ``size`` hits.

        Videos already mapped are skipped by the query itself (``captions_cue_mapped``
        marked on the video), so batch N+1 picks up where batch N stopped instead of
        rescanning the same head of the list every time.
        """
        if video_id:
            data, _ = ElasticWrap(f"{VIDEO_INDEX}/_doc/{video_id}").get()
            source = data.get("_source") or {}
            return [source] if source else []

        must = [{"exists": {"field": "subtitles.name"}}]
        must_not = [] if self.remap else [{"exists": {"field": "captions_cue_mapped"}}]
        data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(
            {
                "query": {"bool": {"must": must, "must_not": must_not}},
                "sort": [{"date_downloaded": {"order": "desc"}}],
                "size": max(1, limit),
                "_source": ["youtube_id", "media_url", "subtitles"],
            }
        )
        if status != 200:
            return []
        return [
            hit.get("_source") or {}
            for hit in (data.get("hits") or {}).get("hits") or []
        ]

    def _vtt_path(self, video: dict) -> str | None:
        media_url = video.get("media_url") or ""
        if not media_url:
            return None
        base = media_url.rsplit(".", 1)[0]
        return os.path.join(self.media_dir, f"{base}.{self.lang}.vtt")

    def _existing(self, youtube_id: str) -> dict:
        """Current caption documents, keyed by subtitle_index, WITH their ids.

        IndexPaginate hands back ``_source`` only, so a doc from it has no ``_id`` and
        the update silently does nothing. Search directly to keep the id.
        """
        docs = {}
        offset = 0
        while True:
            data, status = ElasticWrap(f"{SUBTITLE_INDEX}/_search").post(
                {
                    "query": {"term": {"youtube_id": youtube_id}},
                    "sort": [{"subtitle_index": {"order": "asc"}}],
                    "size": 1000,
                    "from": offset,
                }
            )
            if status != 200:
                return docs
            hits = (data.get("hits") or {}).get("hits") or []
            for hit in hits:
                source = dict(hit.get("_source") or {})
                source["_id"] = hit.get("_id")
                docs[int(source.get("subtitle_index") or 0)] = source
            if len(hits) < 1000 or offset >= 9000:
                # 500 was a cap on the first version: a two-hour video has thousands of
                # chunks and its tail was counted as mismatched forever.
                break
            offset += 1000
        return docs

    def _one(self, video: dict) -> dict:
        youtube_id = video.get("youtube_id")
        path = self._vtt_path(video)
        if not path or not os.path.exists(path):
            if self.apply:
                self._mark(video, {}, "no-vtt")
            return {"skipped": 1, "note": "  (no vtt on disk)"}

        with open(path, encoding="utf-8", errors="replace") as handle:
            cues = cuemap.parse_vtt(handle.read())
        if not cues:
            if self.apply:
                self._mark(video, {}, "no-cues")
            return {"cues": 0, "skipped": 1, "note": "  (vtt has no cues)"}

        rebuilt = cuemap.build_chunks(cues)
        existing = self._existing(youtube_id)
        if not existing:
            # A caption file with nothing indexed: nothing to map, ever. Marking it is
            # what lets the loop move past -- without this it selected the same 200
            # videos forever and the no-progress guard (correctly) stopped the run.
            if self.apply:
                self._mark(video, {}, "no-documents")
            return {"cues": len(cues), "skipped": 1, "note": "  (no documents indexed)"}

        if any(doc.get("subtitle_source") == "asr" for doc in existing.values()):
            # An ASR transcript is one document per cue: its timestamps are already
            # exact, and there is no 5-cue chunk to locate a cue inside. Mapping it
            # would find nothing to match, count every chunk as mismatched, and mark
            # the video "unlocatable" -- a lie about the best-shaped transcript here.
            # Mark it and move on, so the mismatch counter stays honest.
            if self.apply:
                self._mark(video, {}, "asr")
            return {
                "cues": len(cues),
                "skipped": 1,
                "note": "  (ASR transcript, already per-cue)",
            }

        matched = mismatched = updated = 0
        pending = []
        for chunk in rebuilt:
            current = existing.get(chunk["subtitle_index"])
            if not current:
                # The index can hold fewer chunks than the file implies (historically
                # truncated tails). Counted separately from a text disagreement, which
                # is a different -- and much more interesting -- problem.
                mismatched += 1
                continue

            # Offsets are located inside the stored text, not in a rebuilt one, so a
            # stray space in the .vtt cannot shift them.
            offsets = cuemap.locate_offsets(
                current.get("subtitle_line") or "",
                [
                    cue["text"]
                    for cue in cues[
                        (chunk["subtitle_index"] - 1)
                        * cuemap.CHUNK_SIZE : chunk["subtitle_index"]
                        * cuemap.CHUNK_SIZE
                    ]
                ],
            )
            if offsets is None:
                mismatched += 1
                continue
            matched += 1
            if current.get("cue_starts") and not self.refresh:
                continue
            if self.apply:
                pending.append((current, chunk, offsets))

        if self.apply and pending:
            updated += self._flush(pending)

        if self.apply:
            state = "mapped" if matched else "unlocatable"
            self._mark(
                video,
                {"mapped": matched, "skipped": mismatched, "written": updated},
                state,
            )

        return {
            "cues": len(cues),
            "matched": matched,
            "mismatched": mismatched,
            "updated": updated,
        }

    def _mark(self, video: dict, stats: dict, state: str = "mapped") -> None:
        """Remember that this video has been through the command.

        A marker on the video, not a side ledger: it cannot drift from the data it
        describes, and a batch that dies mid-run simply leaves the rest unmarked.
        """
        video_id = video.get("youtube_id")
        if not video_id:
            return
        ElasticWrap(f"{VIDEO_INDEX}/_update/{video_id}").post(
            {
                "doc": {
                    "captions_cue_mapped": {
                        "at": datetime.now().strftime("%Y%m%dT%H%M%S"),
                        "state": state,
                        "chunks": stats.get("mapped", 0),
                        "skipped": stats.get("skipped", 0),
                    }
                }
            }
        )

    def _flush(self, pending: list, batch: int = 500) -> int:
        """Write updates in bulk. Returns how many Elasticsearch actually acknowledged.

        One ``_update`` per document meant one round trip per document: ~1,900 a minute,
        which is 90 hours for this archive. ``_bulk`` carries 500 in a request and is the
        difference between a three-day job and a few hours.

        Every item is checked: a bulk request returns 200 even when individual documents
        failed, so trusting the HTTP status would report work that never happened.
        """
        written = 0
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        for start in range(0, len(pending), batch):
            lines = []
            for doc, chunk, offsets in pending[start : start + batch]:
                doc_id = doc.get("_id")
                if not doc_id:
                    continue
                lines.append(json.dumps({"update": {"_id": doc_id}}))
                lines.append(
                    json.dumps(
                        {
                            "doc": {
                                "cue_starts": chunk["cue_starts"],
                                "cue_offsets": offsets,
                                "cue_mapped_at": stamp,
                            }
                        }
                    )
                )
            if not lines:
                continue
            data, status = ElasticWrap(f"{SUBTITLE_INDEX}/_bulk").post(
                "\n".join(lines) + "\n", ndjson=True
            )
            if status != 200:
                continue
            for item in (data or {}).get("items") or []:
                result = (item or {}).get("update") or {}
                if result.get("error") is None:
                    written += 1
        return written
