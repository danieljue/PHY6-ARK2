"""
functionality:
- PHY6 supplement sweep
- find already downloaded videos missing subtitles or comments
- re-fetch only the missing supplement, never media or documents
"""

import logging
import random
import time

from common.src.es_connect import ElasticWrap
from common.src.ta_redis import RedisBase
from common.src.youtube_gate import YouTubeGate
from video.src.comments import Comments
from video.src.index import YoutubeVideo
from video.src.subtitle import YoutubeSubtitle

logger = logging.getLogger(__name__)

# last attempt per video id, short cooldown: a gap may just be a transient 429
COOLDOWN_KEY = "phy6:supplement_cooldown"
COOLDOWN_SECONDS = 6 * 60 * 60
# results that will not change on retry, e.g. video has no caption track at all
DEAD_KEY = "phy6:supplement_dead"
DEAD_SECONDS = 30 * 24 * 60 * 60
DEAD_RESULTS = ("no-captions-available", "no-comments-returned", "no-es-doc")

# ta_video is the alias for the current versioned video index, never hardcode _v2
VIDEO_INDEX = "ta_video"
COMMENT_INDEX = "ta_comment"
_DOWNLOADED = {"exists": {"field": "media_url"}}


def _hgetall(key: str) -> dict:
    """decode a redis hash of id -> int"""
    raw = RedisBase().conn.hgetall(key) or {}
    return {
        key_val.decode() if isinstance(key_val, bytes) else key_val: int(val)
        for key_val, val in raw.items()
    }


def _mark(key: str, yt_id: str) -> None:
    """remember an attempt so unchanging gaps don't spin forever"""
    RedisBase().conn.hset(key, yt_id, int(time.time()))


def _live_ids(key: str, ttl: int) -> set:
    """ids in a marker hash whose stamp is still inside ttl, dropping the expired ones.

    _mark writes with HSET and no expiry, and nothing ever removed a field, so both hashes
    grew for the life of the archive -- a dead id was honoured for 30 days and then kept
    forever, and _skip_ids re-read all of them with HGETALL twice per sweep. The expired
    fields are deleted as they are found, which keeps the hash to roughly one window's worth
    without depending on HEXPIRE (redis 7.4+, and this stack does not pin a version).
    """
    now = int(time.time())
    live = set()
    stale = []
    for yt_id, stamp in _hgetall(key).items():
        if now - stamp <= ttl:
            live.add(yt_id)
        else:
            stale.append(yt_id)
    if stale:
        conn = RedisBase().conn
        for start in range(0, len(stale), 500):  # HDEL takes the keys as arguments
            conn.hdel(key, *stale[start : start + 500])
    return live


def _skip_ids() -> set:
    """ids we should not retry right now"""
    skip = _live_ids(COOLDOWN_KEY, COOLDOWN_SECONDS)
    skip.update(_live_ids(DEAD_KEY, DEAD_SECONDS))
    return skip


def _gap_ids(kind: str, scan: int) -> list:
    """ask es for downloaded videos missing the given supplement, newest first"""
    if kind == "subs":
        missing = {"exists": {"field": "subtitles.name"}}
    elif kind == "comments":
        # comment_count is only written when comments got indexed
        missing = {"range": {"comment_count": {"gt": 0}}}
    else:
        raise ValueError(f"unknown gap kind: {kind}")

    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(
        {
            "query": {"bool": {"must": [_DOWNLOADED], "must_not": [missing]}},
            "size": scan,
            "_source": ["youtube_id"],
            "sort": [{"date_downloaded": {"order": "desc"}}],
        }
    )
    if status != 200:
        raise RuntimeError(f"{VIDEO_INDEX} gap query failed: {data}")
    return [
        hit["_source"]["youtube_id"]
        for hit in data.get("hits", {}).get("hits", [])
        if hit.get("_source", {}).get("youtube_id")
    ]


def _has_comments(yt_ids: list) -> set:
    """ids that already have a non-empty comment doc"""
    if not yt_ids:
        return set()
    data, status = ElasticWrap(f"{COMMENT_INDEX}/_mget").post({"ids": yt_ids})
    if status != 200:
        raise RuntimeError(f"{COMMENT_INDEX} mget failed: {data}")
    found = set()
    for doc in data.get("docs", []):
        src = doc.get("_source") or {}
        if doc.get("found") and src.get("comment_comments"):
            found.add(doc.get("_id"))
    return found


def _rest(pause: int) -> None:
    """Wait between videos, with the interval scattered either side.

    A fixed five seconds for an hour is not a person reading a page, and the timedtext
    endpoint answered 49 rate limits in one such hour. Real intervals vary; this varies.
    """
    time.sleep(random.uniform(pause, pause * 3))


def find_gaps(kind: str, limit: int = 100) -> list:
    """youtube_ids missing the requested supplement, newest first"""
    scan = min(max(limit * 20, 200), 2000)
    candidates = _gap_ids(kind, scan)
    skip = _skip_ids()
    candidates = [yt_id for yt_id in candidates if yt_id not in skip]

    if kind == "comments":
        # the video doc can lag behind the comment index, don't waste an extract
        commented = _has_comments(candidates)
        candidates = [yt_id for yt_id in candidates if yt_id not in commented]

    return candidates[:limit]


def fix_subtitles(yt_id: str) -> str:
    """download and index subtitles for one existing video

    "Nothing came down" and "there is nothing to come down" are opposites, and the sweep
    used to record both as no-captions-available -- which is a dead result, so a video
    throttled by a 429 was written off for a month. The difference is knowable before any
    fetch: the metadata says which tracks exist. A listed track that fails to arrive is a
    transient fetch failure and gets a short cooldown, not a verdict.
    """
    video = YoutubeVideo(yt_id)
    video.get_from_es()
    if not video.json_data:
        return "no-es-doc"
    if video.json_data.get("subtitles"):
        return "already-has-subs"
    video.get_from_youtube()
    if not video.youtube_meta:
        return f"no-yt-meta ({video.error})"

    wanted = YoutubeSubtitle(video).get_subtitles() or []

    video.check_subtitles()
    subs = video.json_data.get("subtitles") or []
    if subs:
        write_status = video.upload_to_es()
        if write_status not in (200, 201):
            return f"es-write-failed ({write_status})"
        return f"ok ({len(subs)} tracks)"
    if wanted:
        return f"captions-listed-but-fetch-failed ({len(wanted)})"
    return "no-captions-available"


def fix_comments(yt_id: str) -> str:
    """download and index comments for one existing video"""
    handler = Comments(yt_id)
    handler.check_config()
    if not handler.is_activated:
        return "comments-disabled-in-config"
    handler.build_json(upload=True)
    total = len((handler.json_data or {}).get("comment_comments") or [])
    if total == 0:
        return "no-comments-returned"
    return f"ok ({total} comments)"


def sweep(
    limit: int = 4,
    pause: int = 15,
    kinds: tuple = ("subs", "comments"),
    task_id: str | None = None,
):
    """one bounded, spaced sweep run; returns a summary dict

    task_id turns the STOP flag on: without it nothing can cancel the sweep and
    a press of the stop button does nothing until every gap is exhausted. The
    check runs at the natural boundary -- before each kind and before each
    video -- so a stop lands within one video's work, not one run's worth.
    """
    from task.src.task_manager import (  # pylint: disable=import-outside-toplevel
        TaskManager,
    )

    manager = TaskManager() if task_id else None

    def _stopped() -> bool:
        """poll the STOP command; no task_id means this run cannot be stopped"""
        return bool(manager and manager.is_stopped(task_id))

    summary: dict = {"limit": limit, "results": [], "stopped": False}
    for kind in kinds:
        if _stopped():
            summary["stopped"] = True
            break
        try:
            gaps = find_gaps(kind, limit=limit)
        except Exception as exc:  # pylint: disable=broad-except
            logger.error(f"[supplement_sweep] {kind} gap query error: {exc}")
            summary["results"].append(
                {"kind": kind, "yt_id": None, "result": f"error ({exc})"}
            )
            continue
        for yt_id in gaps:
            if _stopped():
                summary["stopped"] = True
                break
            result = "skipped (youtube busy)"
            try:
                with YouTubeGate() as gate:
                    if not gate.acquired:
                        # The download run is mid-fetch. Doing nothing here is the right
                        # answer: the id stays in the gap and the next sweep takes it.
                        result = "skipped (youtube busy)"
                    elif kind == "subs":
                        result = fix_subtitles(yt_id)
                    else:
                        result = fix_comments(yt_id)
            except Exception as exc:  # pylint: disable=broad-except
                result = f"error ({exc})"
            logger.info(f"[supplement_sweep] {kind} {yt_id}: {result}")
            summary["results"].append({"kind": kind, "yt_id": yt_id, "result": result})
            if result in DEAD_RESULTS:
                _mark(DEAD_KEY, yt_id)
            elif result == "skipped (youtube busy)":
                # Not an outcome. Marking it would start a cooldown that hides the gap.
                _rest(pause)
                continue
            else:
                _mark(COOLDOWN_KEY, yt_id)
            _rest(pause)
    return summary
