"""Contract tests for the download strategy registry.

`downloads.dl_order` is a stored config value, so the registry's promises are
load-bearing: every strategy class is selectable by name, every topic is
selectable, MetaRandom never delegates to itself, and an absent or unknown name
falls back to upstream FIFO instead of raising mid-run.
"""

import pytest

from download.src.strategies import (
    STRATEGY_CLASSES,
    MetaRandom,
    Strategy,
    StrategyManager,
)
from download.src.strategies import registry
from download.src.strategies.topics import TOPICS


def build():
    return StrategyManager.build_strategies()


def test_registry_holds_classes_topics_and_meta_random():
    strategies = build()
    assert len(strategies) == len(STRATEGY_CLASSES) + len(TOPICS) + 1


def test_every_listed_class_is_registered_and_is_a_strategy():
    strategies = build()
    for strategy_class in STRATEGY_CLASSES:
        assert issubclass(strategy_class, Strategy)
        assert strategy_class.__name__ in strategies


def test_every_topic_is_selectable():
    strategies = build()
    for entry in TOPICS:
        assert entry[0] in strategies


def test_names_are_unique_and_instances_answer_to_their_key():
    for name, strategy in build().items():
        assert strategy.name == name
        assert strategy.desc


def test_meta_random_never_delegates_to_itself():
    meta = build()["MetaRandom"]
    assert isinstance(meta, MetaRandom)
    for _ in range(50):
        meta._roll()
        assert not isinstance(meta.strat, MetaRandom)


class _FakeAppConfig:
    def __init__(self, config):
        self.config = config


@pytest.mark.parametrize(
    "config,expected",
    [
        ({"downloads": {"dl_order": "car"}}, "car"),
        ({"downloads": {"dl_order": "no-such-strategy"}}, "UpstreamFifo"),
        ({"downloads": {"dl_order": None}}, "UpstreamFifo"),
        ({"downloads": {}}, "UpstreamFifo"),
        ({}, "UpstreamFifo"),
    ],
)
def test_get_strategy_resolves_or_falls_back(monkeypatch, config, expected):
    monkeypatch.setattr(registry, "AppConfig", lambda: _FakeAppConfig(config))
    assert StrategyManager().get_strategy().name == expected
