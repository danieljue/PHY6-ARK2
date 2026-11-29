"""Strategy registry: the mapping from `downloads.dl_order` to a live strategy.

Adding an ordering rule is two edits: write the class against
`strategies.base.Strategy`, then list it in `STRATEGY_CLASSES`. Adding a keyword
topic is one entry in `strategies.topics.TOPICS`. Nothing enumerates strategies
by reflection, so no other file changes.
"""

import logging
import random

from appsettings.src.config import AppConfig
from download.src.strategies.base import Strategy
from download.src.strategies.duration import (
    CommonStrategy,
    RareStrategy,
    SemiLongestStrategy,
    SemiShortestStrategy,
)
from download.src.strategies.fifo import UpstreamFifo
from download.src.strategies.media_type import (
    ShortsStrategy,
    StreamsStrategy,
    VideosStrategy,
)
from download.src.strategies.published import (
    PublishedAscending,
    PublishedDescending,
)
from download.src.strategies.random import RandomStrategy
from download.src.strategies.timestamp import (
    TimestampAscASAsc,
    TimestampAscASDesc,
    TimestampDescASAsc,
    TimestampDescASDesc,
)
from download.src.strategies.topics import build_topic_strategies

logger = logging.getLogger(__name__)

# Ordering is deliberate: upstream FIFO first (it is the fallback), then
# time/type/channel rules, then random. Topics and MetaRandom follow at runtime.
STRATEGY_CLASSES: tuple[type[Strategy], ...] = (
    UpstreamFifo,
    TimestampDescASDesc,
    TimestampAscASDesc,
    TimestampDescASAsc,
    TimestampAscASAsc,
    PublishedDescending,
    PublishedAscending,
    StreamsStrategy,
    ShortsStrategy,
    VideosStrategy,
    RareStrategy,
    CommonStrategy,
    SemiLongestStrategy,
    SemiShortestStrategy,
    RandomStrategy,
)


class StrategyManager:
    """Resolves `downloads.dl_order` to the strategy instance that orders the queue.

    Strategies are stateless apart from MetaRandom's last roll, so one instance
    per process is shared by every caller instead of rebuilding the world per
    video.
    """

    _strategies: dict[str, Strategy] | None = None

    @classmethod
    def build_strategies(cls) -> dict[str, Strategy]:
        """Every selectable strategy, keyed by the name stored in dl_order."""
        if cls._strategies is None:
            strategies = [strategy_class() for strategy_class in STRATEGY_CLASSES]
            strategies.extend(build_topic_strategies())
            # MetaRandom goes last: constructed earlier it would roll against a
            # half-built registry.
            strategies.append(MetaRandom())
            cls._strategies = {strategy.name: strategy for strategy in strategies}
        return cls._strategies

    @classmethod
    def choices(cls) -> list[tuple[str, str]]:
        """(value, label) pairs for a settings picker, placeholder row first.

        A strategy that reports itself unavailable stays listed, with the
        reason in the label, so the operator sees the option and why it is
        closed rather than wondering where it went.
        """
        rows = [("", "-- Download Strategy --")]
        for strategy in cls.build_strategies().values():
            ready, reason = strategy.available()
            if ready:
                rows.append(strategy.get_form_choice())
            else:
                rows.append((strategy.name, f"[unavailable] {strategy.desc}: {reason}"))
        return rows

    def get_strategy(self) -> Strategy:
        """The strategy named by `downloads.dl_order`, or upstream FIFO.

        An unset key (a config that predates dl_order) and a stale name (a
        strategy renamed since the config was saved) both fall back rather than
        raise: ordering is not worth a failed download run. A strategy that
        reports itself unavailable falls back the same way, with the reason
        logged, so a stored dl_order can never turn into a mid-run
        ModuleNotFoundError.
        """
        downloads = (AppConfig().config or {}).get("downloads") or {}
        configured = downloads.get("dl_order")
        strategies = self.build_strategies()
        if configured:
            strategy = strategies.get(configured)
            if strategy is not None:
                ready, reason = strategy.available()
                if ready:
                    return strategy
                logger.warning(
                    "downloads.dl_order %r is unavailable: %s; using %s",
                    configured,
                    reason,
                    UpstreamFifo.__name__,
                )
                return strategies[UpstreamFifo.__name__]
            logger.warning(
                "unknown downloads.dl_order %r, using %s",
                configured,
                UpstreamFifo.__name__,
            )
        return strategies[UpstreamFifo.__name__]


class MetaRandom(Strategy):
    """Orders each download with a randomly chosen strategy.

    The roll happens per `get_next` call, so one queue drains in several
    interleaved orders. MetaRandom excludes itself from its own pool: a delegate
    delegating again would report a strategy that did no ordering. The delegate
    that actually ran is named in the message returned with the row.
    """

    def __init__(self):
        super().__init__()
        self.desc = "random strategy per video"
        self.key: str | None = None
        self.strategy: Strategy | None = None

    def _roll(self) -> None:
        pool = {
            key: strategy
            for key, strategy in StrategyManager.build_strategies().items()
            if not isinstance(strategy, MetaRandom) and strategy.available()[0]
        }
        if not pool:
            raise RuntimeError("MetaRandom has no candidate strategy to delegate to")
        self.key, self.strategy = random.choice(list(pool.items()))

    def get_download_queue(self):
        if self.strategy is None:
            self._roll()
        return self.strategy.get_download_queue()

    def get_next(self, auto_only):
        self._roll()
        logger.debug("%s chose %s", self.name, self.key)
        return self.strategy.get_next(auto_only)
