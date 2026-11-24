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
    def __init__(self, sleep_interval=10):
        self.config = {"downloads": {"sleep_interval": sleep_interval}}


@pytest.fixture
def evader(monkeypatch):
    monkeypatch.setattr(evasion, "AppConfig", lambda: _FakeAppConfig(10))
    monkeypatch.setattr(evasion, "sleep", lambda seconds: None)
    return Evader("test")


def test_base_sleep_comes_from_config(evader):
    assert evader.base_sleep_time == 10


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
