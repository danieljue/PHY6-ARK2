"""
Functionality:
- collect tasks
- handle task callbacks
- handle task notifications
- handle task locking
"""

import logging
import random
import time
from datetime import datetime, timezone
from time import sleep

from appsettings.src.backup import ElasticBackup
from appsettings.src.config import AppConfig, ReleaseVersion
from appsettings.src.filesystem import Scanner
from appsettings.src.index_setup import ElasticIndexWrap
from appsettings.src.manual import ImportFolderScanner
from appsettings.src.reindex import Reindex, ReindexManual, ReindexPopulate
from celery import Task, shared_task
from celery.exceptions import Retry
from channel.src.index import YoutubeChannel
from common.src.phy6_budget import can_download
from common.src.ta_redis import RedisArchivist
from common.src.urlparser import ParsedURLType, Parser
from download.src.auto import auto_download_enabled
from download.src.queue import PendingList
from download.src.subscriptions import SubscriptionHandler, SubscriptionScanner
from download.src.thumbnails import ThumbValidator
from download.src.yt_dlp_handler import VideoDownloader
from task.src.notify import Notifications
from task.src.task_config import TASK_CONFIG
from task.src.task_manager import TaskManager
from video.src.meta_embed import MetadataEmbed

logger = logging.getLogger(__name__)


class BaseTask(Task):
    # How long a progress message may outlive its last write. Longer than any gap between
    # two progress writes, short enough that a dead run stops looking alive.
    MESSAGE_TTL = 1800

    """base class to inherit each class from"""

    # pylint: disable=abstract-method

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        """callback for task failure

        Persists the reason, not just the state. Previously this only pushed a Redis
        message that expires in 20 seconds, so by the time anyone looked, the task
        record said FAILED and nothing else -- the operator (or an agent calling
        task_get) could not tell a 429 from a NameError. Celery's worker already has
        the traceback in ``einfo``; this writes it where the API can read it.
        """
        logger.warning(f"{task_id} Failed callback: {exc}")
        try:
            self.update_state(
                task_id=task_id,
                state="FAILURE",
                meta={
                    "exc_type": type(exc).__name__,
                    "exc_message": str(exc)[:2000],
                    "traceback": str(einfo)[-6000:],
                },
                # Celery stores a traceback passed as its own argument in the field the
                # API/UI read as `traceback`; putting it only inside meta leaves that
                # field null and buries the reason in `result`.
                traceback=str(einfo)[-6000:],
            )
        except Exception as err:  # noqa: BLE001 - never mask the original failure
            logger.error(f"{task_id} could not store failure detail: {err}")
        message, key = self._build_message(level="error")
        message.update({"messages": [f"Task failed: {exc}"]})
        RedisArchivist().set_message(key, message, expire=20)

    def on_success(self, retval, task_id, args, kwargs):
        """callback task completed"""
        logger.info(f"{task_id} success callback")
        message, key = self._build_message()
        message.update({"messages": ["Task completed"]})
        RedisArchivist().set_message(key, message, expire=5)

    def before_start(self, task_id, args, kwargs):
        """callback before initiating task"""
        logger.info(f"{self.name} create callback")
        message, key = self._build_message()
        message.update({"messages": ["New task received."]})
        # Expiry, always: without one this key outlives the run and the UI shows "New task
        # received." for a task that died an hour ago. It also lets a dead record vanish
        # instead of sitting there looking like work in progress.
        RedisArchivist().set_message(key, message, expire=self.MESSAGE_TTL)

    def after_return(self, status, retval, task_id, args, kwargs, einfo):
        """callback after task returns"""
        logger.info(f"{task_id} return callback")
        task_title = TASK_CONFIG.get(self.name).get("title")
        Notifications(self.name).send(task_id, task_title)

    def _jitter_start(self, default_window=1800):
        """Delay a *scheduled* run by a random offset.

        Beat fires on fixed clock edges, and "every day at 16:00:00" is trivial
        to separate from human activity without any deep analysis. Only runs
        dispatched by django-celery-beat are jittered - beat stamps them with
        periodic_task_name - so actions taken from the UI still start instantly.
        """
        if not self.request.get("periodic_task_name"):
            return 0

        window = default_window
        try:
            configured = (
                AppConfig().config["downloads"].get("schedule_jitter_seconds", window)
            )
            window = int(configured)
        except Exception:  # pylint: disable=broad-except
            pass

        if window <= 0:
            return 0

        delay = random.randint(0, window)
        if not delay:
            return False

        logger.info(f"[task][{self.name}] scheduled start jitter: {delay}s")
        self.send_progress(
            [
                "Waiting to start",
                f"Starting in about {max(1, delay // 60)} min - Stop cancels",
            ]
        )
        # Sliced, not one sleep: the record exists from before this call, so a stop pressed
        # during the delay has something to address and must not wait it out.
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if self.is_stopped():
                logger.info(f"[task][{self.name}] stop requested during start-up delay")
                return True
            sleep(min(5, max(0.0, deadline - time.monotonic())))
        # False means "the delay finished". Returning the delay here made every scheduled run
        # exit the moment its wait ended: a 1103s delay is truthy, and the caller read it as
        # "stopped", so the queue downloaded nothing at all for hours.
        return False

    def send_progress(self, message_lines, progress=False, title=False, level="info"):
        """send progress message"""
        message, key = self._build_message(level=level)
        message.update(
            {
                "messages": message_lines,
                "progress": progress,
                # When this was last written. Without it a PENDING record cannot be told
                # apart from a dead one: the queue reads the record, sees PENDING, decides
                # a run is in flight, and refuses to start one for as long as the corpse
                # sits there. The timestamp is the difference between a claim and evidence.
                "date": datetime.now(timezone.utc).isoformat(),
            }
        )
        if title:
            message["title"] = title

        RedisArchivist().set_message(key, message, expire=self.MESSAGE_TTL)

    def _build_message(self, level="info"):
        """build message dict"""
        task_id = self.request.id
        message = TASK_CONFIG.get(self.name).copy()
        message.update({"level": level, "id": task_id})
        task_result = TaskManager().get_task(task_id)
        if task_result:
            command = task_result.get("command", None)
            message.update({"command": command})

        key = f"message:{message.get('group')}:{task_id.split('-')[0]}"
        return message, key

    def is_stopped(self):
        """check if task is stopped"""
        return TaskManager().is_stopped(self.request.id)


@shared_task(name="update_subscribed", bind=True, base=BaseTask)
def update_subscribed(self):
    """look for missing videos and add to pending"""
    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] rescan already running")
        self.send_progress(["Rescan already in progress."])
        return None

    # Record first, then jitter. Reversed, the run was invisible for up to half an hour:
    # no record meant no task id on the tasks page, so there was nothing for a Stop button
    # to address while the run sat in its start-up delay.
    manager.init(self)
    if self._jitter_start():
        # Stopped during the start-up delay. The record was just written, so it says so.
        self.send_progress(
            ["Stopping", "Stopped by the operator during start-up delay"]
        )
        return "stopped by operator before start"
    handler = SubscriptionScanner(task=self)
    added = handler.scan()
    auto_start = handler.auto_start
    if added:
        if auto_start:
            download_pending.delay(auto_only=True)

        return f"Found {added} videos to add to the queue."

    return None


@shared_task(
    name="download_pending",
    bind=True,
    base=BaseTask,
    max_retries=3,
    default_retry_delay=10,
)
def download_pending(self, auto_only=False, force=False):
    """download latest pending videos

    ``force`` is what a person's request carries. Every automatic caller -- the beat,
    a subscription scan, an item added with auto-start -- passes nothing, so the
    automatic-download switch reaches all three of them from one place. Returning
    before ``manager.init`` matters: a gated beat must not leave a PENDING record that
    reads like a run in progress, which is the shape of bug this queue already had.
    """
    if not force and not auto_download_enabled():
        logger.info(f"[task][{self.name}] automatic downloads are off, not starting")
        return "skipped: automatic downloads are off"

    manager = TaskManager()
    if manager.is_pending(self):
        # A PENDING record left behind by a worker that was restarted will never be
        # cleared by anyone: the new worker's dispatch sees it, decides the queue is
        # already running, and returns. The queue then stops dead while every dashboard
        # says the task is pending. fail_pending() only marks the records the cluster is
        # not actually working on, so a run that is genuinely alive still blocks this one.
        manager.fail_pending()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] download queue already running")
        self.send_progress(["Download Queue is already running."])
        return None

    # Record first, then jitter: a run that exists has a task id for the Stop button.
    manager.init(self)
    if self._jitter_start():
        self.send_progress(
            ["Stopping", "Stopped by the operator during start-up delay"]
        )
        return

    # PHY6: never start a run that would eat the last of the pool. This is a pause,
    # not a skip - the queue keeps every item at status=pending.
    if not can_download(self.name):
        self.send_progress(["Stopped: free space is below the download floor."])
        return "stopped: low disk"

    try:
        downloader = VideoDownloader(task=self)
        downloaded, failed = downloader.run_queue(auto_only=auto_only)

        if failed and not self.is_stopped():
            logger.warning(f"[task][{self.name}] Videos failed, retry.")
            self.send_progress(["Videos failed, retry."])
            raise self.retry()

    except Retry as exc:
        raise exc

    if downloaded:
        return f"downloaded {downloaded} video(s)."

    return None


@shared_task(name="extract_download", bind=True, base=BaseTask)
def extrac_dl(
    self,
    youtube_ids: str | list[ParsedURLType],
    auto_start: bool = False,
    flat: bool = False,
    force: bool = False,
    status: str = "pending",
) -> str | None:
    """parse list passed and add to pending"""
    TaskManager().init(self)
    if isinstance(youtube_ids, str):
        to_add = Parser(youtube_ids).parse()
    else:
        to_add = youtube_ids

    pending_handler = PendingList(
        youtube_ids=to_add,
        task=self,
        auto_start=auto_start,
        flat=flat,
        force=force,
    )
    videos_added = pending_handler.parse_url_list(status=status)

    if auto_start:
        download_pending.delay(auto_only=True)

    if videos_added:
        return f"added {videos_added} Videos to Queue"

    return None


@shared_task(bind=True, name="check_reindex", base=BaseTask)
def check_reindex(self, data=False, extract_videos=False):
    """run the reindex main command"""
    if data:
        # started from frontend through API
        logger.info(f"[task][{self.name}] reindex {data}")
        self.send_progress(["Add items to the reindex Queue."])
        ReindexManual(extract_videos=extract_videos).extract_data(data)

    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] reindex queue is already running")
        self.send_progress(["Reindex Queue is already running."])
        return

    # Record first, then jitter: a run that exists has a task id for the Stop button.
    manager.init(self)
    if self._jitter_start():
        self.send_progress(
            ["Stopping", "Stopped by the operator during start-up delay"]
        )
        return
    if not data:
        # started from scheduler
        populate = ReindexPopulate()
        logger.info(f"[task][{self.name}] reindex outdated documents")
        self.send_progress(["Add recent documents to the reindex Queue."])
        populate.get_interval()
        populate.add_recent()
        self.send_progress(["Add outdated documents to the reindex Queue."])
        populate.add_outdated()

    handler = Reindex(task=self)
    handler.reindex_all()

    return handler.build_message()


@shared_task(bind=True, name="manual_import", base=BaseTask)
def manual_import(self, ignore_error, prefer_local):
    """called from settings page, to go through import folder"""
    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] manual import is already running")
        self.send_progress(["Manual import is already running."])
        return

    manager.init(self)
    ImportFolderScanner(
        task=self, ignore_error=ignore_error, prefer_local=prefer_local
    ).scan()


@shared_task(bind=True, name="run_backup", base=BaseTask)
def run_backup(self, reason="auto"):
    """called from settings page, dump backup to zip file"""
    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] backup is already running")
        self.send_progress(["Backup is already running."])
        return

    manager.init(self)
    ElasticBackup(reason=reason, task=self).backup_all_indexes()


@shared_task(bind=True, name="restore_backup", base=BaseTask)
def run_restore_backup(self, filename):
    """called from settings page, dump backup to zip file"""
    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] restore is already running")
        self.send_progress(["Restore is already running."])
        return None

    manager.init(self)
    # Validate BEFORE reset. reset() deletes all seven indexes; if it ran first, a
    # truncated or empty archive left the cluster blank with a success message. The
    # count is logged so a restore that quietly restores far less than expected is
    # visible in task history.
    backup = ElasticBackup(task=self)
    documents = backup.validate(filename)
    logger.info(f"restore {filename}: {documents} documents validated")
    self.send_progress([f"Reset your Index ({documents} documents in {filename})"])
    ElasticIndexWrap().reset()
    backup.restore(filename)
    logger.info("index restore finished")

    return f"backup restore completed: {filename} ({documents} documents)"


@shared_task(bind=True, name="rescan_filesystem", base=BaseTask)
def rescan_filesystem(self, ignore_error, prefer_local):
    """check the media folder for mismatches"""
    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] filesystem rescan already running")
        self.send_progress(["Filesystem Rescan is already running."])
        return

    manager.init(self)
    handler = Scanner(task=self, ignore_error=ignore_error, prefer_local=prefer_local)
    handler.scan()
    handler.apply()
    thumbnail_check.delay()


@shared_task(bind=True, name="thumbnail_check", base=BaseTask)
def thumbnail_check(self):
    """validate thumbnails"""
    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] thumbnail check is already running")
        self.send_progress(["Thumbnail check is already running."])
        return

    # Record first, then jitter: a run that exists has a task id for the Stop button.
    manager.init(self)
    if self._jitter_start():
        self.send_progress(
            ["Stopping", "Stopped by the operator during start-up delay"]
        )
        return
    thumbnail = ThumbValidator(task=self)
    thumbnail.validate()
    thumbnail.clean_up()


@shared_task(bind=True, name="resync_metadata", base=BaseTask)
def re_sync_metadata(self):
    """resync metadata to media files"""
    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] metadata re-embed is already running")
        self.send_progress(["Metadata re-embed is already running."])
        return

    manager.init(self)
    MetadataEmbed(task=self).embed()


@shared_task(bind=True, name="subscribe_to", base=BaseTask)
def subscribe_to(self, url_str: str, expected_type: str | bool = False):
    """
    take a list of urls to subscribe to
    optionally validate expected_type channel / playlist
    """
    SubscriptionHandler(url_str, task=self).subscribe(expected_type)


@shared_task(bind=True, name="index_playlists", base=BaseTask)
def index_channel_playlists(self, channel_id):
    """add all playlists of channel to index"""
    channel = YoutubeChannel(channel_id, task=self)
    channel.index_channel_playlists()


@shared_task(name="version_check")
def version_check():
    """check for new updates"""
    ReleaseVersion().check()


@shared_task(bind=True, name="supplement_sweep", base=BaseTask)
def supplement_sweep(self, limit: int = 20, pause: int = 8):
    """PHY6: fill in subtitles and comments for already downloaded videos"""
    from task.src.supplement import sweep  # pylint: disable=import-outside-toplevel

    manager = TaskManager()
    if manager.is_pending(self):
        logger.info(f"[task][{self.name}] supplement sweep is already running")
        return
    manager.init(self)
    self.send_progress(["Checking for missing subtitles and comments."])
    summary = sweep(limit=limit, pause=pause, task_id=self.request.id)
    if summary.get("stopped"):
        self.send_progress(["Supplement sweep stopped."])
        return summary
    self.send_progress([f"Supplement sweep done: {len(summary['results'])} checked."])
    return summary
