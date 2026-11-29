"""Shaping the transcription queue for the operator's page (stories C1/C3).

Pure functions: an Elasticsearch response in, a dict of counts and ages out. The view does
the two reads, this module does every piece of arithmetic, and the template prints what it
is handed -- so an age is computed once, in Python, from a stamp the index actually gave us,
and never in a template filter.

The field names are `common.src.asrqueue`'s, not re-invented here: `youtube_id`, `status`,
`requested_at`, `claimed_at`, `claimed_by` are what the API writes and what the GPU tool
reads. Two readers of one queue with two spellings of "claimed" is how a screen ends up
counting nothing while the queue is full.

The rule this module holds: a timestamp that cannot be parsed is `None` here and "unknown"
on the page, counted in its own tally -- never silently treated as "now", which would make a
stuck request look brand new.
"""

from __future__ import annotations

from datetime import datetime, timezone

#: The video index. Spelled here rather than imported from `ui.src.catalog` so this screen
#: reads one index and does not depend on the document shaper's module to render a count.
VIDEO_INDEX = "ta_video"

#: What the page asks for from a queue row. `duration` and `channel` are not displayed;
#: they are the fields the operator copies out when a row needs chasing.
QUEUE_FIELDS = (
    "youtube_id",
    "title",
    "channel",
    "channel_id",
    "duration",
    "status",
    "requested_at",
    "requested_by",
    "claimed_at",
    "claimed_by",
)

#: A claim older than this is a worker that stopped, not a job that is slow. Thirty minutes
#: is the number the operator's own check uses (story C1/C3, the 23:00 check).
STALE_CLAIM_SECONDS = 30 * 60

#: The newest queue rows the page shows, and how many claims it inspects when looking for a
#: wedged worker. Ten claims sorted oldest-first is enough: if any claim is stale, the oldest
#: one is the one that proves it.
RECENT_ROWS = 20
CLAIM_SCAN = 10

#: Bucket name Elasticsearch is told to use for a row with no `status` at all. It is a real
#: answer ("this row is malformed"), and it is shown rather than dropped.
NO_STATUS = "(no status)"

#: What each status means, in the order the page shows them. `requested` and `claimed` are
#: the live ones; `done` and `no-speech` are both finished, and the difference is whether
#: anything was written; `error` is a result to look at, not a verdict (the API retries it).
STATUS_NOTES = {
    "requested": "waiting for a worker to pick it up",
    "claimed": "a worker has it in hand",
    "done": "finished, and the words were written",
    "no-speech": "finished, and there was no speech to write",
    "error": "the worker stopped with an error; asking again retries it",
}


# --- the two searches -------------------------------------------------------------


def queue_body(limit: int = RECENT_ROWS, claim_scan: int = CLAIM_SCAN) -> dict:
    """One search over the queue: status counts, the two oldest stamps, the newest rows.

    A search rather than four round trips: the page is read while something is wrong, so it
    should be one request whose failure is one failure. `missing` on both the terms agg and
    the sort keeps a row with no status or no timestamp visible instead of vanishing from a
    count that then reads as complete.
    """
    return {
        "size": limit,
        "track_total_hits": True,
        "sort": [{"requested_at": {"order": "desc", "missing": "_last"}}],
        "_source": list(QUEUE_FIELDS),
        "query": {"match_all": {}},
        "aggs": {
            "by_status": {
                "terms": {"field": "status", "size": 25, "missing": NO_STATUS}
            },
            "oldest_waiting": {
                "filter": {"term": {"status": "requested"}},
                "aggs": {
                    "oldest": {"min": {"field": "requested_at"}},
                    "row": {
                        "top_hits": {
                            "size": 1,
                            "sort": [{"requested_at": {"order": "asc"}}],
                            "_source": ["youtube_id", "title", "requested_at"],
                        }
                    },
                },
            },
            "oldest_claimed": {
                "filter": {"term": {"status": "claimed"}},
                "aggs": {
                    "oldest": {"min": {"field": "claimed_at"}},
                    "rows": {
                        "top_hits": {
                            "size": claim_scan,
                            "sort": [{"claimed_at": {"order": "asc"}}],
                            "_source": [
                                "youtube_id",
                                "title",
                                "claimed_at",
                                "claimed_by",
                            ],
                        }
                    },
                },
            },
        },
    }


def work_body() -> dict:
    """How many videos have no transcript at all, asked for or not.

    `must_not exists subtitles.name` is the same test `ui.src.catalog` uses for a channel's
    "still has no words" list and the same one the API's coverage count uses, so the three
    screens mean one thing by it. `size: 0` because only the total is read.
    """
    return {
        "size": 0,
        "track_total_hits": True,
        "query": {"bool": {"must_not": [{"exists": {"field": "subtitles.name"}}]}},
    }


# --- time -------------------------------------------------------------------------


def parse_stamp(raw):
    """A timestamp from the index as an aware UTC datetime, or None if it is not one.

    Three shapes reach here: an ISO string with an offset, the same with a `Z`, and the
    epoch milliseconds an Elasticsearch `min` agg returns. A naive string is read as UTC
    because that is what the index stores; reading it as local time would shift every age
    by the server's offset, which is exactly the kind of error nobody notices.
    """
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return _from_epoch(raw)

    text = str(raw).strip()
    if not text:
        return None

    stamp = _from_text(text)
    if stamp is None:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _from_epoch(raw):
    """Elasticsearch `min`/`max` aggs on a date field answer epoch milliseconds."""
    try:
        return datetime.fromtimestamp(float(raw) / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _from_text(text):
    """ISO first -- it handles offsets and microseconds -- then the two shapes it misses."""
    shaped = f"{text[:-1]}+00:00" if text[-1] in ("Z", "z") else text
    try:
        return datetime.fromisoformat(shaped)
    except ValueError:
        pass
    for shape in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(shaped, shape)
        except ValueError:
            continue
    return None


def _aware(now):
    """The caller's clock, guaranteed aware and in UTC."""
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def age_seconds(stamp, now) -> float | None:
    """Seconds between a stamp and now, or None when either is unknown."""
    if stamp is None:
        return None
    return (now - stamp).total_seconds()


def age_hours(seconds) -> float | None:
    """The age in hours, rounded to a tenth. None stays None: unknown is not zero."""
    if seconds is None:
        return None
    return round(seconds / 3600, 1)


def age_text(seconds) -> str:
    """An age as a short string: `12s`, `45m`, `2h 13m`, `3d 4h`, or `unknown`.

    Deliberately not a clock: a queue row is read for "how long has this been stuck", and
    seconds past the hour carry no weight there.
    """
    if seconds is None:
        return "unknown"
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m"
    return f"{secs}s"


def stamp_text(stamp) -> str:
    """A stamp as the page shows it, in UTC, or `unknown`."""
    if stamp is None:
        return "unknown"
    return stamp.strftime("%Y-%m-%d %H:%M UTC")


def _aged(raw, now) -> dict:
    """One timestamp and everything the page needs to say about it."""
    stamp = parse_stamp(raw)
    seconds = age_seconds(stamp, now)
    return {
        "present": raw not in (None, ""),
        "stamp": stamp,
        "when": stamp_text(stamp),
        "age_seconds": seconds,
        "age_hours": age_hours(seconds),
        "age": age_text(seconds),
        "known": stamp is not None,
    }


# --- shaping ----------------------------------------------------------------------


def _hits(block) -> list:
    """The hits under a `top_hits` aggregation, or nothing."""
    return ((block or {}).get("hits") or {}).get("hits") or []


def _video_id(hit) -> str | None:
    source = (hit or {}).get("_source") or {}
    return source.get("youtube_id") or (hit or {}).get("_id")


def _status_rows(aggs: dict) -> tuple[list, dict]:
    """Counts per status, known first in a fixed order, then anything else by name.

    An unknown status is not hidden and not folded into "other": the row is printed with the
    name the index gave it, so a typo or a new state written by a newer GPU tool is visible
    to the person reading the queue rather than missing from it.
    """
    found: dict[str, int] = {}
    for bucket in ((aggs.get("by_status") or {}).get("buckets")) or []:
        key = bucket.get("key")
        found[NO_STATUS if key is None else str(key)] = int(
            bucket.get("doc_count") or 0
        )

    rows = [
        {"key": key, "count": found.get(key, 0), "note": note, "known": True}
        for key, note in STATUS_NOTES.items()
    ]
    for key in sorted(found):
        if key not in STATUS_NOTES:
            rows.append({"key": key, "count": found[key], "note": "", "known": False})

    counts = {key: found.get(key, 0) for key in STATUS_NOTES}
    return rows, counts


def _oldest(block, field: str, now, hits_key: str) -> dict:
    """The oldest stamp in a filtered block, aged in Python, with the row behind it."""
    agg = (block or {}).get("oldest") or {}
    raw = agg.get("value_as_string")
    if raw in (None, ""):
        raw = agg.get("value")
    hits = _hits((block or {}).get(hits_key))
    if raw in (None, "") and hits:
        # The min agg is missing but a row came back: read that row's stamp rather than
        # claiming there is nothing there.
        raw = (hits[0].get("_source") or {}).get(field)

    aged = _aged(raw, now)
    aged["video_id"] = _video_id(hits[0]) if hits else None
    aged["claimed_by"] = (
        ((hits[0].get("_source") or {}).get("claimed_by")) if hits else None
    )
    return aged


def shape_rows(hits: list, now) -> tuple[list, int]:
    """The newest queue rows, newest first as the search returned them.

    Returns the rows and the number whose `requested_at` was present but unreadable. Those
    are not dropped and not given an age: they say "unknown", and the page says how many.
    """
    rows = []
    unparsed = 0
    for hit in hits:
        source = hit.get("_source") or {}
        raw = source.get("requested_at")
        aged = _aged(raw, now)
        if aged["present"] and not aged["known"]:
            unparsed += 1
        video_id = _video_id(hit)
        rows.append(
            {
                "video_id": video_id,
                "has_id": bool(video_id),
                "title": source.get("title") or "",
                "status": source.get("status") or NO_STATUS,
                "when": aged["when"],
                "ago": aged["age"] if aged["known"] else "unknown",
                "age_seconds": aged["age_seconds"],
            }
        )
    return rows, unparsed


def stale_claims(claim_hits: list, now) -> tuple[list, int]:
    """Claims older than the wedge threshold, and claims whose stamp cannot be read.

    The hits arrive oldest first, so the first list is in the order an operator wants it:
    the longest-held claim (the most likely wedged worker) at the top.
    """
    stale = []
    unread = 0
    for hit in claim_hits:
        source = hit.get("_source") or {}
        aged = _aged(source.get("claimed_at"), now)
        if not aged["known"]:
            # A claimed row with no readable stamp is its own fact: it cannot be called
            # stale, and it cannot be called fine either.
            unread += 1
            continue
        if aged["age_seconds"] > STALE_CLAIM_SECONDS:
            stale.append(
                {
                    "video_id": _video_id(hit),
                    "when": aged["when"],
                    "age": aged["age"],
                    "age_seconds": aged["age_seconds"],
                    "age_hours": aged["age_hours"],
                    "claimed_by": source.get("claimed_by"),
                }
            )
    return stale, unread


def shape_queue(data, now=None) -> dict:
    """Everything the page shows about the queue itself, from one search response."""
    now = _aware(now)
    data = data or {}
    aggs = data.get("aggregations") or {}
    hits_block = data.get("hits") or {}

    total = hits_block.get("total")
    if isinstance(total, dict):
        total = total.get("value")
    total = int(total) if isinstance(total, int) else None

    by_status, counts = _status_rows(aggs)

    waiting = _oldest(aggs.get("oldest_waiting"), "requested_at", now, "row")
    claim_block = aggs.get("oldest_claimed")
    claim = _oldest(claim_block, "claimed_at", now, "rows")

    stale, claims_unread = stale_claims(_hits((claim_block or {}).get("rows")), now)
    rows, unparsed = shape_rows(hits_block.get("hits") or [], now)

    return {
        "total": total,
        "empty": total == 0,
        "by_status": by_status,
        "counts": counts,
        "oldest_requested": waiting,
        "oldest_claim": claim,
        "stale_claims": stale,
        "claims_unread": claims_unread,
        "rows": rows,
        "rows_unparsed": unparsed,
    }


def shape_work(data) -> dict:
    """How many videos have no transcript, from the `ta_video` count search.

    A response with no readable total is `unknown`, not zero: a body this page cannot count
    is not evidence that the archive is complete.
    """
    total = ((data or {}).get("hits") or {}).get("total")
    if isinstance(total, dict):
        total = total.get("value")
    if not isinstance(total, int) or isinstance(total, bool):
        return {"count": None}
    return {"count": total}
