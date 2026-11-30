"""A hard ceiling on how many videos an hour leave this address.

Spacing alone does not bound volume: a download run that never stops produces the same
few hundred fetches every day, and "a few hundred a day, every day, from one address" is
a different thing from "a person who watched some videos". The evader keeps individual
requests apart and the gate keeps them non-overlapping; this caps the total, which is the
number a rate-limit actually looks at.

The window is a fixed hour rather than a rolling one on purpose. A rolling window would
let a run that is slightly under the cap creep forward forever, which is the same volume
with more bookkeeping; a fixed window resets at the hour and the archive comes back.

When the allowance is spent the caller stops the run and leaves its queue intact. Nothing
is lost, and the next hour's run picks up where this one stopped.
"""

import logging

from common.src.ta_redis import RedisBase

logger = logging.getLogger(__name__)

WINDOW_KEY = "phy6:downloads:window"
#: The fallback when the config document has no `videos_per_hour`. Kept equal to the
#: shipped default (24) so an absent key does not silently throttle twice as hard.
DEFAULT_PER_HOUR = 24


class RateBudget(RedisBase):
    """counts this hour's fetches and says when the allowance is gone"""

    def __init__(self, per_hour: int = DEFAULT_PER_HOUR):
        super().__init__()
        self.per_hour = per_hour
        self.key = self.NAME_SPACE + WINDOW_KEY

    def used(self) -> int:
        """how many videos this hour has already cost"""
        try:
            return int(self.conn.get(self.key) or 0)
        except (ValueError, TypeError):
            return 0

    def take(self, per_hour: int | None = None) -> bool:
        """Count one video against this hour. False means the allowance is spent."""
        allowance = self.per_hour if per_hour is None else per_hour
        if allowance <= 0:
            return True  # 0 means uncapped, so an operator can turn it off

        try:
            count = self.conn.incr(self.key)
            # Re-armed whenever the key has no expiry, not only when the counter is new.
            # Arming it on count == 1 meant one failed EXPIRE -- a dropped connection, a
            # process killed between the two calls -- left a counter with no deadline. It
            # would never roll over, the allowance would stay spent, and the archive would
            # stop downloading for good with nothing in the log to say why.
            if self.conn.ttl(self.key) < 0:
                self.conn.expire(self.key, 3600)
        except Exception as exc:  # noqa: BLE001 - redis trouble must not stop downloads
            logger.info("[budget] could not count this video, allowing it: %s", exc)
            return True

        if count > allowance:
            # Give the count back: refusing a video must not consume allowance, or a
            # paused run would drain the hour it never used.
            try:
                self.conn.decr(self.key)
            except Exception:  # noqa: BLE001
                pass
            logger.info(
                "[budget] hourly allowance spent (%s videos), stopping this run",
                allowance,
            )
            return False
        return True


def next_window_in() -> int:
    """seconds until this window's counter expires, for status output"""
    try:
        budget = RateBudget()
        ttl = budget.conn.ttl(budget.key)
        return max(0, int(ttl)) if ttl and ttl > 0 else 0
    except Exception:  # noqa: BLE001
        return 0
