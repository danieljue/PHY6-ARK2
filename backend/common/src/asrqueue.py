"""A queue of "transcribe this" requests, written by the UI and drained by the GPUs.

The browser cannot run whisper, and the workstation that can is not reachable from the
app, so the request goes into Elasticsearch and the transcription tool polls it. The
index is the handoff: the UI writes a row, the tool claims it, and both sides can see
what happened without either one holding a connection to the other.

Nothing here touches a video. A request is a note that says "this one has no caption
track and somebody wants one".
"""

from datetime import datetime, timezone

from common.src.es_connect import ElasticWrap

INDEX = "ta_asr_queue"

# youtube_id and status are terms in every query, so they are keywords. Everything else
# is informational and can stay dynamic.
MAPPINGS = {
    "mappings": {
        "properties": {
            "youtube_id": {"type": "keyword"},
            "status": {"type": "keyword"},
            "channel_id": {"type": "keyword"},
            "requested_at": {"type": "date"},
            "claimed_at": {"type": "date"},
            "finished_at": {"type": "date"},
        }
    }
}


def ensure_index() -> bool:
    """Create the index once. Returns True when it had to be created."""
    _, status = ElasticWrap(INDEX).get()
    if status == 200:
        return False
    ElasticWrap(INDEX).put(data=MAPPINGS)
    return True


def request_transcription(video: dict, requested_by: str = "ui") -> dict:
    """Record a request for one video. Idempotent: asking twice is not two jobs.

    A finished request is left alone. Re-requesting something the GPU already failed on
    puts it back to ``requested`` so it is retried -- an error is a result to look at,
    not a permanent verdict on the video.
    """
    ensure_index()

    video_id = video.get("youtube_id")
    if not video_id:
        raise ValueError("video has no youtube_id")

    path = f"{INDEX}/_doc/{video_id}"
    existing, status = ElasticWrap(path).get()
    if status == 200:
        current = (existing or {}).get("_source") or {}
        if current.get("status") in ("requested", "claimed", "done"):
            return {
                "video_id": video_id,
                "status": current.get("status"),
                "created": False,
            }

    player = video.get("player") or {}
    channel = video.get("channel") or {}
    document = {
        "youtube_id": video_id,
        "title": video.get("title"),
        "channel": channel.get("channel_name"),
        "channel_id": channel.get("channel_id"),
        "duration": player.get("duration"),
        "status": "requested",
        "requested_at": datetime.now(timezone.utc).isoformat(),
        "requested_by": requested_by,
    }
    # refresh=true: the UI reads the queue straight back to show "queued", and an
    # Elasticsearch write is not visible to a search until the next refresh -- without
    # this the page says nothing was queued a millisecond after it was.
    _, put_status = ElasticWrap(path).put(data=document, refresh=True)
    if put_status not in (200, 201):
        raise RuntimeError(f"could not write the request (status {put_status})")
    return {"video_id": video_id, "status": "requested", "created": True}


def video_state(video_id: str) -> dict:
    """Where one video stands: has captions now, queued, claimed, or never asked for.

    The button needs this to stop saying "queued" forever. A request is only worth
    anything to the reader once the words are there, and the archive can answer that
    itself: the caption track appearing in ta_video is the truth, and the queue row is
    the explanation for why it has not appeared yet.
    """
    data, status = ElasticWrap(f"ta_video/_doc/{video_id}").get()
    if status != 200:
        return {"video_id": video_id, "state": "unknown"}

    video = (data or {}).get("_source") or {}
    tracks = video.get("subtitles") or []
    if tracks:
        return {
            "video_id": video_id,
            "state": "done",
            "tracks": [
                {"lang": t.get("lang"), "source": t.get("source")} for t in tracks
            ],
        }

    row, row_status = ElasticWrap(f"{INDEX}/_doc/{video_id}").get()
    if row_status != 200:
        return {"video_id": video_id, "state": "none"}

    source = (row or {}).get("_source") or {}
    row_state = source.get("status") or "requested"

    # "done" on the row only means the GPU finished with it. On a clip with no speech
    # there is nothing to write, so the video stays captionless and the reader would be
    # told the words exist when they never will. Measured on two such rows: 34s and 15s
    # of engine noise, finished, transcribed to nothing.
    state = "no-speech" if row_state == "done" else row_state

    return {
        "video_id": video_id,
        "state": state,
        "requested": source.get("requested_at"),
        "claimed_by": source.get("claimed_by"),
        "finished_at": source.get("finished_at"),
    }


def pending(limit: int = 50) -> dict:
    """What is waiting. ``claimed`` rows are counted but not returned as work."""
    body = {
        "size": limit,
        "query": {"term": {"status": "requested"}},
        "sort": [{"requested_at": {"order": "asc"}}],
        "_source": [
            "youtube_id",
            "title",
            "channel",
            "channel_id",
            "duration",
            "requested_at",
        ],
    }
    data, status = ElasticWrap(f"{INDEX}/_search").get(data=body)
    if status == 404:
        return {"count": 0, "requests": []}
    if status != 200:
        raise RuntimeError(f"queue read failed with status {status}")

    hits = ((data.get("hits") or {}).get("hits")) or []
    total = ((data.get("hits") or {}).get("total") or {}).get("value") or 0
    return {
        "count": total,
        "requests": [hit.get("_source") or {} for hit in hits],
    }
