"""Contract tests for the throttling policy.

`Evader` is the archive's rate-limit response: the numbers below are what keeps a
240k-video queue from tripping YouTube's abuse detection, so they are pinned
rather than left to a comment.
"""

import math

import pytest
from download.src import evasion
from download.src.evasion import (
    FAILURE_PENALTY,
    MAX_PENALTY,
    PENALTY_POWER,
    SUCCESS_REWARD,
    TREND_THRESHOLD,
    Evader,
)


class _FakeAppConfig:
    def __init__(self, sleep_interval=10, pause_one_in=None):
        self.config = {"downloads": {"sleep_interval": sleep_interval}}
        if pause_one_in is not None:
            self.config["downloads"]["pause_one_in"] = pause_one_in


@pytest.fixture
def evader(monkeypatch):
    """An evader whose sleep advances its clock.

    The pause now sleeps in slices and checks the deadline against its clock, so a fake
    sleep that does not move time spins for the full real duration of the pause -- which is
    what stalled this suite when the slice loop landed.
    """
    monkeypatch.setattr(evasion, "AppConfig", lambda: _FakeAppConfig(10))
    clock = {"now": 0.0}

    def fake_sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(evasion, "sleep", fake_sleep)
    return Evader("test", clock=lambda: clock["now"])


def test_base_sleep_comes_from_config(evader):
    assert evader.base_sleep_time == 10


def test_a_null_sleep_interval_does_not_crash_the_penalty(evader) -> None:
    """`downloads.sleep_interval` is nullable, and upstream treated a falsy value as "no sleep".

    abs(None) raised TypeError inside penalty_time(), on the second video of every run, and
    the caller catches only RunStopped and ValueError -- so one null in the config failed the
    whole download task after the first video had already been committed.
    """
    evader.base_sleep_time = None

    assert evader.penalty_time() == 0.0


def test_failure_raises_and_success_lowers_the_penalty(evader):
    evader.recent_failure()
    assert evader.current_penalty == pytest.approx(FAILURE_PENALTY)
    evader.recent_success()
    assert evader.current_penalty == pytest.approx(FAILURE_PENALTY - SUCCESS_REWARD)


def test_penalty_never_goes_below_zero_or_above_the_cap(evader):
    for _ in range(50):
        evader.recent_success()
    assert evader.current_penalty == 0
    for _ in range(50):
        evader.recent_failure()
    assert evader.current_penalty == pytest.approx(MAX_PENALTY)


def test_penalty_time_stays_inside_its_band(evader):
    for penalty in (0, 1, 3, MAX_PENALTY):
        evader.current_penalty = penalty
        ceiling = (evader.base_sleep_time * PENALTY_POWER**penalty) + math.sqrt(
            evader.base_sleep_time
        )
        for _ in range(20):
            sleep_time = evader.penalty_time()
            assert evader.base_sleep_time <= sleep_time <= ceiling


def test_one_sample_cannot_show_a_trend(evader):
    """The derivative needs two samples: a cold start is never a stop signal."""
    evader.recent_failure()
    assert evader.check_trend()[0] is False


def test_a_failing_run_is_told_to_stop(evader):
    """TREND_THRESHOLD consecutive rising draws raise instead of hammering on."""
    evader.recent_failure()
    evader.check_trend()  # first sample, no derivative yet
    for _ in range(TREND_THRESHOLD + 1):
        evader.recent_failure()
        evader.check_trend()
    with pytest.raises(ValueError):
        evader.evade()


def test_recovering_resets_the_stop_counter(evader):
    """The threshold counts consecutive rises, so a drop clears it."""
    evader.recent_failure()
    evader.check_trend()
    for _ in range(TREND_THRESHOLD):
        evader.recent_failure()
        evader.check_trend()
    assert evader.consecutive_positive_trends == TREND_THRESHOLD

    # successes step the penalty down; three of them (0.25 each) outweigh the
    # rises still inside the three-sample window
    evader.recent_success()
    evader.recent_success()
    evader.recent_success()
    trend, derivative = evader.check_trend()
    assert trend is False
    assert derivative < 0
    assert evader.consecutive_positive_trends == 0
    evader.evade()  # and the run continues


def test_a_healthy_run_keeps_going(evader):
    evader.evade()  # penalty 0, no trend yet: sleeps the base interval
    assert evader.current_penalty == 0


class TestHumanPause:
    """A metronome is a signature; the pause is what breaks it."""

    def test_most_intervals_get_no_pause(self, monkeypatch, evader):
        """seven steps in eight are the plain interval"""
        monkeypatch.setattr(evasion.random, "random", lambda: 0.9)
        assert evader.pause_time() == 0

    def test_one_step_in_eight_gets_a_long_gap(self, monkeypatch, evader):
        """long enough to look like someone left the room, not a slow request"""
        monkeypatch.setattr(evasion.random, "random", lambda: 0.0)
        monkeypatch.setattr(evasion.random, "uniform", lambda low, high: high)
        assert evader.pause_time() == evasion.PAUSE_MAX
        assert evasion.PAUSE_MIN >= 300

    def test_the_pause_never_stacks_on_a_throttled_run(self, monkeypatch, evader):
        """the widening interval is already the answer to a rising penalty"""
        evader.current_penalty = evasion.PAUSE_PENALTY_FLOOR
        monkeypatch.setattr(evasion.random, "random", lambda: 0.0)
        assert evader.pause_time() == 0

    def test_the_pause_can_be_switched_off(self, monkeypatch):
        """zero means never, so an operator can turn it off from settings alone"""
        monkeypatch.setattr(
            evasion, "AppConfig", lambda: _FakeAppConfig(10, pause_one_in=0)
        )
        monkeypatch.setattr(evasion, "sleep", lambda seconds: None)
        instance = Evader("test")
        monkeypatch.setattr(evasion.random, "random", lambda: 0.0)
        assert instance.pause_time() == 0

    def test_evade_sleeps_the_interval_plus_the_pause(self, monkeypatch):
        """The pause adds to the interval rather than replacing it, and is served in slices
        so a stop request can end it. It used to be one long sleep, which is exactly why a
        stop pressed during a pause did nothing."""
        monkeypatch.setattr(evasion, "AppConfig", lambda: _FakeAppConfig(10))
        monkeypatch.setattr(evasion.random, "random", lambda: 0.0)
        monkeypatch.setattr(evasion.random, "uniform", lambda low, high: high)

        clock = {"now": 0.0}
        slept = []

        def fake_sleep(seconds):
            slept.append(seconds)
            clock["now"] += seconds

        monkeypatch.setattr(evasion, "sleep", fake_sleep)
        instance = Evader("test", clock=lambda: clock["now"])

        instance.evade()

        assert sum(slept) >= evasion.PAUSE_MAX
        assert max(slept) <= evasion.STOP_POLL_SECONDS
