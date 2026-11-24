"""Escalating randomized throttling for YouTube requests (ported from the PHY6 fork).

Copied out of the 0.4.5 tree with the imports adapted to the 0.6.0 package layout.
`print` is shadowed so the fork's very chatty logging does not flood the container log;
the sleeps it performs are the point, not the noise.
"""

import logging


def print(*args, **kwargs):  # noqa: A001
    """silence the fork's debug output"""
    return None

import random 
from time import sleep 
import math 
from appsettings.src.config import AppConfig

logger = logging.getLogger(__name__)


def throttle_evade(desc=None,min=1,max=3):
    random_sleep_amount = random.uniform(min,max)
    logger.info(f"{desc}: {random_sleep_amount}")
    sleep(random_sleep_amount)

#
class Evader():
    def __init__(self, name="Evader") -> None:
        self.name = name
        self.base_sleep_time =0
        self.update_base_sleep_from_config()
        self.current_penalty=0
        self.failure_penalty = .72
        self.success_reward = 0.25
        self.max_penalty = 7
        self.trend_threshold = 3  # Set your threshold for a significant increasing trend
        self.recent_penalty_changes = []
        self.consecutive_positive_trends = 0
        self.penalty_power_base = 1.7

    def update_base_sleep_from_config(self):
        config_sleep_time = AppConfig().config["downloads"].get("sleep_interval")
        if self.base_sleep_time != config_sleep_time:
            # reset
            logger.info(f"Updating Base Sleep Time to {config_sleep_time}")
            self.base_sleep_time = config_sleep_time
            self.consecutive_positive_trends = 0
            self.current_penalty =0

    def recent_success(self):
        self.current_penalty = max(0, self.current_penalty - self.success_reward)
        
    def recent_failure(self):
        self.current_penalty =min(self.max_penalty, self.current_penalty + self.failure_penalty)

    def penalty_time(self):
        #base_sleep_time = AppConfig().config["downloads"].get("sleep_interval")
        sleep_variance = math.sqrt(abs(self.base_sleep_time))
        max_sleep =  (self.base_sleep_time * (self.penalty_power_base ** self.current_penalty))+sleep_variance
        pt = random.uniform(self.base_sleep_time, max_sleep)
        return pt

    def calculate_derivative(self,changes):
        # Ensure there are enough data points to calculate the derivative
        if len(changes) <= 1:
            return 0
        # Calculate the average derivative of the changes
        return sum(changes[i] - changes[i-1] for i in range(1, len(changes))) / (len(changes) - 1)

    def check_trend(self):
 
        # Add the current penalty change to the list
        self.recent_penalty_changes.append(self.current_penalty)

        # Keep only the last 'trend_threshold' penalty changes
        self.recent_penalty_changes = self.recent_penalty_changes[-self.trend_threshold:]

        # Calculate the average derivative
        average_derivative = self.calculate_derivative(self.recent_penalty_changes)

        # Check if the average derivative is positive (indicating an increasing trend)
        trend_indicator = average_derivative > 0

        # Update the counter for consecutive positive trends
        if trend_indicator:
            self.consecutive_positive_trends += 1
        else:
            self.consecutive_positive_trends = 0

        return trend_indicator, average_derivative

    def evade(self,error_to_report="Could not evade"):
        trend_indicator, average_derivative = self.check_trend()

        if trend_indicator and self.consecutive_positive_trends >= self.trend_threshold:
            logger.warning(f"Warning: There is a significant trend of increasing penalties. Current penalty: {self.current_penalty}. Average derivative: {average_derivative:.2f}")
            raise ValueError(f"{self.name}: {error_to_report}")

        sleep_time = self.penalty_time()
        logger.info(f"Current P:{self.current_penalty}, Avg Penalty Derivative: {average_derivative}.  Sleeping for {sleep_time} in video.py index_new_video")
        sleep(sleep_time)
