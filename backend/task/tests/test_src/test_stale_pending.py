"""A PENDING record is a claim about now, and a claim needs a timestamp.

The download queue wedged for hours because a run died while moving a file into the
archive and left its record behind: the record said PENDING, every twenty-minute start
read that as "a download is already running", and exited. These tests pin the three ways
that can be decided -- a live heartbeat, an old heartbeat, and a record too old to have
one -- and pin that a record which cannot be shown dead is left alone.
"""

import datetime

from task.src import task_manager as tm_module
from task.src.task_manager import TaskManager

TASK = "download_pending"
TASK_ID = "a38315b6-8d32-44b8-8db5-9d85b197c542"


def _fake_archivist(monkeypatch, message):
    """The real one needs a broker; the parse is what this test is about."""

    class _Archivist:
        def get_message_dict(self, key):
            return message

    monkeypatch.setattr(tm_module, "RedisArchivist", _Archivist)


class _Named:
    """the only thing is_pending needs from a bound celery task"""

    name = TASK


class _Manager(TaskManager):
    """TaskManager with the two I/O edges replaced, so the decision is what gets tested"""

    def __init__(self, records, age, sleep_interval=None):
        self.records = [dict(i) for i in records]
        self._age = age
        self._sleep_interval = sleep_interval

    def _configured_sleep_interval(self):
        return 10.0 if self._sleep_interval is None else float(self._sleep_interval)

    def get_tasks_by_name(self, task_name):
        return [dict(i) for i in self.records]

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


def _writes(monkeypatch, manager=None):
    """Fake TaskRedis that also writes back into the manager's records.

    Without the write-back, is_pending re-reads the record it just cleared and answers from
    the corpse -- which is the bug, not the fix.
    """
    store = {}

    class _Redis:
        def set_key(self, key, value, expire=False):
            store[key] = dict(value)
            for record in (manager.records if manager else []):
                if record.get("task_id") == key:
                    record.update(value)

    monkeypatch.setattr(tm_module, "TaskRedis", _Redis)
    return store


def test_a_live_heartbeat_is_a_running_task(monkeypatch):
    """A run that reported progress five seconds ago is running; do not start a second."""
    manager = _Manager([_record()], age=5)
    _writes(monkeypatch, manager)

    assert manager.is_pending(_Named()) is True
    assert manager.clear_stale(TASK) == []


def test_an_old_heartbeat_is_a_corpse(monkeypatch):
    """Silence past the threshold means the run that wrote the record is gone."""
    manager = _Manager([_record()], age=_Manager([_record()], age=0).stale_seconds())
    store = _writes(monkeypatch, manager)

    assert manager.is_pending(_Named()) is False

    written = store[TASK_ID]
    assert written["status"] == "FAILED"
    # The message quotes the real age, and the age is now the derived threshold (103 minutes
    # at the default sleep_interval), not the old hour.
    assert "no progress for" in written["traceback"]
    assert "minutes" in written["traceback"]


def test_the_boundary_clears_and_just_under_it_does_not(monkeypatch):
    """The line is stale_seconds(), which depends on the configured sleep_interval.

    It used to be the fixed STALE_SECONDS, and asserting against that constant is what let
    the real bug through: the threshold was longer than a pause but not longer than the
    pre-pause backoff plus the pause, so a sleeping run could be declared dead.
    """
    threshold = _Manager([_record()], age=0).stale_seconds()

    fresh = _Manager([_record()], age=threshold - 1)
    _writes(monkeypatch, fresh)
    assert fresh.is_pending(_Named()) is True

    stale = _Manager([_record()], age=threshold)
    _writes(monkeypatch, stale)
    assert stale.is_pending(_Named()) is False


def test_a_record_that_never_reported_and_is_not_active_is_cleared(monkeypatch):
    """Records written before heartbeats carried timestamps fall back to the cluster."""
    monkeypatch.setattr(tm_module, "active_task_ids", lambda *a, **k: set())
    manager = _Manager([_record()], age=None)
    store = _writes(monkeypatch, manager)

    assert manager.is_pending(_Named()) is False
    assert store[TASK_ID]["status"] == "FAILED"
    assert "no progress was ever reported" in store[TASK_ID]["traceback"]


def test_a_record_the_cluster_is_working_on_is_kept(monkeypatch):
    """A legacy record that the cluster lists as active stays PENDING, however old."""
    monkeypatch.setattr(tm_module, "active_task_ids", lambda *a, **k: {TASK_ID})
    manager = _Manager([_record()], age=None)
    store = _writes(monkeypatch, manager)

    assert manager.is_pending(_Named()) is True
    assert store == {}


def test_an_unreachable_cluster_clears_nothing(monkeypatch):
    """Nothing answered is not the same as nothing running -- no idea means no decision."""
    monkeypatch.setattr(tm_module, "active_task_ids", lambda *a, **k: None)
    manager = _Manager([_record()], age=None)
    store = _writes(monkeypatch, manager)

    assert manager.is_pending(_Named()) is True
    assert store == {}


def test_failed_records_are_not_offered_to_the_cleaner(monkeypatch):
    """Only PENDING records are candidates; a run that finished is evidence, not debris."""
    manager = _Manager([_record(status="SUCCESS")], age=99999)
    store = _writes(monkeypatch, manager)

    assert manager.clear_stale(TASK) == []
    assert store == {}


def test_heartbeat_age_is_measured_from_the_timestamp(monkeypatch):
    """The timestamp is the whole point: it turns a claim into something checkable."""
    stamp = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        seconds=90
    )
    _fake_archivist(monkeypatch, {"date": stamp.isoformat()})

    age = TaskManager()._heartbeat_age(TASK_ID, TASK)

    assert age is not None and 85 <= age <= 95


def test_a_naive_timestamp_is_read_as_utc(monkeypatch):
    """Older writers stamped naive UTC; comparing that to an aware now must not throw."""
    stamp = datetime.datetime.now(datetime.timezone.utc).replace(
        tzinfo=None
    ) - datetime.timedelta(seconds=90)
    _fake_archivist(monkeypatch, {"date": stamp.isoformat()})

    age = TaskManager()._heartbeat_age(TASK_ID, TASK)

    assert age is not None and 85 <= age <= 95


def test_a_message_without_a_timestamp_cannot_testify(monkeypatch):
    """No date is None, not zero: the caller falls back to the cluster instead of believing
    a record that has nothing to say about when it was written."""
    _fake_archivist(monkeypatch, {"messages": ["Downloading"]})

    assert TaskManager()._heartbeat_age(TASK_ID, TASK) is None


def test_the_stale_threshold_is_longer_than_a_legal_pause():
    """A run that draws a human pause announces it once and then sleeps.

    PAUSE_MAX is 45 minutes and the announcement is a single progress write, so any
    threshold at or below it turns a healthy, resting run into a corpse -- and a corpse
    is exactly what lets a second download run start beside the first. Keeping the two
    constants tied by a test stops a future tweak to either from re-opening that hole.
    """
    from download.src.evasion import MAX_PENALTY, PAUSE_MAX, PENALTY_POWER

    # The old assertion was `STALE_SECONDS > PAUSE_MAX`, which is true and not enough: the run
    # is silent for the pre-pause backoff as well as the pause, so at sleep_interval 22 the
    # legal silence is ~3607s and the fixed threshold of 3600 declared it dead.
    for sleep_interval in (0, 10, 22, 60):
        legal = PAUSE_MAX + sleep_interval * (PENALTY_POWER**MAX_PENALTY)
        assert (
            _Manager([_record()], age=0, sleep_interval=sleep_interval).stale_seconds()
            > legal
        )
