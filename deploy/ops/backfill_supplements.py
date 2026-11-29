"""Backfill subtitles and comments for already-downloaded videos.

Reads the existing video doc, refreshes only YouTube metadata, adds the
missing supplement, and writes the doc back unchanged otherwise. Never
deletes media, docs, or index data.

Run inside the ta container:
    python manage.py shell -c "exec(open('/tmp/backfill.py').read()); run(mode='subs', channel_id='UC...')"
    python manage.py shell -c "exec(open('/tmp/backfill.py').read()); run(mode='comments', channel_id='UC...')"

channel_id is required (or pass ids=[...]): there is deliberately no default channel.
"""

import logging

import json
import os
import time
import traceback

from common.src.es_connect import ElasticWrap
from video.src.comments import Comments
from video.src.index import YoutubeVideo

logger = logging.getLogger(__name__)

LOG_PATH = "/tmp/backfill_supplements.log"
STATE_PATH = "/tmp/backfill_supplements_state.json"


def log(msg):
    """append to log file and stdout"""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    logger.info(line)
    with open(LOG_PATH, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def load_state():
    """resume state"""
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as handle:
            return json.load(handle)
    return {"done_subs": [], "done_comments": [], "failed": {}}


def save_state(state):
    """persist resume state"""
    with open(STATE_PATH, "w", encoding="utf-8") as handle:
        json.dump(state, handle)


def count_docs(index, youtube_id):
    """number of docs referencing a video id"""
    query = {"query": {"term": {"youtube_id": youtube_id}}, "size": 0}
    data, _ = ElasticWrap(f"{index}/_search").post(query)
    return data["hits"]["total"]["value"]


def gap_ids(channel_id, kind):
    """youtube_ids of downloaded channel videos still missing a supplement"""
    query = {
        "query": {
            "bool": {
                "filter": [
                    {"term": {"channel.channel_id": channel_id}},
                    {"exists": {"field": "media_url"}},
                ]
            }
        },
        "size": 5000,
        "_source": ["youtube_id", "subtitles"],
    }
    data, _ = ElasticWrap("ta_video_v2/_search").post(query)
    videos = [hit["_source"] for hit in data["hits"]["hits"]]
    if kind == "subs":
        return [v["youtube_id"] for v in videos if not v.get("subtitles")]
    return [v["youtube_id"] for v in videos if count_docs("ta_comment", v["youtube_id"]) == 0]


def add_subtitles(youtube_id):
    """download and index subtitles for one existing video"""
    video = YoutubeVideo(youtube_id)
    video.get_from_es()
    if not video.json_data:
        return "no-es-doc"
    if video.json_data.get("subtitles"):
        return "already-has-subs"
    video.get_from_youtube()
    if not video.youtube_meta:
        return f"no-yt-meta ({video.error})"
    video.check_subtitles()
    subs = video.json_data.get("subtitles") or []
    if not subs:
        return "no-captions-available"
    video.upload_to_es()
    return f"ok ({len(subs)} tracks)"


def add_comments(youtube_id):
    """download and index comments for one existing video"""
    handler = Comments(youtube_id)
    handler.check_config()
    if not handler.is_activated:
        return "comments-disabled-in-config"
    handler.build_json(upload=True)
    total = len((handler.json_data or {}).get("comment_comments") or [])
    if total == 0:
        return "no-comments-returned"
    return f"ok ({total} comments)"


def run(mode="subs", channel_id=None, limit=0, sleep=5, ids=None):
    """backfill loop

    channel_id has no default on purpose: this script used to default to one specific
    channel, which both published which channel we were working on and made a bare run
    quietly operate on real archive data. Pass a channel id, or pass ids= explicitly.
    """
    if not channel_id and not ids:
        raise SystemExit(
            "backfill_supplements: give a channel id (or ids=); there is deliberately no "
            "default channel"
        )
    state = load_state()
    do_subs = mode in ("subs", "both")
    do_comments = mode in ("comments", "both")
    work = []
    if ids:
        work = list(ids)
    else:
        if do_subs:
            work += gap_ids(channel_id, "subs")
        if do_comments:
            done_key = "done_comments"
            work += [i for i in gap_ids(channel_id, "comments") if i not in state[done_key]]

    seen, unique = set(), []
    for yt_id in work:
        if yt_id not in seen:
            seen.add(yt_id)
            unique.append(yt_id)
    work = unique[:limit] if limit else unique

    log(f"START mode={mode} channel={channel_id} items={len(work)}")
    for idx, yt_id in enumerate(work, 1):
        try:
            if do_subs:
                result = add_subtitles(yt_id)
                log(f"  subs {idx}/{len(work)} {yt_id}: {result}")
                if result.startswith("ok"):
                    state["done_subs"].append(yt_id)
            if do_comments:
                result = add_comments(yt_id)
                log(f"  comments {idx}/{len(work)} {yt_id}: {result}")
                if result.startswith("ok"):
                    state["done_comments"].append(yt_id)
            save_state(state)
        except Exception as exc:  # pylint: disable=broad-except
            state["failed"][yt_id] = str(exc)
            save_state(state)
            log(f"  FAIL {yt_id}: {exc}\n{traceback.format_exc(limit=3)}")
        time.sleep(sleep)
    log(f"DONE mode={mode} processed={len(work)}")
    return {"processed": len(work), "failed": state["failed"]}
