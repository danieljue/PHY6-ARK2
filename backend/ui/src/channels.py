"""The channel index (work package CHANNELS): every channel the archive keeps.

Four pieces, kept apart like `find.py` keeps its own:

* `parse_params` turns the address into a validated request, or raises a `ValueError`
  whose message names the value it could not honour;
* `body` / `_video_agg` turn that request into Elasticsearch bodies -- pure, so the
  query can be asserted without a cluster;
* `search` shapes one page of channels into exactly the fields the table prints;
* `query_string` rebuilds an address that carries the same sort (the pager links).

Facts come from two indexes, because the archive keeps them in two places: who a
channel is (`channel_name`, `channel_subs`, `channel_last_refresh`) lives in
`ta_channel`; how much of it is here (video count) can only be counted from
`ta_video`, aggregated over `channel.channel_id`. Sorting by video count is
therefore an aggregation sort: buckets ordered by `doc_count`, sliced to the page,
then the channel documents fetched for exactly the ids on that page. The other two
sorts are plain field sorts on `ta_channel`, and attach the page's video counts with
the same aggregation filtered to the ids on the page -- exact counts, one round trip.

`channel_name` is a `text` field, so the name sort uses its `.keyword` subfield (the
same clause the API's channel list uses). A channel with no videos has no bucket in
the aggregation, so its count is a real zero -- counted, not unknown.

Only `search` touches the cluster. A failure there raises `catalog.Unavailable`,
which the view renders as a 503 page: an index that did not answer must never paint
like an archive with no channels.
"""

from __future__ import annotations

from urllib.parse import urlencode

from common.src.es_connect import ElasticWrap
from ui.src.catalog import Unavailable, thousands

CHANNEL_INDEX = "ta_channel"
VIDEO_INDEX = "ta_video"

#: Fixed, like `find.py`: a page is 50 rows and the URL may not choose otherwise.
PAGE_SIZE = 50

#: Elasticsearch refuses `from + size` past its result window (10,000 default), so
#: 200 pages is the deepest this page can honestly go.
MAX_PAGE = 200

DEFAULT_SORT = "name"

#: sort value -> label. `subs` and `videos` order biggest first: a second order is a
#: second column of the table, and the table has those two columns.
SORTS = {
    "name": "name (A-Z)",
    "subs": "most subscribers",
    "videos": "most videos in the archive",
}
SORT_CHOICES = tuple(SORTS.items())

#: Sortable headings toggle a column (docs/UI-FIXES.md #3), so each sort names the
#: direction it means by default and the other direction is `?dir=` on the address.
#: `subs` and `videos` mean biggest first by default; a name means A-Z.
DIRS = ("asc", "desc")
DEFAULT_DIRS = {"name": "asc", "subs": "desc", "videos": "desc"}

#: What a channel row needs. `channel_subscribed` is carried so the row can mark a
#: subscription the archive holds; `channel_active` so a channel that is gone can be
#: shown as gone rather than looking like the others.
CHANNEL_FIELDS = [
    "channel_id",
    "channel_name",
    "channel_subs",
    "channel_subscribed",
    "channel_last_refresh",
    "channel_active",
]

#: `channel_name` is `text`; ordering by it is the `.keyword` subfield, the same
#: clause the API's channel list uses. `channel_id` is the tiebreaker so two rows
#: cannot swap places between pages.
SORT_CLAUSES = {
    "name": [
        {"channel_name.keyword": {"order": "asc"}},
        {"channel_id": {"order": "asc"}},
    ],
    "subs": [
        {"channel_subs": {"order": "desc", "missing": "_last"}},
        {"channel_name.keyword": {"order": "asc"}},
    ],
}


def _get(query, key: str) -> str:
    value = query.get(key)
    return "" if value is None else str(value).strip()


def parse_params(query) -> dict:
    """The address as a validated request, or a sentence saying what is wrong.

    `query` is anything with `.get` -- a `QueryDict` in the view, a plain dict in a
    test. Values are stripped, not case-folded, for the same reason `find.py` gives.
    """
    page_raw = _get(query, "page")
    if not page_raw:
        page = 1
    else:
        try:
            page = int(page_raw)
        except (TypeError, ValueError):
            raise ValueError(f"page must be a whole number: {page_raw!r}") from None
        if not 1 <= page <= MAX_PAGE:
            raise ValueError(f"page must be between 1 and {MAX_PAGE}: {page_raw!r}")

    sort = _get(query, "sort") or DEFAULT_SORT
    if sort not in SORTS:
        raise ValueError(f"unknown sort {sort!r} (use one of {', '.join(SORTS)})")

    dir_raw = _get(query, "dir")
    direction = dir_raw or DEFAULT_DIRS[sort]
    if direction not in DIRS:
        raise ValueError(f"unknown direction {dir_raw!r} (use asc or desc)")

    return {"sort": sort, "dir": direction, "page": page}


def sort_clauses(sort: str, direction: str = "asc") -> list | None:
    """The field sort for one sort value in one direction, or `None` for the video-count
    sort (that one is an aggregation order, not a field sort).

    `channel_name` is `text`, so its clause is the `.keyword` multifield in both
    directions; the numeric sorts keep `missing: _last` so a channel that never recorded
    a value stays at the end instead of vanishing.
    """
    if sort == "name":
        return [
            {"channel_name.keyword": {"order": direction}},
            {"channel_id": {"order": "asc"}},
        ]
    if sort == "subs":
        return [
            {"channel_subs": {"order": direction, "missing": "_last"}},
            {"channel_name.keyword": {"order": "asc"}},
        ]
    return None


def body(params: dict) -> dict | None:
    """The Elasticsearch body for the channel page, or `None` when the sort is the
    video-count sort (that one is an aggregation over `ta_video`, not a field sort).

    Pure: no cluster, no clock.
    """
    page = int(params.get("page") or 1)
    sort = params.get("sort") or DEFAULT_SORT
    direction = params.get("dir") or DEFAULT_DIRS[sort]
    if sort not in SORT_CLAUSES:
        return None
    return {
        "from": (page - 1) * PAGE_SIZE,
        "size": PAGE_SIZE,
        "track_total_hits": True,
        "_source": list(CHANNEL_FIELDS),
        "sort": sort_clauses(sort, direction),
        "query": {"match_all": {}},
    }


def _video_agg(
    ids: list[str] | None, bucket_size: int, direction: str = "desc"
) -> dict:
    """The body that counts videos per channel in `ta_video`.

    With `ids`, it is filtered to exactly those channels: the counts for the rows on
    the page, nothing else. With `ids=None`, it is the whole archive's buckets, which
    is what the video-count sort paginates over; `direction` is that sort's toggle.
    """
    agg = {
        "terms": {
            "field": "channel.channel_id",
            "size": max(1, int(bucket_size)),
            # Deterministic bucket order: doc_count in the asked direction, then the
            # id, so two channels with the same count cannot swap places between pages.
            "order": [{"_count": direction}, {"_key": "asc"}],
        }
    }
    result = {"size": 0, "aggs": {"per_channel": agg}}
    if ids is not None:
        result["query"] = {"terms": {"channel.channel_id": list(ids)}}
    return result


def _rows(
    docs: dict[str, dict], counts: dict[str, int], order: list[str]
) -> list[dict]:
    """Channel documents plus their counts, shaped into the fields the table prints.

    Every gap gets a word, not a blank cell (the same rule as `find.rows`): a name
    the document does not carry stays a sentence, and a count the aggregation did not
    answer is a real zero -- no bucket in `ta_video` means no videos here.
    """
    shaped = []
    for channel_id in order:
        doc = docs.get(channel_id) or {}
        shaped.append(
            {
                "channel_id": channel_id,
                "name": doc.get("channel_name") or "(no name)",
                "videos": counts.get(channel_id, 0),
                "subs": doc.get("channel_subs"),
                # One formatter for the shell, so the page prints the same number the
                # other screens print: `None` reads "unknown", not 0.
                "subs_text": thousands(doc.get("channel_subs")),
                "subscribed": bool(doc.get("channel_subscribed")),
                "active": bool(doc.get("channel_active")),
                "last_refresh": doc.get("channel_last_refresh"),
            }
        )
    return shaped


def _channel_docs(ids: list[str]) -> tuple[dict[str, dict], str | None]:
    """The `ta_channel` documents for this page's ids, keyed by id.

    The second element is a refusal sentence when the index does not answer; the
    caller turns it into `Unavailable`.
    """
    channel_body = {
        "size": len(ids),
        "query": {"terms": {"channel_id": list(ids)}},
        "_source": list(CHANNEL_FIELDS),
        "sort": SORT_CLAUSES["name"],
    }
    data, status = ElasticWrap(f"{CHANNEL_INDEX}/_search").post(channel_body)
    if status != 200:
        return {}, f"the channel index did not answer (status {status})"
    docs = {}
    for hit in (data or {}).get("hits", {}).get("hits") or []:
        doc = hit.get("_source") or {}
        if doc.get("channel_id"):
            docs[doc["channel_id"]] = doc
    return docs, None


def _counts(ids: list[str]) -> tuple[dict[str, int], str | None]:
    """Video counts for exactly these channel ids, from one filtered aggregation."""
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(_video_agg(ids, len(ids)))
    if status != 200:
        return {}, f"the video index did not answer (status {status})"
    buckets = ((data or {}).get("aggregations") or {}).get("per_channel", {}).get(
        "buckets"
    ) or []
    return {b["key"]: int(b.get("doc_count") or 0) for b in buckets}, None


def search(params: dict) -> dict:
    """One page of channels, or `Unavailable` when an index does not answer.

    Three states travel out and the page prints them differently: rows with their
    counts, an empty archive (a 200 with zero channels -- a sentence, not a table),
    and the refusal. The pager is honest about the deepest page the index will open.
    """
    page = int(params.get("page") or 1)
    sort = params.get("sort") or DEFAULT_SORT
    direction = params.get("dir") or DEFAULT_DIRS[sort]
    offset = (page - 1) * PAGE_SIZE

    if sort == "videos":
        # The video-count sort is paginated over the buckets themselves: enough
        # buckets to reach this page, the page's slice, then those channels fetched.
        bucket_size = page * PAGE_SIZE
        data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(
            _video_agg(None, bucket_size, direction)
        )
        if status != 200:
            raise Unavailable(
                f"the video index did not answer for this sort (status {status})"
            )
        agg = ((data or {}).get("aggregations") or {}).get("per_channel") or {}
        buckets = agg.get("buckets") or []
        other = int(agg.get("sum_other_doc_count") or 0)
        total = len(buckets) + other
        order = [b["key"] for b in buckets[offset : offset + PAGE_SIZE]]
        counts = {b["key"]: int(b.get("doc_count") or 0) for b in buckets}
    else:
        channel_body = body(params)
        if channel_body is None:  # the sort was checked above; this cannot happen
            raise Unavailable("this sort is not a channel field sort")
        data, status = ElasticWrap(f"{CHANNEL_INDEX}/_search").post(channel_body)
        if status != 200:
            raise Unavailable(
                f"the channel index did not answer for this page (status {status})"
            )
        hits_block = (data or {}).get("hits") or {}
        total = int((hits_block.get("total") or {}).get("value") or 0)
        ids = [
            (hit.get("_source") or {}).get("channel_id")
            for hit in hits_block.get("hits") or []
        ]
        ids = [channel_id for channel_id in ids if channel_id]
        order = ids
        counts, problem = _counts(ids)
        if problem:
            raise Unavailable(problem)

    if order:
        docs, problem = _channel_docs(order)
        if problem:
            raise Unavailable(problem)
    else:
        docs = {}

    pages = max(1, -(-total // PAGE_SIZE))
    # The index refuses `from + size` past its window, so the deepest page it will
    # open is MAX_PAGE. Offering "next" past that hands the reader a link whose only
    # answer is a 400.
    last_page = min(pages, MAX_PAGE)
    return {
        "rows": _rows(docs, counts, order),
        "total": total,
        "page": page,
        "pages": pages,
        "last_page": last_page,
        "next_possible": page < last_page,
    }


def query_string(params: dict, page: int | None = None) -> str:
    """An address that carries the same sort, with a page number attached.

    The defaults stay out of the URL, so a bare `/v2/channels/` is the first page in
    name order and every non-default state is visible in the address.
    """
    sort = params.get("sort") or DEFAULT_SORT
    direction = params.get("dir") or DEFAULT_DIRS[sort]
    page = page if page is not None else int(params.get("page") or 1)
    qs = {}
    if sort != DEFAULT_SORT:
        qs["sort"] = sort
    # A direction is on the address only when it is not the one the sort already
    # means, so a bare `/v2/channels/` stays bare.
    if direction != DEFAULT_DIRS[sort]:
        qs["dir"] = direction
    if page != 1:
        qs["page"] = page
    return urlencode(qs)
