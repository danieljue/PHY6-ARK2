"""What counts as a finished download pass - the first behavioural test for run_queue.

A pass is finished when the automatic queue is drained and nothing failed; only then may
the ``auto_start`` latch be cleared. Every other exit is an interruption and must leave
the latch alone, because the next automatic pass selects on that latch and nothing else:
a row left pending is consumed by manual runs, not by the automatic one.

These tests drive run_queue through every exit with its collaborators replaced, and assert
which exits clear the schedule. Nothing here reaches Elasticsearch, redis, yt-dlp or a real
celery task - the module's own names are the seam run_queue calls through.
"""

from types import SimpleNamespace

from download.src import yt_dlp_handler
from download.src.strategies.base import Strategy
from download.src.yt_dlp_handler import DownloadPostProcess, RunExit, VideoDownloader


class FakeTask:
    """the three things run_queue asks of a celery task"""

    name = "download_pending"

    def __init__(self, stopped=False):
        self.stopped = stopped
        self.messages = []

    def is_stopped(self):
        return self.stopped

    def send_progress(self, message, progress=False, level=None):
        self.messages.append(message)


class FakeStrategy(Strategy):
    """a strategy whose queue is a list the test hands over, then empty"""

    def __init__(self, rows):
        super().__init__()
        self.rows = list(rows)
        self.calls = 0

    def get_next(self, auto_only):
        self.calls += 1
        if not self.rows:
            return False, "no pending items"
        return self.rows.pop(0), "fake ordering"


class FakeConfig:
    """the config keys the downloader and the post processor read"""

    def __init__(self, **overrides):
        self.config = {
            "downloads": {
                "videos_per_hour": 12,
                "comment_max": 0,
                "autodelete_days": 0,
                "add_metadata": False,
                "sleep_interval": 0,
                "format": "",
                "format_sort": "",
                "limit_speed": 0,
                "throttledratelimit": 0,
            }
        }
        self.config["downloads"].update(overrides)


def _row(youtube_id):
    return {
        "youtube_id": youtube_id,
        "channel_id": f"chan-{youtube_id}",
        "vid_type": "videos",
        "title": f"Video {youtube_id}",
    }


class _EmptyPriority:
    """the priority tier has nothing bumped, so the strategy answers"""

    def get_next(self, auto_only):
        return False, "empty"


class _Queue:
    """stands in for redis; run_queue only writes to it on a successful commit"""

    def __init__(self, name=None):
        self.name = name

    def add(self, item):
        return None

    def clear(self):
        return None


class _NoEvader:
    """the evader is tested on its own; here it must not sleep at all"""

    def recent_failure(self):
        return None

    def recent_success(self):
        return None


class _Budget:
    def __init__(self, state, per_hour=None):
        self.state = state
        self.per_hour = per_hour

    def take(self, per_hour=None):
        return self.state["rate_ok"]


class _Gate:
    def __init__(self, state, wait=None, ttl=None):
        self.state = state

    def __enter__(self):
        self.acquired = self.state["gate_ok"]
        return self

    def __exit__(self, *exc_info):
        return False


class _PostProcess:
    def __init__(self, state, task=None):
        self.state = state
        self.task = task

    def run(self):
        self.state["post_processed"] += 1


class _Fakes:
    """every collaborator run_queue touches, bound to one test's state.

    The state dict is the recorder: counters for what the pass decided, and the queue of
    download outcomes the test lined up.
    """

    def __init__(self, state):
        self.state = state

    def dl(self, youtube_id, channel_id):
        state = self.state
        state["attempts"].append(youtube_id)
        ok = state["results"].pop(0) if state["results"] else False
        return ok, ({"title": youtube_id} if ok else None)

    def archive(self, vid_dict):
        if self.state["archive_error"]:
            raise OSError("commit refused")

    def reset(self):
        self.state["reset"] += 1

    def evade(self):
        self.state["evaded"] += 1
        return self.state["evade_ok"]

    @staticmethod
    def delete_from_pending(youtube_id):
        return None

    @staticmethod
    def archived_yet(youtube_id):
        return False

    def budget(self, per_hour=None):
        return _Budget(self.state)

    def gate(self, wait=None, ttl=None):
        return _Gate(self.state)

    def post_process(self, task=None):
        return _PostProcess(self.state, task)

    @staticmethod
    def evader(*args, **kwargs):
        return _NoEvader()


def _index_new_video(youtube_id, video_type=None, youtube_meta=None):
    return {
        "youtube_id": youtube_id,
        "channel": {"channel_id": f"chan-{youtube_id}"},
        "media_url": f"chan-{youtube_id}/{youtube_id}.mp4",
        "title": youtube_id,
    }


def _install(monkeypatch, fakes, strategy):
    """replace the module's collaborators at its own namespace"""
    monkeypatch.setattr(yt_dlp_handler, "AppConfig", lambda: FakeConfig())
    monkeypatch.setattr(yt_dlp_handler, "get_channel_overwrites", lambda: {})
    monkeypatch.setattr(
        yt_dlp_handler, "can_download", lambda context="x": fakes.state["disk_ok"]
    )
    monkeypatch.setattr(yt_dlp_handler, "RateBudget", fakes.budget)
    monkeypatch.setattr(yt_dlp_handler, "YouTubeGate", fakes.gate)
    monkeypatch.setattr(yt_dlp_handler, "Evader", fakes.evader)
    monkeypatch.setattr(yt_dlp_handler, "PriorityQueue", _EmptyPriority)
    monkeypatch.setattr(yt_dlp_handler, "RedisQueue", _Queue)
    monkeypatch.setattr(yt_dlp_handler, "index_new_video", _index_new_video)
    monkeypatch.setattr(yt_dlp_handler, "write_video_sidecar", lambda vid: None)
    monkeypatch.setattr(yt_dlp_handler, "DownloadPostProcess", fakes.post_process)
    monkeypatch.setattr(
        yt_dlp_handler,
        "_strategy",
        lambda: SimpleNamespace(get_strategy=lambda: strategy),
    )
    monkeypatch.setattr(VideoDownloader, "_dl_single_vid", fakes.dl)
    monkeypatch.setattr(VideoDownloader, "move_to_archive", fakes.archive)
    monkeypatch.setattr(
        VideoDownloader, "_delete_from_pending", staticmethod(fakes.delete_from_pending)
    )
    monkeypatch.setattr(
        VideoDownloader, "_archived_yet", staticmethod(fakes.archived_yet)
    )
    monkeypatch.setattr(VideoDownloader, "_reset_auto", fakes.reset)
    monkeypatch.setattr(VideoDownloader, "_evade", fakes.evade)


def _rig(
    monkeypatch,
    rows,
    results=None,
    stopped=False,
    disk_ok=True,
    rate_ok=True,
    gate_ok=True,
    evade_ok=True,
    archive_error=False,
):
    """A VideoDownloader wired to fakes, plus the task and the recorder it reports to.

    ``results`` is consumed one entry per download attempt: True is a good download,
    False is yt-dlp refusing the video.
    """
    state = {
        "reset": 0,
        "evaded": 0,
        "post_processed": 0,
        "attempts": [],
        "results": list(results or []),
        "disk_ok": disk_ok,
        "rate_ok": rate_ok,
        "gate_ok": gate_ok,
        "evade_ok": evade_ok,
        "archive_error": archive_error,
    }
    _install(monkeypatch, _Fakes(state), FakeStrategy(rows))
    task = FakeTask(stopped=stopped)
    return VideoDownloader(task=task), task, state


def test_a_drained_pass_clears_the_schedule_once(monkeypatch):
    """Identical to the behaviour before the split: drain clean, reset once."""
    downloader, task, state = _rig(
        monkeypatch, [_row("one"), _row("two")], results=[True, True]
    )

    downloaded, failed = downloader.run_queue(auto_only=True)

    assert (downloaded, failed) == (2, 0)
    assert state["reset"] == 1
    assert downloader.exit_reason is RunExit.DRAINED
    assert state["attempts"] == ["one", "two"]
    assert state["post_processed"] == 1


def test_a_drained_pass_with_failures_keeps_the_schedule(monkeypatch):
    """The retry has to have work to select, so a failed video stays scheduled."""
    downloader, task, state = _rig(monkeypatch, [_row("one")], results=[False])

    downloaded, failed = downloader.run_queue(auto_only=True)

    assert (downloaded, failed) == (0, 1)
    assert state["reset"] == 0
    assert downloader.exit_reason is RunExit.DRAINED


def test_the_disk_floor_leaves_the_schedule(monkeypatch):
    """A full disk is a pause; the next pass resumes the same videos."""
    downloader, task, state = _rig(monkeypatch, [_row("one")], disk_ok=False)

    downloaded, failed = downloader.run_queue(auto_only=True)

    assert (downloaded, failed) == (0, 0)
    assert state["reset"] == 0
    assert state["attempts"] == []
    assert downloader.exit_reason is RunExit.DISK_FLOOR


def test_the_hourly_allowance_leaves_the_schedule(monkeypatch):
    """The routine ceiling: videos_per_hour spent must not empty next hour's pass."""
    downloader, task, state = _rig(monkeypatch, [_row("one")], rate_ok=False)

    downloaded, failed = downloader.run_queue(auto_only=True)

    assert (downloaded, failed) == (0, 0)
    assert state["reset"] == 0
    assert state["attempts"] == []
    assert downloader.exit_reason is RunExit.HOURLY_BUDGET
    # and it says so, rather than looking like an empty queue
    assert ["Pacing", "Hourly allowance spent - resuming next hour"] in task.messages


def test_an_operator_stop_leaves_the_schedule(monkeypatch):
    """A stop is an instruction to pause this pass, not to forget what it was doing."""
    downloader, task, state = _rig(
        monkeypatch, [_row("one")], results=[True], stopped=True
    )

    downloaded, failed = downloader.run_queue(auto_only=True)

    assert (downloaded, failed) == (0, 0)
    assert state["reset"] == 0
    assert state["attempts"] == []
    assert downloader.exit_reason is RunExit.STOPPED


def test_a_busy_gate_leaves_the_schedule(monkeypatch):
    """Someone else is mid-request; this video is queued for the next pass, not dropped."""
    downloader, task, state = _rig(monkeypatch, [_row("one")], gate_ok=False)

    downloaded, failed = downloader.run_queue(auto_only=True)

    assert (downloaded, failed) == (0, 0)
    assert state["reset"] == 0
    assert state["attempts"] == []
    assert downloader.exit_reason is RunExit.GATE_BUSY


def test_evasion_giving_up_leaves_the_schedule(monkeypatch):
    """Climbing penalties stop the pass without discarding its schedule."""
    downloader, task, state = _rig(
        monkeypatch, [_row("one"), _row("two")], results=[True], evade_ok=False
    )

    downloaded, failed = downloader.run_queue(auto_only=True)

    assert (downloaded, failed) == (1, 0)
    assert state["evaded"] == 1
    assert state["reset"] == 0
    assert downloader.exit_reason is RunExit.EVADE_GAVE_UP


def test_a_commit_failure_leaves_the_schedule(monkeypatch):
    """A file that cannot be filed stays queued, and stays scheduled."""
    downloader, task, state = _rig(
        monkeypatch, [_row("one")], results=[True], archive_error=True
    )

    downloaded, failed = downloader.run_queue(auto_only=True)

    assert failed == 1
    assert state["reset"] == 0
    assert downloader.exit_reason is RunExit.COMMIT_FAILED


def test_a_failed_first_video_is_followed_by_a_delay(monkeypatch):
    """A failure is work: the next request must wait, or the run hammers a refusal.

    Gating the delay on successes only meant the video *after* a failure went out
    immediately - the one moment the widening interval exists for.
    """
    downloader, task, state = _rig(
        monkeypatch, [_row("one"), _row("two")], results=[False, True]
    )

    downloader.run_queue(auto_only=True)

    assert state["attempts"] == ["one", "two"]
    assert state["evaded"] == 1


# --- post processing: it is part of the pass, so a stop ends it too ---------------------


def _post_process(monkeypatch, task):
    """The real DownloadPostProcess with every step replaced by a recorder."""
    monkeypatch.setattr(yt_dlp_handler, "AppConfig", lambda: FakeConfig())
    monkeypatch.setattr(yt_dlp_handler, "get_channel_overwrites", lambda: {})
    called = []

    for step in (
        "auto_delete_all",
        "auto_delete_overwrites",
        "refresh_playlist",
        "match_videos",
        "get_comments",
        "embed_metadata",
    ):
        monkeypatch.setattr(
            DownloadPostProcess, step, lambda self, _step=step: called.append(_step)
        )

    class _RecordingQueue:
        def __init__(self, name=None):
            self.name = name

        def clear(self):
            called.append("clear video queue")

    monkeypatch.setattr(yt_dlp_handler, "RedisQueue", _RecordingQueue)
    return DownloadPostProcess(task=task), called


def test_a_stopped_pass_does_not_post_process(monkeypatch):
    """The steps below paginate YouTube and rewrite media; a stop did not ask for them."""
    post, called = _post_process(monkeypatch, FakeTask(stopped=True))

    post.run()

    assert called == []


def test_a_pass_that_was_not_stopped_still_post_processes(monkeypatch):
    """The guard must not swallow the ordinary case."""
    post, called = _post_process(monkeypatch, FakeTask(stopped=False))

    post.run()

    assert called == [
        "auto_delete_all",
        "auto_delete_overwrites",
        "refresh_playlist",
        "match_videos",
        "get_comments",
        "embed_metadata",
        "clear video queue",
    ]


def test_embedding_metadata_waits_for_room_on_disk(monkeypatch):
    """Embedding rewrites each file in place, which needs space the floor says is gone."""
    monkeypatch.setattr(
        yt_dlp_handler, "AppConfig", lambda: FakeConfig(add_metadata=True)
    )
    monkeypatch.setattr(yt_dlp_handler, "get_channel_overwrites", lambda: {})
    embedded = []

    class _Video:
        def __init__(self, youtube_id):
            self.youtube_id = youtube_id

        def embed_metadata(self):
            embedded.append(self.youtube_id)

    class _VideoQueue:
        def __init__(self, name=None):
            pass

        def max_score(self):
            return 1

        def get_all(self):
            return ["one"]

    monkeypatch.setattr(yt_dlp_handler, "YoutubeVideo", _Video)
    monkeypatch.setattr(yt_dlp_handler, "RedisQueue", _VideoQueue)

    post = DownloadPostProcess(task=FakeTask())
    monkeypatch.setattr(yt_dlp_handler, "can_download", lambda context="x": False)
    post.embed_metadata()
    assert embedded == []

    monkeypatch.setattr(yt_dlp_handler, "can_download", lambda context="x": True)
    post.embed_metadata()
    assert embedded == ["one"]
