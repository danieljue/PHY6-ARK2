"""The builder's whole job is to be permissive about shape and strict about limits.

Every rejection here is a case where a cheerful 'yes' would have produced either an
Elasticsearch error a caller cannot act on, or a scan that hurts the cluster.
"""

import pytest
from common.src import querybuild
from common.src.querybuild import QueryError, build_query


class TestFilters:
    def test_term_single_and_list(self) -> None:
        body = build_query({"term": {"vid_type": "videos"}})
        assert body["query"]["bool"]["must"] == [{"term": {"vid_type": "videos"}}]

        body = build_query({"term": {"channel.channel_id": ["UC1", "UC2"]}})
        assert body["query"]["bool"]["must"] == [
            {"terms": {"channel.channel_id": ["UC1", "UC2"]}}
        ]

    def test_match_is_required_for_text_fields(self) -> None:
        body = build_query({"match": {"title": "valve lash"}})
        assert body["query"]["bool"]["must"] == [{"match": {"title": "valve lash"}}]

    def test_term_on_a_text_field_is_refused(self) -> None:
        """`category` is analysed text: a term query on it matches nothing, quietly."""
        with pytest.raises(QueryError) as err:
            build_query({"term": {"category": "Education"}})
        assert "match" in str(err.value)

    def test_unknown_field_names_what_is_allowed(self) -> None:
        with pytest.raises(QueryError) as err:
            build_query({"term": {"watched": True}})
        assert "watched" in str(err.value) and "player.watched" in str(err.value)

    def test_range_bounds_are_validated(self) -> None:
        body = build_query({"range": {"player.duration": {"gte": 600, "lt": 3600}}})
        assert body["query"]["bool"]["must"] == [
            {"range": {"player.duration": {"gte": 600, "lt": 3600}}}
        ]
        with pytest.raises(QueryError):
            build_query({"range": {"player.duration": {"between": [1, 2]}}})

    def test_bool_needs_a_bool(self) -> None:
        assert build_query({"bool": {"player.watched": False}})["query"]["bool"][
            "must"
        ] == [{"term": {"player.watched": False}}]
        with pytest.raises(QueryError):
            build_query({"bool": {"player.watched": "yes"}})

    def test_exists_and_missing(self) -> None:
        body = build_query({"exists": ["subtitles.name"], "missing": ["media_url"]})
        assert body["query"]["bool"]["must"] == [
            {"exists": {"field": "subtitles.name"}}
        ]
        assert body["query"]["bool"]["must_not"] == [{"exists": {"field": "media_url"}}]

    def test_any_is_a_should_with_minimum_match(self) -> None:
        body = build_query(
            {"any": {"vid_type": ["videos", "shorts"]}, "exists": ["media_url"]}
        )
        assert body["query"]["bool"]["minimum_should_match"] == 1


class TestLimits:
    def test_unfiltered_query_is_refused(self) -> None:
        with pytest.raises(QueryError) as err:
            build_query({})
        assert "unfiltered" in str(err.value)

    def test_unfiltered_aggregation_is_allowed(self) -> None:
        body = build_query({"agg": {"by_type": {"terms": {"field": "vid_type"}}}})
        assert body["query"] == {"match_all": {}}
        assert body["aggregations"]["by_type"]["terms"]["field"] == "vid_type"

    def test_size_is_bounded(self) -> None:
        assert build_query({"exists": ["media_url"], "size": 200})["size"] == 200
        with pytest.raises(QueryError):
            build_query({"exists": ["media_url"], "size": 5000})

    def test_from_is_bounded(self) -> None:
        with pytest.raises(QueryError):
            build_query({"exists": ["media_url"], "from": 10**9})

    def test_sort_is_whitelisted(self) -> None:
        assert build_query(
            {"exists": ["media_url"], "sort": [{"stats.view_count": "desc"}]}
        )["sort"] == [{"stats.view_count": {"order": "desc"}}]
        with pytest.raises(QueryError):
            build_query({"exists": ["media_url"], "sort": [{"title": "asc"}]})
        with pytest.raises(QueryError):
            build_query({"exists": ["media_url"], "sort": [{"published": "sideways"}]})


class TestAggregations:
    def test_terms_size_capped(self) -> None:
        with pytest.raises(QueryError):
            build_query(
                {"agg": {"c": {"terms": {"field": "channel.channel_id", "size": 1000}}}}
            )

    def test_terms_on_text_field_refused(self) -> None:
        with pytest.raises(QueryError):
            build_query({"agg": {"c": {"terms": {"field": "title"}}}})

    def test_date_histogram_interval_validated(self) -> None:
        body = build_query(
            {
                "agg": {
                    "per_month": {
                        "date_histogram": {"field": "published", "interval": "month"}
                    }
                }
            }
        )
        assert (
            body["aggregations"]["per_month"]["date_histogram"]["calendar_interval"]
            == "month"
        )
        with pytest.raises(QueryError):
            build_query(
                {
                    "agg": {
                        "p": {
                            "date_histogram": {
                                "field": "published",
                                "interval": "fortnight",
                            }
                        }
                    }
                }
            )

    def test_metric_and_range_aggs(self) -> None:
        body = build_query(
            {
                "agg": {
                    "views": {"stats": {"field": "stats.view_count"}},
                    "buckets": {
                        "ranges": {
                            "field": "player.duration",
                            "ranges": [{"to": 600}, {"from": 600, "to": 3600}],
                        }
                    },
                }
            }
        )
        assert body["aggregations"]["views"] == {"stats": {"field": "stats.view_count"}}
        assert len(body["aggregations"]["buckets"]["range"]["ranges"]) == 2

    def test_unknown_aggregation_says_what_is_supported(self) -> None:
        with pytest.raises(QueryError) as err:
            build_query({"agg": {"x": {"scripted_metric": {"init_script": "..."}}}})
        assert "scripted_metric" in str(err.value)
        assert "terms" in str(err.value)


class TestSource:
    def test_default_source_is_curated_not_whole_documents(self) -> None:
        body = build_query({"exists": ["media_url"]})
        assert body["_source"] == querybuild.DEFAULT_SOURCE
        assert "description" not in body["_source"]

    def test_requested_source_is_validated(self) -> None:
        body = build_query({"exists": ["media_url"], "source": ["youtube_id", "title"]})
        assert body["_source"] == ["youtube_id", "title"]
        with pytest.raises(QueryError):
            build_query({"exists": ["media_url"], "source": ["nonsense"]})

    def test_raw_omits_source_filter(self) -> None:
        body = build_query({"exists": ["media_url"], "raw": True})
        assert "_source" not in body


class TestShaping:
    DATA = {
        "hits": {
            "total": {"value": 42, "relation": "eq"},
            "hits": [
                {
                    "_id": "abc",
                    "_score": 1.5,
                    "_source": {"youtube_id": "abc", "title": "T"},
                }
            ],
        },
        "aggregations": {"by_type": {"buckets": [{"key": "videos", "doc_count": 3}]}},
    }

    def test_total_is_unwrapped_and_hits_carry_a_link(self) -> None:
        out = querybuild.shape_response(self.DATA, "http://host:8000", {})
        assert out["total"] == 42
        assert out["matched_exactly"] is True
        assert out["hits"][0]["player_url"] == "http://host:8000/video/abc/"
        assert out["hits"][0]["title"] == "T"

    def test_aggregations_pass_through(self) -> None:
        out = querybuild.shape_response(self.DATA, "http://h", {})
        assert out["aggregations"]["by_type"]["buckets"][0]["key"] == "videos"

    def test_raw_mode_keeps_the_document_intact(self) -> None:
        out = querybuild.shape_response(self.DATA, "http://h", {}, raw=True)
        assert out["hits"][0]["_source"]["title"] == "T"
        assert "title" not in out["hits"][0]

    def test_dotted_fields_come_back_dotted(self) -> None:
        """Ask for player.duration, get player.duration -- not a nested dict."""
        data = {
            "hits": {
                "total": {"value": 1, "relation": "eq"},
                "hits": [
                    {
                        "_id": "abc",
                        "_score": 1.0,
                        "_source": {
                            "youtube_id": "abc",
                            "player": {"duration": 3600, "watched": False},
                        },
                    }
                ],
            }
        }
        body = {"_source": ["youtube_id", "player.duration"]}
        out = querybuild.shape_response(data, "http://h", body)
        self_ = out["hits"][0]
        assert self_["player.duration"] == 3600
        assert "player" not in self_

    def test_a_missing_field_reads_as_none_not_a_crash(self) -> None:
        data = {
            "hits": {
                "total": {"value": 1, "relation": "eq"},
                "hits": [{"_id": "a", "_source": {"youtube_id": "a"}}],
            }
        }
        out = querybuild.shape_response(
            data, "http://h", {"_source": ["player.duration"]}
        )
        assert out["hits"][0]["player.duration"] is None

    def test_the_executed_query_is_always_echoed(self) -> None:
        body = {"size": 1}
        assert (
            querybuild.shape_response(self.DATA, "http://h", body)["query_executed"]
            == body
        )


class TestCounting:
    def test_totals_are_exact_not_capped_at_10000(self) -> None:
        """ES counts to 10,000 by default and says 'gte' -- which turns 'how many
        videos lack captions?' into a flat 10,000. Aggregations need the real number."""
        body = build_query({"missing": ["subtitles.name"], "size": 0})
        assert body["track_total_hits"] is True

    def test_size_zero_is_allowed_for_count_only_queries(self) -> None:
        """Aggregations do not need documents; refusing 0 forced callers to fetch 20
        hits they would throw away."""
        assert build_query({"exists": ["media_url"], "size": 0})["size"] == 0


class TestParameterTypes:
    """A parameter that cannot be read is a 400, never a 500.

    ``int()`` on a JSON value reached the view as an unhandled ValueError, so a mistyped
    page size or offset was a server error with a traceback and no explanation.
    """

    @pytest.mark.parametrize("spec", [{"size": "abc"}, {"size": None}, {"from": "1e3"}])
    def test_numeric_parameters_are_refused_not_crashed(self, spec) -> None:
        with pytest.raises(QueryError, match="must be an integer"):
            build_query(spec)

    @pytest.mark.parametrize("key", ["term", "match", "range", "bool", "any"])
    def test_a_filter_block_that_is_not_an_object_is_refused(self, key) -> None:
        with pytest.raises(QueryError, match=key):
            build_query({key: "youtube_id"})

    def test_aggregation_size_is_refused_not_crashed(self) -> None:
        with pytest.raises(QueryError, match="size"):
            build_query(
                {"agg": {"a": {"terms": {"field": "youtube_id", "size": "ten"}}}}
            )
