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

import os
from datetime import datetime

from django.core.management.base import BaseCommand

from common.src import cuemap
from common.src.env_settings import EnvironmentSettings
from common.src.es_connect import ElasticWrap, IndexPaginate

VIDEO_INDEX = "ta_video"
SUBTITLE_INDEX = "ta_subtitle"


class Command(BaseCommand):
    """write cue maps onto existing caption documents"""

    help = "add per-cue start times and text offsets to caption chunks (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50, help="videos per run")
        parser.add_argument("--apply", action="store_true", help="write (default: dry run)")
        parser.add_argument("--video", default="", help="one youtube_id only")
        parser.add_argument("--lang", default="en", help="caption language suffix")
        parser.add_argument(
            "--refresh", action="store_true", help="also rewrite documents that already have a map"
        )

    def handle(self, *args, **options):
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
            self.stdout.write(
                f"  {video['youtube_id']}  cues={result.get('cues', 0):>4} "
                f"matched={result.get('matched', 0):>3} mismatched={result.get('mismatched', 0):>3} "
                f"written={result.get('updated', 0):>3}{result.get('note', '')}"
            )

        self.stdout.write(
            f"\n{'APPLIED' if self.apply else 'DRY RUN'}: {counts['videos']} videos, "
            f"{counts['matched']} chunks matched, {counts['mismatched']} mismatched, "
            f"{counts['docs']} documents written"
        )

    # --- helpers ---------------------------------------------------------
    def _videos(self, limit: int, video_id: str) -> list:
        """Videos that have captions, newest first (or exactly one, if asked)."""
        if video_id:
            data, _ = ElasticWrap(f"{VIDEO_INDEX}/_doc/{video_id}").get()
            source = data.get("_source") or {}
            return [source] if source else []

        paginate = IndexPaginate(
            VIDEO_INDEX,
            data={
                "query": {"exists": {"field": "subtitles.name"}},
                "sort": [{"date_downloaded": {"order": "desc"}}],
            },
            size=limit,
            _source=["youtube_id", "media_url", "subtitles"],
        )
        return paginate.get_results() or []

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
        data, status = ElasticWrap(f"{SUBTITLE_INDEX}/_search").post(
            {
                "query": {"term": {"youtube_id": youtube_id}},
                "sort": [{"subtitle_index": {"order": "asc"}}],
                "size": 500,
            }
        )
        if status != 200:
            return {}
        docs = {}
        for hit in (data.get("hits") or {}).get("hits") or []:
            source = dict(hit.get("_source") or {})
            source["_id"] = hit.get("_id")
            docs[int(source.get("subtitle_index") or 0)] = source
        return docs

    def _one(self, video: dict) -> dict:
        youtube_id = video.get("youtube_id")
        path = self._vtt_path(video)
        if not path or not os.path.exists(path):
            return {"skipped": 1, "note": "  (no vtt on disk)"}

        with open(path, encoding="utf-8", errors="replace") as handle:
            cues = cuemap.parse_vtt(handle.read())
        if not cues:
            return {"cues": 0, "skipped": 1, "note": "  (vtt has no cues)"}

        rebuilt = cuemap.build_chunks(cues)
        existing = self._existing(youtube_id)
        if not existing:
            return {"cues": len(cues), "skipped": 1, "note": "  (no documents indexed)"}

        matched = mismatched = updated = 0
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
                        (chunk["subtitle_index"] - 1) * cuemap.CHUNK_SIZE :
                        chunk["subtitle_index"] * cuemap.CHUNK_SIZE
                    ]
                ],
            )
            if offsets is None:
                mismatched += 1
                continue
            matched += 1
            if current.get("cue_starts") and not self.refresh:
                continue
            if self.apply and self._write(current, chunk, offsets):
                updated += 1

        return {
            "cues": len(cues),
            "matched": matched,
            "mismatched": mismatched,
            "updated": updated,
        }

    def _write(self, doc: dict, chunk: dict, offsets: list) -> bool:
        """Merge the two arrays onto the document. True only if the write landed."""
        doc_id = doc.get("_id")
        if not doc_id:
            return False
        body = {
            "doc": {
                "cue_starts": chunk["cue_starts"],
                "cue_offsets": offsets,
                "cue_mapped_at": datetime.now().strftime("%Y%m%dT%H%M%S"),
            }
        }
        # ElasticWrap.post json-encodes its argument; handing it a dumped string
        # double-encodes and Elasticsearch answers 400.
        data, status = ElasticWrap(f"{SUBTITLE_INDEX}/_update/{doc_id}").post(body)
        return status == 200 and not (data or {}).get("error")
