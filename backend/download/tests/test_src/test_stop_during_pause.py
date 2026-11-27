"""A pause must be interruptible, and a stop must be observable.

The evader draws a pause from a long tail -- up to forty minutes -- and used to sleep it
in one call. The stop flag was only read between videos, so pressing stop during a pause
did nothing for up to forty minutes and the button looked broken rather than queued. These
tests pin that the sleep notices the flag, ends promptly, and reports itself as a stop
rather than as throttling.
"""

import pytest
from download.src import evasion
from download.src.evasion import Evader, RunStopped


def _evader(monkeypatch, stop_after=None, paused=None):
    """An evader with no penalty, no config lookups, and a clock the test owns.

    The sleep must advance time or the slice loop never reaches its deadline -- which is
    exactly how this test hung the suite the first time it ran.
    """
    slept = []
    clock = {"now": 0.0}

    def fake_sleep(seconds):
        slept.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(evasion, "sleep", fake_sleep, raising=True)
    monkeypatch.setattr(
        Evader, "update_base_sleep_from_config", lambda self: None, raising=True
    )
    monkeypatch.setattr(Evader, "check_trend", lambda self: (False, 0.0), raising=True)
    monkeypatch.setattr(Evader, "penalty_time", lambda self: 0.0, raising=True)
    monkeypatch.setattr(Evader, "pause_time", lambda self: 1800.0, raising=True)

    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return stop_after is not None and calls["n"] >= stop_after

    evader = Evader(
        "test", should_stop=should_stop, on_pause=paused, clock=lambda: clock["now"]
    )
    evader.base_sleep_time = 0
    return evader, slept


def test_a_stop_during_a_pause_ends_it_promptly(monkeypatch):
    """Third poll (about ten seconds in) sees the flag; the caller learns it was a stop."""
    evader, slept = _evader(monkeypatch, stop_after=3)

    with pytest.raises(RunStopped):
        evader.evade()

    # it never slept the whole half hour, and each slice was the poll interval
    assert slept, "the pause must sleep in slices"
    assert sum(slept) < 60
    assert all(step <= evasion.STOP_POLL_SECONDS for step in slept)


def test_a_pause_with_no_stop_request_runs_to_completion(monkeypatch):
    evader, slept = _evader(monkeypatch, stop_after=None)

    evader.evade()

    assert sum(slept) == pytest.approx(1800.0, abs=1)


def test_the_pause_is_announced_so_the_ui_can_show_it(monkeypatch):
    """A run that is asleep for half an hour should say so, or it looks hung."""
    announced = []
    evader, _ = _evader(monkeypatch, stop_after=None, paused=announced.append)

    evader.evade()

    assert announced == [1800.0]


def test_a_throttle_stop_is_not_an_operator_stop(monkeypatch):
    """A climbing penalty still raises ValueError: it is the service pushing back, not an
    instruction, and the two must not be confused by the caller."""
    slept = []
    monkeypatch.setattr(evasion, "sleep", slept.append, raising=True)
    monkeypatch.setattr(
        Evader, "update_base_sleep_from_config", lambda self: None, raising=True
    )
    monkeypatch.setattr(Evader, "check_trend", lambda self: (True, 1.0), raising=True)

    evader = Evader("test")
    evader.base_sleep_time = 0
    evader.current_penalty = 1.0
    evader.consecutive_positive_trends = evasion.TREND_THRESHOLD

    with pytest.raises(ValueError):
        evader.evade()
    assert slept == []
