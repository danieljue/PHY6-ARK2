"""A scan that stopped early must say so.

Silent truncation is the worst failure mode in this codebase: a partial result set looks
exactly like a complete one, and the caller writes it somewhere authoritative.
"""

import importlib

import pytest

es_connect = importlib.import_module("common.src.es_connect")
index_setup = importlib.import_module("appsettings.src.index_setup")


class _FakeWrap:
    """Stand-in for ElasticWrap: replays prepared (body, status) pairs."""

    replies: list = []

    def __init__(self, path):
        self.path = path

    def get(self, **kwargs):
        return self.replies.pop(0)

    def post(self, data=None, timeout=None):
        return self.replies.pop(0)


@pytest.fixture
def fake_es(monkeypatch):
    def install(replies):
        _FakeWrap.replies = list(replies)
        monkeypatch.setattr(es_connect, "ElasticWrap", _FakeWrap)
        monkeypatch.setattr(index_setup, "ElasticWrap", _FakeWrap)
        return _FakeWrap

    return install


def _paginate(**kwargs):
    pager = es_connect.IndexPaginate(
        "ta_subtitle", {"query": {"match_all": {}}}, **kwargs
    )
    pager.data["pit"] = {"id": "fake", "keep_alive": "1m"}
    pager.data["size"] = 2
    return pager


HIT = {"_source": {"youtube_id": "a"}, "sort": [1]}


class TestAScanThatFailsReportsIt:
    def test_a_circuit_breaker_is_not_an_empty_index(self, fake_es):
        """429 with no hits used to read as "end of index"."""
        fake_es([({"error": {"type": "circuit_breaking_exception"}}, 429)])

        with pytest.raises(ValueError) as failure:
            _paginate().run_loop()

        assert "429" in str(failure.value)
        assert "ta_subtitle" in str(failure.value)

    def test_a_failure_after_a_successful_page_still_raises(self, fake_es):
        """The dangerous case: the dump is not empty, so nothing looks wrong."""
        fake_es([({"hits": {"hits": [HIT]}}, 200), ({"error": "boom"}, 503)])

        with pytest.raises(ValueError):
            _paginate().run_loop()

    def test_a_missing_index_is_an_empty_index(self, fake_es):
        """A first run against an index that was never created is not an error."""
        body = {"error": {"type": "index_not_found_exception"}, "status": 404}
        fake_es([(body, 404)])

        assert _paginate().run_loop() == []

    def test_a_complete_scan_returns_every_page(self, fake_es):
        fake_es(
            [
                ({"hits": {"hits": [HIT]}}, 200),
                (
                    {"hits": {"hits": [{"_source": {"youtube_id": "b"}, "sort": [2]}]}},
                    200,
                ),
                ({"hits": {"hits": []}}, 200),
            ]
        )

        assert _paginate().run_loop() == [
            {"youtube_id": "a"},
            {"youtube_id": "b"},
        ]


def _stub_index():
    class _Stub(index_setup.ElasticIndex):
        def __init__(self):
            pass

        @property
        def index_namespace(self):
            return "ta_subtitle"

    return _Stub()


class TestReindexIsJudgedByItsResult:
    """200 with failures/timed_out is a partial copy, and the caller deletes the old
    index right afterwards."""

    def test_a_reported_failure_raises(self, fake_es):
        fake_es(
            [({"failures": [{"cause": {"type": "mapper_parsing_exception"}}]}, 200)]
        )

        with pytest.raises(ValueError) as failure:
            _stub_index().reindex(new_version=3, removed_fields=set())

        assert "incomplete" in str(failure.value)

    def test_a_timeout_raises(self, fake_es):
        fake_es([({"timed_out": True, "created": 10, "total": 10}, 200)])

        with pytest.raises(ValueError):
            _stub_index().reindex(new_version=3, removed_fields=set())

    def test_a_short_count_raises(self, fake_es):
        """No failures listed, but not every document arrived either."""
        fake_es([({"timed_out": False, "created": 9, "total": 10}, 200)])

        with pytest.raises(ValueError) as failure:
            _stub_index().reindex(new_version=3, removed_fields=set())

        assert "9 of 10" in str(failure.value)

    def test_a_complete_reindex_passes(self, fake_es):
        fake_es(
            [({"created": 10, "total": 10, "failures": [], "timed_out": False}, 200)]
        )

        _stub_index().reindex(new_version=3, removed_fields={"gone"})

    def test_an_empty_index_reindexes_cleanly(self, fake_es):
        """0 of 0 is complete, not a short count."""
        fake_es([({"created": 0, "total": 0, "failures": []}, 200)])

        _stub_index().reindex(new_version=3, removed_fields=set())


class TestAnIndexThatWasNeverCreated:
    """A fresh install scans indexes that do not exist yet.

    run_loop tolerates that, and get_pit used to raise before the loop was reached --
    so the two entry points disagreed and the first poll of the transcription queue on a
    new install was an exception instead of an empty result.
    """

    def test_get_results_returns_empty_without_scanning(self, fake_es):
        body = {"error": {"type": "index_not_found_exception"}, "status": 404}
        fake = fake_es([(body, 404)])
        pager = es_connect.IndexPaginate("ta_asr_queue", {}, size=50)

        assert pager.get_results() == []
        assert pager.empty_index is True
        # the pit never opened, so no search was issued: the only prepared reply is spent
        assert fake.replies == []

    def test_a_real_failure_opening_the_pit_still_raises(self, fake_es):
        fake_es([({"error": {"type": "security_exception"}}, 403)])
        pager = es_connect.IndexPaginate("ta_video", {}, size=50)

        with pytest.raises(ValueError) as failure:
            pager.get_results()

        assert "403" in str(failure.value)
