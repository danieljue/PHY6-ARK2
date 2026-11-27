"""
Functionality:
- processing search results for frontend
- this is duplicated code from home.src.frontend.searching.SearchHandler
"""

import urllib.parse
from pathlib import Path

from common.src.helper import date_parser, get_duration_str
from common.src.ta_redis import RedisArchivist
from download.src.thumbnails import ThumbManager


class SearchProcess:
    """process search results"""

    def __init__(self, response, match_video_user_progress: None | int = None):
        self.response = response
        self.processed = False
        self.position_index = self.get_user_progress(match_video_user_progress)

    def process(self):
        """detect type and process"""
        if "_source" in self.response.keys():
            # single
            self.processed = self._process_result(self.response)

        elif "hits" in self.response.keys():
            # multiple
            self.processed = []
            all_sources = self.response["hits"]["hits"]
            for result in all_sources:
                self.processed.append(self._process_result(result))

        return self.processed

    def get_user_progress(self, match_video_user_progress) -> dict | None:
        """get user video watch progress"""
        if not match_video_user_progress:
            return None

        query = f"{match_video_user_progress}:progress:*"
        all_positions = RedisArchivist().list_items(query)
        if not all_positions:
            return None

        pos_index = {
            i["youtube_id"]: i["position"]
            for i in all_positions
            if not i.get("watched")
        }
        return pos_index

    def _process_result(self, result):
        """detect which type of data to process"""
        index = result["_index"]
        processed = False
        if index.startswith("ta_video"):
            processed = self._process_video(result["_source"])
        if index.startswith("ta_channel"):
            processed = self._process_channel(result["_source"])
        if index.startswith("ta_playlist"):
            processed = self._process_playlist(result["_source"])
        if index.startswith("ta_download"):
            processed = self._process_download(result["_source"])
        if index.startswith("ta_comment"):
            processed = self._process_comment(result["_source"])
        if index.startswith("ta_subtitle"):
            processed = self._process_subtitle(result)

        if isinstance(processed, dict):
            processed.update(
                {
                    "_index": index,
                    "_score": round(result.get("_score") or 0, 2),
                }
            )

        return processed

    @staticmethod
    def _process_channel(channel_dict):
        """run on single channel"""
        channel_id = channel_dict.get("channel_id")
        art_base = f"/media/thumb/channel/{channel_id}"
        date_str = date_parser(channel_dict.get("channel_last_refresh"))
        channel_dict.update(
            {
                "channel_last_refresh": date_str,
                "channel_description": channel_dict.get("channel_description"),
            }
        )

        if channel_dict.get("channel_banner_url"):
            channel_dict["channel_banner_url"] = f"{art_base}/banner.jpg"
        else:
            channel_dict["channel_banner_url"] = None

        if channel_dict.get("channel_thumb_url"):
            channel_dict["channel_thumb_url"] = f"{art_base}/thumb.jpg"
        else:
            channel_dict["channel_thumb_url"] = None

        if channel_dict.get("channel_tvart_url"):
            channel_dict["channel_tvart_url"] = f"{art_base}/tvart.jpg"
        else:
            channel_dict["channel_tvart_url"] = None

        return dict(sorted(channel_dict.items()))

    def _process_video(self, video_dict):
        """run on single video dict

        Every field is read defensively: a video document without a media file (or one
        written by an older version) is a legitimate row in this index, and it used to
        turn the whole list endpoint into a 500 the moment it appeared in a page.
        """
        video_id = video_dict.get("youtube_id")
        media_url = urllib.parse.quote(video_dict.get("media_url") or "")
        vid_last_refresh = date_parser(video_dict.get("vid_last_refresh"))
        published = date_parser(video_dict.get("published"))
        channel = self._process_channel(video_dict.get("channel") or {})

        for track in video_dict.get("subtitles") or []:
            if isinstance(track, dict):
                url = track.get("media_url") or ""
                track["media_url"] = f"/media/subtitle/{url}"
        video_dict.setdefault("subtitles", [])

        video_dict.update(
            {
                "channel": channel,
                "media_url": f"/media/stream/{media_url}",
                "vid_last_refresh": vid_last_refresh,
                "published": published,
                "vid_thumb_url": f"/media/thumb/video/{video_id}.jpg",
                "description": video_dict.get("description"),
            }
        )

        if self.position_index:
            player_position = self.position_index.get(video_id)
            total = (video_dict.get("player") or {}).get("duration")
            if player_position and total:
                progress = 100 * (player_position / total)
                video_dict["player"].update(
                    {
                        "progress": progress,
                        "position": player_position,
                    }
                )

        if "playlist" not in video_dict:
            video_dict["playlist"] = []

        return dict(sorted(video_dict.items()))

    def _process_playlist(self, playlist_dict):
        """run on single playlist dict"""
        playlist_last_refresh = date_parser(
            playlist_dict.get("playlist_last_refresh")
        )
        playlist_thumbnail = self._playlist_thumb_vid_check(playlist_dict)
        description = playlist_dict.get("playlist_description")
        playlist_dict.update(
            {
                "playlist_thumbnail": playlist_thumbnail,
                "playlist_last_refresh": playlist_last_refresh,
                "playlist_description": description,
            }
        )

        return dict(sorted(playlist_dict.items()))

    @staticmethod
    def _playlist_thumb_vid_check(playlist_dict: dict):
        """use first video in playlist if available
        this is usually higher resolution"""
        entries = playlist_dict.get("playlist_entries", [])
        first = entries[0] if entries else None
        if isinstance(first, dict) and first.get("downloaded") and first.get("youtube_id"):
            first_vid_id = first["youtube_id"]
            vid_path = ThumbManager(first_vid_id).vid_thumb_path(absolute=True)
            if Path(vid_path).exists():
                return f"/media/thumb/video/{first_vid_id}.jpg"

        return f"/media/thumb/playlist/{playlist_dict.get('playlist_id')}.jpg"

    def _process_download(self, download_dict):
        """run on single download item"""
        vid_thumb_url = None
        if download_dict.get("vid_thumb_url"):
            video_id = download_dict["youtube_id"]
            vid_thumb_path = Path(
                ThumbManager(item_id=video_id).vid_thumb_path(absolute=True)
            )
            if vid_thumb_path.exists():
                vid_thumb_url = f"/media/thumb/video/{video_id}.jpg"

        download_dict.update(
            {
                "vid_thumb_url": vid_thumb_url,
                # a queue row for a video YouTube reported without a publish date is
                # normal; indexing it used to raise KeyError and take the page down
                "published": date_parser(download_dict.get("published")),
            }
        )
        return dict(sorted(download_dict.items()))

    def _process_comment(self, comment_dict):
        """run on all comments, create reply thread"""
        comment_tree = []
        lookup = {}
        for comment in comment_dict["comment_comments"]:
            comment = comment.copy()
            comment["comment_replies"] = []
            lookup[comment["comment_id"]] = comment

        for comment in lookup.values():
            parent = comment.get("comment_parent")
            if parent == "root":
                comment_tree.append(comment)
            else:
                parent_node = lookup.get(parent)
                if parent_node:
                    parent_node["comment_replies"].append(comment)

        return comment_tree

    def _process_subtitle(self, result):
        """take complete result dict to extract highlight"""
        subtitle_dict = result.get("_source") or {}
        highlight = result.get("highlight") or {}
        # A hit can carry a highlight block for a different field, or none at all;
        # subscripting it turned a plain search into a 500.
        lines = highlight.get("subtitle_line") or []
        if lines:
            subtitle_dict["subtitle_line"] = lines[0]

        video_id = subtitle_dict.get("youtube_id")
        subtitle_dict.update(
            {"vid_thumb_url": f"/media/thumb/video/{video_id}.jpg"}
        )

        return subtitle_dict


def process_aggs(response):
    """convert aggs duration to str"""

    if response.get("aggregations"):
        aggs = response["aggregations"]
        if "total_duration" in aggs:
            # null on an archive with no durations indexed; int(None) was a 500
            duration_sec = int(aggs["total_duration"].get("value") or 0)
            aggs["total_duration"].update(
                {"value_str": get_duration_str(duration_sec)}
            )
