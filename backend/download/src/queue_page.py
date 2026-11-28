"""One page of the download queue, shaped for whoever is rendering it.

The shell at ``/v2/queue/`` and the JSON endpoint answer the same question, so they ask
it here. Two things this deliberately does NOT do:

* it does not build a query from scratch -- it calls ``queue_query``, which is where the
  search grammar and the sort orders are defined, so "pending" cannot come to mean two
  things;
* it does not return Elasticsearch documents. It returns the eleven fields a row needs,
  because a template that reaches into a nested document is a template that breaks when
  the mapping does, and because the response should never carry more than the page shows.

``page_of_queue`` is pure about its inputs: give it the same filters and the same page
number and it asks the same question. The only side effect is the search itself.
"""

from __future__ import annotations

from common.src.es_connect import ElasticWrap
from download.src.queue_query import QUEUE_SORTS, queue_search_clause

# What a row needs to render, and nothing else. `status` is included because it is the
# one field that changes what the row means (a priority row is not a waiting row).
FIELDS = [
    "youtube_id",
    "title",
    "channel_name",
    "channel_id",
    "status",
    "vid_type",
    "timestamp",
    "published",
    "dur_seconds",
    "auto_start",
    "message",
]

SEARCH_BASE = "ta_download/_search/"
DEFAULT_PAGE_SIZE = 50
# Loading a 240k-row queue into a page is not a thing that should be possible. The cap
# is a refusal, not a clamp: a caller asking for 10,000 rows gets 200.
MAX_PAGE_SIZE = 200


class PageRefused(ValueError):
    """The page request itself is wrong -- not an empty result, a bad question."""


def _bounds(page, size):
    if not isinstance(page, int) or page < 1:
        raise PageRefused(f"page must be an integer >= 1, got {page!r}")
    if not isinstance(size, int) or not 1 <= size <= MAX_PAGE_SIZE:
        raise PageRefused(f"size must be 1..{MAX_PAGE_SIZE}, got {size!r}")
    return (page - 1) * size, size


def query_body(
    *,
    query_filter=None,
    channel=None,
    vid_type=None,
    search=None,
    error=None,
    sort="queue",
    page=1,
    size=DEFAULT_PAGE_SIZE,
) -> dict:
    """The Elasticsearch body for one page. Testable without a cluster."""
    if sort not in QUEUE_SORTS:
        raise PageRefused(f"unknown sort {sort!r}")
    offset, limit = _bounds(page, size)

    must: list = []
    if query_filter:
        must.append({"term": {"status": {"value": query_filter}}})
    if channel:
        must.append({"term": {"channel_id": {"value": channel}}})
    if vid_type:
        must.append({"term": {"vid_type": {"value": vid_type}}})
    clause = queue_search_clause(search)
    if clause:
        must.append(clause)
    if error is not None:
        operator = "must" if error else "must_not"
        must.append({"bool": {operator: [{"exists": {"field": "message"}}]}})

    return {
        "size": limit,
        "from": offset,
        "sort": QUEUE_SORTS[sort],
        "_source": FIELDS,
        "track_total_hits": True,
        "query": {"bool": {"must": must}},
    }


def page_of_queue(**kwargs) -> dict:
    """Fetch one page. Returns rows plus the counts a pager needs."""
    body = query_body(**kwargs)
    data, status = ElasticWrap(SEARCH_BASE).get(data=body)
    if status != 200:
        # An unreachable index and an empty queue are different facts, and the caller
        # must be able to say which. Raising keeps the distinction; returning [] would
        # erase it, which is the defect the study calls C3-1.
        raise PageRefused(f"the queue index did not answer (status {status})")

    hits = data.get("hits") or {}
    total = (hits.get("total") or {}).get("value", 0)
    rows = []
    for hit in hits.get("hits") or []:
        source = hit.get("_source") or {}
        rows.append(
            {
                "youtube_id": hit.get("_id") or source.get("youtube_id"),
                **{
                    field: source.get(field)
                    for field in FIELDS
                    if field != "youtube_id"
                },
            }
        )

    size = body["size"]
    return {
        "rows": rows,
        "total": total,
        "page": body["from"] // size + 1,
        "size": size,
        "pages": max(1, -(-total // size)),
    }


def queue_counts() -> dict:
    """How much is waiting, by status -- one aggregation, no documents fetched.

    The rail shows this, and every page load asks for it, so it is a `size: 0` query:
    the browser gets counts, not rows. A failure answers empty counts rather than raising,
    because a broken count must not take down a page that can still show the queue; the
    template renders "unavailable" instead of a zero, so silence is not mistaken for an
    empty queue.
    """
    body = {
        "size": 0,
        "track_total_hits": True,
        "aggs": {"by_status": {"terms": {"field": "status", "size": 10}}},
    }
    data, status = ElasticWrap(SEARCH_BASE).get(data=body)
    if status != 200:
        return {"ok": False, "total": 0, "by_status": {}}

    buckets = ((data.get("aggregations") or {}).get("by_status") or {}).get(
        "buckets"
    ) or []
    return {
        "ok": True,
        "total": ((data.get("hits") or {}).get("total") or {}).get("value", 0),
        "by_status": {bucket["key"]: bucket["doc_count"] for bucket in buckets},
    }
