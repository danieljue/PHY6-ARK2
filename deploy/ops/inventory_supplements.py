"""Inventory supplement gaps (subtitles + comments) per channel.

Read-only. Prints counts and, with --list, the affected youtube_ids.

Usage (inside ta container):
    python manage.py shell < /app/deploy/ops/inventory_supplements.py
"""

import json

from common.src.es_connect import ElasticWrap


def video_ids_for_channel(channel_id, require_downloaded=True):
    """all youtube_ids of a channel, optionally only downloaded ones"""
    query = {
        "query": {
            "bool": {
                "filter": [{"term": {"channel.channel_id": channel_id}}],
                "must": [{"exists": {"field": "media_url"}}] if require_downloaded else [],
            }
        },
        "size": 5000,
        "_source": ["youtube_id", "title", "subtitles", "date_downloaded"],
        "sort": [{"date_downloaded": "desc"}],
    }
    data, _ = ElasticWrap("ta_video_v2/_search").post(query)
    return [h["_source"] for h in data["hits"]["hits"]]


def subtitle_cue_count(youtube_id):
    """indexed subtitle cues for a video"""
    query = {"query": {"term": {"youtube_id": youtube_id}}, "size": 0}
    data, _ = ElasticWrap("ta_subtitle/_search").post(query)
    return data["hits"]["total"]["value"]


def comment_count(youtube_id):
    """indexed comment docs for a video"""
    query = {"query": {"term": {"youtube_id": youtube_id}}, "size": 0}
    data, _ = ElasticWrap("ta_comment/_search").post(query)
    return data["hits"]["total"]["value"]


def report(channel_id, show_list=False):
    """print gap report"""
    videos = video_ids_for_channel(channel_id)
    no_subs, no_comments = [], []
    for v in videos:
        yt_id = v["youtube_id"]
        if not v.get("subtitles"):
            no_subs.append(yt_id)
        if comment_count(yt_id) == 0:
            no_comments.append(yt_id)
    print(f"channel {channel_id}: downloaded={len(videos)}")
    print(f"  missing subtitle metadata: {len(no_subs)}")
    print(f"  missing comments: {len(no_comments)}")
    print(f"  in both gaps: {len(set(no_subs) & set(no_comments))}")
    if show_list:
        print("NO_SUBS=" + json.dumps(no_subs))
        print("NO_COMMENTS=" + json.dumps(no_comments))
    return no_subs, no_comments


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        raise SystemExit(
            "inventory_supplements: usage: inventory_supplements.py <channel_id> [--list] "
            "-- there is deliberately no default channel"
        )
    channel = sys.argv[1]
    report(channel, show_list="--list" in sys.argv)
