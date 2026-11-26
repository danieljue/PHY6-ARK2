"""One voice at a time towards YouTube.

The worker runs four celery slots, and every task that touches YouTube was free to run
at the same time: the download run pulling a video, the supplement sweep pulling twenty
subtitle tracks, the comment fetcher paginating a thread. Measured on this archive that
produced 429s from the subtitle endpoint while a download was in flight - three streams
from one address, which is the loudest machine signal there is and also the shape of
traffic a person never produces.

Everything that speaks to YouTube takes this gate first, so however many tasks are queued
the traffic leaves as one request sequence with no overlaps. The gate is held per unit of
work (one video, one comment thread), not per run: a long run that holds it for hours
would starve the sweeps, and interleaving between videos is exactly what a person does.

The TTL is the recovery path. A task killed while holding the gate cannot release it, and
the archive should go quiet for half an hour rather than stay silent until someone
notices - short enough to matter, far longer than any single video fetch.
"""

import logging
import time

from common.src.ta_redis import RedisBase

logger = logging.getLogger(__name__)

GATE_KEY = "lock:youtube"
# 40 minutes: longer than any plausible single video fetch, short enough that a task
# killed while holding the gate does not silence the archive for a working day.
DEFAULT_TTL = 2400
DEFAULT_WAIT = 600


class YouTubeGate(RedisBase):
    """exclusive right to talk to YouTube, held for one unit of work"""

    def __init__(self, wait: int = DEFAULT_WAIT, ttl: int = DEFAULT_TTL):
        super().__init__()
        self.wait = wait
        self.ttl = ttl
        # namespaced like every other key in this redis, so two stacks sharing one
        # server cannot gate each other
        self.key = self.NAME_SPACE + GATE_KEY
        self.held = False
        self.waited = 0.0

    def __enter__(self) -> "YouTubeGate":
        started = time.monotonic()
        deadline = started + self.wait
        while True:
            if self.conn.set(self.key, "1", nx=True, ex=self.ttl):
                self.held = True
                self.waited = time.monotonic() - started
                if self.waited > 5:
                    logger.info(
                        "[gate] waited %.0fs for the previous YouTube request to finish",
                        self.waited,
                    )
                return self
            if time.monotonic() >= deadline:
                # Waiting forever looks like a hung task. Give up and let the caller
                # decide; the TTL means the holder cannot keep it forever either.
                logger.info("[gate] still busy after %ss, skipping this slot", self.wait)
                return self
            time.sleep(1)

    def __exit__(self, *exc_info) -> bool:
        if self.held:
            self.conn.delete(self.key)
            self.held = False
        return False

    @property
    def acquired(self) -> bool:
        """True when the gate was actually taken. Always check before doing network work."""
        return self.held
