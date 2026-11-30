"""The document side of the shell: one video, one channel, and the words on disk.

Everything here reads. The only write is `nominate`, and it does not touch the archive: it
writes a row into `ta_asr_queue`, which is the handoff the GPU tool has polled since long
before this UI existed. Reusing `common.src.asrqueue` rather than writing that index again is
the whole rule -- two writers of one queue is two definitions of what "queued" means.

Refusals are exceptions with a sentence in them, because the views turn them into a 404 page
that names what could not be found (story C2). A silent empty list is the failure mode this
archive has been bitten by repeatedly: an index that does not answer and a channel with no
videos must not look the same.
"""

from __future__ import annotations

import os
import re

from common.src import asrqueue
from common.src.es_connect import ElasticWrap
from common.src.sidecar import media_path
from ui.src import thumbs

#: The same alphabet the API uses for ids. An id reaches an Elasticsearch path and, in
#: `load_transcript`, a filesystem path -- so it is checked once, here, at the boundary.
ID_SAFE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

VIDEO_INDEX = "ta_video"

#: What a watch page shows. `subtitles` decides whether there are words; `player` carries
#: the duration; `channel` is the link back to story B1.
VIDEO_FIELDS = [
    "youtube_id",
    "title",
    "description",
    "published",
    "date_downloaded",
    "media_url",
    "vid_type",
    "tags",
    "subtitles",
    "player",
    "channel.channel_id",
    "channel.channel_name",
    "channel.channel_subs",
    "stats.view_count",
    "stats.like_count",
]

CHANNEL_ROW_FIELDS = [
    "youtube_id",
    "title",
    "vid_type",
    "subtitles",
    "player",
    "date_downloaded",
    "published",
    "channel.channel_name",
    # Carried only so `?view=grid` can offer it (docs/UI-FIXES.md #5); it points at
    # i.ytimg.com, so the grid that renders it is opt-in and nothing else reads it.
    "vid_thumb_url",
]

#: Sortable headings on a channel's table (docs/UI-FIXES.md #3): the two numeric
#: columns it shows. Title and Words stay labels -- a title order would need a keyword
#: subfield this page does not ask for, and Words is a badge, not an order.
CHANNEL_SORTS = {
    "added": "date added",
    "length": "length",
}
CHANNEL_DIRS = ("asc", "desc")
CHANNEL_DEFAULT_DIRS = {"added": "desc", "length": "desc"}


def thousands(n) -> str:
    """An integer as a person reads it: 238456 -> '238,456'.

    Pure on purpose: no locale, no byte-vs-binary assumption, no thousand-separator
    guessing -- one formatter, so every screen in the shell prints the same number the
    same way. `None` is the literal word 'unknown' and only that: a count that could not
    be read is not zero, and `0` is a real count, printed as '0'. A negative keeps its
    sign: -1234 -> '-1,234'.
    """
    if n is None:
        return "unknown"
    return f"{n:,}"


class Refused(Exception):
    """The request cannot be honoured, and the page should say why (story C2)."""


class NotFound(Refused):
    """No such video or channel in the archive."""


class Unavailable(Refused):
    """Elasticsearch did not answer. Distinct from empty on purpose."""


def _require_id(value: str, what: str) -> str:
    value = (value or "").strip()
    if not ID_SAFE.match(value):
        raise Refused(f"that is not a {what} identifier: {value!r}")
    return value


def _source(data, status, what: str) -> dict:
    if status == 404:
        raise NotFound(f"the archive does not have {what}")
    if status != 200:
        raise Unavailable(f"the index did not answer for {what} (status {status})")
    return (data or {}).get("_source") or {}


def video(video_id: str) -> dict:
    """One `ta_video` document, shaped for the watch page."""
    video_id = _require_id(video_id, "video")
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_doc/{video_id}").get()
    doc = _source(data, status, f"a video with id {video_id}")

    player = doc.get("player") or {}
    channel = doc.get("channel") or {}
    stats = doc.get("stats") or {}
    return {
        "youtube_id": doc.get("youtube_id") or video_id,
        "title": doc.get("title") or "(no title)",
        "description": doc.get("description") or "",
        "published": doc.get("published"),
        "date_downloaded": doc.get("date_downloaded"),
        "media_url": doc.get("media_url"),
        "vid_type": doc.get("vid_type") or "videos",
        "tags": doc.get("tags") or [],
        "subtitles": doc.get("subtitles") or [],
        "duration": player.get("duration"),
        "duration_str": player.get("duration_str"),
        "watched": player.get("watched"),
        "channel_id": channel.get("channel_id"),
        "channel_name": channel.get("channel_name") or "(unknown channel)",
        "channel_subs": channel.get("channel_subs"),
        "views": stats.get("view_count"),
        "likes": stats.get("like_count"),
    }


def _rows(hits: list) -> list[dict]:
    rows = []
    for hit in hits:
        doc = hit.get("_source") or {}
        player = doc.get("player") or {}
        rows.append(
            {
                "youtube_id": hit.get("_id") or doc.get("youtube_id"),
                "title": doc.get("title") or "(no title)",
                "vid_type": doc.get("vid_type") or "videos",
                "duration": player.get("duration"),
                "duration_str": player.get("duration_str"),
                "date_downloaded": doc.get("date_downloaded"),
                "published": doc.get("published"),
                # Served from the archive's own cache (`ui.src.thumbs`); the document's
                # hotlink only when the cached file is absent (handover decision,
                # 2026-11-30).
                "vid_thumb_url": thumbs.serve_url(
                    hit.get("_id") or doc.get("youtube_id"),
                    fallback=doc.get("vid_thumb_url"),
                ),
                "has_transcript": bool(doc.get("subtitles")),
                "channel_name": (doc.get("channel") or {}).get("channel_name"),
            }
        )
    return rows


def channel(
    channel_id: str,
    page: int = 1,
    size: int = 50,
    needs_transcript: bool = False,
    sort: str = "added",
    direction: str = "desc",
) -> dict:
    """One page of a channel's videos, newest download first by default.

    `needs_transcript=True` is the curation question from story B1: what did I keep that
    still has no words, so I can walk the list and nominate the ones that matter.

    `sort`/`direction` are the sortable headings' vocabulary (`CHANNEL_SORTS`); the
    default pair is byte-for-byte the request this page has always made, and a value
    outside the lists is refused by name, the same way the address parsers refuse one.
    """
    channel_id = _require_id(channel_id, "channel")
    page = max(1, int(page))
    size = max(1, min(int(size), 200))
    if sort not in CHANNEL_SORTS:
        raise Refused(f"unknown sort {sort!r} (use one of {', '.join(CHANNEL_SORTS)})")
    if direction not in CHANNEL_DIRS:
        raise Refused(f"unknown direction {direction!r} (use asc or desc)")

    field = "date_downloaded" if sort == "added" else "player.duration"
    head = {"order": direction, "missing": "_last"}
    if field == "player.duration":
        head["unmapped_type"] = "long"

    must: list[dict] = [{"term": {"channel.channel_id": channel_id}}]
    if needs_transcript:
        must.append({"bool": {"must_not": [{"exists": {"field": "subtitles.name"}}]}})

    body = {
        "from": (page - 1) * size,
        "size": size,
        "track_total_hits": True,
        "sort": [
            {field: head},
            {"date_downloaded": {"order": "desc", "missing": "_last"}},
            {"youtube_id": {"order": "asc"}},
        ],
        "_source": CHANNEL_ROW_FIELDS,
        "query": {"bool": {"must": must}},
    }
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").get(data=body)
    if status != 200:
        raise Unavailable(
            f"the index did not answer for this channel (status {status})"
        )

    hits = ((data.get("hits") or {}).get("hits")) or []
    total = (((data.get("hits") or {}).get("total")) or {}).get("value") or 0
    return {
        "rows": _rows(hits),
        "total": total,
        "page": page,
        "size": size,
        "pages": max(1, -(-total // size)),
    }


def channel_doc(channel_id: str) -> dict:
    """The channel's own document from `ta_channel`, for the facts only it carries.

    `channel_thumb_url` lives there, not on the videos (docs/UI-FIXES.md #4). A channel
    the index has never answered for is `{}`, not an error: the page's counts come from
    `ta_video` and stand on their own, so a missing channel document costs the page its
    avatar, not its facts.
    """
    channel_id = _require_id(channel_id, "channel")
    body = {
        "size": 1,
        "query": {"term": {"channel_id": channel_id}},
        "_source": ["channel_id", "channel_name", "channel_thumb_url"],
    }
    data, status = ElasticWrap("ta_channel/_search").post(body)
    if status != 200:
        raise Unavailable(f"the channel index did not answer (status {status})")
    hits = ((data or {}).get("hits") or {}).get("hits") or []
    if not hits:
        return {}
    doc = hits[0].get("_source") or {}
    return {
        "channel_id": doc.get("channel_id") or channel_id,
        "channel_name": doc.get("channel_name") or None,
        # Served from the archive's own cache (`ui.src.thumbs`); the document's own
        # hotlink stays as the fallback when the cached file is absent, and "" costs
        # the page its image, not its facts.
        "thumb_url": thumbs.channel_art_url(
            doc.get("channel_id") or channel_id,
            fallback=doc.get("channel_thumb_url"),
        ),
    }


def channel_facts(channel_id: str) -> dict:
    """How much of a channel is in the archive, and how much of that has words."""
    channel_id = _require_id(channel_id, "channel")
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": {"term": {"channel.channel_id": channel_id}},
        "aggs": {
            "with_words": {"filter": {"exists": {"field": "subtitles.name"}}},
            "newest": {"max": {"field": "date_downloaded"}},
        },
    }
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").get(data=body)
    if status != 200:
        raise Unavailable(
            f"the index did not answer for this channel (status {status})"
        )

    hits = ((data.get("hits") or {}).get("total")) or {}
    total = hits.get("value") or 0
    aggs = data.get("aggregations") or {}
    with_words = ((aggs.get("with_words") or {}).get("doc_count")) or 0
    if not total:
        raise NotFound(f"the archive has no videos from channel {channel_id}")
    return {
        "in_archive": total,
        "with_transcript": with_words,
        "without_transcript": total - with_words,
        "newest": ((aggs.get("newest") or {}).get("value")),
    }


def load_transcript(doc: dict, media_root: str = "/youtube") -> dict:
    """The caption text for a video document, or why there is none.

    Returns `{"text": str, "path": str|None, "error": str|None}`. Three different facts must
    stay different (story A5 and B4): no track at all, a track recorded whose file is
    missing, and a track that reads fine. Collapsing them into an empty string is how a
    page ends up promising words that were never written.
    """
    tracks = doc.get("subtitles") or []
    if not tracks:
        return {"text": "", "path": None, "error": None}

    for track in tracks:
        rel = track.get("media_url")
        if not rel:
            continue
        try:
            # The only place a caption path is resolved: media_path abspaths the join and
            # refuses anything outside the root, because media_url is YouTube-shaped input.
            path = media_path(rel, media_root)
        except ValueError:
            return {
                "text": "",
                "path": None,
                "error": "the caption path for this video is outside the media root",
            }
        try:
            with open(path, encoding="utf-8", errors="replace", newline="") as handle:
                return {"text": handle.read(), "path": path, "error": None}
        except FileNotFoundError:
            return {
                "text": "",
                "path": path,
                "error": f"the caption file named in the index is not on disk ({rel})",
            }
        except OSError as error:
            return {
                "text": "",
                "path": path,
                "error": f"the caption file could not be read ({error.strerror})",
            }

    return {
        "text": "",
        "path": None,
        "error": "the index describes a caption track with no file path",
    }


def media_present(doc: dict, media_root: str = "/youtube") -> bool:
    """Whether the playable file is on disk *now* (story B4).

    The index says a video was archived; the disk is where that is either true or not. One
    stat is cheap next to a page that shows a player for a file somebody deleted by hand.
    """
    rel = doc.get("media_url") or ""
    if not rel:
        return False
    try:
        return os.path.isfile(media_path(rel, media_root))
    except ValueError:
        return False


def transcript_exists(doc: dict, media_root: str = "/youtube") -> bool:
    rel = next(
        (t.get("media_url") for t in doc.get("subtitles") or [] if t.get("media_url")),
        None,
    )
    if not rel:
        return False
    try:
        return os.path.isfile(media_path(rel, media_root))
    except ValueError:
        return False


def asr_state(video_id: str) -> dict:
    """Where a transcription request stands (story A4). Read through the API's own module."""
    return asrqueue.video_state(_require_id(video_id, "video"))


def nominate(doc: dict, requested_by: str = "ui") -> dict:
    """Ask the GPU tool for a transcript. Idempotent, and it never touches the video."""
    try:
        return asrqueue.request_transcription(doc, requested_by=requested_by)
    except (ValueError, RuntimeError) as error:
        raise Unavailable(f"the request was not recorded: {error}") from error
