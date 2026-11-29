"""The channel index (B1/B3): the query, the shaping, and what the page says.

The aggregation is asserted as a dict and the shaping is asserted against a response
written by hand -- no cluster, because these tests are about one request's shape and one
response's reading, and both are pure functions. The view tests monkeypatch
`library.fetch`, so a page is rendered from the same shaped data the real module produces.

The honesty rules get their own tests: an unreachable index is a 503 that names it, a
number the index did not return reads "unknown" rather than 0, a lower-bound total says
"at least", and a channel count says "approximately" because a distinct count is an
estimate.
"""

import pytest
from django.urls import reverse
from ui.src import library

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis answered
    at import time; without it every response is a 500 and the test measures the harness.
    """
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="x")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def _bucket(key, name, videos, with_words, newest=1715376165.0, size=None, sized=None):
    """One `terms` bucket as Elasticsearch returns it, sub-aggregations included.

    `size`/`sized` are optional so the older tests keep describing a bucket that predates the
    bytes sub-aggregation -- which is also the shape a cluster answer takes if the aggregation
    is ever renamed, and is worth rendering rather than crashing on.
    """
    bucket = {
        "key": key,
        "doc_count": videos,
        "with_transcript": {"doc_count": with_words},
        "without_transcript": {"doc_count": videos - with_words},
        "newest": {"value": newest},
        "name": {"hits": {"hits": [{"_source": {"channel": {"channel_name": name}}}]}},
    }
    if size is not None:
        bucket["media_size_sum"] = {"value": float(size)}
        bucket["sized"] = {"doc_count": videos if sized is None else sized}
    return bucket


#: 412 videos, 3 channels, 87 of them without a transcript. The numbers add up on purpose:
#: a fixture whose totals disagree with its rows cannot catch a page that mixes them.
RESPONSE = {
    "hits": {"total": {"value": 412, "relation": "eq"}, "hits": []},
    "aggregations": {
        "channels": {
            "sum_other_doc_count": 0,
            "buckets": [
                _bucket("UC_sloppy", "Sloppy Mechanics", 300, 250),
                _bucket("UC_silent", "Silent Garage", 37, 0),
                _bucket("UC_words", "All Words Channel", 75, 75),
            ],
        },
        "total_channels": {"value": 3},
        "without_transcript": {"doc_count": 87},
    },
}


@pytest.fixture
def archive(monkeypatch):
    """The module's one index function, answering from a hand-written response."""
    calls = {"asked": [], "response": RESPONSE}

    def fake_fetch(sort="size", needs=False, page=1, direction="desc"):
        calls["asked"].append(
            {"sort": sort, "needs": needs, "page": page, "direction": direction}
        )
        shaped = library.channels(calls["response"])
        if not library.uses_window(sort, needs):
            # Elasticsearch pages these orders itself (`from`/`size` on the terms agg), so
            # the stub has to cut the same way or the page tests would measure nothing.
            start = (page - 1) * library.PAGE_SIZE
            shaped = {
                **shaped,
                "rows": shaped["rows"][start : start + library.PAGE_SIZE],
            }
        return shaped

    monkeypatch.setattr(library, "fetch", fake_fetch)
    return calls


def _terms_nodes(node, found=None):
    """Every `terms` aggregation in a query body, so "one aggregation" can be counted."""
    found = [] if found is None else found
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "terms":
                found.append(value)
            _terms_nodes(value, found)
    elif isinstance(node, list):
        for item in node:
            _terms_nodes(item, found)
    return found


# --- the query (shape, no cluster) ----------------------------------------------------


def test_the_query_is_one_terms_aggregation_over_channels():
    body = library.body("size", False, 1)

    assert body["size"] == 0  # no documents wanted: the aggregation is the answer
    assert body["track_total_hits"] is True

    assert len(_terms_nodes(body)) == 1  # one aggregation, not one per column
    terms = body["aggs"]["channels"]["terms"]
    assert terms["field"] == "channel.channel_id"
    assert terms["size"] == library.PAGE_SIZE
    # A `terms` aggregation has no `from`. Asking for one is a 400 from the cluster, and it
    # was in here for a deploy because the test read this dict instead of the cluster's
    # answer. The page is cut in Python; see `library.body`.
    assert "from" not in terms
    assert terms["order"][0] == {"_count": "desc"}

    subs = body["aggs"]["channels"]["aggs"]
    assert subs["with_transcript"] == {
        "filter": {"exists": {"field": "subtitles.name"}}
    }
    assert subs["without_transcript"] == {
        "filter": {"bool": {"must_not": [{"exists": {"field": "subtitles.name"}}]}}
    }
    assert subs["newest"] == {"max": {"field": "date_downloaded"}}
    assert subs["name"]["top_hits"]["size"] == 1
    assert subs["name"]["top_hits"]["_source"] == ["channel.channel_name"]


def test_the_channel_total_is_a_distinct_count_not_a_bucket_count():
    body = library.body("size", False, 1)

    cardinality = body["aggs"]["total_channels"]["cardinality"]
    assert cardinality["field"] == "channel.channel_id"
    # The terms aggregation is capped, so counting its buckets would report the cap.
    assert cardinality["precision_threshold"] == 40_000


def test_the_videos_without_a_transcript_are_counted_once_for_the_whole_archive():
    body = library.body("size", False, 1)

    assert body["aggs"]["without_transcript"] == {
        "filter": {"bool": {"must_not": [{"exists": {"field": "subtitles.name"}}]}}
    }


def test_the_window_moves_with_the_page_for_a_size_order():
    """Depth, not offset: the bucket list is fetched to the end of the page and cut here."""
    first = library.body("size", False, 1)["aggs"]["channels"]["terms"]
    third = library.body("size", False, 3)["aggs"]["channels"]["terms"]

    assert "from" not in first and "from" not in third
    assert first["size"] == library.PAGE_SIZE
    assert third["size"] == 3 * library.PAGE_SIZE


def test_a_terms_aggregation_is_only_asked_for_things_it_has():
    """The allow-list Elasticsearch actually accepts inside `terms`. A field invented here
    fails at the cluster with a 400 that no unit test reading the dict can see."""
    legal = {
        "field",
        "size",
        "order",
        "min_doc_count",
        "shard_size",
        "missing",
        "include",
        "exclude",
        "execution_hint",
        "collect_mode",
        "script",
    }
    for sort in library.SORTS:
        for needs in (False, True):
            for page in (1, 3):
                terms = library.body(sort, needs, page)["aggs"]["channels"]["terms"]
                assert set(terms) <= legal, (sort, needs, page, set(terms) - legal)


def test_the_needs_order_sorts_by_the_missing_count():
    terms = library.body("needs", True, 1)["aggs"]["channels"]["terms"]

    assert terms["order"][0] == {"without_transcript": "desc"}
    # The filter has to see the whole order, so the aggregation is asked for the window.
    assert terms["size"] == library.MAX_BUCKETS
    assert "from" not in terms


def test_the_newest_order_sorts_by_the_max_download():
    terms = library.body("newest", False, 1)["aggs"]["channels"]["terms"]

    assert terms["order"][0] == {"newest": "desc"}


def test_a_name_order_cannot_be_expressed_so_the_window_is_ordered_here():
    terms = library.body("name", False, 1)["aggs"]["channels"]["terms"]

    # A terms order follows _count, _key or a metric on the bucket; a name is none of them.
    assert terms["order"][0] == {"_count": "desc"}
    assert terms["size"] == library.MAX_BUCKETS
    assert library.uses_window("name", False) is True
    assert library.uses_window("size", False) is False


# --- the address ----------------------------------------------------------------------


def test_a_size_in_the_address_is_not_read():
    params = library.parse_params({"size": "500", "page": "2", "sort": "needs"})

    assert params == {"page": 2, "sort": "needs", "needs": False, "dir": "desc"}
    assert library.PAGE_SIZE == 50


def test_the_defaults_are_page_one_sorted_by_size():
    assert library.parse_params({}) == {
        "page": 1,
        "sort": "size",
        "needs": False,
        "dir": "desc",
    }


def test_needs_is_a_flag():
    assert library.parse_params({"needs": "1"})["needs"] is True
    assert library.parse_params({"needs": "0"})["needs"] is False


@pytest.mark.parametrize(
    "query,value",
    [
        ({"sort": "nonsense"}, "nonsense"),
        ({"page": "0"}, "0"),
        ({"page": "-3"}, "-3"),
        ({"page": "lunch"}, "lunch"),
        ({"page": "10001"}, "10001"),
    ],
)
def test_a_value_this_page_cannot_honour_is_named(query, value):
    with pytest.raises(ValueError) as refused:
        library.parse_params(query)

    assert value in str(refused.value)


# --- the shaping (response in, page data out) -----------------------------------------


def test_shaping_turns_buckets_into_rows_and_totals():
    shaped = library.channels(RESPONSE)

    first = shaped["rows"][0]
    assert first["channel_id"] == "UC_sloppy"
    assert first["name"] == "Sloppy Mechanics"  # from the bucket's one kept hit
    assert first["videos"] == 300
    assert first["with_transcript"] == 250
    assert first["without_transcript"] == 50
    assert first["needs_work"] is True
    assert first["newest"] == 1715376165

    assert shaped["rows"][1]["needs_work"] is True  # 37 without words
    assert shaped["rows"][2]["needs_work"] is False

    assert shaped["channel_count"] == "approximately 3"
    assert shaped["video_count"] == "412"
    assert shaped["without_count"] == "87"
    assert shaped["truncated"] is False


def test_a_channel_without_a_name_falls_back_to_its_identifier():
    response = {
        "hits": {"total": {"value": 1, "relation": "eq"}},
        "aggregations": {
            "channels": {
                "buckets": [
                    {
                        "key": "UC999",
                        "doc_count": 1,
                        "with_transcript": {"doc_count": 0},
                        "without_transcript": {"doc_count": 1},
                        "newest": {"value": 1715376165.0},
                        "name": {"hits": {"hits": []}},
                    }
                ]
            },
            "total_channels": {"value": 1},
            "without_transcript": {"doc_count": 1},
        },
    }

    assert library.channels(response)["rows"][0]["name"] == "UC999"


def test_a_number_the_index_did_not_return_reads_unknown_not_zero():
    response = {
        "aggregations": {
            "channels": {
                "buckets": [
                    {
                        "key": "UC1",
                        "doc_count": 4,
                        "newest": {"value": None},
                        "name": {"hits": {"hits": []}},
                    }
                ]
            },
        }
    }

    shaped = library.channels(response)

    assert shaped["channel_count"] == "unknown"
    assert shaped["video_count"] == "unknown"
    assert shaped["without_count"] == "unknown"
    assert shaped["rows"][0]["without_text"] == "unknown"
    assert (
        shaped["rows"][0]["needs_work"] is None
    )  # unknown is not "does not need work"


def test_a_lower_bound_total_says_at_least():
    response = {
        "hits": {"total": {"value": 205000, "relation": "gte"}},
        "aggregations": {
            "channels": {"buckets": []},
            "total_channels": {"value": 900},
            "without_transcript": {"doc_count": 90000},
        },
    }

    shaped = library.channels(response)

    assert shaped["video_count"] == "at least 205,000"
    assert shaped["counted_by_index"] == "gte"


def test_an_answer_without_the_aggregation_is_unavailable_not_empty():
    with pytest.raises(library.Unavailable):
        library.channels({"hits": {"total": {"value": 0, "relation": "eq"}}})


# --- the page -------------------------------------------------------------------------


def test_the_page_renders_rows_and_the_rail_counts(client, staff, archive):
    client.force_login(staff)

    response = client.get(reverse("ui:library"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "Sloppy Mechanics" in body
    assert "Silent Garage" in body
    assert "approximately 3" in body  # a cardinality count, said as an estimate
    assert "412" in body
    assert "87" in body
    assert "needs transcription" in body
    # The count is what the archive kept, and a channel it never saw cannot be here.
    assert "what this archive kept" in body
    assert "<script" not in body


def test_every_row_links_to_its_channel_page(client, staff, archive):
    client.force_login(staff)

    body = client.get(reverse("ui:library")).content.decode()

    assert 'href="/v2/channel/UC_sloppy/"' in body
    assert 'href="/v2/channel/UC_words/"' in body


def test_the_address_reaches_the_module_unchanged(client, staff, archive):
    client.force_login(staff)

    client.get(reverse("ui:library") + "?sort=newest&page=2")

    assert archive["asked"] == [
        {"sort": "newest", "needs": False, "page": 2, "direction": "desc"}
    ]


def test_the_needs_filter_hides_channels_and_says_so(client, staff, archive):
    client.force_login(staff)

    body = client.get(reverse("ui:library") + "?needs=1").content.decode()

    assert "Sloppy Mechanics" in body
    assert "Silent Garage" in body
    assert "All Words Channel" not in body  # nothing to do for the GPUs
    assert "hides channels that do not need the GPUs" in body
    assert "approximately 3" in body  # the count above still counts them all


def test_the_pager_carries_the_sort_and_the_needs_flag(client, staff, archive):
    archive["response"] = {
        "hits": {"total": {"value": 550, "relation": "eq"}},
        "aggregations": {
            "channels": {
                "sum_other_doc_count": 0,
                "buckets": [
                    _bucket(f"UC{i:03d}", f"Channel {i:03d}", 10, 8) for i in range(55)
                ],
            },
            "total_channels": {"value": 55},
            "without_transcript": {"doc_count": 110},
        },
    }
    client.force_login(staff)

    body = client.get(reverse("ui:library") + "?sort=name&needs=1").content.decode()

    assert "?needs=1&amp;sort=name&amp;page=2" in body  # Django escapes the ampersands
    assert "page 1 of 2 · 55 channels" in body


def test_a_window_that_left_channels_behind_says_so(client, staff, archive):
    archive["response"] = {
        "hits": {"total": {"value": 9, "relation": "eq"}},
        "aggregations": {
            "channels": {
                "sum_other_doc_count": 4,
                "buckets": [_bucket("UC1", "One", 5, 5)],
            },
            "total_channels": {"value": 9},
            "without_transcript": {"doc_count": 0},
        },
    }
    client.force_login(staff)

    body = client.get(reverse("ui:library") + "?sort=name").content.decode()

    assert "One window, not the whole list" in body
    assert "at most 1000 channels" in body


def test_an_unreachable_index_is_a_503_that_names_it(client, staff, monkeypatch):
    def refuse(sort="size", needs=False, page=1, direction="desc"):
        raise library.Unavailable("the channel index did not answer (status 503)")

    monkeypatch.setattr(library, "fetch", refuse)
    client.force_login(staff)

    response = client.get(reverse("ui:library"))
    body = response.content.decode()

    assert response.status_code == 503
    assert "did not answer" in body
    assert "No channel has a video in the archive" not in body  # not an empty archive


def test_a_sort_this_page_does_not_have_is_a_400_naming_it(client, staff, archive):
    client.force_login(staff)

    response = client.get(reverse("ui:library") + "?sort=whatever")
    body = response.content.decode()

    assert response.status_code == 400
    assert "unknown sort" in body and "whatever" in body


def test_a_page_that_is_not_a_page_is_a_400_naming_it(client, staff, archive):
    client.force_login(staff)

    response = client.get(reverse("ui:library") + "?page=0")

    assert response.status_code == 400
    assert "page must be 1 or more" in response.content.decode()


def test_a_page_past_the_end_says_so_instead_of_an_empty_archive(
    client, staff, archive
):
    client.force_login(staff)

    response = client.get(reverse("ui:library") + "?page=9")
    body = response.content.decode()

    assert response.status_code == 200
    assert "past the last channel" in body
    assert "No channel has a video in the archive" not in body


def test_anonymous_visitors_are_sent_to_the_login_with_the_way_back(client):
    response = client.get(reverse("ui:library"))

    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/?next=")
    assert "/v2/library/" in response.url


def test_no_template_comment_leaks_onto_the_page(client, staff, archive):
    client.force_login(staff)

    body = client.get(reverse("ui:library")).content.decode()

    assert "{%" not in body
    assert "{#" not in body


def test_a_newest_max_in_milliseconds_renders_a_date_instead_of_a_500(
    client, staff, monkeypatch
):
    """The live failure, pinned.

    Elasticsearch answers a `max` on a date field in epoch *milliseconds*. Rendered as
    seconds that is the year 56656, and `datetime.fromtimestamp` refuses -- so the page that
    passed every test here answered 500 in production while the aggregation itself was fine.
    Both ends are fixed: the shaper normalises, and the filter tolerates either unit.
    """
    from ui.src import library as lib

    shaped = {
        "rows": [
            {
                "channel_id": "UC_sloppy",
                "name": "Sloppy Mechanics",
                "videos": 300,
                "videos_text": "300",
                "with_transcript": 250,
                "with_text": "250",
                "without_transcript": 50,
                "without_text": "50",
                "needs_work": True,
                "newest": 1715376165,  # already normalised by `channels`
            }
        ],
        "total_channels": 1,
        "channel_count": "approximately 1",
        "total_videos": 300,
        "videos_text": "300",
        "without_transcript": 50,
        "without_text": "50",
        "other_doc_count": 0,
        "relation": "eq",
    }
    monkeypatch.setattr(lib, "fetch", lambda **kwargs: shaped)
    client.force_login(staff)

    response = client.get(reverse("ui:library"))

    assert response.status_code == 200
    assert "2024-05-10" in response.content.decode()


def test_the_shaper_normalises_a_millisecond_max_to_seconds():
    from ui.src import library as lib

    response = {
        "hits": {"total": {"value": 1, "relation": "eq"}, "hits": []},
        "aggregations": {
            "channels": {"buckets": [_bucket("UC_a", "A", 1, 1, newest=1715376165000)]},
            "total_channels": {"value": 1},
            "without_transcript": {"doc_count": 0},
        },
    }

    row = lib.channels(response)["rows"][0]

    assert row["newest"] == 1715376165


# --- ordering channels by bytes (upstream: "which channels eat the disk") --------------


def test_biggest_orders_the_bucket_by_the_sum_sub_aggregation():
    """Bucket ordering by a metric sub-agg is legal; `from` inside a terms agg is not."""
    body = library.body("biggest", False, 1)

    terms = body["aggs"]["channels"]["terms"]
    assert terms["order"][0] == {"media_size_sum": "desc"}
    # `_key` last: ties stay in one order between two requests, so paging can repeat.
    assert terms["order"][-1] == {"_key": "asc"}
    assert "from" not in terms

    subs = body["aggs"]["channels"]["aggs"]
    assert subs["media_size_sum"] == {"sum": {"field": "media_size"}}
    # The count of documents that actually carried the field: without it a sum of 0 over no
    # measurements would be indistinguishable from a genuinely empty channel.
    assert subs["sized"] == {"value_count": {"field": "media_size"}}


def test_the_bytes_window_is_the_page_depth_not_a_canned_slice():
    first = library.body("biggest", False, 1)["aggs"]["channels"]["terms"]
    third = library.body("biggest", False, 3)["aggs"]["channels"]["terms"]

    assert first["size"] == library.PAGE_SIZE
    assert third["size"] == 3 * library.PAGE_SIZE
    assert "from" not in first and "from" not in third


def test_biggest_is_an_order_this_page_can_expand_without_a_window():
    """Total bytes is a metric on the bucket, so the cluster orders it -- no Python pass."""
    assert library.uses_window("biggest", False) is False
    assert library.parse_params({"sort": "biggest"})["sort"] == "biggest"


def test_a_biggest_row_carries_its_total_bytes_in_words():
    response = {
        "hits": {"total": {"value": 4, "relation": "eq"}},
        "aggregations": {
            "channels": {
                "buckets": [
                    _bucket("UC_big", "Big Channel", 4, 4, size=1_610_612_736, sized=4)
                ]
            },
            "total_channels": {"value": 1},
            "without_transcript": {"doc_count": 0},
        },
    }

    row = library.channels(response)["rows"][0]

    assert row["size_bytes"] == 1_610_612_736
    assert row["size_text"] == "1.5 GB"


def test_a_partly_measured_channel_says_at_least():
    """Two of four documents carry a size: the sum is a floor, so the page says so."""
    response = {
        "aggregations": {
            "channels": {
                "buckets": [
                    _bucket(
                        "UC_half", "Half Measured", 4, 4, size=1_610_612_736, sized=2
                    )
                ]
            },
            "total_channels": {"value": 1},
            "without_transcript": {"doc_count": 0},
        }
    }

    assert library.channels(response)["rows"][0]["size_text"] == "at least 1.5 GB"


def test_a_bucket_with_no_byte_aggregation_says_unknown_not_zero():
    """A null (or absent) sub-aggregation is not 0 bytes and must not become a 500."""
    response = {
        "aggregations": {
            "channels": {
                "buckets": [
                    {
                        "key": "UC_null",
                        "doc_count": 3,
                        "with_transcript": {"doc_count": 1},
                        "without_transcript": {"doc_count": 2},
                        "newest": {"value": 1715376165.0},
                        "media_size_sum": None,
                        "sized": None,
                        "name": {"hits": {"hits": []}},
                    }
                ]
            },
            "total_channels": {"value": 1},
            "without_transcript": {"doc_count": 2},
        }
    }

    shaped = library.channels(response)

    assert shaped["rows"][0]["size_text"] == "unknown"
    assert shaped["rows"][0]["size_bytes"] is None


def test_a_channel_with_no_videos_renders_zero_instead_of_vanishing(
    client, staff, archive
):
    """A bucket with `doc_count: 0` is a channel the list has seen and must not hide."""
    archive["response"] = {
        "hits": {"total": {"value": 0, "relation": "eq"}},
        "aggregations": {
            "channels": {
                "buckets": [
                    {
                        "key": "UC_empty",
                        "doc_count": 0,
                        "with_transcript": {"doc_count": 0},
                        "without_transcript": {"doc_count": 0},
                        "newest": {"value": None},
                        "media_size_sum": {"value": 0.0},
                        "sized": {"doc_count": 0},
                        "name": {
                            "hits": {
                                "hits": [
                                    {
                                        "_source": {
                                            "channel": {"channel_name": "Empty Channel"}
                                        }
                                    }
                                ]
                            }
                        },
                    }
                ]
            },
            "total_channels": {"value": 1},
            "without_transcript": {"doc_count": 0},
        },
    }
    client.force_login(staff)

    shaped = library.channels(archive["response"])
    body = client.get(reverse("ui:library") + "?sort=biggest").content.decode()

    assert shaped["rows"][0]["videos"] == 0
    assert shaped["rows"][0]["videos_text"] == "0"
    assert shaped["rows"][0]["size_text"] == "0 B"  # nothing stored is 0 bytes, truly
    assert "Empty Channel" in body
    assert "0 B" in body


def test_the_page_shows_bytes_and_says_which_order_it_is_in(client, staff, archive):
    archive["response"] = {
        "hits": {"total": {"value": 4, "relation": "eq"}},
        "aggregations": {
            "channels": {
                "buckets": [
                    _bucket("UC_big", "Big Channel", 4, 4, size=1_610_612_736, sized=4),
                    _bucket("UC_small", "Small Channel", 3, 3, size=1024, sized=3),
                ]
            },
            "total_channels": {"value": 2},
            "without_transcript": {"doc_count": 0},
        },
    }
    client.force_login(staff)

    body = client.get(reverse("ui:library") + "?sort=biggest").content.decode()

    assert "Big Channel" in body and "Small Channel" in body
    assert "1.5 GB" in body
    assert "1.0 KB" in body
    assert "Ordered by bytes" in body  # the rail explains what the column is


def test_every_sort_this_page_offers_is_one_it_can_run():
    assert tuple(value for value, _ in library.SORT_LABELS) == library.SORTS
    for sort in library.SORTS:
        assert library.parse_params({"sort": sort})["sort"] == sort
        assert "order" in library.body(sort, False, 1)["aggs"]["channels"]["terms"]


def test_a_misspelt_bytes_order_is_a_400_that_names_the_ones_it_has(
    client, staff, archive
):
    client.force_login(staff)

    response = client.get(reverse("ui:library") + "?sort=bytes")
    body = response.content.decode()

    assert response.status_code == 400
    assert "bytes" in body
    assert "biggest" in body  # the sort that does exist for this


# --- the transcripts column (the count that links to where the action lives) ------------


def test_the_transcript_column_links_the_count_to_the_channel_page(
    client, staff, archive
):
    """The number is the row's own `without_transcript` count, linking to the screen that
    offers the action -- the library shows the need, the channel page carries the button.
    """
    client.force_login(staff)

    body = client.get(reverse("ui:library")).content.decode()

    assert '<a href="/v2/channel/UC_sloppy/">50</a>' in body
    assert '<a href="/v2/channel/UC_silent/">37</a>' in body
    # A channel with nothing to do links its (true) zero too: the aggregation answered.
    assert '<a href="/v2/channel/UC_words/">0</a>' in body


def test_a_count_the_index_did_not_return_is_unknown_not_zero_in_the_column(
    client, staff, archive
):
    """The sub-aggregation was not answered: the cell says so rather than claiming none."""
    archive["response"] = {
        "hits": {"total": {"value": 4, "relation": "eq"}},
        "aggregations": {
            "channels": {
                "sum_other_doc_count": 0,
                "buckets": [
                    {
                        "key": "UC_gap",
                        "doc_count": 4,
                        "newest": {"value": 1715376165.0},
                        "name": {"hits": {"hits": []}},
                    }
                ],
            },
            "total_channels": {"value": 1},
            "without_transcript": {"doc_count": 0},
        },
    }
    client.force_login(staff)

    body = client.get(reverse("ui:library")).content.decode()

    assert "unknown" in body
    assert 'href="/v2/channel/UC_gap/">0</a>' not in body


def test_the_column_adds_no_new_aggregation_to_the_query():
    body = library.body("size", False, 1)

    subs = body["aggs"]["channels"]["aggs"]
    # The column reads the sub-aggregation the Without column and badge already read.
    assert "without_transcript" in subs
    assert set(subs) == {
        "with_transcript",
        "without_transcript",
        "newest",
        "media_size_sum",
        "sized",
        "name",
    }


def test_the_page_still_makes_exactly_one_elasticsearch_request(
    client, staff, monkeypatch
):
    """The counting-fake pattern from test_budgets.py: ElasticWrap is replaced by a
    counter, the view and data module run for real, and the count means something."""
    from ui.src import library as lib

    asked = []

    class CountingWrap:
        def __init__(self, address, *args, **kwargs):
            self.address = address

        def post(self, body=None, **kwargs):
            asked.append((self.address, body))
            return RESPONSE, 200

        def get(self, data=None, **kwargs):  # pragma: no cover - not this page's shape
            asked.append((self.address, data))
            return RESPONSE, 200

    real = lib.ElasticWrap
    lib.ElasticWrap = CountingWrap
    try:
        client.force_login(staff)
        response = client.get(reverse("ui:library") + "?sort=needs")
    finally:
        lib.ElasticWrap = real

    assert response.status_code == 200
    assert len(asked) == 1  # one search: rows, rail and column from the same response
    assert asked[0][0].endswith("ta_video/_search")


def test_the_new_column_leaks_no_script_or_template_markup(client, staff, archive):
    client.force_login(staff)

    body = client.get(reverse("ui:library")).content.decode()

    assert "<script" not in body
    assert "{#" not in body
    assert "{%" not in body
