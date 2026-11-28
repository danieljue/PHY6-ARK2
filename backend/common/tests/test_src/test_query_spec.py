"""The filter whitelist is the mapping's, not a second opinion.

A term filter on a field mapped ``index: false`` does not answer "no results": it makes
Elasticsearch refuse the whole query, which the endpoint reported as a 502. These tests
hold the builder to ``index_mapping.json`` so the two cannot drift apart again.
"""

import json
from pathlib import Path

import pytest
from common.src import querybuild
from common.src.querybuild import QueryError, build_query
from django.conf import settings

#: Fields the video index stores without indexing. None of them can answer a filter.
UNSEARCHABLE = [
    "media_url",
    "vid_thumb_url",
    "streams.type",
    "subtitles.lang",
    "subtitles.ext",
    "subtitles.media_url",
    "subtitles.url",
]


def _video_mapping() -> dict:
    """dotted field name -> mapping entry, read independently of querybuild itself"""
    path = Path(settings.BASE_DIR).joinpath("appsettings", "index_mapping.json")
    index_config = json.loads(path.read_text(encoding="utf-8"))["index_config"]
    video = next(i for i in index_config if i["index_name"] == "video")

    fields: dict = {}

    def walk(node: dict, prefix: str = "") -> None:
        for name, body in node.items():
            if not isinstance(body, dict):
                continue
            if body.get("properties"):
                walk(body["properties"], f"{prefix}{name}.")
            elif body.get("type"):
                fields[f"{prefix}{name}"] = body

    walk(video["expected_map"])
    return fields


@pytest.mark.parametrize("field", sorted(querybuild.TERM_FIELDS))
def test_every_term_field_is_indexed(field):
    """A whitelist entry Elasticsearch cannot search is a 502 we wrote ourselves."""
    assert _video_mapping()[field].get("index") is not False


@pytest.mark.parametrize("field", sorted(querybuild.MATCH_FIELDS))
def test_every_match_field_is_indexed(field):
    assert _video_mapping()[field].get("index") is not False


@pytest.mark.parametrize("field", UNSEARCHABLE)
def test_the_builder_agrees_the_field_is_unsearchable(field):
    """The mapping is what the test is about, not the curated set."""
    assert _video_mapping()[field].get("index") is False
    assert field in querybuild.UNINDEXED_FIELDS


@pytest.mark.parametrize("field", UNSEARCHABLE)
def test_a_term_filter_on_an_unindexed_field_is_a_400(field):
    with pytest.raises(QueryError) as err:
        build_query({"term": {field: "x"}})

    message = str(err.value)
    assert field in message
    assert "not indexed" in message


def test_the_refusal_lists_the_fields_that_can_be_filtered_on():
    """The old 400 recommended the very field that produced a 502."""
    with pytest.raises(QueryError) as err:
        build_query({"term": {"subtitles.lang": "en"}})

    message = str(err.value)
    for field in querybuild.TERM_FIELDS:
        assert field in message


def test_an_any_filter_is_held_to_the_same_list():
    with pytest.raises(QueryError, match="not indexed"):
        build_query({"any": {"media_url": ["http://x"]}})


def test_a_terms_aggregation_cannot_use_an_unindexed_field():
    with pytest.raises(QueryError, match="not indexed"):
        build_query({"agg": {"langs": {"terms": {"field": "subtitles.lang"}}}})


def test_an_unindexed_field_is_never_suggested_as_a_filter():
    """ "Did you mean" must not name something that cannot be filtered on."""
    with pytest.raises(QueryError) as err:
        build_query({"term": {"lang": "en"}})

    assert "subtitles.lang" not in str(err.value)


def test_a_filterable_field_still_works():
    body = build_query({"term": {"vid_type": "videos"}})
    assert body["query"]["bool"]["must"] == [{"term": {"vid_type": "videos"}}]


def test_a_text_field_wants_a_match_not_a_term():
    """``streams.codec`` is analysed text: a term query would match nothing, quietly."""
    with pytest.raises(QueryError, match="match"):
        build_query({"term": {"streams.codec": "h264"}})

    body = build_query({"match": {"streams.codec": "h264"}})
    assert body["query"]["bool"]["must"] == [{"match": {"streams.codec": "h264"}}]


def test_a_near_miss_still_names_a_real_field():
    with pytest.raises(QueryError) as err:
        build_query({"term": {"watched": True}})

    assert "player.watched" in str(err.value)
