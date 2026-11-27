"""Regression tests for the honesty and robustness passes.

Each test here is one way the archive could previously lie about what it had done, or die
on a value it should have tolerated. They are grouped because they share one subject: a
claim must be backed by evidence, and a missing piece of evidence must not be a crash.
"""

import pathlib

import pytest
from common.src import index_generic
from stats.src.aggs import Video as VideoAggs
from task import tasks as tasks_module
from task.src.task_manager import TaskManager
from video.src.media_streams import MediaStreamExtractor

# --- a missing record is not a crash -------------------------------------------------------


def test_a_stop_check_on_a_missing_record_answers_no(monkeypatch):
    """is_stopped runs on every video in the download loop; a cleaned-up record used to
    raise AttributeError and take the run down with it."""
    monkeypatch.setattr(
        TaskManager, "get_task", lambda self, task_id: None, raising=True
    )

    assert TaskManager().is_stopped("no-such-task") is False


def test_a_stop_command_is_still_read(monkeypatch):
    monkeypatch.setattr(
        TaskManager, "get_task", lambda self, task_id: {"command": "STOP"}, raising=True
    )

    assert TaskManager().is_stopped("t") is True


# --- an unguarded index into a list of options ---------------------------------------------


def test_a_move_for_a_video_that_is_not_in_the_playlist_changes_nothing():
    """get_video_index answers -1, and -1 is a valid index: the previous code popped the
    last entry of the playlist and saved the result."""
    from playlist.src.index import YoutubePlaylist

    playlist = object.__new__(YoutubePlaylist)
    entries = [{"youtube_id": "aaa", "idx": 0}, {"youtube_id": "bbb", "idx": 1}]
    playlist.youtube_id = "PL_test"
    playlist.json_data = {"playlist_entries": [dict(i) for i in entries]}
    playlist.get_from_es = lambda: playlist.json_data

    assert playlist.move_video("not-here", "up") is False
    assert [i["youtube_id"] for i in playlist.json_data["playlist_entries"]] == [
        "aaa",
        "bbb",
    ]


# --- empty aggregation buckets ------------------------------------------------------------


class _NullVideoAggs(VideoAggs):
    """An ES answer where the buckets exist but their values are null, which is what an
    aggregation over documents missing the field returns."""

    def get(self):
        return {
            "video_count": {"value": 1},
            "video_media_size": {"value": None},
            "duration": {"value": None},
            # ES nests bucket lists under "buckets", the way the code reads them
            "video_type": {
                "buckets": [
                    {
                        "key": "videos",
                        "doc_count": 1,
                        "duration": {"value": None},
                        "media_size": {"value": None},
                    }
                ]
            },
            "video_active": {
                "buckets": [
                    {
                        "key": "2026-11",
                        "key_as_string": "November 2026",
                        "doc_count": 1,
                        "duration": {"value": None},
                        "media_size": {"value": None},
                    }
                ]
            },
        }


def test_null_aggregation_values_are_zero_not_a_crash(monkeypatch):
    """int(None) used to take the whole dashboard down when a bucket had nothing to add."""
    from stats.src import aggs as aggs_module

    monkeypatch.setattr(
        aggs_module, "get_duration_str", lambda value: "0s", raising=True
    )

    response = _NullVideoAggs().process()

    assert response["media_size"] == 0
    assert response["duration"] == 0
    assert response["type_videos"]["media_size"] == 0
    assert response["active_November 2026"]["duration"] == 0


# --- metadata that is absent rather than malformed ----------------------------------------


def test_a_video_without_an_upload_date_raises_something_readable():
    """It was a KeyError with no message; the error the caller already handles is the
    ValueError below it."""
    from video.src.index import YoutubeVideo

    video = object.__new__(YoutubeVideo)
    video.youtube_id = "abc12345678"
    video.youtube_meta = {"id": "abc12345678"}

    with pytest.raises(ValueError, match="Could not extract published date"):
        video._build_published()


def test_a_partial_video_stream_does_not_raise(monkeypatch):
    """yt metadata carries streams with no height or width; indexing them killed the
    document build."""
    extractor = MediaStreamExtractor.__new__(MediaStreamExtractor)
    extractor.metadata = []

    extractor._extract_video_metadata({"bit_rate": 1000, "codec_type": "video"})

    assert extractor.metadata[0]["height"] == 0
    assert extractor.metadata[0]["codec"] == "undefined"


# --- a write that failed is not a write that happened -------------------------------------


class _FakePut:
    def __init__(self, status):
        self.status = status
        self.seen = []

    def put(self, data, refresh=False):
        self.seen.append(data)
        return {"error": "rejected"}, self.status


def test_an_index_write_returns_its_status(monkeypatch):
    """The status used to be discarded, so a rejected write looked stored."""
    fake = _FakePut(400)

    class _Doc(index_generic.YouTubeItem):
        pass

    doc = object.__new__(_Doc)
    doc.youtube_id = "abc12345678"
    doc.es_path = "ta_video/_doc/abc12345678"
    doc.json_data = {"title": "x"}

    monkeypatch.setattr(index_generic, "ElasticWrap", lambda path: fake, raising=True)

    assert doc.upload_to_es() == 400


def test_a_successful_write_returns_its_status(monkeypatch):
    class _Doc(index_generic.YouTubeItem):
        pass

    doc = object.__new__(_Doc)
    doc.youtube_id = "abc12345678"
    doc.es_path = "ta_video/_doc/abc12345678"
    doc.json_data = {"title": "x"}

    monkeypatch.setattr(
        index_generic, "ElasticWrap", lambda path: _FakePut(200), raising=True
    )

    assert doc.upload_to_es() == 200


# --- messages that outlive their run -------------------------------------------------------


class _RecordingArchivist:
    writes = []

    def set_message(self, key, message, expire=False, save=False):
        _RecordingArchivist.writes.append({"key": key, "expire": expire})


def test_progress_and_start_messages_carry_an_expiry(monkeypatch):
    """Without one, "New task received." outlives the task and the UI shows work that
    stopped an hour ago."""
    _RecordingArchivist.writes = []
    monkeypatch.setattr(
        tasks_module, "RedisArchivist", _RecordingArchivist, raising=True
    )

    class _Task(tasks_module.BaseTask):
        name = "download_pending"

        def _build_message(self, level="info"):
            return {"messages": []}, "message:download:run:abc12345"

    task = object.__new__(_Task)
    task.send_progress(["Downloading"])
    task.before_start("task-id", (), {})

    assert len(_RecordingArchivist.writes) == 2
    for write in _RecordingArchivist.writes:
        assert write["expire"], write


# --- queue items that must not be dropped -------------------------------------------------


def test_a_failed_comment_extract_puts_the_video_back(monkeypatch):
    """get_next pops; an extract failure used to look exactly like a video with no comments
    and the id was simply gone."""
    from video.src import comments as comments_module

    requeued = []
    popped = [("vid12345678", 1.0), (None, None)]

    class _Queue:
        def __init__(self, key):
            pass

        def max_score(self):
            return 2

        def get_next(self):
            return popped.pop(0)

        def requeue(self, youtube_id, idx):
            requeued.append(youtube_id)

    class _Comment:
        def __init__(self, youtube_id, config=None):
            self.youtube_id = youtube_id
            self.json_data = {}
            self.fetch_failed = True

        def build_json(self):
            pass

    monkeypatch.setattr(comments_module, "RedisQueue", _Queue, raising=True)
    monkeypatch.setattr(comments_module, "Comments", _Comment, raising=True)
    monkeypatch.setattr(
        comments_module, "throttle_evade", lambda *a, **k: None, raising=True
    )

    handler = object.__new__(comments_module.CommentList)
    handler.task = False
    handler.config = {"downloads": {"comment_max": None}}

    class _Gate:
        acquired = True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(comments_module, "YouTubeGate", _Gate, raising=True)

    handler.index()

    assert requeued == ["vid12345678"]


# --- a deferred request is not an answer ---------------------------------------------------


def test_deferred_means_youtube_was_never_asked():
    from common.src.index_generic import YOUTUBE_BUSY, YouTubeItem

    item = object.__new__(YouTubeItem)
    item.error = YOUTUBE_BUSY

    assert item.deferred is True

    item.error = "ERROR: [youtube] x: This video is unavailable"
    assert item.deferred is False


def test_a_deferred_playlist_refresh_returns_no_verdict():
    """A reindex that overlaps a download used to deactivate a healthy playlist, because
    "could not ask" and "does not exist" both arrived as False."""
    from playlist.src.index import YoutubePlaylist

    playlist = object.__new__(YoutubePlaylist)
    playlist.youtube_id = "PL_test"
    playlist.error = "youtube busy"
    playlist.json_data = False
    playlist.build_json = lambda scrape=False: None

    assert playlist.update_playlist() is None


def test_a_vanished_playlist_is_still_deactivated():
    from playlist.src.index import YoutubePlaylist

    playlist = object.__new__(YoutubePlaylist)
    playlist.youtube_id = "PL_test"
    playlist.error = "ERROR: [youtube] PL_test: The playlist does not exist"
    playlist.json_data = False
    playlist.build_json = lambda scrape=False: None

    assert playlist.update_playlist() is False


def test_a_deferred_channel_refresh_leaves_the_channel_active(monkeypatch):
    """Deactivating on a busy gate marked a healthy channel and every one of its videos
    inactive -- a verdict nothing had reached."""
    from appsettings.src import reindex as reindex_module

    deactivated = []

    class _Channel:
        json_data = {"channel_subscribed": True}

        def __init__(self, channel_id):
            self.channel_id = channel_id
            self.youtube_meta = False
            self.error = "youtube busy"

        def get_from_es(self):
            pass

        def get_from_youtube(self):
            pass

        @property
        def deferred(self):
            return True

        def deactivate(self):
            deactivated.append(self.channel_id)

        def sync_to_videos(self):
            deactivated.append(f"sync:{self.channel_id}")

    monkeypatch.setattr(reindex_module, "YoutubeChannel", _Channel, raising=True)

    reindex = object.__new__(reindex_module.Reindex)
    reindex.config = {}
    reindex._reindex_single_channel("UC_test")

    assert deactivated == []


def test_a_channel_youtube_says_is_gone_still_deactivates(monkeypatch):
    from appsettings.src import reindex as reindex_module

    deactivated = []

    class _Channel:
        json_data = {"channel_subscribed": True}

        def __init__(self, channel_id):
            self.channel_id = channel_id
            self.youtube_meta = False
            self.error = "ERROR: [youtube] UC_test: This channel does not exist"

        def get_from_es(self):
            pass

        def get_from_youtube(self):
            pass

        @property
        def deferred(self):
            return False

        def deactivate(self):
            deactivated.append(self.channel_id)

        def sync_to_videos(self):
            pass

    monkeypatch.setattr(reindex_module, "YoutubeChannel", _Channel, raising=True)

    reindex = object.__new__(reindex_module.Reindex)
    reindex.config = {}
    reindex._reindex_single_channel("UC_test")

    assert deactivated == ["UC_test"]


# --- a run must be addressable before it starts working ------------------------------------


def test_a_stop_during_the_start_up_delay_ends_it(monkeypatch):
    """The record was written after the jitter, so during the delay there was no task id
    for the Stop button to address -- the run simply appeared not to be running."""
    from task import tasks as tasks_module

    class _Task(tasks_module.BaseTask):
        name = "download_pending"

        def is_stopped(self):
            return True

        def _build_message(self, level="info"):
            return {}, "message:download:run:abc12345"

        @property
        def request(self):
            # celery's request is dict-like and read-only: the jitter reads it with .get()
            return {"periodic_task_name": "download_pending", "id": "x"}

    task = object.__new__(_Task)
    monkeypatch.setattr(tasks_module.random, "randint", lambda a, b: 30, raising=True)
    monkeypatch.setattr(tasks_module, "sleep", lambda seconds: None, raising=True)
    # the delay announces itself, which writes a progress message
    monkeypatch.setattr(
        tasks_module, "RedisArchivist", _RecordingArchivist, raising=True
    )
    monkeypatch.setattr(
        tasks_module,
        "AppConfig",
        lambda: (_ for _ in ()).throw(RuntimeError()),
        raising=False,
    )

    assert task._jitter_start() is True


def test_a_finished_start_up_delay_is_not_a_stop(monkeypatch):
    from task import tasks as tasks_module

    class _Task(tasks_module.BaseTask):
        name = "download_pending"

        def is_stopped(self):
            return False

        def _build_message(self, level="info"):
            return {}, "message:download:run:abc12345"

        @property
        def request(self):
            # celery's request is dict-like and read-only: the jitter reads it with .get()
            return {"periodic_task_name": "download_pending", "id": "x"}

    task = object.__new__(_Task)
    monkeypatch.setattr(tasks_module.random, "randint", lambda a, b: 0, raising=True)
    monkeypatch.setattr(tasks_module, "sleep", lambda seconds: None, raising=True)
    monkeypatch.setattr(
        tasks_module,
        "AppConfig",
        lambda: (_ for _ in ()).throw(RuntimeError()),
        raising=False,
    )

    assert task._jitter_start() is False


# --- a refusal must be recognisable as a refusal -------------------------------------------


def test_a_401_says_error_not_only_detail():
    """The browser extension treats a response without an ``error`` member as "this video is
    in the archive". DRF's own 401 says ``detail``, so a stale token painted a green tick on
    every thumbnail while the archive had nothing behind it."""
    from common.exceptions import bad_request_logging_exception_handler
    from rest_framework.exceptions import NotAuthenticated
    from rest_framework.test import APIRequestFactory

    request = APIRequestFactory().get("/api/video/abc/")
    response = bad_request_logging_exception_handler(
        NotAuthenticated("Invalid token."), {"request": request}
    )

    assert response.status_code == 401
    assert response.data["error"] == "Invalid token."
    assert "detail" in response.data  # the original shape is preserved


def test_a_404_from_drf_also_carries_error():
    from common.exceptions import bad_request_logging_exception_handler
    from django.http import Http404
    from rest_framework.test import APIRequestFactory

    request = APIRequestFactory().get("/api/video/abc/")
    response = bad_request_logging_exception_handler(Http404(), {"request": request})

    assert response.status_code == 404
    assert response.data["error"]


def test_a_successful_response_is_untouched():
    """Only errors are rewritten: adding a key to a 200 would be its own kind of lie."""
    from common.exceptions import _ensure_error_key

    class _Ok:
        status_code = 200
        data = {"title": "a video"}

    assert _ensure_error_key(_Ok()).data == {"title": "a video"}


def test_an_existing_error_member_is_not_overwritten():
    from common.exceptions import _ensure_error_key

    class _Err:
        status_code = 404
        data = {"error": "video not found"}

    assert _ensure_error_key(_Err()).data["error"] == "video not found"


# --- a dead run must not keep claiming it is downloading ----------------------------------


def test_an_orphaned_run_message_is_cleared(monkeypatch):
    """A killed download leaves its last progress write behind ("34 seconds left"). The UI
    reads that key as a live run, so the operator sees a download that is not happening.
    """
    from task.src import task_manager

    class _Redis:
        deleted = []

        def list_keys(self, _query):
            return ["message:download:run:c72fcb2d", "message:download:run:aaaa1111"]

        def del_message(self, key):
            self.deleted.append(key)
            return True

    fake = _Redis()
    monkeypatch.setattr(task_manager, "active_task_ids", lambda: {"aaaa1111-1"})
    monkeypatch.setattr(
        "common.src.ta_redis.RedisArchivist", lambda: fake, raising=True
    )

    cleared = task_manager.clear_orphaned_run_messages()

    assert cleared == ["message:download:run:c72fcb2d"]
    assert "message:download:run:aaaa1111" not in fake.deleted


def test_the_sweep_does_nothing_when_no_worker_answers(monkeypatch):
    """``inspect`` returning None means "no idea", not "nothing is running": deleting on that
    would blank a live run's progress."""
    from task.src import task_manager

    class _Redis:
        deleted = []

        def list_keys(self, _query):
            return ["message:download:run:c72fcb2d"]

        def del_message(self, key):
            self.deleted.append(key)
            return True

    fake = _Redis()
    monkeypatch.setattr(task_manager, "active_task_ids", lambda: None)
    monkeypatch.setattr(
        "common.src.ta_redis.RedisArchivist", lambda: fake, raising=True
    )

    assert task_manager.clear_orphaned_run_messages() == []
    assert fake.deleted == []


def test_the_reconcile_thread_waits_for_a_cluster_that_answers(monkeypatch):
    """ "Does not know yet" is not "nothing is running": the reconcile retries until inspect
    answers, then retires the abandoned records and messages."""
    from task import celery as celery_module

    answers = iter([None, None, set()])
    called = {"fail_pending": 0, "sweep": 0}

    class _Manager:
        def fail_pending(self):
            called["fail_pending"] += 1

    import task.src.task_manager as tm

    monkeypatch.setattr(tm, "active_task_ids", lambda: next(answers, set()))
    monkeypatch.setattr(tm, "TaskManager", _Manager, raising=False)

    def _sweep():
        called["sweep"] += 1
        return ["message:download:run:dead"]

    monkeypatch.setattr(tm, "clear_orphaned_run_messages", _sweep, raising=False)

    got = celery_module._phy6_reconcile_abandoned_runs(attempts=4, delay=0)

    assert got == ["message:download:run:dead"]
    assert called["fail_pending"] == 1 and called["sweep"] == 1


def test_the_reconcile_thread_gives_up_quietly(monkeypatch):
    """A worker that cannot see itself must not be stopped by startup hygiene."""
    import task.src.task_manager as tm
    from task import celery as celery_module

    monkeypatch.setattr(tm, "active_task_ids", lambda: None)

    assert celery_module._phy6_reconcile_abandoned_runs(attempts=2, delay=0) == []


# --- the login endpoint must not be a free guessing surface --------------------------------


def test_the_login_view_is_throttled():
    """Upstream ships no throttle on /api/user/login/. Publishing a fork with an unthrottled
    login, and a 400 that distinguishes a wrong password from a malformed request, hands every
    deployment a credential-stuffing target."""
    from user.views import LoginApiView, LoginRateThrottle

    assert LoginRateThrottle in LoginApiView.throttle_classes
    assert LoginRateThrottle().rate == "10/min"


# --- a metadata field must not steer a write out of the media root -------------------------


def test_a_sidecar_path_cannot_escape_the_media_root():
    """media_url comes from YouTube metadata; a channel name containing ".." would otherwise
    write the sidecar outside the archive."""
    import pytest
    from common.src.sidecar import media_path

    root = "/youtube"
    assert (
        media_path("Channel/video.info.json", root)
        == "/youtube/Channel/video.info.json"
    )
    assert media_path("/Channel/v.info.json", root) == "/youtube/Channel/v.info.json"
    # Backslashes are not separators on the platform this runs on, so they are a filename
    # there; the traversal cases are the ones with "/".
    for bad in ("../etc/passwd", "Channel/../../x.json", "/../etc/passwd"):
        with pytest.raises(ValueError):
            media_path(bad, root)
