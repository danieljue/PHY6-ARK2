"""STOP must actually stop the supplement sweep.

The live run bb753850-7991 received a STOP signal at 11:47:21 and kept fetching
comments until it succeeded at 11:52:31: sweep() had no stop check anywhere, so
the button did nothing and the run finished as SUCCESS after being cancelled.
Each test here exercises one boundary the check now runs on, against a fake
index stub so no Elasticsearch is needed.
"""

import pytest
from task.src import supplement
from task.src.task_manager import TaskManager


class FakeTaskManager:
    """TaskManager stub whose is_stopped flips after N answers"""

    def __init__(self, stop_after: int):
        self.stop_after = stop_after
        self.polled = 0

    def is_stopped(self, _task_id):
        self.polled += 1
        return self.polled > self.stop_after

    def __bool__(self):
        return True


@pytest.fixture
def stubs(monkeypatch):
    """fake index (find_gaps), fake per-video work, no sleeping"""
    processed = []

    def fake_find_gaps(kind, limit=100):
        return [f"{kind}-vid-{i}" for i in range(4)]

    def fake_fix(kind):
        def _fix(yt_id):
            processed.append(yt_id)
            return "ok (fake)"

        return _fix

    class FakeGate:
        """context manager stub: the gate is always acquired"""

        acquired = True

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(supplement, "find_gaps", fake_find_gaps)
    monkeypatch.setattr(supplement, "fix_subtitles", fake_fix("subs"))
    monkeypatch.setattr(supplement, "fix_comments", fake_fix("comments"))
    monkeypatch.setattr(supplement, "_rest", lambda pause: None)
    monkeypatch.setattr(supplement, "YouTubeGate", FakeGate)
    monkeypatch.setattr(supplement, "_mark", lambda key, yt_id: None)
    return processed


def test_stop_between_videos(stubs, monkeypatch):
    """A STOP that arrives mid-sweep ends the run at the next video boundary."""
    # poll order per video: kind-top, then one check before each video's work.
    # stop_after=3 lets the first two videos run and cancels before the third.
    manager = FakeTaskManager(stop_after=3)
    monkeypatch.setattr(
        TaskManager, "is_stopped", lambda self, tid: manager.is_stopped(tid)
    )

    summary = supplement.sweep(limit=4, pause=0, task_id="t1")

    assert summary["stopped"] is True
    assert len(summary["results"]) == 2
    assert len(stubs) == 2, "videos after the stop were still processed"


def test_stop_before_any_video(stubs, monkeypatch):
    """A STOP that is already set does no work at all."""
    monkeypatch.setattr(TaskManager, "is_stopped", lambda self, tid: True, raising=True)

    summary = supplement.sweep(limit=4, pause=0, task_id="t1")

    assert summary["stopped"] is True
    assert summary["results"] == []
    assert stubs == []


def test_stop_before_the_second_kind(stubs, monkeypatch):
    """A STOP between kinds skips the remaining kind's gap query too."""
    kinds_seen = []
    real_find_gaps = supplement.find_gaps

    def spy_find_gaps(kind, limit=100):
        kinds_seen.append(kind)
        return real_find_gaps(kind, limit)

    monkeypatch.setattr(supplement, "find_gaps", spy_find_gaps)
    calls = {"n": 0}

    def flip_after_first(*args, **kwargs):
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(TaskManager, "is_stopped", flip_after_first, raising=True)

    summary = supplement.sweep(
        limit=4, pause=0, kinds=("subs", "comments"), task_id="t1"
    )

    assert kinds_seen == ["subs"], "the stopped kind still queried the index"
    assert summary["stopped"] is True


def test_no_task_id_sweeps_to_completion(stubs):
    """A sweep without task_id cannot be stopped -- the default schedule path
    must run to completion exactly as before the stop wiring existed."""
    summary = supplement.sweep(limit=4, pause=0)

    assert summary["stopped"] is False
    assert len(summary["results"]) == 8  # 4 subs + 4 comments
    assert len(stubs) == 8
