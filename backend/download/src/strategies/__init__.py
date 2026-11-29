"""Download ordering strategies, selected by `downloads.dl_order`.

The stock queue is strict FIFO. This package adds channel-aware (rare/common),
time-based, type-based (shorts/streams), length-based, random and keyword/word2vec
ordering behind a single registry.

Layout:
    base       - Strategy ABC, Elasticsearch hit unwrapping, the available() probe
    fifo       - UpstreamFifo, the fallback order
    timestamp  - timestamp order, crossed with auto_start order
    published  - publish date order
    media_type - streams / shorts / videos first
    duration   - channel rarity and clip length
    random     - random score per queue fetch
    keyword    - TitleKeywordBased, the word2vec ordering
    topics     - keyword topics for the word2vec strategies
    registry   - StrategyManager (dl_order -> instance) and MetaRandom
"""

from download.src.strategies.base import Strategy
from download.src.strategies.registry import (
    STRATEGY_CLASSES,
    MetaRandom,
    StrategyManager,
)

__all__ = ["STRATEGY_CLASSES", "MetaRandom", "Strategy", "StrategyManager"]
