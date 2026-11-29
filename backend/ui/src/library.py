"""The channel index: which channels are here, and which ones eat the GPUs (B1/B3).

One `terms` aggregation over `ta_video` answers the whole screen. Each channel bucket
carries its archive size, its transcript split, its newest download and its name, and two
top-level aggregations carry the archive totals beside it. One request, one response, so
the rows and the rail cannot disagree about how many videos there are.

Three limits are stated on the page rather than hidden by it:

* a `terms` aggregation returns a finite number of buckets (`MAX_BUCKETS`), so with an order
  the aggregation cannot express the page can only list that window;
* `sort=name` is one of those: a `terms` order follows `_count`, `_key` or a metric on the
  same bucket, and a name is not a metric, so buckets come back by size and are ordered by
  name here, after shaping. `sort=biggest` is not one of those: total bytes *is* a metric on
  the bucket (`media_size_sum`), so the cluster does that ordering itself and the page only
  cuts it;
* the channel total is a `cardinality` count -- exact to 40,000 with the precision set
  here, an estimate above it, which is why the page says "approximately".

`needs=1` is filtered here, on the ordered buckets, rather than by a `bucket_selector`: a
selector runs after the aggregation has already been cut to a page, so a page could come
back holding twelve rows and a pager claiming there were more. Filtering the ordered
window leaves every page full and every count honest, and the rail says which count still
covers the channels the page hides.
"""

from __future__ import annotations

from common.src.es_connect import ElasticWrap
from ui.src.catalog import VIDEO_INDEX, Unavailable

#: One byte formatter for both screens. `find` owns it because the search row is where it is
#: printed first; importing it here is what keeps `1.5 GB` meaning the same thing on both.
from ui.src.find import human_size

#: Fixed, and not read from the address: a page is 50 channels whatever `?size=` says.
PAGE_SIZE = 50

#: The most channel buckets one request returns. Past this, a channel cannot be listed.
MAX_BUCKETS = 1000

#: A page number beyond this is a typo, not a page. Refused by name rather than clamped,
#: because a URL that says `page=90000` and shows page 20 is a lie about its own address.
MAX_PAGE = 10_000

SORTS = ("size", "biggest", "needs", "name", "newest")
DEFAULT_SORT = "size"

#: Sortable headings toggle a column (docs/UI-FIXES.md #3): each order names the
#: direction it means by default -- biggest or most first for the four metric orders --
#: and the other direction rides on the address as `?dir=`.
DIRS = ("asc", "desc")
DEFAULT_DIRS = {
    "size": "desc",
    "biggest": "desc",
    "needs": "desc",
    "name": "asc",
    "newest": "desc",
}

#: Sort value -> the label a person reads in the order control.
SORT_LABELS = (
    ("size", "archive size"),
    ("biggest", "most bytes stored"),
    ("needs", "most missing transcripts"),
    ("name", "channel name"),
    ("newest", "newest download"),
)

_FIELD = "channel.channel_id"

#: "has no caption track". The same predicate `catalog.channel` uses for `needs_transcript`.
_NO_WORDS = {"bool": {"must_not": [{"exists": {"field": "subtitles.name"}}]}}

#: The bucket order per sort. `_key` last so ties are stable between two requests, which is
#: what makes paging over an aggregation repeatable at all.
#:
#: `biggest` orders by a metric sub-aggregation on the bucket. That is legal where `from` is
#: not: a `terms` aggregation may be ordered by `_count`, `_key` or any single-value sub-agg,
#: so bytes are a real order the cluster can apply. A sum on a field no document in a bucket
#: carries comes back as 0, which is why `media_size_sum` is read together with `sized`.
_ORDER = {
    "size": [{"_count": "desc"}, {"_key": "asc"}],
    "biggest": [{"media_size_sum": "desc"}, {"_count": "desc"}, {"_key": "asc"}],
    "needs": [{"without_transcript": "desc"}, {"_count": "desc"}, {"_key": "asc"}],
    "newest": [{"newest": "desc"}, {"_count": "desc"}, {"_key": "asc"}],
    "name": [{"_count": "desc"}, {"_key": "asc"}],
}

#: The clause a toggle flips: the bucket's own order. The `_count`/`_key` tiebreakers
#: that follow stay fixed, which is what keeps ties stable between pages in either
#: direction.
_FLIPPED = {
    "size": "_count",
    "biggest": "media_size_sum",
    "needs": "without_transcript",
    "newest": "newest",
}


def bucket_order(sort: str, direction: str = "desc") -> list:
    """The aggregation's bucket order for one sort in one direction.

    `name` is not here on purpose: it is one of the windowed orders (see `uses_window`)
    whose buckets come back by size and are cut in Python, so a direction is not
    something the cluster is asked for.
    """
    if sort not in _FLIPPED:
        return list(_ORDER[sort])
    flipped = [{_FLIPPED[sort]: direction}]
    return flipped + list(_ORDER[sort][1:])


def parse_params(query) -> dict:
    """The address as validated values, or ValueError carrying a sentence for the page.

    `size` is deliberately not read: the size is fixed, and an address asking for another
    one is answered with 50 rather than with an error about a parameter this page does not
    have. `needs` is a flag -- `1` means "only channels with a video missing a transcript";
    anything else means all of them.
    """
    sort = (query.get("sort") or DEFAULT_SORT).strip()
    if sort not in SORTS:
        raise ValueError(f"unknown sort {sort!r} (use one of {', '.join(SORTS)})")

    raw = (query.get("page") or "1").strip()
    try:
        page = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"page must be a whole number, not {raw!r}") from None
    if page < 1:
        raise ValueError(f"page must be 1 or more, not {page}")
    if page > MAX_PAGE:
        raise ValueError(f"page must be {MAX_PAGE} or less, not {page}")

    dir_raw = (query.get("dir") or "").strip()
    direction = dir_raw or DEFAULT_DIRS[sort]
    if direction not in DIRS:
        raise ValueError(f"unknown direction {dir_raw!r} (use asc or desc)")

    return {
        "page": page,
        "sort": sort,
        "dir": direction,
        "needs": (query.get("needs") or "").strip() == "1",
    }


def uses_window(sort: str, needs: bool) -> bool:
    """Whether this order needs the whole list before the page can be cut.

    `name` cannot be expressed by the aggregation at all, and `needs` must be filtered
    before pages are counted. For those two the aggregation is asked for the window and the
    page is cut here; the view and `body` must agree, so both ask this function.
    """
    return needs or sort == "name"


def body(
    sort: str = DEFAULT_SORT,
    needs: bool = False,
    page: int = 1,
    direction: str = "desc",
) -> dict:
    """The Elasticsearch body for the whole screen.

    Pure: same arguments, same dict. `size: 0` because no video document is wanted -- the
    aggregation is the answer.
    """
    if sort not in _ORDER:
        raise ValueError(f"unknown sort {sort!r}")
    page = max(1, int(page))

    # A `terms` aggregation has no `from`: that is a real parameter of a search body and a
    # fiction inside a bucket list, and an Elasticsearch that is asked for it answers 400
    # ("[terms] unknown field [from]") -- which is how this page first failed live while its
    # unit tests passed, because the tests were reading the dict this function returns
    # rather than what a cluster does with it. So the buckets are fetched up to the end of
    # the requested page and the page is cut in Python, with `_key` as the tiebreak so the
    # order is stable across requests. Cost grows with depth and stops at MAX_BUCKETS.
    depth = (
        MAX_BUCKETS if uses_window(sort, needs) else min(MAX_BUCKETS, page * PAGE_SIZE)
    )

    return {
        "size": 0,
        "track_total_hits": True,
        "aggs": {
            "channels": {
                "terms": {
                    "field": _FIELD,
                    "size": depth,
                    "min_doc_count": 1,
                    "order": bucket_order(sort, direction),
                },
                "aggs": {
                    "with_transcript": {
                        "filter": {"exists": {"field": "subtitles.name"}}
                    },
                    "without_transcript": {"filter": _NO_WORDS},
                    "newest": {"max": {"field": "date_downloaded"}},
                    # Total bytes kept for this channel. `sized` counts the documents that
                    # actually carried the field: a sum over none of them is 0, and 0 is a
                    # number this page must not print for "nobody measured it".
                    "media_size_sum": {"sum": {"field": "media_size"}},
                    "sized": {"value_count": {"field": "media_size"}},
                    "name": {
                        "top_hits": {
                            "size": 1,
                            "_source": ["channel.channel_name"],
                        }
                    },
                },
            },
            # A distinct count, not a bucket count: the terms aggregation is capped at
            # MAX_BUCKETS, so counting its buckets would report the cap as the archive.
            "total_channels": {
                "cardinality": {"field": _FIELD, "precision_threshold": 40_000}
            },
            "without_transcript": {"filter": _NO_WORDS},
        },
    }


def fetch(
    sort: str = DEFAULT_SORT,
    needs: bool = False,
    page: int = 1,
    direction: str = "desc",
) -> dict:
    """Ask the index and shape the answer. Raises Unavailable when it did not answer."""
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(
        body(sort=sort, needs=needs, page=page, direction=direction)
    )
    if status != 200:
        raise Unavailable(f"the channel index did not answer (status {status})")
    return channels(data)


def _count(node) -> int | None:
    """A single-bucket aggregation's doc_count, or None when it was not returned."""
    if not isinstance(node, dict):
        return None
    value = node.get("doc_count")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _metric(node) -> int | None:
    """A single-value metric's value, or None. `None` prints "unknown", never 0.

    A `max` on a date comes back as a float (`1.715376165E9`), and a cardinality as an int;
    both are whole numbers of something, so both are returned as one.
    """
    if not isinstance(node, dict):
        return None
    value = node.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _bucket_name(bucket: dict) -> str | None:
    """The channel's name from the one hit the bucket kept, if it kept one."""
    hits = (((bucket.get("name") or {}).get("hits") or {}).get("hits")) or []
    if not hits:
        return None
    channel = ((hits[0].get("_source") or {}).get("channel")) or {}
    return channel.get("channel_name") or None


def _label_channels(value: int | None) -> str:
    return "unknown" if value is None else f"approximately {value:,}"


def _label_videos(value: int | None, relation: str) -> str:
    """`at least N` when the index only promised a lower bound (relation `gte`)."""
    if value is None:
        return "unknown"
    return f"at least {value:,}" if relation == "gte" else f"{value:,}"


def _label_count(value: int | None) -> str:
    return "unknown" if value is None else f"{value:,}"


def _bytes_text(total: int | None, sized: int | None, videos: int | None) -> str:
    """A channel's bytes as words, honest about what the index actually measured.

    Three states, not two. `unknown` when the sum was not answered or when no document in the
    bucket carries `media_size` (a sum over nothing is 0, and 0 bytes is a claim); `at least N`
    when only some of the channel's documents carry a size, because the sum is then a floor;
    and the plain human size when every document was measured. A channel with no videos at all
    is `0 B`, which is true of a channel that stores nothing.
    """
    if total is None:
        return "unknown"
    if sized is None:
        # The cluster answered the sum but not the count beside it. The sum is still its own
        # answer, so print it rather than downgrade a measured number to "unknown".
        return human_size(total)
    if sized == 0:
        return "0 B" if videos == 0 else "unknown"
    if videos is not None and sized < videos:
        return f"at least {human_size(total)}"
    return human_size(total)


def channels(response: dict) -> dict:
    """The aggregation as rows and totals. Pure: a response in, a page's data out.

    A 200 that carries no `channels` aggregation is not an empty archive -- it is an index
    that did not do what was asked, so it raises rather than painting an empty list.
    """
    aggs = (response or {}).get("aggregations")
    if not isinstance(aggs, dict) or not isinstance(aggs.get("channels"), dict):
        raise Unavailable("the index answered without the channel aggregation")
    buckets = aggs["channels"].get("buckets")
    if not isinstance(buckets, list):
        raise Unavailable("the index answered without channel buckets")

    rows = []
    for bucket in buckets:
        if not isinstance(bucket, dict) or not bucket.get("key"):
            continue
        videos = _count(bucket)
        without = _count(bucket.get("without_transcript"))
        with_words = _count(bucket.get("with_transcript"))
        newest = _metric(bucket.get("newest"))
        size_total = _metric(bucket.get("media_size_sum"))
        sized = _count(bucket.get("sized"))
        # A `max` aggregation on a date field answers epoch **milliseconds**; the `epochdate`
        # filter takes seconds. Normalising here means the template receives one convention,
        # and the filter's tolerance of both is a second line of defence rather than the plan.
        if newest is not None and newest > 100_000_000_000:
            newest //= 1000
        rows.append(
            {
                "channel_id": bucket["key"],
                "name": _bucket_name(bucket) or bucket["key"],
                "videos": videos,
                "videos_text": _label_count(videos),
                "with_transcript": with_words,
                "with_text": _label_count(with_words),
                "without_transcript": without,
                "without_text": _label_count(without),
                # The badge and the `needs` filter use one fact, so they cannot disagree.
                "needs_work": None if without is None else without > 0,
                "newest": newest,
                "size_bytes": size_total,
                "size_text": _bytes_text(size_total, sized, videos),
            }
        )

    hits = (response.get("hits") or {}).get("total")
    total_videos = None
    relation = "eq"
    if isinstance(hits, dict):
        total_videos = hits.get("value")
        relation = hits.get("relation") or "eq"

    return {
        "rows": rows,
        "total_channels": _metric(aggs.get("total_channels")),
        "channel_count": _label_channels(_metric(aggs.get("total_channels"))),
        "total_videos": total_videos,
        "video_count": _label_videos(total_videos, relation),
        "counted_by_index": relation,
        "total_without": _count(aggs.get("without_transcript")),
        "without_count": _label_count(_count(aggs.get("without_transcript"))),
        # Documents sitting in buckets the terms aggregation did not return. Above zero
        # there are more channels than this list can reach in its current window.
        "truncated": bool(aggs["channels"].get("sum_other_doc_count") or 0),
    }
