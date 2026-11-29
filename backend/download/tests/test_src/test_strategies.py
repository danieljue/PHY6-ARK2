"""Contract tests for the download strategy registry.

`downloads.dl_order` is a stored config value, so the registry's promises are
load-bearing: every strategy class is selectable by name, every topic is
selectable, MetaRandom never delegates to itself, and an absent or unknown name
falls back to upstream FIFO instead of raising mid-run.
"""

import sys

import pytest
from download.src.strategies import (
    STRATEGY_CLASSES,
    MetaRandom,
    Strategy,
    StrategyManager,
    registry,
)
from download.src.strategies.keyword import TitleKeywordBased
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
        assert not isinstance(meta.strategy, MetaRandom)


class _FakeAppConfig:
    def __init__(self, config):
        self.config = config


@pytest.mark.parametrize(
    "config,expected",
    [
        ({"downloads": {"dl_order": "no-such-strategy"}}, "UpstreamFifo"),
        ({"downloads": {"dl_order": None}}, "UpstreamFifo"),
        ({"downloads": {}}, "UpstreamFifo"),
        ({}, "UpstreamFifo"),
    ],
)
def test_get_strategy_resolves_or_falls_back(monkeypatch, config, expected):
    monkeypatch.setattr(registry, "AppConfig", lambda: _FakeAppConfig(config))
    assert StrategyManager().get_strategy().name == expected


def test_get_strategy_honours_a_ready_strategy(monkeypatch):
    monkeypatch.setattr(
        registry,
        "AppConfig",
        lambda: _FakeAppConfig({"downloads": {"dl_order": "car"}}),
    )
    # gensim may or may not be installed where the suite runs; "car" is a
    # word2vec topic, so make readiness explicit instead of environmental
    monkeypatch.setattr(TitleKeywordBased, "available", lambda self: (True, None))
    assert StrategyManager().get_strategy().name == "car"


def test_get_strategy_falls_back_when_the_stored_one_is_unavailable(monkeypatch):
    # a stored dl_order whose strategy lost its dependency must fall back with
    # the reason logged, never raise at download time
    monkeypatch.setattr(
        registry,
        "AppConfig",
        lambda: _FakeAppConfig({"downloads": {"dl_order": "car"}}),
    )
    monkeypatch.setattr(
        TitleKeywordBased, "available", lambda self: (False, "gensim is gone")
    )
    assert StrategyManager().get_strategy().name == "UpstreamFifo"


def test_plain_strategies_are_always_available():
    for name in ("UpstreamFifo", "RandomStrategy"):
        ready, reason = build()[name].available()
        assert (ready, reason) == (True, None)


def test_probe_reports_missing_gensim_in_one_sentence(monkeypatch):
    # no gensim installed: the probe must say so without raising
    monkeypatch.setitem(sys.modules, "gensim", None)
    strategy = TitleKeywordBased(name="probe", keywords=["x"])
    ready, reason = strategy.available()
    assert ready is False
    assert "gensim" in reason
    assert "." not in reason  # one clause, no prose


def test_probe_reports_missing_model_data_in_one_sentence(monkeypatch, tmp_path):
    # gensim present but the 1.6 GB vectors never cached: say that instead
    fake_downloader = type(sys)("gensim.downloader")
    fake_downloader.BASE_DIR = str(tmp_path)
    fake_gensim = type(sys)("gensim")
    fake_gensim.downloader = fake_downloader
    monkeypatch.setitem(sys.modules, "gensim", fake_gensim)
    monkeypatch.setitem(sys.modules, "gensim.downloader", fake_downloader)
    strategy = TitleKeywordBased(name="probe", keywords=["x"])
    ready, reason = strategy.available()
    assert ready is False
    assert "word2vec-google-news-300" in reason
    assert "cached" in reason


def test_probe_reports_ready_when_the_model_is_cached(monkeypatch, tmp_path):
    fake_downloader = type(sys)("gensim.downloader")
    fake_downloader.BASE_DIR = str(tmp_path)
    fake_gensim = type(sys)("gensim")
    fake_gensim.downloader = fake_downloader
    monkeypatch.setitem(sys.modules, "gensim", fake_gensim)
    monkeypatch.setitem(sys.modules, "gensim.downloader", fake_downloader)
    (
        tmp_path / "word2vec-google-news-300" / "word2vec-google-news-300.gz"
    ).parent.mkdir(exist_ok=True)
    (tmp_path / "word2vec-google-news-300" / "word2vec-google-news-300.gz").write_bytes(
        b"stub"
    )
    strategy = TitleKeywordBased(name="probe", keywords=["x"])
    assert strategy.available() == (True, None)


def test_choices_marks_unavailable_strategies_with_the_reason(monkeypatch):
    monkeypatch.setattr(
        TitleKeywordBased, "available", lambda self: (False, "no model data")
    )
    rows = dict(StrategyManager.choices())
    assert "car" in rows
    assert "[unavailable]" in rows["car"]
    assert "no model data" in rows["car"]


def test_meta_random_never_delegates_to_an_unavailable_strategy(monkeypatch):
    monkeypatch.setattr(
        TitleKeywordBased, "available", lambda self: (False, "no model data")
    )
    meta = build()["MetaRandom"]
    for _ in range(50):
        meta._roll()
        assert not isinstance(meta.strategy, TitleKeywordBased)
