"""
functionality:
- handle yt_dlp
- build options and post processor
- download video files
- move to archive
"""

import logging
import os
import shutil
from datetime import datetime
from enum import Enum

from appsettings.src.config import AppConfig
from channel.src.index import YoutubeChannel
from common.src.env_settings import EnvironmentSettings
from common.src.es_connect import ElasticWrap, IndexPaginate, update_by_query
from common.src.helper import (
    get_channel_overwrites,
    get_playlists,
    ignore_filelist,
    rand_sleep,
)
from common.src.phy6_budget import can_download
from common.src.rate_budget import RateBudget
from common.src.sidecar import write_video_sidecar
from common.src.ta_redis import RedisQueue
from common.src.urlparser import ParsedURLType
from common.src.youtube_gate import YouTubeGate
from download.src import live
from download.src.evasion import Evader, RunStopped
from download.src.priority import PriorityQueue
from download.src.queue import PendingList
from download.src.yt_dlp_base import YtWrap
from playlist.src.index import YoutubePlaylist
from video.src.comments import CommentList, Comments
from video.src.constants import VideoTypeEnum
from video.src.index import YoutubeVideo, index_new_video

logger = logging.getLogger(__name__)


class RunExit(Enum):
    """Why a download pass stopped, and whether that means it is finished.

    ``auto_start`` is the only record that a row was scheduled for an automatic pass.
    ``status=pending`` is not a substitute: a manual queue run is what consumes pending
    rows, so a row left pending by a cut-short automatic pass is not what the next
    automatic pass selects on - it selects on ``auto_start``. Clearing the latch on an
    early exit therefore does not "reset the queue", it loses the schedule, and the next
    automatic pass finds nothing to do while every video is still waiting.

    Only DRAINED is a finished pass: the automatic queue was read to the end. Every other
    exit - disk floor, hourly allowance, operator stop, evasion giving up, the gate being
    busy, a commit that failed - is an interruption, and the latch stays so the next pass
    resumes the same work.
    """

    DRAINED = "queue drained"
    DISK_FLOOR = "disk floor reached"
    HOURLY_BUDGET = "hourly allowance spent"
    STOPPED = "stop requested"
    EVADE_GAVE_UP = "evasion gave up"
    GATE_BUSY = "gate busy"
    COMMIT_FAILED = "commit failed"


_STRATEGY_MANAGER = None


def _strategy():
    """lazily built, cached StrategyManager (building it per video is wasteful)"""
    global _STRATEGY_MANAGER
    if _STRATEGY_MANAGER is None:
        from download.src.strategies import StrategyManager

        _STRATEGY_MANAGER = StrategyManager()
    return _STRATEGY_MANAGER


class DownloaderBase:
    """base class for shared config"""

    CACHE_DIR = EnvironmentSettings.CACHE_DIR
    MEDIA_DIR = EnvironmentSettings.MEDIA_DIR
    CHANNEL_QUEUE = "download:channel"
    PLAYLIST_QUEUE = "download:playlist:full"
    PLAYLIST_QUICK = "download:playlist:quick"
    VIDEO_QUEUE = "download:video"

    def __init__(self, task=None):
        self.task = task
        self.config = AppConfig().config
        self.channel_overwrites = get_channel_overwrites()
        self.now = int(datetime.now().timestamp())


class VideoDownloader(DownloaderBase):
    """handle the video download functionality"""

    def __init__(self, task=None):
        super().__init__(task)
        self.obs = False
        self.exit_reason = None
        self._build_obs()
        # PHY6: escalating randomized throttling between videos. The interval
        # grows while downloads fail and decays on success; a fixed
        # sleep_interval ignores that signal entirely.
        self.evader = Evader(
            "download", should_stop=self._stop_requested, on_pause=self._announce_pause
        )
        # Per-video throttle state for the live progress records. One dict for the
        # whole run: the download loop is serial, one video at a time.
        self._live_state: dict = {}

    def _stop_requested(self) -> bool:
        """Is the operator asking this run to stop?

        Called from inside the pause now, not only between videos: a stop request that has
        to wait out a forty-minute sleep is indistinguishable from a button that does
        nothing.
        """
        return bool(self.task and self.task.is_stopped())

    def _announce_pause(self, seconds: float) -> None:
        """Say the run is resting, and that stop ends the rest immediately."""
        if not self.task:
            return
        minutes = max(1, int(seconds // 60))
        self.task.send_progress(
            ["Pausing", f"Stepping away for about {minutes} min - Stop ends the pause"]
        )

    def _evade(self) -> bool:
        """sleep with escalating penalty; False means stop this run"""
        try:
            self.evader.evade()
            return True
        except RunStopped:
            logger.info("[download] stop requested - ending the run")
            if self.task:
                self.task.send_progress(["Stopping", "Stopped by the operator"])
            return False
        except ValueError as exc:
            # Sustained climb in the penalty trend: stop rather than keep
            # hammering. The rest of the queue stays queued for the next run.
            logger.info(f"[download] {exc} - pausing this run, queue is preserved")
            if self.task:
                self.task.send_progress(
                    ["Throttling", "Request penalties climbing - pausing this run"]
                )
            return False

    def run_queue(self, auto_only=False) -> tuple[int, int]:
        """setup download queue in redis loop until no more items"""
        downloaded = 0
        failed = 0
        while True:
            # PHY6: re-check the budget before every single video. A run that crosses
            # the floor stops here and leaves the queue intact - the opposite of the
            # stock behaviour, which keeps pulling until the disk or yt-dlp gives out.
            if not can_download("run_queue"):
                logger.info(
                    "[budget] stopping run before the next video; queue untouched"
                )
                self._finish(RunExit.DISK_FLOOR)
                break

            video_data = self._get_next(auto_only)
            if self.task.is_stopped():
                logger.info("[download] stop requested - ending the run")
                if self.task:
                    self.task.send_progress(["Stopping", "Stopped by the operator"])
                self._finish(RunExit.STOPPED)
                break
            if not video_data:
                # The only path that means "this pass consumed the automatic queue". If
                # videos failed during it, the latch stays so the retry has work to do:
                # clearing it here is what made `raise self.retry()` a no-op, which then
                # recorded SUCCESS while the log line said "Videos failed, retry".
                self._finish(RunExit.DRAINED, failed)
                break

            # PHY6: the hourly ceiling. Spacing keeps requests apart but does not bound
            # how many happen in a day; this does. The queue is left intact for next hour.
            if not RateBudget().take(self.config["downloads"].get("videos_per_hour")):
                if self.task:
                    self.task.send_progress(
                        ["Pacing", "Hourly allowance spent - resuming next hour"]
                    )
                self._finish(RunExit.HOURLY_BUDGET)
                break

            # A delay belongs between videos, not before the first one: a run that starts
            # by sleeping looks stalled. But a failure counts as work too - the second
            # video after a failed first one used to skip the delay entirely, which is the
            # one moment the widening interval matters most.
            if (downloaded or failed) and not self._evade():
                self._finish(RunExit.EVADE_GAVE_UP)
                break

            youtube_id = video_data["youtube_id"]
            channel_id = video_data["channel_id"]
            logger.info(f"{youtube_id}: Downloading video")
            self._notify(video_data, "Validate download format")

            success, yt_info = False, None
            with YouTubeGate() as gate:
                if not gate.acquired:
                    # Someone else is mid-request. Leave this video queued rather than
                    # opening a second stream at YouTube; the next run picks it up.
                    logger.info(f"{youtube_id}: YouTube busy, leaving it queued")
                    self._finish(RunExit.GATE_BUSY)
                    break
                success, yt_info = self._dl_single_vid(youtube_id, channel_id)
            if not success:
                failed += 1
                self.evader.recent_failure()
                continue
            self.evader.recent_success()

            self._notify(video_data, "Add video metadata to index", progress=1)
            video_type = VideoTypeEnum(video_data["vid_type"])
            try:
                vid_dict = index_new_video(
                    youtube_id, video_type=video_type, youtube_meta=yt_info
                )
            except Exception as exc:  # pylint: disable=broad-except
                # Never lose a downloaded file over an unexpected info shape:
                # fall back to the old behaviour of re-extracting metadata.
                logger.info(
                    f"[download] reusing download metadata failed for {youtube_id}: {exc}"
                )
                vid_dict = index_new_video(youtube_id, video_type=video_type)
            RedisQueue(self.CHANNEL_QUEUE).add(channel_id)
            RedisQueue(self.VIDEO_QUEUE).add(youtube_id)

            self._notify(video_data, "Move downloaded file to archive")
            # The commit is guarded because an exception here used to end the entire run:
            # a file was downloaded, indexed, and then move_to_archive raised, killing the
            # task mid-loop and leaving a PENDING record behind that stopped every later
            # start ("download queue already running") for hours. One video that cannot be
            # filed must not take the archive offline.
            try:
                self.move_to_archive(vid_dict)
                self._delete_from_pending(youtube_id)
            except Exception as exc:  # pylint: disable=broad-except
                logger.error(f"[download] commit failed for {youtube_id}: {exc}")
                if self._archived_yet(youtube_id):
                    # The file landed even though the commit complained. Say so and keep
                    # the video rather than downloading it again.
                    logger.warning(
                        f"[download] {youtube_id} is in the archive despite that error"
                    )
                    self._delete_from_pending(youtube_id)
                else:
                    failed += 1
                    self.evader.recent_failure()
                    if self.task:
                        self.task.send_progress(
                            ["Commit failed", f"{youtube_id}: {exc} - left queued"],
                            level="error",
                        )
                    # Stop this run instead of retrying the same video in a hot loop; it
                    # stays queued and the next run picks it up.
                    self._finish(RunExit.COMMIT_FAILED)
                    break
            # Write the .info.json sidecar immediately, so a new video has its
            # metadata next to the media from the moment it lands. A sidecar
            # failure must never fail the download itself.
            try:
                write_video_sidecar(vid_dict)
            except OSError as exc:
                logger.error(f"[download] sidecar write failed for {youtube_id}: {exc}")
            # PHY6: fetch comments in the SAME pass as the media. Stock TA only
            # pulls comments from DownloadPostProcess, which runs after the whole
            # queue drains - on a subscription-fed archive that never happens (the
            # loop is stopped or killed mid-run), so videos landed with no
            # comments. Best effort: a comment failure must never fail a download.
            if self.config["downloads"].get("comment_max"):
                try:
                    with YouTubeGate() as cgate:
                        if cgate.acquired:
                            Comments(youtube_id, config=self.config).build_json(
                                upload=True
                            )
                        else:
                            # Deferred, not lost: the comment queue picks it up later.
                            logger.info(
                                f"{youtube_id}: comments deferred, YouTube busy"
                            )
                except Exception as exc:  # pylint: disable=broad-except
                    logger.error(
                        f"[download] comment fetch failed for {youtube_id}: {exc}"
                    )
            downloaded += 1

        # post processing
        DownloadPostProcess(self.task).run()

        return downloaded, failed

    def _notify(self, video_data, message, progress=False):
        """send progress notification to task"""
        if not self.task:
            return

        typ = VideoTypeEnum(video_data["vid_type"]).value.rstrip("s").title()
        title = video_data.get("title")
        self.task.send_progress(
            [f"Processing {typ}: {title}", message], progress=progress
        )

    def _get_next(self, auto_only):
        """get next item in queue, ordered by the configured download strategy

        Upstream hard-codes (auto_start desc, timestamp asc) here. The PHY6 fork
        delegates the choice to a strategy so the operator can prefer rare
        channels, newest-first, shorts, longest, keyword matches, etc.
        """
        # NOTE: _strategy() caches the StrategyManager, not a strategy. Resolving
        # per call keeps a dl_order change in settings effective on the next video
        # instead of needing a container restart.
        # PHY6: an explicit operator bump (or a keyword rule) outranks every
        # strategy. Nothing bumped means this tier is empty and the strategy
        # below behaves exactly as it did before.
        # A bug or an ES hiccup in this tier must never stop a download run, so
        # the failure is swallowed and the strategy below answers as it always
        # did. The tier is additive: losing it costs ordering, not downloads.
        try:
            video, message = PriorityQueue().get_next(auto_only)
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning(f"[download] priority tier skipped: {exc}")
            video = False
        if video:
            return video

        video, message = _strategy().get_strategy().get_next(auto_only)
        if not video:
            if message:
                logger.info(f"[download] strategy {message}")
            return False
        return video

    def _progress_hook(self, response):
        """process the progress_hooks from yt_dlp"""
        # The live bar: a throttled heartbeat into Redis. A failed write is logged
        # once per video and never ends the download; the task message below is the
        # queue's own progress and keeps its old shape.
        try:
            live.observe(response, state=self._live_state)
        except Exception as exc:  # noqa: BLE001 - a hook must not kill a download
            live.log_hook_failure((response.get("info_dict") or {}).get("id"), exc)

        progress = False
        try:
            size = response.get("_total_bytes_str")
            if size.strip() == "N/A":
                size = response.get("_total_bytes_estimate_str", "N/A")

            percent = response["_percent_str"]
            progress = float(percent.strip("%")) / 100
            speed = response["_speed_str"]
            eta = response["_eta_str"]
            message = f"{percent} of {size} at {speed} - time left: {eta}"
        except KeyError:
            message = "processing"

        if self.task:
            title = response["info_dict"]["title"]
            self.task.send_progress([title, message], progress=progress)

    def _build_obs(self):
        """collection to build all obs passed to yt-dlp"""
        self._build_obs_basic()
        self._build_obs_user()
        self._build_obs_postprocessors()

    def _build_obs_basic(self):
        """initial obs"""
        self.obs = {
            "merge_output_format": "mp4",
            "outtmpl": (self.CACHE_DIR + "/download/%(id)s.mp4"),
            "progress_hooks": [self._progress_hook],
            "noprogress": True,
            "continuedl": True,
            "writethumbnail": False,
            "noplaylist": True,
            "color": "no_color",
        }

    def _build_obs_user(self):
        """build user customized options"""
        if self.config["downloads"]["format"]:
            self.obs["format"] = self.config["downloads"]["format"]
        if self.config["downloads"]["format_sort"]:
            format_sort = self.config["downloads"]["format_sort"]
            format_sort_list = [i.strip() for i in format_sort.split(",")]
            self.obs["format_sort"] = format_sort_list
        if self.config["downloads"]["limit_speed"]:
            self.obs["ratelimit"] = self.config["downloads"]["limit_speed"] * 1024

        throttle = self.config["downloads"]["throttledratelimit"]
        if throttle:
            self.obs["throttledratelimit"] = throttle * 1024

    def _build_obs_postprocessors(self):
        """add postprocessor to obs"""
        postprocessors = []

        if self.config["downloads"]["add_metadata"]:
            # full metadata is added in DownloadPostProcess
            postprocessors.append(
                {
                    "key": "FFmpegMetadata",
                    "add_chapters": True,
                }
            )

        self.obs["postprocessors"] = postprocessors

    def _set_overwrites(self, obs: dict, channel_id: str) -> None:
        """add overwrites to obs"""
        overwrites = self.channel_overwrites.get(channel_id)
        if overwrites and overwrites.get("download_format"):
            obs["format"] = overwrites.get("download_format")

    def _dl_single_vid(
        self, youtube_id: str, channel_id: str
    ) -> tuple[bool, dict | None]:
        """download single video, returning (ok, yt-dlp info dict)"""
        obs = self.obs.copy()
        self._set_overwrites(obs, channel_id)
        dl_cache = os.path.join(self.CACHE_DIR, "download")

        success, info = YtWrap(obs, self.config).download(youtube_id)
        if not success:
            # The bar is over for this id: mark it so the queue page stops showing a
            # heartbeat that will not come. A Redis hiccup here is not a download error.
            try:
                live.live_error(youtube_id, info if isinstance(info, str) else None)
            except Exception as exc:  # noqa: BLE001 - progress is a nicety
                logger.info(f"[live] could not mark {youtube_id} failed: {exc}")
            self._handle_error(youtube_id, info)
            return False, None

        if self.obs["writethumbnail"]:
            # webp files don't get cleaned up automatically
            all_cached = ignore_filelist(os.listdir(dl_cache))
            to_clean = [i for i in all_cached if not i.endswith(".mp4")]
            for file_name in to_clean:
                file_path = os.path.join(dl_cache, file_name)
                os.remove(file_path)

        return True, info

    @staticmethod
    def _handle_error(youtube_id, message):
        """store error message"""
        data = {"doc": {"message": message}}
        _, _ = ElasticWrap(f"ta_download/_update/{youtube_id}").post(data=data)

    def move_to_archive(self, vid_dict):
        """move downloaded video from cache to archive"""
        # make folder
        folder = os.path.join(self.MEDIA_DIR, vid_dict["channel"]["channel_id"])
        if not os.path.exists(folder):
            os.makedirs(folder)

        # move media file
        media_file = vid_dict["youtube_id"] + ".mp4"
        old_path = os.path.join(self.CACHE_DIR, "download", media_file)
        new_path = os.path.join(self.MEDIA_DIR, vid_dict["media_url"])
        shutil.move(old_path, new_path, copy_function=shutil.copyfile)

    @staticmethod
    def _delete_from_pending(youtube_id):
        """delete downloaded video from pending index if its there"""
        path = f"ta_download/_doc/{youtube_id}?refresh=true"
        data, status = ElasticWrap(path).delete()
        if status not in (200, 404):
            # It stays queued and would be downloaded twice. Loud, not silent.
            logger.error(
                f"[download] could not clear {youtube_id} from the queue: {status} {data}"
            )

    @staticmethod
    def _archived_yet(youtube_id) -> bool:
        """Is this video actually in the archive, media and all?

        Used to decide what a failed commit means: if the file is there, the error was
        noise and the video is done; if it is not, the video stays queued.
        """
        data, status = ElasticWrap(f"ta_video/_doc/{youtube_id}").get()
        if status != 200:
            return False
        return bool(((data or {}).get("_source") or {}).get("media_url"))

    def _finish(self, reason: RunExit, failed: int = 0) -> None:
        """Close a pass: clear the automatic schedule only when the pass was fulfilled.

        The schedule is the ``auto_start`` latch, and it is the only thing that says "this
        row belongs to the automatic pass" - pending is shared with manual runs. So it is
        cleared on exactly one exit: the queue was read to the end and nothing failed. An
        interruption (disk floor, hourly ceiling, stop, evasion, busy gate, failed commit)
        leaves it set, which is what lets the next pass pick up the same videos instead of
        finding an empty schedule and reporting a clean, hollow run.

        ``failed`` is deliberately part of the condition rather than the caller's problem:
        a drained pass with failures is not a finished pass, because the retry that
        follows it has to have something to select.
        """
        self.exit_reason = reason
        if reason is not RunExit.DRAINED:
            logger.info(
                f"[download] pass interrupted ({reason.value}) - "
                "automatic queue kept for the next run"
            )
            return
        if failed:
            logger.info(
                f"[download] pass drained with {failed} failed video(s) - "
                "keep them scheduled for the retry"
            )
            return
        self._reset_auto()

    def _reset_auto(self):
        """reset autostart to defaults after a finished pass"""
        data = {
            "query": {"term": {"auto_start": {"value": True}}},
            "script": {
                "source": "ctx._source.auto_start = false",
                "lang": "painless",
            },
        }
        updated, partial = update_by_query(
            "ta_download/_update_by_query", data, "[download] reset auto start"
        )
        if updated:
            logger.info(f"[download] reset auto start on {updated} videos.")
        if partial:
            logger.warning("[download] WARNING: some queue rows keep auto_start=true")


class DownloadPostProcess(DownloaderBase):
    """handle task to run after download queue finishes"""

    def run(self):
        """run all functions"""
        if self.task and self.task.is_stopped():
            # A stop ends the whole pass, not only the download loop. Everything below
            # talks to YouTube (playlist pagination, comment threads) or rewrites media
            # files in place, and the operator who pressed stop did not ask for another
            # stretch of that. Nothing is lost by stopping here: the redis queues this
            # reads outlive the task, so the next pass consumes them.
            logger.info("[download] stop requested - skipping post processing")
            return

        self.auto_delete_all()
        self.auto_delete_overwrites()
        self.refresh_playlist()
        self.match_videos()
        self.get_comments()
        self.embed_metadata()

        RedisQueue(self.VIDEO_QUEUE).clear()

    def auto_delete_all(self):
        """handle auto delete"""
        autodelete_days = self.config["downloads"]["autodelete_days"]
        if not autodelete_days:
            return

        logger.info(f"auto delete older than {autodelete_days} days")
        now_lte = str(self.now - autodelete_days * 24 * 60 * 60)
        channel_overwrite = "channel.channel_overwrites.autodelete_days"
        data = {
            "query": {
                "bool": {
                    "must": [
                        {"range": {"player.watched_date": {"lte": now_lte}}},
                        {"term": {"player.watched": True}},
                    ],
                    "must_not": [
                        {"exists": {"field": channel_overwrite}},
                    ],
                }
            },
            "sort": [{"player.watched_date": {"order": "asc"}}],
        }
        self._auto_delete_watched(data)

    def auto_delete_overwrites(self):
        """handle per channel auto delete from overwrites"""
        for channel_id, value in self.channel_overwrites.items():
            if "autodelete_days" in value:
                autodelete_days = value.get("autodelete_days")
                if autodelete_days is None:
                    continue

                logger.info(f"{channel_id}: delete older than {autodelete_days}d")
                now_lte = str(self.now - autodelete_days * 24 * 60 * 60)
                must_list = [
                    {"range": {"player.watched_date": {"lte": now_lte}}},
                    {"term": {"channel.channel_id": {"value": channel_id}}},
                    {"term": {"player.watched": True}},
                ]
                data = {
                    "query": {"bool": {"must": must_list}},
                    "sort": [{"player.watched_date": {"order": "desc"}}],
                }
                self._auto_delete_watched(data)

    @staticmethod
    def _auto_delete_watched(data) -> None:
        """delete watched videos after x days"""
        to_delete = IndexPaginate("ta_video", data).get_results()
        if not to_delete:
            return

        for video in to_delete:
            youtube_id = video["youtube_id"]
            logger.info(f"{youtube_id}: auto delete video")
            YoutubeVideo(youtube_id).delete_media_file()

        logger.info("add deleted to ignore list")

        parsed_ids: list[ParsedURLType] = []

        for video_item in to_delete:
            vid_type = getattr(VideoTypeEnum, video_item["vid_type"].upper())
            parsed_ids.append(
                {
                    "type": "video",
                    "url": video_item["youtube_id"],
                    "vid_type": vid_type,
                }
            )

        PendingList(youtube_ids=parsed_ids).parse_url_list(status="ignore")

    def refresh_playlist(self) -> None:
        """match videos with playlists"""
        self.add_playlists_to_refresh()

        queue = RedisQueue(self.PLAYLIST_QUEUE)
        while True:
            total = queue.max_score()
            playlist_id, idx = queue.get_next()
            if not playlist_id or not idx or not total:
                break

            try:
                playlist = YoutubePlaylist(playlist_id)
                playlist.update_playlist(skip_on_empty=True)
                if not playlist.json_data:
                    raise ValueError("no json data extracted for playlist")

            except ValueError as err:
                message = [
                    f"{playlist_id}: skip failed playlist import",
                    str(err),
                ]
                logger.info(message)
                if self.task:
                    self.task.send_progress(message)

                continue

            if not self.task:
                continue

            channel_name = playlist.json_data["playlist_channel"]
            playlist_title = playlist.json_data["playlist_name"]
            message = [
                f"Post Processing Playlists for: {channel_name}",
                f"{playlist_title} [{idx}/{total}]",
            ]
            progress = idx / total
            self.task.send_progress(message, progress=progress)
            rand_sleep(self.config)

    def add_playlists_to_refresh(self) -> None:
        """add playlists to refresh"""
        if self.task:
            message = ["Post Processing Playlists", "Scanning for Playlists"]
            self.task.send_progress(message)

        self._add_playlist_sub()
        self._add_channel_playlists()
        self._add_video_playlists()

    def _add_playlist_sub(self):
        """add subscribed playlists to refresh"""
        playlists = get_playlists(subscribed_only=True, source=["playlist_id"])
        to_add = [i["playlist_id"] for i in playlists]
        RedisQueue(self.PLAYLIST_QUEUE).add_list(to_add)

    def _add_channel_playlists(self):
        """add playlists from channels to refresh"""
        queue = RedisQueue(self.CHANNEL_QUEUE)
        while True:
            channel_id, _ = queue.get_next()
            if not channel_id:
                break

            channel = YoutubeChannel(channel_id)
            channel.get_from_es()
            if not channel.json_data:
                logger.warning(f"{channel_id}: skip failed channel import")
                continue

            overwrites = channel.get_overwrites()
            if overwrites.get("index_playlists"):
                channel.get_all_playlists()
                to_add = [i[0] for i in channel.all_playlists]
                RedisQueue(self.PLAYLIST_QUEUE).add_list(to_add)

    def _add_video_playlists(self):
        """add other playlists for quick sync"""
        all_playlists = RedisQueue(self.PLAYLIST_QUEUE).get_all()
        must_not = [{"terms": {"playlist_id": all_playlists}}]
        video_ids = RedisQueue(self.VIDEO_QUEUE).get_all()
        must = [{"terms": {"playlist_entries.youtube_id": video_ids}}]
        data = {
            "query": {"bool": {"must_not": must_not, "must": must}},
            "_source": ["playlist_id"],
        }
        playlists = IndexPaginate("ta_playlist", data).get_results()
        to_add = [i["playlist_id"] for i in playlists]
        RedisQueue(self.PLAYLIST_QUICK).add_list(to_add)

    def match_videos(self) -> None:
        """scan rest of indexed playlists to match videos"""
        queue = RedisQueue(self.PLAYLIST_QUICK)
        while True:
            total = queue.max_score()
            playlist_id, idx = queue.get_next()
            if not playlist_id or not idx or not total:
                break

            playlist = YoutubePlaylist(playlist_id)
            playlist.get_from_es()
            if not playlist.json_data:
                logger.warning(f"{playlist_id}: skip failed playlist import")
                continue

            playlist.add_vids_to_playlist()
            playlist.remove_vids_from_playlist()
            playlist.match_local()

            if not self.task:
                continue

            message = [
                "Post Processing Playlists.",
                f"Validate Playlists: - {idx}/{total}",
            ]
            progress = idx / total
            self.task.send_progress(message, progress=progress)

    def get_comments(self):
        """get comments from youtube"""
        video_queue = RedisQueue(self.VIDEO_QUEUE)
        comment_list = CommentList(task=self.task)
        comment_list.add(video_ids=video_queue.get_all())
        comment_list.index()

    def embed_metadata(self):
        """embed metadata in media file"""
        if not self.config["downloads"].get("add_metadata"):
            return

        if not can_download("embed_metadata"):
            # Embedding rewrites every file in place, which needs temporary space on the
            # same filesystem. Below the floor that is how a nearly full disk turns a
            # finished download into a truncated one, so this waits for a pass that has
            # room. Nothing is lost: the media is already complete and playable, and the
            # queue entry resumes with the next run.
            return

        queue = RedisQueue(self.VIDEO_QUEUE)
        total = queue.max_score()
        video_ids = queue.get_all()

        for idx, youtube_id in enumerate(video_ids):
            YoutubeVideo(youtube_id).embed_metadata()

            if not self.task:
                continue

            message = [
                "Post Processing Videos.",
                f"Embed metadata: - {idx}/{total}",
            ]
            progress = idx / total
            self.task.send_progress(message, progress=progress)
