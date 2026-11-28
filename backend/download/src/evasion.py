"""Escalating randomized throttling for requests to YouTube.

A fixed sleep interval is both too slow on a healthy run and too fast once
YouTube starts pushing back. `Evader` scales its interval with a penalty that
grows on consecutive failures and decays on success, and raises `ValueError`
when the penalty keeps climbing, so the caller stops the run instead of
hammering a service that is already refusing requests.
"""

import logging
import math
import random
import time
from time import sleep

from appsettings.src.config import AppConfig

logger = logging.getLogger(__name__)


class RunStopped(Exception):
    """The operator asked this run to stop while it was waiting.

    Distinct from ValueError, which means the penalty is climbing: one is an instruction,
    the other is the service pushing back, and the caller treats them differently.
    """


#: How often a pause checks for a stop request. Small enough that pressing stop during a
#: forty-minute pause feels immediate, large enough not to hammer redis for the duration.
STOP_POLL_SECONDS = 5

# how much each failure raises and each success lowers the penalty
FAILURE_PENALTY = 0.72
SUCCESS_REWARD = 0.25
MAX_PENALTY = 7.0
# the interval grows as base * PENALTY_POWER ** penalty
PENALTY_POWER = 1.7
# consecutive rising penalty draws before the caller is told to stop
TREND_THRESHOLD = 3

# A person does not fetch one video every N seconds, all day, without looking up. They
# stop: lunch, a phone call, the end of the evening. A uniform interval is a metronome,
# and a metronome is a signature - so one interval in PAUSE_ONE_IN is drawn from a long
# tail instead. The pause is skipped while the penalty is up, because the widening
# interval is already the response to that and stacking the two would stall the run.
PAUSE_ONE_IN = 8
PAUSE_MIN = 600
PAUSE_MAX = 2700
PAUSE_PENALTY_FLOOR = 0.5


def throttle_evade(desc=None, min_seconds=1, max_seconds=3):
    """Sleep a uniform random interval, then log it."""
    sleep_time = random.uniform(min_seconds, max_seconds)
    logger.info(f"{desc}: {sleep_time:.2f}")
    sleep(sleep_time)


class Evader:
    """Penalty-driven sleep between requests, with a stop signal.

    The penalty is a float in [0, MAX_PENALTY]. `evade()` sleeps a random
    interval between the configured base and base * PENALTY_POWER ** penalty,
    so a healthy run is fast and a failing one widens out.
    """

    def __init__(self, name="Evader", should_stop=None, on_pause=None, clock=None):
        self.name = name
        # Both optional, both about being deaf while asleep: the evader could sit in a
        # forty-minute pause with a stop request already recorded and never look, so the
        # operator's only way out was to wait or restart the worker.
        self.should_stop = should_stop
        self.on_pause = on_pause
        # Monotonic seconds. Injectable so a test can drive the pause without patching the
        # global time module -- replacing time.monotonic process-wide hangs pytest's own
        # timing, which is how this fixture first failed.
        self.clock = clock or time.monotonic
        self.base_sleep_time = 0
        self.update_base_sleep_from_config()
        self.current_penalty = 0
        self.recent_penalty_changes = []
        self.consecutive_positive_trends = 0

    def update_base_sleep_from_config(self):
        """Pick up `downloads.sleep_interval`, resetting the penalty if it changed."""
        config_sleep_time = AppConfig().config["downloads"].get("sleep_interval")
        if self.base_sleep_time != config_sleep_time:
            logger.info(f"Updating Base Sleep Time to {config_sleep_time}")
            self.base_sleep_time = config_sleep_time
            self.consecutive_positive_trends = 0
            self.current_penalty = 0

    def recent_success(self):
        self.current_penalty = max(0, self.current_penalty - SUCCESS_REWARD)

    def recent_failure(self):
        self.current_penalty = min(MAX_PENALTY, self.current_penalty + FAILURE_PENALTY)

    def penalty_time(self):
        """A random interval in [base, base * PENALTY_POWER ** penalty + spread]."""
        # `downloads.sleep_interval` is nullable in the serializer, and upstream's rand_sleep
        # treated a falsy interval as "do not sleep". abs(None) raised TypeError on the second
        # video of every run instead, so honour the old convention rather than crash.
        base = float(self.base_sleep_time or 0)
        if base <= 0:
            return 0.0
        sleep_variance = math.sqrt(base)
        max_sleep = (base * (PENALTY_POWER**self.current_penalty)) + sleep_variance
        return random.uniform(base, max_sleep)

    def calculate_derivative(self, changes):
        """Average step between consecutive penalty samples."""
        if len(changes) <= 1:
            return 0
        return sum(changes[i] - changes[i - 1] for i in range(1, len(changes))) / (
            len(changes) - 1
        )

    def check_trend(self):
        """Record the current penalty and report whether it is trending up."""
        self.recent_penalty_changes.append(self.current_penalty)
        self.recent_penalty_changes = self.recent_penalty_changes[-TREND_THRESHOLD:]
        average_derivative = self.calculate_derivative(self.recent_penalty_changes)
        trend_indicator = average_derivative > 0
        if trend_indicator:
            self.consecutive_positive_trends += 1
        else:
            self.consecutive_positive_trends = 0
        return trend_indicator, average_derivative

    def pause_time(self) -> float:
        """Occasionally stop for far longer than the base interval.

        Returns 0 for the common case. The draw is independent of the penalty so that a
        healthy run still looks like a person leaving the room, which is the whole point:
        evenly spaced requests are as recognisable as no spacing at all.
        """
        if self.current_penalty >= PAUSE_PENALTY_FLOOR:
            return 0.0
        # An explicit 0 means "never", so it must not fall through to the default the
        # way `or` would: a disabled pause that silently sleeps 10 minutes is worse
        # than no knob at all.
        configured = AppConfig().config["downloads"].get("pause_one_in")
        one_in = PAUSE_ONE_IN if configured is None else configured
        if one_in <= 0 or random.random() >= 1.0 / one_in:
            return 0.0
        return random.uniform(PAUSE_MIN, PAUSE_MAX)

    def _sleep_until_stopped(self, sleep_time: float) -> None:
        """Sleep, but notice a stop request instead of sleeping through it.

        A pause drawn from the long tail can be forty minutes. Checking the stop flag only
        between videos meant the button did nothing observable for that long, which reads
        as a broken button rather than a queued instruction.
        """
        deadline = self.clock() + sleep_time
        while True:
            remaining = deadline - self.clock()
            if remaining <= 0:
                return
            if self.should_stop and self.should_stop():
                logger.info("stop requested during a pause - ending the pause")
                raise RunStopped()
            sleep(min(STOP_POLL_SECONDS, remaining))

    def evade(self, error_to_report="Could not evade"):
        """Sleep before the next request, or raise when the penalty keeps climbing."""
        trend_indicator, average_derivative = self.check_trend()
        if trend_indicator and self.consecutive_positive_trends >= TREND_THRESHOLD:
            logger.warning(
                "penalty trend still rising: penalty=%.2f average derivative=%.2f",
                self.current_penalty,
                average_derivative,
            )
            raise ValueError(f"{self.name}: {error_to_report}")

        sleep_time = self.penalty_time()
        pause = self.pause_time()
        if pause:
            sleep_time += pause
            logger.info("stepping away for %.0fs (human pause)", pause)
            if self.on_pause:
                self.on_pause(pause)
        logger.info(
            "Current P:%.2f, Avg Penalty Derivative:%.2f. Sleeping for %.2f",
            self.current_penalty,
            average_derivative,
            sleep_time,
        )
        self._sleep_until_stopped(sleep_time)
