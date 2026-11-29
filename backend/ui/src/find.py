"""Search across the archive (story B2): which other videos are about this subject.

Four pieces, kept apart on purpose:

* `parse_params` turns the address into a validated request, or raises a `ValueError` whose
  message names the value it could not honour;
* `body` turns that request into an Elasticsearch body -- pure, so the query can be asserted
  without a cluster;
* `rows` shapes hits into exactly the fields the table prints;
* `query_string` rebuilds an address that carries the same search (paging links).

Only `search` touches the cluster. A failure there raises `catalog.Unavailable`, which the
view renders as a 503 page: a search that did not run must never paint like a search that
found nothing. This archive has confused those two before, and an empty table is the shape
the mistake takes.
"""

from __future__ import annotations

from urllib.parse import urlencode

from common.src.es_connect import ElasticWrap
from ui.src.catalog import VIDEO_INDEX, Unavailable

#: Fixed. The address may not choose it: a `size` in the URL is ignored, so a page is
#: always 50 rows and two people comparing the same address are looking at the same page.
PAGE_SIZE = 50

#: Elasticsearch refuses `from + size` beyond its result window (10,000 by default), so
#: 200 pages is the deepest this page can honestly go. Past that the answer is a narrower
#: search, not a silent clamp to a different page than the address asked for.
MAX_PAGE = 200

DEFAULT_SORT = "relevance"

#: sort value -> label. `newest`/`oldest` are by the date the archive downloaded the file,
#: because that is the date the table shows; calling them "newest published" would promise
#: an ordering by a field the row does not display.
SORTS = {
    "relevance": "best match",
    "newest": "newest downloaded",
    "oldest": "oldest downloaded",
    "views": "most views",
}

HAS = {
    "any": "any",
    "transcript": "with a transcript",
    "none": "without a transcript",
}

TYPES = {
    "any": "any type",
    "videos": "videos",
    "shorts": "shorts",
    "streams": "streams",
}

SORT_CHOICES = tuple(SORTS.items())
HAS_CHOICES = tuple(HAS.items())
TYPE_CHOICES = tuple(TYPES.items())

#: What a row needs. `stats.view_count` is not printed, but it is the sort key for
#: `sort=views`; asking for it keeps one field list rather than two.
RESULT_FIELDS = [
    "youtube_id",
    "title",
    "vid_type",
    "subtitles",
    "player",
    "date_downloaded",
    "channel.channel_id",
    "channel.channel_name",
    "stats.view_count",
]

#: The fields the study names, title first. `multi_match` + `best_fields` + `operator: and`
#: means every word typed has to appear in the same field of the same video, which is what
#: "all the words" reads as to a person.
#:
#: `query_string` is deliberately NOT used and the user's text is never parsed as query
#: syntax: `query_string` reads `-`, `:`, `AND`, `*`, parentheses and `field:value` as
#: operators, so a title pasted from YouTube ("Holley 4150 - idle circuit: part 2") becomes
#: a different, narrower search than the words the person typed -- and an unbalanced quote
#: is a 400 from Elasticsearch shown as a broken page. A text box is text, not a grammar.
TERM_FIELDS = ["title^3", "description", "tags", "channel.channel_name^2"]

#: A search box this size is a sentence or two, not a document. Longer is refused by name
#: rather than truncated, because a silently shortened search is an answer to a question
#: nobody asked.
MAX_QUERY_CHARS = 200

#: Paging has to be deterministic: two hits with the same date and no tiebreaker can swap
#: places between pages, so a row is either shown twice or missed.
SORT_CLAUSES = {
    "relevance": [
        {"_score": {"order": "desc"}},
        {"date_downloaded": {"order": "desc", "missing": "_last"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "newest": [
        {"date_downloaded": {"order": "desc", "missing": "_last"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "oldest": [
        {"date_downloaded": {"order": "asc", "missing": "_last"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "views": [
        {"stats.view_count": {"order": "desc", "missing": "_last"}},
        {"date_downloaded": {"order": "desc", "missing": "_last"}},
        {"youtube_id": {"order": "asc"}},
    ],
}


def _get(query, key: str) -> str:
    value = query.get(key)
    return "" if value is None else str(value).strip()


def parse_params(query) -> dict:
    """The address as a validated search request, or a sentence saying what is wrong.

    `query` is anything with `.get` -- a `QueryDict` in the view, a plain dict in a test.
    Values are stripped, not case-folded: `sort=Newest` is refused and named rather than
    quietly treated as `newest`, because a page that shows a different order than the
    address says is the same class of lie as a button that reports work it never did.
    """
    q = _get(query, "q")
    if len(q) > MAX_QUERY_CHARS:
        raise ValueError(
            f"that search is {len(q)} characters; this page takes up to {MAX_QUERY_CHARS}"
        )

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
        raise ValueError(
            f"unknown sort {sort!r} (use relevance, newest, oldest or views)"
        )

    has = _get(query, "has") or "any"
    if has not in HAS:
        raise ValueError(
            f"unknown transcript filter {has!r} (use any, transcript or none)"
        )

    vid_type = _get(query, "type") or "any"
    if vid_type not in TYPES:
        raise ValueError(
            f"unknown video type {vid_type!r} (use any, videos, shorts or streams)"
        )

    return {
        "q": q,
        "terms": q.split(),
        "page": page,
        "sort": sort,
        "has": has,
        "type": vid_type,
    }


def body(params: dict) -> dict:
    """The Elasticsearch body for a parsed request. Pure: no cluster, no clock."""
    must: list[dict] = []
    must_not: list[dict] = []

    terms = params.get("terms") or []
    if terms:
        must.append(
            {
                "multi_match": {
                    "query": " ".join(terms),
                    "fields": list(TERM_FIELDS),
                    "type": "best_fields",
                    "operator": "and",
                }
            }
        )

    # "has a transcript" and "has none" are the two halves of one fact, so they are built
    # from the same field: presence of `subtitles.name` is what the index knows, and what
    # is on disk is a different question the watch page answers.
    if params.get("has") == "transcript":
        must.append({"exists": {"field": "subtitles.name"}})
    elif params.get("has") == "none":
        must_not.append({"exists": {"field": "subtitles.name"}})

    vid_type = params.get("type")
    if vid_type and vid_type != "any":
        must.append({"term": {"vid_type": vid_type}})

    clause: dict = {}
    if must:
        clause["must"] = must
    if must_not:
        clause["must_not"] = must_not

    page = int(params.get("page") or 1)
    return {
        "from": (page - 1) * PAGE_SIZE,
        "size": PAGE_SIZE,
        # True, not a number: the index counts every hit above its window too, so the page
        # can say "120" instead of approximating. That is also why the `gte` branch below
        # stays: if the setting ever changes, the page says "at least" rather than lying.
        "track_total_hits": True,
        "_source": list(RESULT_FIELDS),
        "sort": SORT_CLAUSES[params.get("sort") or DEFAULT_SORT],
        "query": {"bool": clause} if clause else {"match_all": {}},
    }


def rows(hits) -> list[dict]:
    """Hits shaped into the fields the table prints. Nothing is invented for a gap: a
    missing channel id stays `None` so the template can print a name without a link."""
    shaped = []
    for hit in hits or []:
        doc = hit.get("_source") or {}
        player = doc.get("player") or {}
        channel = doc.get("channel") or {}
        shaped.append(
            {
                "youtube_id": doc.get("youtube_id") or hit.get("_id"),
                "title": doc.get("title") or "(no title)",
                "vid_type": doc.get("vid_type") or "videos",
                "duration": player.get("duration"),
                "duration_str": player.get("duration_str"),
                "date_downloaded": doc.get("date_downloaded"),
                "has_transcript": bool(doc.get("subtitles")),
                "channel_id": channel.get("channel_id"),
                "channel_name": channel.get("channel_name"),
            }
        )
    return shaped


def search(params: dict) -> dict:
    """One page of results, or `Unavailable` when the index does not answer.

    `relation` is Elasticsearch's own word for the total: `eq` is a count, `gte` is a floor.
    They are carried separately because the page prints them differently -- "120" and
    "at least 120" are different statements, and only one of them is a count.
    """
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(body(params))
    if status != 200:
        raise Unavailable(f"the index did not answer for this search (status {status})")

    hits_block = (data or {}).get("hits") or {}
    total_block = hits_block.get("total") or {}
    total = int(total_block.get("value") or 0)
    relation = total_block.get("relation") or "eq"
    found = rows(hits_block.get("hits"))
    page = int(params.get("page") or 1)

    if relation == "eq":
        pages = max(1, -(-total // PAGE_SIZE))
        # The index refuses `from + size` past its result window, so the deepest page it
        # will open is MAX_PAGE. Offering "next" past that would hand the reader a link
        # whose only answer is a 400.
        last_page = min(pages, MAX_PAGE)
        next_possible = page < last_page
    else:
        # A floor is not a total: "page 3 of 200" would be a number the index did not say,
        # so no page count is offered and "next" exists only while this page came back full.
        pages = None
        last_page = MAX_PAGE
        next_possible = len(found) == PAGE_SIZE and page < MAX_PAGE

    return {
        "rows": found,
        "total": total,
        "relation": relation,
        "page": page,
        "size": PAGE_SIZE,
        "pages": pages,
        "last_page": last_page,
        "next_possible": next_possible,
    }


def query_string(params: dict, page: int | None = None) -> str:
    """The same search as a query string, with paging replaced.

    Defaults are left out so an unfiltered search reads `find/`, not `find/?sort=relevance`.
    `q` is encoded: a search for `cam & timing` has to survive being put back in an href.
    """
    pairs = []
    if params.get("q"):
        pairs.append(("q", params["q"]))
    if params.get("sort") and params["sort"] != DEFAULT_SORT:
        pairs.append(("sort", params["sort"]))
    if params.get("has") and params["has"] != "any":
        pairs.append(("has", params["has"]))
    if params.get("type") and params["type"] != "any":
        pairs.append(("type", params["type"]))

    target = params.get("page", 1) if page is None else page
    if target and int(target) > 1:
        pairs.append(("page", str(target)))

    return urlencode(pairs)
