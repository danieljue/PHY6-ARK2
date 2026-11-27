"""Tests for caption coverage, the caption filter, and queue statistics.

These are the parts that decide what the UI is allowed to claim, so they are tested as
pure functions: no Elasticsearch, no HTTP, just the bodies that would be sent and the
shapes that come back.
"""

from common.src import coverage, queuestats
from common.src.searching import apply_caption_filter, caption_condition


class TestCaptionCondition:
    """the clause for each caption state"""

    @staticmethod
    def test_none_means_no_track():
        """'none' is the absence of a caption track, not an empty one"""
        clause = caption_condition("none")
        assert clause == {
            "bool": {"must_not": [{"exists": {"field": "subtitles.name"}}]}
        }

    @staticmethod
    def test_asr_is_its_own_source():
        """transcribed-here is distinguishable from YouTube's auto captions"""
        assert caption_condition("asr") == {"terms": {"subtitles.source": ["asr"]}}

    @staticmethod
    def test_manual_covers_both_spellings():
        """TA writes 'user' for an upload; 'manual' is what the UI says"""
        assert caption_condition("manual") == {
            "terms": {"subtitles.source": ["user", "manual"]}
        }

    @staticmethod
    def test_source_field_is_not_a_keyword_subfield():
        """subtitles.source is mapped as keyword; asking for .keyword silently matches nothing"""
        clause = caption_condition("auto")
        assert "subtitles.source" in clause["terms"]
        assert "subtitles.source.keyword" not in clause["terms"]

    @staticmethod
    def test_unknown_choice_is_refused():
        """a typo must fail loudly rather than quietly returning everything"""
        try:
            caption_condition("youtube")
        except ValueError as error:
            assert "unknown caption filter" in str(error)
        else:
            raise AssertionError("expected ValueError")


class TestApplyCaptionFilter:
    """the filter has to constrain videos without deleting channels and playlists"""

    @staticmethod
    def _query():
        return {
            "size": 30,
            "query": {"bool": {"must": [{"match": {"title": "valve"}}]}},
        }

    def test_condition_is_the_filter(self):
        """the clause is the caption condition itself, applied as a bool filter"""
        query = apply_caption_filter(self._query(), "asr")
        assert query["query"]["bool"]["filter"][0] == {
            "terms": {"subtitles.source": ["asr"]}
        }

    def test_index_is_never_matched_by_name(self):
        """TA's concrete indices are versioned (ta_video_v2); an _index term never fires"""
        query = apply_caption_filter(self._query(), "none")
        assert "_index" not in str(query["query"]["bool"]["filter"])

    def test_existing_must_is_kept(self):
        """filtering must narrow the search, never replace what was asked for"""
        query = apply_caption_filter(self._query(), "none")
        assert query["query"]["bool"]["must"] == [{"match": {"title": "valve"}}]

    def test_filter_accumulates(self):
        """two calls add two filters instead of overwriting the first"""
        query = apply_caption_filter(self._query(), "auto")
        apply_caption_filter(query, "none")
        assert len(query["query"]["bool"]["filter"]) == 2


class TestCoverage:
    """what the coverage numbers mean"""

    @staticmethod
    def _response():
        return {
            "hits": {"total": {"value": 1000}},
            "aggregations": {
                "captioned": {
                    "doc_count": 750,
                    # ES puts a filter agg's sub-aggregations beside doc_count. Nesting
                    # them under "aggs" here would reproduce the bug in the test.
                    "by_source": {
                        "buckets": [
                            {"key": "auto", "doc_count": 700},
                            {"key": "asr", "doc_count": 60},
                            {"key": "user", "doc_count": 40},
                        ]
                    },
                },
                "silent": {"doc_count": 250},
            },
        }

    def test_percent_is_coverage_not_quality(self):
        """percent counts any track at all, so it must match captioned over total"""
        shaped = coverage.shape_coverage(self._response())
        assert shaped["percent"] == 75.0
        assert shaped["captioned"] == 750
        assert shaped["silent"] == 250

    def test_sources_are_separate_buckets(self):
        """the answer has to say which kind, or coverage is a meaningless number"""
        shaped = coverage.shape_coverage(self._response())
        assert shaped["by_source"]["auto"] == 700
        assert shaped["asr"] == 60

    def test_empty_archive_does_not_divide_by_zero(self):
        """a channel with no videos returns zeros, not a crash"""
        shaped = coverage.shape_coverage(
            {"hits": {"total": {"value": 0}}, "aggregations": {}}
        )
        assert shaped == {
            "videos": 0,
            "captioned": 0,
            "silent": 0,
            "percent": 0.0,
            "by_source": {},
            "asr": 0,
            "note": "a video with two tracks counts in both source buckets",
        }

    def test_channel_filter_goes_into_the_body(self):
        """asking about one channel filters the aggregation, not the response"""
        body = coverage.coverage_body(channel_id="UC123")
        assert {"term": {"channel.channel_id": "UC123"}} in body["query"]["bool"][
            "filter"
        ]

    def test_archive_query_has_no_filter(self):
        """no channel means the whole archive"""
        body = coverage.coverage_body()
        assert body["query"]["bool"]["filter"] == []


class TestQueueStats:
    """the queue summary has to survive a six-figure backlog"""

    @staticmethod
    def _response():
        return {
            "hits": {"total": {"value": 242157}},
            "aggregations": {
                "by_status": {
                    "buckets": [
                        {"key": "pending", "doc_count": 242000},
                        {"key": "ignore", "doc_count": 157},
                    ]
                },
                "by_channel": {
                    "buckets": [{"key": "UC8uf_zVTV63l1-uRSx6XbnQ", "doc_count": 900}]
                },
                "by_type": {
                    "buckets": [
                        {"key": "videos", "doc_count": 214258},
                        {"key": "streams", "doc_count": 7905},
                    ]
                },
                "bumped": {"doc_count": 809},
                "no_priority": {"doc_count": 241000},
            },
        }

    def test_channel_buckets_keep_the_id(self):
        """ta_download stores channel_name as unaggregatable text; the id is the bucket"""
        shaped = queuestats.shape_stats(self._response())
        assert shaped["top_channels"][0]["channel_id"] == "UC8uf_zVTV63l1-uRSx6XbnQ"
        assert shaped["by_type"]["streams"] == 7905

    def test_counts_survive_large_numbers(self):
        """242,157 is a real queue size, not a test artefact"""
        shaped = queuestats.shape_stats(self._response())
        assert shaped["total"] == 242157
        assert shaped["pending"] == 242000
        assert shaped["bumped"] == 809

    def test_rules_are_reported(self):
        """the page needs to say which rule promoted what"""
        rules = {
            "hits": {
                "hits": [
                    {
                        "_source": {
                            "label": "example-talks",
                            "field": "title",
                            "match": "phrase",
                            "value": "LET'S TALK",
                            "priority": 300,
                            "enabled": True,
                        }
                    }
                ]
            }
        }
        shaped = queuestats.shape_stats(self._response(), rules)
        assert shaped["rules"][0]["label"] == "example-talks"
        assert shaped["rules"][0]["priority"] == 300

    def test_missing_rule_index_does_not_blank_the_numbers(self):
        """rules are decoration; a missing index must not hide the queue"""
        shaped = queuestats.shape_stats(self._response(), None)
        assert shaped["rules"] == []
        assert shaped["total"] == 242157

    def test_bump_floor_matches_the_priority_mechanism(self):
        """promotion is an epoch-second value; the floor must sit above every rule"""
        body = queuestats.stats_body()
        bumped = body["aggs"]["bumped"]["filter"]["range"]["dl_priority"]["gte"]
        assert bumped == 1_000_000_000
