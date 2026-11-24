"""
Functionality:
- scan the filesystem to delete or index
"""

import logging

import os

from appsettings.src.config import AppConfig
from common.src.env_settings import EnvironmentSettings
from common.src.es_connect import IndexPaginate
from common.src.helper import ignore_filelist, rand_sleep
from download.src.queue_interact import PendingInteract
from video.src.comments import Comments
from video.src.index import YoutubeVideo, index_new_video
from video.src.meta_embed import IndexFromEmbed

logger = logging.getLogger(__name__)

#: Never act on a delete set larger than this share of the index, in percent.
#: WHY: a missing or mistyped bind-mount source does not raise on Docker/NAS setups -
#: the container gets an EMPTY /youtube - so `indexed - downloaded` becomes the entire
#: library and every video document gets deleted with refresh=true. Refusing a scan is
#: always cheaper than rebuilding 237k documents and 10M subtitle fragments.
#: Raise it deliberately (PHY6_SCAN_MAX_DELETE_PCT=100) for a genuine mass removal.
MAX_DELETE_PCT = float(os.environ.get("PHY6_SCAN_MAX_DELETE_PCT", "20"))


def check_delete_set(
    downloaded: int, indexed: int, max_pct: float = MAX_DELETE_PCT
) -> int:
    """Return the delete-set percentage, or raise when it cannot be right.

    Pure on purpose: this is the guard that stands between one UI click and a wiped
    index, so it is unit-tested without a cluster (test_filesystem_guard.py).
    """
    if indexed <= 0:
        return 0
    to_delete = indexed - downloaded
    if to_delete <= 0:
        return 0
    if downloaded <= 0:
        raise ValueError(
            f"refusing to rescan: the media directory looks empty while {indexed} "
            "videos are indexed. A missing bind mount reads as an empty folder - "
            "check the mount before rescanning. Nothing was deleted."
        )
    pct = 100.0 * to_delete / indexed
    if pct > max_pct:
        raise ValueError(
            f"refusing to rescan: it would delete {to_delete} of {indexed} indexed "
            f"videos ({pct:.1f}%), above the {max_pct:g}% safety limit. If that is "
            "genuinely intended, set PHY6_SCAN_MAX_DELETE_PCT=100. Nothing was deleted."
        )
    return int(pct)


class Scanner:
    """scan index and filesystem"""

    VIDEOS: str = EnvironmentSettings.MEDIA_DIR

    def __init__(
        self,
        task=False,
        ignore_error: bool = False,
        prefer_local: bool = False,
    ) -> None:
        self.task = task
        self.ignore_error = ignore_error
        self.prefer_local = prefer_local
        self.config = None
        self.to_delete: set[tuple[str, str]] = set()
        self.to_index: set[tuple[str, str]] = set()

    def scan(self) -> None:
        """scan the filesystem"""
        downloaded = self._get_downloaded()
        indexed = self._get_indexed()
        self.to_index = downloaded - indexed
        self.to_delete = indexed - downloaded
        check_delete_set(len(downloaded), len(indexed))
        logger.info(
            "[scanner] %s downloaded, %s indexed, %s to index, %s to delete",
            len(downloaded),
            len(indexed),
            len(self.to_index),
            len(self.to_delete),
        )

    def _get_downloaded(self) -> set[tuple[str, str]]:
        """get downloaded ids"""
        if self.task:
            self.task.send_progress(["Scan your filesystem for videos."])

        # An absent directory is a mount problem, not an empty library. Say so, rather
        # than returning an empty set that the delete guard then has to guess about.
        if not os.path.isdir(self.VIDEOS):
            raise ValueError(
                f"media directory {self.VIDEOS} does not exist - refusing to scan"
            )

        downloaded: set = set()
        channels = ignore_filelist(os.listdir(self.VIDEOS))
        for channel in channels:
            folder = os.path.join(self.VIDEOS, channel)
            files = ignore_filelist(os.listdir(folder))
            downloaded.update(
                {
                    (i.split(".")[0], f"{channel}/{i}")
                    for i in files
                    if i.endswith(".mp4")
                }
            )

        return downloaded

    def _get_indexed(self) -> set[tuple[str, str]]:
        """get all indexed ids"""
        if self.task:
            self.task.send_progress(["Get all videos indexed."])

        data = {
            "query": {"match_all": {}},
            "_source": ["youtube_id", "media_url"],
        }
        response = IndexPaginate("ta_video", data).get_results()
        return {(i["youtube_id"], i["media_url"]) for i in response}

    def apply(self) -> None:
        """apply all changes"""
        if not self.config:
            self.config = AppConfig().config

        self.delete()
        self.index()

    def delete(self) -> None:
        """delete videos from index"""
        if not self.to_delete:
            logger.info("[scanner] nothing to delete")
            return

        if self.task:
            self.task.send_progress(
                [f"Remove {len(self.to_delete)} videos from index."]
            )

        for youtube_id, _ in self.to_delete:
            YoutubeVideo(youtube_id).delete_media_file()

    def index(self) -> None:
        """index new"""
        if not self.to_index:
            logger.info("[scanner] nothing to index")
            return

        total = len(self.to_index)
        for idx, (youtube_id, media_url) in enumerate(self.to_index):
            self._notify(total, youtube_id, idx)

            file_path = os.path.join(self.VIDEOS, media_url)
            if self.prefer_local:
                # try index from embed
                success = self._index_from_embed(file_path, youtube_id)
                if success:
                    continue

            try:
                # try index from remote
                index_new_video(youtube_id)
                self._cleanup(youtube_id)
                Comments(youtube_id).build_json(upload=True)
                YoutubeVideo(youtube_id).embed_metadata()
                rand_sleep(self.config)
            except ValueError as err:
                # fallback from index from embed
                success = self._index_from_embed(file_path, youtube_id)
                if success:
                    continue

                if self.ignore_error:
                    self._notify_error(youtube_id)
                    rand_sleep(self.config)
                    continue

                raise ValueError from err

    def _index_from_embed(self, file_path: str, youtube_id: str) -> bool:
        """index from embedded metadata"""
        json_data = IndexFromEmbed(
            file_path, use_user_conf=True, config=self.config
        ).run_index()
        if json_data:
            self._cleanup(youtube_id)

        return bool(json_data)

    @staticmethod
    def _cleanup(youtube_id: str) -> None:
        """clean up from queue"""
        PendingInteract(youtube_id=youtube_id).delete_item(print_error=False)

    def _notify(self, total, youtube_id, idx):
        """send notification"""
        if not self.task:
            return

        self.task.send_progress(
            message_lines=[
                f"Index missing video {youtube_id}, {idx + 1}/{total}"
            ],
            progress=(idx + 1) / total,
        )

    def _notify_error(self, youtube_id):
        """notify error"""
        if not self.task:
            return

        message = f"[scanner] Failed to index {youtube_id}, no metadata"
        logger.info(f"[scanner] {message}")
        self.task.send_progress(
            message_lines=[message, "Continue..."],
            level="error",
        )
