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
from time import sleep

from appsettings.src.config import AppConfig

logger = logging.getLogger(__name__)

# how much each failure raises and each success lowers the penalty
FAILURE_PENALTY = 0.72
SUCCESS_REWARD = 0.25
MAX_PENALTY = 7.0
# the interval grows as base * PENALTY_POWER ** penalty
PENALTY_POWER = 1.7
# consecutive rising penalty draws before the caller is told to stop
TREND_THRESHOLD = 3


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

    def __init__(self, name="Evader"):
        self.name = name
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
        sleep_variance = math.sqrt(abs(self.base_sleep_time))
        max_sleep = (self.base_sleep_time * (PENALTY_POWER**self.current_penalty)) + sleep_variance
        return random.uniform(self.base_sleep_time, max_sleep)

    def calculate_derivative(self, changes):
        """Average step between consecutive penalty samples."""
        if len(changes) <= 1:
            return 0
        return sum(changes[i] - changes[i - 1] for i in range(1, len(changes))) / (len(changes) - 1)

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
        logger.info(
            "Current P:%.2f, Avg Penalty Derivative:%.2f. Sleeping for %.2f",
            self.current_penalty,
            average_derivative,
            sleep_time,
        )
        sleep(sleep_time)
