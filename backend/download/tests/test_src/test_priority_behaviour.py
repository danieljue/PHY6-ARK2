"""What the priority tier promises the download loop, and what it must refuse.

The tier is the difference between "the strategy decides" and "the operator said now".
Every claim here is one the loop relies on: an explicit bump outranks everything and runs
even in an auto-only run, a keyword rule only reorders the pool the run may already touch,
a parked or failed row is never promoted, and the queue panel and the engine agree on
where a bump starts.

No Elasticsearch: ``ElasticWrap`` and ``update_by_query`` are replaced at the module
boundary and every query body an operator would be affected by is read back out.
"""

import json

import pytest
from common.src import queuestats
from download.src import priority
from download.src.priority import BUMP_FLOOR, PriorityBump, PriorityQueue, QueueRules


class _Call:
    """One wrapped path. Records the verb and the body, answers from the fake."""

    def __init__(self, es, path):
        self.es = es
        self.path = path

    def get(self, data=False, timeout=10, print_error=True):
        self.es.calls.append(("get", self.path, data))
        return self.es.on_get(self.path, data)

    def post(self, data=None, ndjson=False, timeout=None):
        self.es.calls.append(("post", self.path, data))
        if self.path.endswith("_search"):
            return self.es.on_search(self.path, data)
        if "_bulk" in self.path:
            if self.es.bulk_reply is not None:
                return self.es.bulk_reply
            # Elasticsearch answers one item per action, in request order
            actions = len(str(data or "").strip().splitlines()) // 2
            return ({"items": [{"update": {"status": 200}}] * actions}, 200)
        if "_update_by_query" in self.path:
            return self.es.update_reply
        return self.es.doc_reply

    def put(self, data=None, **kwargs):
        self.es.calls.append(("put", self.path, data))
        return self.es.doc_reply

    def delete(self, refresh=False):
        self.es.calls.append(("delete", self.path, refresh))
        return self.es.doc_reply


class _FakeES:
    """The Elasticsearch surface these classes use, with the bodies kept for inspection."""

    def __init__(self, searches=None):
        self.calls = []
        self.searches = list(searches or [])
        self.bulk_reply = None
        self.update_reply = ({"updated": 0, "failures": []}, 200)
        self.doc_reply = ({"_id": "x", "result": "created"}, 201)

    def wrap(self, path):
        return _Call(self, path)

    def on_get(self, path, data):
        if path.endswith("_mapping"):
            return (
                {"ta_download_v2": {"mappings": {"properties": {"dl_priority": {}}}}},
                200,
            )
        if data:
            return ({"hits": {"hits": []}}, 200)
        return ({"error": "not found"}, 404)

    def on_search(self, path, data):
        if self.searches:
            return self.searches.pop(0), 200
        return ({"hits": {"hits": []}}, 200)

    def queries(self):
        """every search body posted, in the order the module posted it"""
        return [
            data
            for verb, path, data in self.calls
            if verb == "post" and path.endswith("_search")
        ]


@pytest.fixture
def es(monkeypatch):
    """install a recording fake; mapping is already declared, so no ES is touched"""
    fake = _FakeES()

    def install(searches=None):
        fake.searches = list(searches or [])
        monkeypatch.setattr(priority, "ElasticWrap", fake.wrap)
        monkeypatch.setattr(priority, "_MAPPING_OK", True)
        return fake

    return install


def _must(query):
    return query["query"]["bool"]["must"]


def _priority_range(must_list):
    return next(
        clause["range"]["dl_priority"] for clause in must_list if "range" in clause
    )


def _has_auto_start(must_list):
    return {"term": {"auto_start": {"value": True}}} in must_list


HIT = {
    "_source": {"youtube_id": "a" * 11, "dl_priority": BUMP_FLOOR, "auto_start": False}
}


class TestTheAutoRunStaysInsideItsOwnPool:
    def test_auto_only_narrows_the_rule_tier_to_auto_start_rows(self, es):
        fake = es()
        PriorityQueue().get_next(auto_only=True)

        bump_tier, rule_tier = fake.queries()
        assert not _has_auto_start(
            _must(bump_tier)
        ), "a bump is an order and must not depend on auto_start"
        assert _has_auto_start(_must(rule_tier))

    def test_a_full_run_is_not_narrowed(self, es):
        fake = es()
        PriorityQueue().get_next(auto_only=False)

        bump_tier, rule_tier = fake.queries()
        assert not _has_auto_start(_must(bump_tier))
        assert not _has_auto_start(_must(rule_tier))

    def test_the_auto_start_term_sits_after_the_pending_and_range_terms(self, es):
        """ES does not care about clause order, but the next reader does: the pool is
        defined first and narrowed last, and a rewrite that moves the term reads as if
        auto_start were the scope rather than a filter on it"""
        fake = es()
        PriorityQueue().get_next(auto_only=True)

        rule_must = _must(fake.queries()[1])
        names = [next(iter(clause)) for clause in rule_must]
        assert names == ["term", "range", "term"]
        assert _has_auto_start([rule_must[-1]])


class TestTheTwoTiers:
    def test_a_bumped_row_runs_first_and_alone(self, es):
        """an operator bump is unconditional: an auto-only run must still do it"""
        fake = es(searches=[{"hits": {"hits": [HIT]}}])
        item, message = PriorityQueue().get_next(auto_only=True)

        assert item["youtube_id"] == "a" * 11
        assert message.startswith("priority ")
        assert (
            len(fake.queries()) == 1
        ), "the rule tier is not asked once a bump answers"

    def test_the_tiers_partition_the_priority_range(self, es):
        """the boundary is where a bump stops being a bump - no value in two tiers and
        none in neither, or a row would run twice or never"""
        fake = es()
        PriorityQueue().get_next(auto_only=False)

        bump_range = _priority_range(_must(fake.queries()[0]))
        rule_range = _priority_range(_must(fake.queries()[1]))
        assert bump_range["gte"] == BUMP_FLOOR
        assert rule_range["gt"] == 0
        assert rule_range["lt"] == BUMP_FLOOR

    def test_the_largest_bump_wins_then_the_oldest(self, es):
        fake = es()
        PriorityQueue().get_next(auto_only=False)

        for query in fake.queries():
            assert query["sort"][0] == {
                "dl_priority": {"order": "desc", "missing": "_last"}
            }
            assert query["sort"][1] == {"timestamp": {"order": "asc"}}

    def test_a_failed_or_parked_row_is_never_promoted(self, es):
        """a row carrying `message` failed once, and a parked row was deferred on
        purpose: promoting either turns a decision into a retry loop"""
        fake = es()
        PriorityQueue().get_next(auto_only=False)

        for query in fake.queries():
            must_not = query["query"]["bool"]["must_not"]
            assert {"exists": {"field": "message"}} in must_not
            assert {"term": {"phy6_parked": True}} in must_not

    def test_an_empty_queue_is_a_miss_not_an_error(self, es):
        es()
        assert PriorityQueue().get_next(auto_only=True) == (False, "empty")

    def test_a_failed_query_degrades_instead_of_raising(self, monkeypatch, es):
        fake = es()
        fake.on_search = lambda path, data: ({"error": "boom"}, 500)
        assert PriorityQueue().get_next(auto_only=True) == (
            False,
            "priority query failed",
        )

    def test_no_mapping_means_no_query_at_all(self, monkeypatch):
        """a mapping problem must cost the priority tier, never the run"""
        monkeypatch.setattr(priority, "_MAPPING_OK", False)
        monkeypatch.setattr(priority, "ensure_mapping", lambda: False)
        monkeypatch.setattr(
            priority, "ElasticWrap", lambda path: pytest.fail(f"asked ES for {path}")
        )

        assert PriorityQueue().get_next(auto_only=True) == (
            False,
            "priority mapping unavailable",
        )


class TestBumpStamps:
    def test_a_bump_is_stamped_above_every_rule_value(self, monkeypatch):
        monkeypatch.setattr(priority.time, "time", lambda: 1_700_000_000.0)

        assert priority.bump_value() == 1_700_000_000_000
        assert priority.bump_value() >= BUMP_FLOOR

    def test_two_bumps_in_one_second_are_still_ordered(self, monkeypatch):
        """millisecond stamps are why 'move A to top, then B' keeps B first"""
        stamps = iter([1_700_000_000.0, 1_700_000_000.5])
        monkeypatch.setattr(priority.time, "time", lambda: next(stamps))

        assert priority.bump_value() - priority.bump_value() == -500

    def test_an_explicit_value_passes_through(self):
        """keyword rules hand out small ints; that must not be re-stamped"""
        assert priority.bump_value(300) == 300


class TestPriorityBumpWrites:
    def _bump(self, es):
        fake = es()
        return PriorityBump(), fake

    def _bulk_lines(self, fake):
        body = fake.calls[-1][2]
        return [json.loads(line) for line in body.strip().splitlines()]

    def test_the_first_id_in_the_list_gets_the_largest_stamp(self, monkeypatch, es):
        """the caller's order is the order; a set would lose it"""
        monkeypatch.setattr(priority.time, "time", lambda: 1_700_000_000.0)
        bump, fake = self._bump(es)

        assert bump.by_ids(["a" * 11, "b" * 11]) == 2

        actions, scripts = self._bulk_lines(fake)[0::2], self._bulk_lines(fake)[1::2]
        assert actions == [
            {"update": {"_index": "ta_download", "_id": "a" * 11}},
            {"update": {"_index": "ta_download", "_id": "b" * 11}},
        ]
        first, second = (script["script"]["params"]["value"] for script in scripts)
        assert first > second >= BUMP_FLOOR

    def test_download_now_makes_the_row_an_auto_download(self, monkeypatch, es):
        monkeypatch.setattr(priority.time, "time", lambda: 1_700_000_000.0)
        bump, fake = self._bump(es)

        bump.by_ids(["a" * 11], download_now=True)
        script = self._bulk_lines(fake)[1]["script"]["source"]

        assert "auto_start = true" in script
        assert "status = 'pending'" in script
        assert "message = null" in script

    def test_a_plain_bump_leaves_the_row_where_it_is(self, monkeypatch, es):
        monkeypatch.setattr(priority.time, "time", lambda: 1_700_000_000.0)
        bump, fake = self._bump(es)

        bump.by_ids(["a" * 11], download_now=False)
        script = self._bulk_lines(fake)[1]["script"]["source"]

        assert script.strip() == "ctx._source.dl_priority = params.value;"

    def test_an_id_that_could_steer_the_bulk_body_is_dropped(self, monkeypatch, es):
        """the body is NDJSON: a quote or a newline in an id appends an action"""
        monkeypatch.setattr(priority.time, "time", lambda: 1_700_000_000.0)
        bump, fake = self._bump(es)

        assert bump.by_ids(['a"b\nc', "a" * 11]) == 1
        assert len(self._bulk_lines(fake)) == 2, "one action, one script"

    def test_nothing_writable_means_no_request(self, monkeypatch, es):
        bump, fake = self._bump(es)

        assert bump.by_ids(["bad id"]) == 0
        assert fake.calls == []

    def test_a_bulk_error_counts_every_item(self, monkeypatch, es):
        monkeypatch.setattr(priority.time, "time", lambda: 1_700_000_000.0)
        bump, fake = self._bump(es)
        fake.bulk_reply = (
            {
                "items": [
                    {"update": {"status": 200}},
                    {"update": {"error": {"type": "x"}}},
                ]
            },
            200,
        )

        assert bump.by_ids(["a" * 11, "b" * 11]) == 1

    def test_clear_only_touches_rows_that_carry_a_priority(self, monkeypatch, es):
        """clearing the whole pending queue must not rewrite 240k docs to change none"""
        recorded = []
        monkeypatch.setattr(
            priority,
            "update_by_query",
            lambda path, data, label: (recorded.append(data) or (7, False)),
        )
        bump, _fake = self._bump(es)

        assert bump.clear({"match_all": {}}) == 7

        assert recorded[0]["query"] == {"range": {"dl_priority": {"gt": 0}}}
        assert recorded[0]["script"]["source"].strip() == "ctx._source.dl_priority = 0;"

    def test_clear_keeps_the_filter_it_was_given(self, monkeypatch, es):
        recorded = []
        monkeypatch.setattr(
            priority,
            "update_by_query",
            lambda path, data, label: (recorded.append(data) or (2, False)),
        )
        bump, _fake = self._bump(es)
        scope = {"term": {"channel_id": {"value": "c" * 11}}}

        bump.clear(scope)

        assert recorded[0]["query"]["bool"]["must"] == [
            scope,
            {"range": {"dl_priority": {"gt": 0}}},
        ]


class TestQueueRules:
    def _rules(self, es):
        fake = es()
        return QueueRules(), fake

    def test_save_normalises_the_document_and_names_the_path(self, es):
        rules, fake = self._rules(es)

        rule_id = rules.save({"field": "title", "value": "welding"})

        verb, path, payload = fake.calls[-1]
        assert (verb, path) == ("post", f"phy6_queue_rule/_doc/{rule_id}?refresh=true")
        assert payload == {
            "label": "",
            "field": "title",
            "match": "phrase",
            "value": "welding",
            "priority": 100,
            "enabled": True,
        }

    def test_save_keeps_the_id_it_was_given(self, es):
        rules, fake = self._rules(es)

        assert rules.save({"field": "title", "value": "x"}, "TA_rule-1") == "TA_rule-1"
        assert fake.calls[-1][1].startswith("phy6_queue_rule/_doc/TA_rule-1")

    @pytest.mark.parametrize(
        "rule",
        [
            {"field": "description", "value": "x"},  # no path in the mapping
            {"field": "title", "value": "  "},  # matches everything
            {"field": "title", "match": "fuzzy", "value": "x"},
        ],
    )
    def test_a_rule_that_cannot_match_is_refused_before_it_is_written(self, es, rule):
        rules, fake = self._rules(es)

        with pytest.raises(ValueError):
            rules.save(rule)
        assert fake.calls == []

    def test_a_rejected_write_is_not_reported_as_saved(self, es):
        rules, fake = self._rules(es)
        fake.doc_reply = ({"error": "mapping explosion"}, 500)

        with pytest.raises(ValueError):
            rules.save({"field": "title", "value": "x"})

    def test_delete_refuses_an_id_that_is_a_path(self, es):
        rules, fake = self._rules(es)

        with pytest.raises(ValueError):
            rules.delete("x/../../ta_video")
        assert fake.calls == []

    def test_delete_addresses_one_document(self, es):
        rules, fake = self._rules(es)

        rules.delete("TA_rule-1")
        assert fake.calls[-1] == ("delete", "phy6_queue_rule/_doc/TA_rule-1", True)

    def test_list_returns_the_id_with_the_source_and_survives_a_missing_index(self, es):
        rules, fake = self._rules(es)
        fake.on_search = lambda path, data: (
            {"hits": {"hits": [{"_id": "r1", "_source": {"label": "mig"}}]}},
            200,
        )
        assert rules.list_rules() == [{"label": "mig", "id": "r1"}]

        fake.on_search = lambda path, data: ({"error": "no index"}, 404)
        assert rules.list_rules() == []

    def test_apply_runs_enabled_rules_only_and_adds_up_the_matches(
        self, monkeypatch, es
    ):
        rules, fake = self._rules(es)
        fake.on_search = lambda path, data: (
            {
                "hits": {
                    "hits": [
                        {
                            "_id": "r1",
                            "_source": {
                                "label": "welding",
                                "field": "title",
                                "match": "phrase",
                                "value": "welding",
                                "priority": 300,
                                "enabled": True,
                            },
                        },
                        {
                            "_id": "r2",
                            "_source": {
                                "label": "paused",
                                "field": "title",
                                "value": "paused",
                                "priority": 900,
                                "enabled": False,
                            },
                        },
                    ]
                }
            },
            200,
        )
        applied = []
        monkeypatch.setattr(
            priority,
            "update_by_query",
            lambda path, data, label: (applied.append((label, data)) or (4, False)),
        )

        result = rules.apply()

        assert [entry["rule"] for entry in result["rules"]] == ["welding"]
        assert result["total_matched"] == 4
        assert result["partial"] is False
        assert len(applied) == 1
        assert applied[0][1]["script"]["params"] == {"p": 300}

    @pytest.mark.parametrize(
        "rule,expected",
        [
            (
                {"field": "title", "value": "barrel nut"},
                {"match_phrase": {"title": {"query": "barrel nut"}}},
            ),
            (
                {"field": "title", "match": "regex", "value": "barrel.*nut"},
                {
                    "regexp": {
                        "title.keyword": {
                            "value": "barrel.*nut",
                            "case_insensitive": True,
                        }
                    }
                },
            ),
            (
                {"field": "youtube_id", "value": "a" * 11},
                {"term": {"youtube_id": {"value": "a" * 11}}},
            ),
        ],
    )
    def test_a_rule_queries_the_path_the_mapping_actually_has(
        self, monkeypatch, es, rule, expected
    ):
        """the wrong path is not an error in ES, it is a rule that silently never
        matches - which reads exactly like 'this channel has no such videos'"""
        rules, fake = self._rules(es)
        stored = dict(rule, label="r", priority=10, enabled=True)
        fake.on_search = lambda path, data: (
            {"hits": {"hits": [{"_id": "r1", "_source": stored}]}},
            200,
        )
        captured = []
        monkeypatch.setattr(
            priority,
            "update_by_query",
            lambda path, data, label: (captured.append(data) or (0, False)),
        )

        rules.apply()

        assert captured[0]["query"]["bool"]["must"][1] == expected

    def test_reset_zeroes_the_rule_tier_and_leaves_bumps_alone(self, monkeypatch, es):
        rules, _fake = self._rules(es)
        captured = []
        monkeypatch.setattr(
            priority,
            "update_by_query",
            lambda path, data, label: (captured.append(data) or (5, True)),
        )

        assert rules.reset_rule_tier() == 5
        assert rules.partial is True
        assert captured[0]["query"]["bool"]["must"] == [
            {"range": {"dl_priority": {"gt": 0, "lt": BUMP_FLOOR}}}
        ]


class TestTheBoundaryIsShared:
    def test_the_queue_panel_counts_a_row_as_bumped_exactly_when_the_engine_runs_it(
        self, es
    ):
        """the panel's 'bumped' number and the engine's tier 1 are the same question
        asked twice; one boundary drifted means the page reports work that never runs"""
        fake = es()
        PriorityQueue().get_next(auto_only=False)

        panel = queuestats.stats_body()["aggs"]["bumped"]["filter"]["range"][
            "dl_priority"
        ]
        engine = _priority_range(_must(fake.queries()[0]))
        rule_tier = _priority_range(_must(fake.queries()[1]))

        assert panel["gte"] == engine["gte"] == queuestats.BUMP_FLOOR
        assert rule_tier["lt"] == panel["gte"]
