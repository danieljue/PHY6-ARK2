"""A task record is rewritten at start-up, not replaced.

Celery writes the record before the task body runs, so a STOP can land in the gap
between dispatch and ``init()``. The old fixed dict dropped it and the run could no
longer be stopped -- the operator's command was erased by bookkeeping.
"""

import types

import pytest
from task.src import task_manager
from task.src.task_manager import TaskManager


class FakeTaskRedis:
    """TaskRedis over a plain dict, shared by every instance"""

    def __init__(self, store):
        self.store = store

    def get_single(self, task_id):
        return dict(self.store.get(task_id) or {})

    def set_key(self, task_id, message, expire=False):
        self.store[task_id] = dict(message)


@pytest.fixture
def store(monkeypatch):
    data = {}
    monkeypatch.setattr(task_manager, "TaskRedis", lambda: FakeTaskRedis(data))
    return data


def _task(task_id="task-1", name="update_subscribed"):
    return types.SimpleNamespace(
        name=name, request=types.SimpleNamespace(id=task_id)
    )


def test_a_stop_that_arrived_before_init_survives(store):
    store["task-1"] = {"status": "PENDING", "task_id": "task-1", "command": "STOP"}

    TaskManager().init(_task())

    assert store["task-1"]["command"] == "STOP"
    assert store["task-1"]["status"] == "PENDING"
    assert store["task-1"]["name"] == "update_subscribed"


def test_the_run_is_still_stoppable_after_init(store):
    store["task-1"] = {"command": "STOP"}

    TaskManager().init(_task())

    assert TaskManager().is_stopped("task-1") is True


def test_any_other_operator_written_field_survives(store):
    store["task-1"] = {"command": "KILL", "operator_note": "restarting the box"}

    TaskManager().init(_task())

    assert store["task-1"]["command"] == "KILL"
    assert store["task-1"]["operator_note"] == "restarting the box"


def test_a_fresh_run_gets_its_state_and_no_invented_command(store):
    TaskManager().init(_task("task-2"))

    record = store["task-2"]
    assert record["status"] == "PENDING"
    assert record["task_id"] == "task-2"
    assert record["date"]
    assert "command" not in record


def test_stale_state_is_still_reset(store):
    """Preserving operator fields must not preserve a previous run's result."""
    store["task-1"] = {
        "status": "SUCCESS",
        "result": "yesterday",
        "traceback": "boom",
        "date_done": "2026-01-01",
    }

    TaskManager().init(_task())

    record = store["task-1"]
    assert record["status"] == "PENDING"
    assert record["result"] is None
    assert record["traceback"] is None
    assert record["date_done"] is False
