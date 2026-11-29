"""The half-finished pile: what the archive has *not marked watched* (story A6).

Read the page as its title says. The only thing `ta_video` stores about watching is a
boolean; a document is listed here because `player.watched` is not `true`, which is a
weaker statement than "you started this and stopped".

The inventory below was read from the live cluster before the page was designed, not
assumed (`ta_video` is an alias for `ta_video_v2` there):

    player.duration      long      seconds
    player.duration_str  keyword   index: false
    player.watched       boolean
    player.watched_date  date      epoch_second

That is the whole of `player`. There is no position, no progress, no offset, no playhead
field -- those four names are absent from the mapping, not merely unset. So this page
reports "not marked watched", and it says out loud that it cannot know where in a video
playback stopped.

Two counts from the same index also shaped the query. At the time of writing there were
238,425 documents: 98 marked watched, 238,275 carrying an explicit `false`, and 52 with no
`player.watched` at all. Hence `must_not term watched=true` rather than
`term watched=false`: a document that never had the flag written is still a candidate for
"unfinished", and a hard `term false` would drop it. The same fact is why the empty state
cannot claim completion -- an archive that never set the flag looks exactly like one that
finished everything -- so when the list is empty the view asks `flag_usage` how much of the
archive carries the flag before it chooses a sentence.

Who sets the flag, in this codebase: a person toggling watched in the classic UI, which
posts to `/api/watched/` (`common.src.watched.WatchState`), or the player's progress
report, `POST /api/video/<id>/progress/`, once the position it carries passes
`common.src.helper.calc_is_watched`. A freshly indexed download starts with the flag false
(`video.src.index` / `video.src.meta_embed`), which is why most of this pile is simply
never played rather than half-watched. Playback positions do exist in this system, but in
Redis, per user and expiring -- not in this index, and not something this page reads.

Four functions are pure (`parse_params`, `body`, `rows`, `count_text`, plus `empty_kind`),
which is what lets the query and the sentences be asserted without a cluster. Only
`search` and `flag_usage` talk to Elasticsearch, and both raise `catalog.Unavailable`
rather than returning an empty list: a broken index must not paint like a finished pile
(R5).
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from common.src.es_connect import ElasticWrap
from ui.src.catalog import VIDEO_INDEX, Unavailable

#: Fixed. The address may not choose it: a `size` in the URL is ignored, so a page is
#: always 50 rows and two people comparing the same address see the same page.
PAGE_SIZE = 50

#: Elasticsearch refuses `from + size` beyond its result window (10,000 by default), which
#: is 200 pages here. Past that the honest answer is a narrower filter, not a page number
#: clamped to something the address did not ask for.
MAX_PAGE = 200

TYPES = {
    "any": "any type",
    "videos": "videos",
    "shorts": "shorts",
    "streams": "streams",
}

TYPE_CHOICES = tuple(TYPES.items())

#: Sortable headings (docs/UI-FIXES.md #3): the two columns this page can order are
#: Length and Archived, both numbers on fields the index maps, and both toggle with
#: `?sort=<key>&dir=<asc|desc>`. The default stays the order this screen has always
#: been in -- newest download first -- so the pile a reader opens is the same pile.
SORT_KEYS = {
    "added": "date_downloaded",
    "length": "player.duration",
}
DEFAULT_SORT = "added"
DIRS = ("asc", "desc")
DEFAULT_DIRS = {"added": "desc", "length": "desc"}

#: What a row prints. `stats.view_count` is not shown; it is asked for because the row
#: shape stays one list rather than two, the same convention `ui.src.find` follows.
ROW_FIELDS = [
    "youtube_id",
    "title",
    "vid_type",
    "published",
    "date_downloaded",
    "subtitles",
    "player.duration",
    "player.duration_str",
    "player.watched",
    "channel.channel_id",
    "channel.channel_name",
    "stats.view_count",
]


#: `date_downloaded` ties are broken by id so paging is deterministic: without a
#: tiebreaker two rows with the same date can swap places between pages, and a row is then
#: either shown twice or missed. `missing: _last` keeps the 52 documents that predate a
#: field in one place instead of dropping them off the list.
def sort_clauses(sort: str, direction: str) -> list:
    """The order the pile is read in, ending on the same stable tiebreak in every shape.

    The default shape -- `added` descending -- is exactly the `SORT` list this module
    has always asked for, so a page with no sort in its address is byte-for-byte the
    same request it was. `player.duration` declares `unmapped_type` for the same reason
    `find.py` does: a document that never carried the field must not turn the request
    into a 400 that reads as "nothing left".
    """
    field = SORT_KEYS[sort]
    head = {field: {"order": direction, "missing": "_last"}}
    if field == "player.duration":
        head[field]["unmapped_type"] = "long"
    return [
        head,
        {"date_downloaded": {"order": "desc", "missing": "_last"}},
        {"youtube_id": {"order": "asc"}},
    ]


#: ASCII digits only: `int()` also accepts `1_0` (ten) and non-Latin numerals, and a page
#: number that silently means something other than what it says is the same defect as a
#: filter that shows a different list than the address bar.
_DIGITS = re.compile(r"[0-9]{1,7}")


def _get(query, key: str) -> str:
    value = query.get(key)
    return "" if value is None else str(value).strip()


def parse_params(query) -> dict:
    """The address as a validated request, or a `ValueError` naming what it cannot honour.

    `query` is anything with `.get` -- a `QueryDict` in the view, a plain dict in a test.
    Values are stripped, not case-folded: `type=Videos` is refused and named rather than
    quietly treated as `videos`, because a page that shows a different list than the
    address says is a lie of the same family as a broken index painted as "nothing left".
    """
    page_raw = _get(query, "page")
    if not page_raw:
        page = 1
    else:
        if not _DIGITS.fullmatch(page_raw):
            raise ValueError(f"page must be a whole number: {page_raw!r}")
        page = int(page_raw)
        if not 1 <= page <= MAX_PAGE:
            raise ValueError(
                f"page must be between 1 and {MAX_PAGE}: {page_raw!r} "
                f"(the index cannot page past {MAX_PAGE * PAGE_SIZE:,} rows)"
            )

    vid_type = _get(query, "type") or "any"
    if vid_type not in TYPES:
        raise ValueError(
            f"unknown video type {vid_type!r} (use any, videos, shorts or streams)"
        )

    sort = _get(query, "sort") or DEFAULT_SORT
    if sort not in SORT_KEYS:
        raise ValueError(f"unknown sort {sort!r} (use one of {', '.join(SORT_KEYS)})")

    dir_raw = _get(query, "dir")
    direction = dir_raw or DEFAULT_DIRS[sort]
    if direction not in DIRS:
        raise ValueError(f"unknown direction {dir_raw!r} (use asc or desc)")

    return {"page": page, "type": vid_type, "sort": sort, "dir": direction}


def body(params: dict) -> dict:
    """The Elasticsearch body for a parsed request. Pure: no cluster, no clock.

    `must_not watched=true` is the point of the whole module. `term watched=false` would be
    a narrower question than the page asks: a document whose flag was never written is not
    marked watched either, and it is exactly the document this pile is for.
    """
    must: list[dict] = []
    vid_type = params.get("type") or "any"
    if vid_type != "any":
        must.append({"term": {"vid_type": vid_type}})

    must_not = [{"term": {"player.watched": True}}]

    clause: dict = {"must_not": must_not}
    if must:
        clause["must"] = must

    page = int(params.get("page") or 1)
    return {
        "from": (page - 1) * PAGE_SIZE,
        "size": PAGE_SIZE,
        # True, not a number: the index counts past its own window, so the page can say
        # "238,327" instead of approximating. The `gte` branch in `count_text` stays for the
        # day that setting changes.
        "track_total_hits": True,
        "sort": sort_clauses(
            params.get("sort") or DEFAULT_SORT,
            params.get("dir") or DEFAULT_DIRS[params.get("sort") or DEFAULT_SORT],
        ),
        "_source": list(ROW_FIELDS),
        "query": {"bool": clause},
        # Asked in the same request, scoped by the same query: "of these, how many have no
        # words" is the one number a re-opening decision needs, and a second round trip
        # could count a different set of documents while downloads are arriving.
        "aggs": {
            "no_transcript": {
                "filter": {
                    "bool": {"must_not": [{"exists": {"field": "subtitles.name"}}]}
                }
            }
        },
    }


def rows(hits) -> list[dict]:
    """Hits shaped into the fields the table prints. A gap stays `None`, never invented."""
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
                "published": doc.get("published"),
                "has_transcript": bool(doc.get("subtitles")),
                # Kept as it was found: `None` is a document whose flag was never written,
                # which is a different fact from `False` even though both are listed here.
                "watched": player.get("watched"),
                "channel_id": channel.get("channel_id"),
                "channel_name": channel.get("channel_name"),
            }
        )
    return shaped


def count_text(total, relation: str = "eq") -> str:
    """The total as a sentence, with Elasticsearch's relation honoured.

    `eq` is a count; `gte` is a floor, and a floor printed as a count is a number the index
    never gave. Unknown is "unknown", never zero -- a zero would read as an empty pile.
    """
    try:
        number = int(total)
    except (TypeError, ValueError):
        return "an unknown number of videos not marked watched"
    text = f"{number:,} not marked watched"
    return f"at least {text}" if relation == "gte" else text


def search(params: dict) -> dict:
    """One page of the pile, or `Unavailable` when the index does not answer."""
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(body(params))
    if status != 200:
        raise Unavailable(f"the video index did not answer (status {status})")

    block = (data or {}).get("hits")
    if not isinstance(block, dict) or "total" not in block:
        # A 200 without a total is a broken answer, not an empty archive. Refusing is the
        # only reading that cannot be mistaken for "nothing left".
        raise Unavailable(
            "the video index answered without a total, so this page cannot say how many "
            "videos are unmarked"
        )

    total_block = block.get("total")
    if isinstance(total_block, dict):
        total = total_block.get("value")
        relation = total_block.get("relation") or "eq"
    else:  # Elasticsearch before 7 answered with a bare number
        total = total_block
        relation = "eq"
    if total is None:
        raise Unavailable(
            "the video index answered without a total, so this page cannot say how many "
            "videos are unmarked"
        )
    total = int(total)

    found = rows(block.get("hits"))
    page = int(params.get("page") or 1)
    if relation == "eq":
        pages = max(1, -(-total // PAGE_SIZE))
        next_possible = page < pages
    else:
        # A floor is not a total: "page 3 of 200" would be a number the index did not say,
        # so no page count is offered and "next" exists only while this page came back full.
        pages = None
        next_possible = len(found) == PAGE_SIZE and page < MAX_PAGE

    aggregate = (data.get("aggregations") or {}).get("no_transcript") or {}
    no_transcript = aggregate.get("doc_count")

    return {
        "rows": found,
        "total": total,
        "relation": relation,
        "page": page,
        "size": PAGE_SIZE,
        "pages": pages,
        "next_possible": next_possible,
        "no_transcript": None if no_transcript is None else int(no_transcript),
        "type": params.get("type") or "any",
    }


def flag_usage() -> dict:
    """How much of the archive has ever used the flag. Asked only when the list is empty.

    An empty list has two causes that look identical: everything is marked watched, or the
    flag has never been written at all. The archive cannot be asked "did you finish" -- it
    can only be asked whether it has the field -- and this is that question.
    """
    request_body = {
        "size": 0,
        "track_total_hits": True,
        "query": {"match_all": {}},
        "aggs": {
            "with_flag": {"filter": {"exists": {"field": "player.watched"}}},
            "marked_watched": {"filter": {"term": {"player.watched": True}}},
        },
    }
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(request_body)
    if status != 200:
        raise Unavailable(f"the video index did not answer (status {status})")

    block = (data or {}).get("hits") or {}
    total_block = block.get("total")
    total = total_block.get("value") if isinstance(total_block, dict) else total_block
    if total is None:
        raise Unavailable(
            "the video index answered without a total, so it did not say whether the "
            "watched flag is used"
        )

    aggregates = data.get("aggregations") or {}
    with_flag = (aggregates.get("with_flag") or {}).get("doc_count")
    marked = (aggregates.get("marked_watched") or {}).get("doc_count")
    if with_flag is None or marked is None:
        raise Unavailable(
            "the video index did not say how much of the archive uses the watched flag"
        )

    return {
        "total": int(total),
        "with_flag": int(with_flag),
        "marked_watched": int(marked),
    }


def empty_kind(listing: dict, usage: dict | None) -> str | None:
    """Which empty this is, as one of a closed set of keys the template words.

    `usage` is `flag_usage()`'s answer, or `None` when it could not be asked. The order
    matters: "the flag was never used" must be decided before "everything is watched",
    because from the outside those two archives are the same page.
    """
    if listing["rows"]:
        return None
    if listing["total"]:
        return "past_end"
    if usage is None:
        return "flag_unknown"

    total = int(usage.get("total") or 0)
    with_flag = int(usage.get("with_flag") or 0)
    marked = int(usage.get("marked_watched") or 0)

    if not total:
        return "archive_empty"
    if not with_flag:
        return "never_set"
    if marked >= total:
        return "all_watched"
    if listing.get("type") not in (None, "any"):
        return "none_of_type"
    # Every document carries the flag, not all of them are marked, and yet nothing was
    # listed: the index contradicts itself. Say unknown rather than pick a sentence.
    return "flag_unknown"


def query_string(params: dict, page: int | None = None) -> str:
    """The same filter as a query string, with paging replaced.

    Defaults are left out, so an unfiltered pile reads `continue/`, not
    `continue/?type=any&page=1`.
    """
    pairs = []
    if params.get("type") and params["type"] != "any":
        pairs.append(("type", params["type"]))
    sort = params.get("sort") or DEFAULT_SORT
    if sort != DEFAULT_SORT:
        pairs.append(("sort", sort))
        # A non-default sort carries its direction with it, so a page two never
        # quietly falls back to the order the address does not say.
        direction = params.get("dir") or DEFAULT_DIRS[sort]
        if direction != DEFAULT_DIRS[sort]:
            pairs.append(("dir", direction))

    target = params.get("page", 1) if page is None else page
    if target and int(target) > 1:
        pairs.append(("page", str(target)))

    return urlencode(pairs)
