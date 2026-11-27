"""A PENDING record is a claim about now, and a claim needs a timestamp.

The download queue wedged for hours because a run died while moving a file into the
archive and left its record behind: the record said PENDING, every twenty-minute start
read that as "a download is already running", and exited. These tests pin the three ways
that can be decided -- a live heartbeat, an old heartbeat, and a record too old to have
one -- and pin that a record which cannot be shown dead is left alone.
"""

import datetime

from common.src.ta_redis import RedisArchivist
from task.src import task_manager as tm_module
from task.src.task_manager import TaskManager

TASK = "download_pending"
TASK_ID = "a38315b6-8d32-44b8-8db5-9d85b197c542"


class _Named:
    """the only thing is_pending needs from a bound celery task"""

    name = TASK


class _Manager(TaskManager):
    """TaskManager with the two I/O edges replaced, so the decision is what gets tested"""

    def __init__(self, records, age):
        self._records = [dict(i) for i in records]
        self._age = age

    def get_tasks_by_name(self, task_name):
        return [dict(i) for i in self._records]

    def _heartbeat_age(self, task_id, task_name):
        return self._age


def _record(status="PENDING"):
    return {
        "status": status,
        "result": None,
        "traceback": None,
        "date_done": False,
        "name": TASK,
        "task_id": TASK_ID,
    }


def _writes(monkeypatch):
    store = {}

    class _Redis:
        def set_key(self, key, value, expire=False):
            store[key] = dict(value)

    monkeypatch.setattr(tm_module, "TaskRedis", _Redis)
    return store


def test_a_live_heartbeat_is_a_running_task(monkeypatch):
    """A run that reported progress five seconds ago is running; do not start a second."""
    _writes(monkeypatch)
    manager = _Manager([_record()], age=5)

    assert manager.is_pending(_Named()) is True
    assert manager.clear_stale(TASK) == []


def test_an_old_heartbeat_is_a_corpse(monkeypatch):
    """No progress for an hour means the run that wrote the record is gone."""
    store = _writes(monkeypatch)
    manager = _Manager([_record()], age=3600)

    assert manager.is_pending(_Named()) is False

    written = store[TASK_ID]
    assert written["status"] == "FAILED"
    assert "no progress for 60 minutes" in written["traceback"]


def test_the_boundary_clears_and_just_under_it_does_not(monkeypatch):
    """Thirty minutes without a heartbeat is the line; a running task writes every few
    seconds, so nothing legitimate sits anywhere near it."""
    _writes(monkeypatch)

    assert _Manager([_record()], age=TaskManager.STALE_SECONDS - 1).is_pending(_Named()) is True
    assert _Manager([_record()], age=TaskManager.STALE_SECONDS).is_pending(_Named()) is False


def test_a_record_that_never_reported_and_is_not_active_is_cleared(monkeypatch):
    """Records written before heartbeats carried timestamps fall back to the cluster."""
    store = _writes(monkeypatch)
    monkeypatch.setattr(tm_module, "active_task_ids", lambda *a, **k: set())

    manager = _Manager([_record()], age=None)

    assert manager.is_pending(_Named()) is False
    assert store[TASK_ID]["status"] == "FAILED"
    assert "never reported" in store[TASK_ID]["traceback"]


def test_a_record_the_cluster_is_working_on_is_kept(monkeypatch):
    """A legacy record that the cluster lists as active stays PENDING, however old."""
    store = _writes(monkeypatch)
    monkeypatch.setattr(tm_module, "active_task_ids", lambda *a, **k: {TASK_ID})

    manager = _Manager([_record()], age=None)

    assert manager.is_pending(_Named()) is True
    assert store == {}


def test_an_unreachable_cluster_clears_nothing(monkeypatch):
    """Nothing answered is not the same as nothing running -- no idea means no decision."""
    store = _writes(monkeypatch)
    monkeypatch.setattr(tm_module, "active_task_ids", lambda *a, **k: None)

    manager = _Manager([_record()], age=None)

    assert manager.is_pending(_Named()) is True
    assert store == {}


def test_failed_records_are_not_offered_to_the_cleaner(monkeypatch):
    """Only PENDING records are candidates; a run that finished is evidence, not debris."""
    store = _writes(monkeypatch)

    assert _Manager([_record(status="SUCCESS")], age=99999).clear_stale(TASK) == []
    assert store == {}


def test_heartbeat_age_is_measured_from_the_timestamp(monkeypatch):
    """The timestamp is the whole point: it turns a claim into something checkable."""
    stamp = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=90)
    monkeypatch.setattr(
        RedisArchivist, "get_message_dict", lambda self, key: {"date": stamp.isoformat()}
    )

    age = TaskManager()._heartbeat_age(TASK_ID, TASK)

    assert 85 <= age <= 95


def test_a_naive_timestamp_is_read_as_utc(monkeypatch):
    """Older writers stamped naive UTC; comparing that to an aware now must not throw."""
    stamp = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(
        seconds=90
    )
    monkeypatch.setattr(
        RedisArchivist, "get_message_dict", lambda self, key: {"date": stamp.isoformat()}
    )

    age = TaskManager()._heartbeat_age(TASK_ID, TASK)

    assert 85 <= age <= 95


def test_a_message_without_a_timestamp_cannot_testify(monkeypatch):
    """No date is None, not zero: the caller falls back to the cluster instead of believing
    a record that has nothing to say about when it was written."""
    monkeypatch.setattr(
        RedisArchivist, "get_message_dict", lambda self, key: {"messages": ["Downloading"]}
    )

    assert TaskManager()._heartbeat_age(TASK_ID, TASK) is None
