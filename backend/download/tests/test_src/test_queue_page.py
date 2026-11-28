"""The queue page service: the body it builds, and what it refuses.

Both UIs ask their questions through this, so a mistake here is a mistake in two places.
The interesting cases are the refusals -- a page number that would make Elasticsearch
return the whole index, a sort nobody defined, a response that never arrived.
"""

import pytest
from download.src import queue_page


def test_the_default_page_is_the_first_fifty_in_queue_order():
    body = queue_page.query_body()

    assert body["size"] == 50
    assert body["from"] == 0
    assert body["sort"] == queue_page.QUEUE_SORTS["queue"]
    assert body["_source"] == queue_page.FIELDS
    assert body["track_total_hits"] is True  # otherwise hits.total stops at 10,000
    assert body["query"]["bool"]["must"] == []


def test_a_page_is_an_offset_not_a_page_number():
    body = queue_page.query_body(page=3, size=25)

    assert body["from"] == 50
    assert body["size"] == 25


def test_every_filter_becomes_exactly_one_clause():
    body = queue_page.query_body(
        query_filter="pending",
        channel="UC123",
        vid_type="videos",
        search="lathe",
        error=True,
    )
    must = body["query"]["bool"]["must"]

    assert {"term": {"status": {"value": "pending"}}} in must
    assert {"term": {"channel_id": {"value": "UC123"}}} in must
    assert {"term": {"vid_type": {"value": "videos"}}} in must
    # the search grammar is the API's, not a copy of it
    assert {"bool": {"must": [{"exists": {"field": "message"}}]}} in must
    assert any("bool" in clause and "should" in clause["bool"] for clause in must)


def test_error_false_means_clean_rows_only():
    body = queue_page.query_body(error=False)

    assert {"bool": {"must_not": [{"exists": {"field": "message"}}]}} in body["query"][
        "bool"
    ]["must"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sort": "nonsense"},
        {"page": 0},
        {"page": -3},
        {"page": "2"},
        {"size": 0},
        {"size": queue_page.MAX_PAGE_SIZE + 1},
        {"size": "50"},
    ],
)
def test_a_question_the_queue_cannot_answer_is_refused(kwargs):
    with pytest.raises(queue_page.PageRefused):
        queue_page.query_body(**kwargs)


def test_rows_are_shaped_and_the_pager_gets_its_numbers(monkeypatch):
    class FakeIndex:
        def get(self, data=None):
            return (
                {
                    "hits": {
                        "total": {"value": 412},
                        "hits": [
                            {
                                "_id": "abc",
                                "_source": {
                                    "title": "T",
                                    "channel_name": "C",
                                    "dur_seconds": 61,
                                },
                            }
                        ],
                    }
                },
                200,
            )

    monkeypatch.setattr(queue_page, "ElasticWrap", lambda _path: FakeIndex())

    page = queue_page.page_of_queue(page=2, size=25)

    assert page["total"] == 412
    assert page["page"] == 2
    assert page["pages"] == 17
    assert page["rows"][0]["youtube_id"] == "abc"
    assert set(page["rows"][0]) == set(queue_page.FIELDS)


def test_an_index_that_does_not_answer_raises_instead_of_looking_empty(monkeypatch):
    class DeadIndex:
        def get(self, data=None):
            return {"error": "unavailable"}, 503

    monkeypatch.setattr(queue_page, "ElasticWrap", lambda _path: DeadIndex())

    with pytest.raises(queue_page.PageRefused, match="did not answer"):
        queue_page.page_of_queue()


def test_counts_are_reported_or_admitted_unknown(monkeypatch):
    class FakeIndex:
        def __init__(self, payload, status):
            self.payload, self.status = payload, status

        def get(self, data=None):
            return self.payload, self.status

    good = {
        "hits": {"total": {"value": 9}},
        "aggregations": {
            "by_status": {
                "buckets": [
                    {"key": "pending", "doc_count": 7},
                    {"key": "ignore", "doc_count": 2},
                ]
            }
        },
    }
    monkeypatch.setattr(queue_page, "ElasticWrap", lambda _path: FakeIndex(good, 200))
    counts = queue_page.queue_counts()
    assert counts["ok"] is True
    assert counts["by_status"] == {"pending": 7, "ignore": 2}

    # A broken count must not be reported as zero: the rail says "unknown" instead.
    monkeypatch.setattr(queue_page, "ElasticWrap", lambda _path: FakeIndex({}, 500))
    counts = queue_page.queue_counts()
    assert counts["ok"] is False
