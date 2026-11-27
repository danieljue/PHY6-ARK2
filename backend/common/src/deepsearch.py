"""PHY6: deep search over what was SAID and what was said ABOUT it.

Why this exists
---------------
``ta_subtitle`` holds ~10.4 M caption fragments with per-cue timestamps, and
``ta_comment`` holds 110 k videos' comment threads. Neither was reachable through
``/api/search/``, which only looks at titles. This module turns both into something you
can ask questions of -- and every hit carries the second it was said, so an answer can
link straight into the player.

Design
------
The pure parts live here (query building, timestamp parsing, de-duplication, exact
comment selection) so they are unit-tested without a cluster; the view only does I/O.
That split matters because ``comment_comments`` is an implicit OBJECT, not ``nested``:
Elasticsearch can only tell you "this video has a comment matching", and the precise
per-comment match has to be finished in Python.

Timestamps are TEXT in this index -- ``"00:00:00.199"`` -- so every consumer needs the
parser below rather than assuming a number. That is a real trap: sorting on
``subtitle_start`` sorts strings.
"""

import re

from common.src import cuemap

#: Caption timestamps: '00:00:00.199', '0:01:23', '01:23.5'
_TIMESTAMP = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:\.(\d{1,3}))?$")

#: Search relaxations, tried in order until something matches. Reporting WHICH rung
#: produced the hits is the difference between an honest answer and a plausible one.
RELAXATIONS = ("phrase", "all-words", "any-words")


def parse_timestamp(value):
    """'00:01:23.400' -> 83.4 seconds. Unparsable input returns 0.0, never raises."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    match = _TIMESTAMP.match(str(value).strip())
    if not match:
        return 0.0
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    fraction = (match.group(4) or "0").ljust(3, "0")[:3]
    return hours * 3600 + minutes * 60 + seconds + int(fraction) / 1000.0


def format_hms(seconds):
    """83.4 -> '0:01:23' -- a human timestamp for citing a moment."""
    total = int(round(float(seconds or 0)))
    return f"{total // 3600}:{(total % 3600) // 60:02d}:{total % 60:02d}"


def player_link(video_id, seconds=None):
    """The in-app deep link that opens the player at the moment something was said."""
    if not video_id:
        return ""
    if seconds is None:
        return f"/video/{video_id}/"
    return f"/video/{video_id}/?t={int(float(seconds))}"


def said_query(
    text,
    relaxation="phrase",
    lang=None,
    video_id=None,
    channel_id=None,
    size=20,
    offset=0,
):
    """ES body for a transcript search at one relaxation rung."""
    if relaxation == "phrase":
        must = [{"match_phrase": {"subtitle_line": {"query": text, "slop": 2}}}]
    elif relaxation == "all-words":
        must = [{"match": {"subtitle_line": {"query": text, "operator": "and"}}}]
    else:
        must = [
            {"match": {"subtitle_line": {"query": text, "minimum_should_match": "60%"}}}
        ]

    filters = []
    if lang:
        filters.append({"term": {"subtitle_lang": lang}})
    if video_id:
        filters.append({"term": {"youtube_id": video_id}})
    if channel_id:
        filters.append({"term": {"subtitle_channel_id": channel_id}})

    return {
        "size": size,
        "from": offset,
        "_source": [
            "youtube_id",
            "title",
            "subtitle_channel",
            "subtitle_channel_id",
            "subtitle_line",
            "subtitle_start",
            "subtitle_end",
            "subtitle_lang",
            "subtitle_source",
            "subtitle_index",
            "cue_starts",
            "cue_offsets",
        ],
        # _score first: the best moment, not the earliest. subtitle_index is the tie
        # break so the output is deterministic (start is TEXT, so it cannot sort).
        "sort": [{"_score": "desc"}, {"subtitle_index": "asc"}],
        "query": {"bool": {"must": must, "filter": filters}},
    }


def shape_said_hit(source, score=0.0, query=None):
    """One ES fragment -> the shape an agent/caller can cite.

    When the fragment carries a cue map and the searched phrase can be located inside it,
    the start becomes the *cue* that contains the phrase rather than the start of the
    five-cue chunk -- which is often 20-40 seconds earlier. ``precision`` says which one
    you got, because a citation that claims more accuracy than it has is worse than one
    that admits the chunk.
    """
    video_id = source.get("youtube_id") or ""
    start = parse_timestamp(source.get("subtitle_start"))
    end = parse_timestamp(source.get("subtitle_end"))
    precision = "chunk"
    exact = cuemap.cue_for_match(source, query) if query else None
    excerpt = None
    if exact:
        start = exact["cue_start_ms"] / 1000
        precision = "cue"
        # One cue, not the whole five-cue chunk: what the agent needs to quote, without
        # ~900 characters of surrounding speech to filter out itself.
        excerpt = cuemap.cue_text_at(
            source.get("subtitle_line") or "",
            source.get("cue_offsets") or [],
            exact["cue_index"],
        )
    return {
        "youtube_id": video_id,
        "title": source.get("title"),
        "channel": source.get("subtitle_channel"),
        "channel_id": source.get("subtitle_channel_id"),
        "start_seconds": round(start, 2),
        "start": format_hms(start),
        "end_seconds": round(end, 2),
        "lang": source.get("subtitle_lang"),
        "source": source.get("subtitle_source"),
        "text": (source.get("subtitle_line") or "").strip(),
        "score": round(float(score or 0), 4),
        "precision": precision,
        "excerpt": excerpt,
        "link": player_link(video_id, start),
    }


def collapse_fragments(hits, window=60.0):
    """Keep one hit per video per time window.

    A 5-cue chunk repeats the same sentences across neighbouring fragments; without
    this, one good moment fills the whole result list. Input must be best-first.
    """
    kept = []
    seen = {}
    for hit in hits:
        video_id = hit.get("youtube_id") or ""
        start = float(hit.get("start_seconds") or 0)
        starts = seen.setdefault(video_id, [])
        if any(abs(start - other) < window for other in starts):
            continue
        starts.append(start)
        kept.append(hit)
    return kept


def transcript_query(video_id, start=None, end=None, size=500):
    """ES body for one video's captions, in order.

    ``subtitle_index`` is the only trustworthy ordering field: ``subtitle_start`` is
    TEXT, so sorting on it would sort strings.
    """
    filters = [{"term": {"youtube_id": video_id}}]
    return {
        "size": size,
        "_source": [
            "subtitle_line",
            "subtitle_start",
            "subtitle_end",
            "subtitle_index",
            "subtitle_lang",
            "subtitle_source",
            "title",
            "subtitle_channel",
        ],
        "sort": [{"subtitle_index": "asc"}],
        "query": {"bool": {"filter": filters}},
    }


def assemble_transcript(fragments, start=None, end=None, max_chars=40000):
    """Ordered caption text with per-fragment stamps, windowed and bounded.

    Returns ``{"text", "segments", "truncated"}`` where each segment carries the second
    it begins, so a summary can still cite. Bounded because a three-hour stream is
    ~40 k words and no caller wants that by accident.
    """
    ordered = sorted(
        fragments or [],
        key=lambda f: int(f.get("subtitle_index") or 0),
    )
    segments = []
    chunks = []
    total = 0
    truncated = False
    for fragment in ordered:
        begin = parse_timestamp(fragment.get("subtitle_start"))
        if start is not None and begin < float(start):
            continue
        if end is not None and begin > float(end):
            break
        line = (fragment.get("subtitle_line") or "").strip()
        if not line:
            continue
        if total + len(line) > max_chars:
            truncated = True
            break
        segments.append(
            {"at": format_hms(begin), "seconds": round(begin, 2), "text": line}
        )
        chunks.append(line)
        total += len(line) + 1
    return {
        "text": "\n".join(chunks),
        "segments": segments,
        "truncated": truncated,
        "chars": total,
    }


def _stamp_from_ms(ms: int, separator: str = ".") -> str:
    """milliseconds -> HH:MM:SS.mmm (or ,mmm for SRT)."""
    ms = max(int(ms), 0)
    hours, remainder = divmod(ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{millis:03d}"


def export_cues(fragments, fmt="vtt"):
    """Stored caption chunks -> individual cues, rendered as vtt, srt or txt.

    The archive keeps five cues per document with a cue map beside them, so an export
    that dumped ``subtitle_line`` would produce 40-second blocks instead of subtitles.
    Where the map exists this splits back into the cues the file originally had; where
    it does not, the whole fragment is emitted rather than losing the text.
    """
    entries = []
    ordered = sorted(fragments or [], key=lambda f: int(f.get("subtitle_index") or 0))

    for fragment in ordered:
        line = (fragment.get("subtitle_line") or "").strip()
        if not line:
            continue

        starts = fragment.get("cue_starts") or []
        offsets = fragment.get("cue_offsets") or []
        if starts and offsets:
            for index, start_ms in enumerate(starts):
                text = (
                    cuemap.cue_text_at(line, offsets, index).replace("\n", " ").strip()
                )
                if not text:
                    continue
                end_ms = (
                    starts[index + 1] if index + 1 < len(starts) else start_ms + 3000
                )
                entries.append((int(start_ms), int(end_ms), text))
        else:
            begin = int(round(parse_timestamp(fragment.get("subtitle_start")) * 1000))
            finish = int(round(parse_timestamp(fragment.get("subtitle_end")) * 1000))
            entries.append(
                (
                    begin,
                    finish if finish > begin else begin + 3000,
                    line.replace("\n", " ").strip(),
                )
            )

    if fmt == "txt":
        return "\n".join(
            f"[{_stamp_from_ms(begin)}] {text}" for begin, _, text in entries
        )

    if fmt == "srt":
        blocks = [
            f"{number}\n{_stamp_from_ms(begin, ',')} --> {_stamp_from_ms(end, ',')}\n{text}\n"
            for number, (begin, end, text) in enumerate(entries, start=1)
        ]
        return "\n".join(blocks)

    # WEBVTT
    blocks = [
        f"{_stamp_from_ms(begin)} --> {_stamp_from_ms(end)}\n{text}\n"
        for begin, end, text in entries
    ]
    return "WEBVTT\n\n" + "\n".join(blocks)


def comments_query(text, author=None, video_id=None, uploader_only=False, size=50):
    """ES body for a comment search. Returns candidate VIDEOS, not comments."""
    must = []
    if text:
        must.append(
            {
                "match": {
                    "comment_comments.comment_text": {"query": text, "operator": "and"}
                }
            }
        )
    if author:
        must.append({"match": {"comment_comments.comment_author": author}})
    filters = []
    if video_id:
        filters.append({"term": {"youtube_id": video_id}})
    if uploader_only:
        filters.append({"term": {"comment_comments.comment_author_is_uploader": True}})
    return {
        "size": size,
        "_source": ["youtube_id", "comment_comments"],
        "query": {"bool": {"must": must, "filter": filters}},
    }


def select_comments(
    comments,
    text=None,
    author=None,
    uploader_only=False,
    min_likes=0,
    limit=20,
):
    """Exact per-comment selection over one video's thread.

    Why in Python: ``comment_comments`` is an object, so an ES filter on author and
    text can match different comments in the same document. Selecting here is precise,
    and it lets the caller rank by likes.
    """
    terms = [t for t in (text or "").lower().split() if t]
    author_needle = (author or "").lower()
    out = []
    for comment in comments or []:
        if not isinstance(comment, dict):
            continue
        body = (comment.get("comment_text") or "").lower()
        if terms and not all(term in body for term in terms):
            continue
        if (
            author_needle
            and author_needle not in (comment.get("comment_author") or "").lower()
        ):
            continue
        if uploader_only and not comment.get("comment_author_is_uploader"):
            continue
        likes = int(comment.get("comment_likecount") or 0)
        if likes < int(min_likes or 0):
            continue
        out.append(
            {
                "author": comment.get("comment_author"),
                "author_id": comment.get("comment_author_id"),
                "is_uploader": bool(comment.get("comment_author_is_uploader")),
                "likes": likes,
                "text": (comment.get("comment_text") or "").strip(),
                "timestamp": comment.get("comment_timestamp"),
            }
        )
    out.sort(key=lambda c: c["likes"], reverse=True)
    return out[:limit]
