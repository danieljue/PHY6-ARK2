"""Search across the archive (story B2): which other videos are about this subject.

Four pieces, kept apart on purpose:

* `parse_params` turns the address into a validated request, or raises a `ValueError` whose
  message names the value it could not honour;
* `body` turns that request into an Elasticsearch body -- pure, so the query can be asserted
  without a cluster;
* `rows` shapes hits into exactly the fields the table prints;
* `query_string` rebuilds an address that carries the same search (paging links).

Two orderings are size orders, and both are stated in the units the row prints: `sort=size`
is by `media_size` (bytes) and `sort=duration` by `player.duration` (seconds). Both fields sit
on documents that need not carry them, so both clauses name an `unmapped_type`: without it a
single document that never set the field can turn the whole request into a 400, and a search
that 400s paints like a search that found nothing.

`exact=1` is the same words as a phrase instead of a bag: `multi_match` with `type: phrase`
over the title and the description, so "cam timing" means those two words next to each other
and in that order, not "somewhere in the same field". It is kept in the pager links for the
same reason the sort is -- a page two that quietly drops the mode is a different search.

Only `search` touches the cluster. A failure there raises `catalog.Unavailable`, which the
view renders as a 503 page: a search that did not run must never paint like a search that
found nothing. This archive has confused those two before, and an empty table is the shape
the mistake takes.
"""

from __future__ import annotations

import logging
from urllib.parse import urlencode

from common.src.es_connect import ElasticWrap
from ui.src import thumbs
from ui.src.catalog import VIDEO_INDEX, Unavailable

logger = logging.getLogger(__name__)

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
#: an ordering by a field the row does not display. `duration` and `size` both order longest
#: or biggest first: a second order is a second column of the table, and the table has one.
SORTS = {
    "relevance": "best match",
    "newest": "newest downloaded",
    "oldest": "oldest downloaded",
    "duration": "longest first",
    "size": "biggest file first",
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
#: `sort=views`; asking for it keeps one field list rather than two. `media_size` is printed
#: as a human size and is also the key for `sort=size`.
RESULT_FIELDS = [
    "youtube_id",
    "title",
    "vid_type",
    "subtitles",
    "player",
    "media_size",
    "date_downloaded",
    "channel.channel_id",
    "channel.channel_name",
    "stats.view_count",
    # Carried only so `?view=grid` can offer it (docs/UI-FIXES.md #5): the URL is never
    # asked for it and it changes nothing about the query. The grid is opt-in exactly
    # because this field points at i.ytimg.com.
    "vid_thumb_url",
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

#: Where a phrase has to appear. Narrower than `TERM_FIELDS` on purpose: a tag list and a
#: channel name are not sentences, so "cam timing" as a phrase over them would answer a
#: question the reader did not ask. The title keeps its weight over the description.
PHRASE_FIELDS = ["title^3", "description"]

#: The channel index, for the fallback below. It holds the channel documents themselves:
#: `channel_id`, `channel_name`, `channel_thumb_url`, `channel_views`, `channel_subs`,
#: `channel_description`, `channel_active` -- a few thousand rows, not the 238k-video
#: index, and it is never reindexed for this.
CHANNEL_INDEX = "ta_channel"

#: What the fallback asks back about a channel. Enough for a page to name it, link it and
#: show its avatar; not a full document, because the fallback answers one question.
CHANNEL_MATCH_FIELDS = [
    "channel_id",
    "channel_name",
    "channel_thumb_url",
    "channel_views",
    "channel_subs",
    "channel_description",
    "channel_active",
]

#: The runtime field the fallback matches on: the channel name with every space removed.
#: Two facts this script had to earn against the live 9.5.5 index:
#:   * `doc['channel_name'].value` is NOT usable -- `channel_name` is a `text` field and
#:     fielddata is disabled on it, so the whole request 400s. The `.keyword` multifield
#:     (normalizer `to_lower`) is what can be read per-document.
#:   * painless's `String.replaceAll(String, String)` is not the Java one: the second
#:     argument is a `Function`, and a plain `''` is a class-cast error. The Pattern
#:     literal form, `/\s+/.matcher(text).replaceAll('')`, is what runs.
#: The `size() == 0` guard keeps a document that does not carry the name from failing the
#: whole query. Verified against the live `ta_channel` (11,038 docs): `teamphy6` returns
#: exactly the channel `TEAM PHY6`.
CHANNEL_NAME_STRIPPED_SOURCE = (
    "if (doc['channel_name.keyword'].size() == 0) return; "
    "emit(/\\s+/.matcher(doc['channel_name.keyword'].value).replaceAll('').toLowerCase())"
)


def channel_fallback_body(q: str) -> dict:
    """The Elasticsearch body for the space-insensitive channel fallback. Pure.

    The query is stripped the same way the script strips the name -- every whitespace
    character out, case folded -- so `teamphy6`, `TEAM PHY6` and `team phy 6` all land on
    the same term. `size` is small on purpose: this is a fact, not a list to page through.
    """
    stripped = "".join(q.split()).lower()
    return {
        "runtime_mappings": {
            "channel_name_stripped": {
                "type": "keyword",
                "script": {"source": CHANNEL_NAME_STRIPPED_SOURCE},
            }
        },
        "query": {"term": {"channel_name_stripped": stripped}},
        "_source": list(CHANNEL_MATCH_FIELDS),
        "size": 5,
    }


def channel_match(q: str):
    """The one channel the typed text resolves to, or `None`.

    A failure here must not turn a search that ran into a page that did not: the term
    search already answered, so an unreachable channel index is a missing fact, not an
    error. Logged, and reported as no match.
    """
    try:
        data, status = ElasticWrap(f"{CHANNEL_INDEX}/_search").post(
            channel_fallback_body(q)
        )
    except (
        Exception
    ) as failure:  # noqa: BLE001 - any failure is "no match", never a 503
        logger.warning(f"[ui] find channel fallback failed: {failure}")
        return None
    if status != 200:
        logger.warning(f"[ui] find channel fallback refused (status {status})")
        return None
    hits = ((data or {}).get("hits") or {}).get("hits") or []
    if not hits:
        return None
    doc = hits[0].get("_source") or {}
    channel_id = doc.get("channel_id") or None
    channel_name = doc.get("channel_name") or None
    if not channel_id and not channel_name:
        return None
    return {
        "channel_id": channel_id,
        "channel_name": channel_name,
        # Served from the archive's own cache (`ui.src.thumbs`); the document's hotlink
        # is the fallback when the cached file is absent.
        "thumb_url": thumbs.channel_art_url(
            channel_id, fallback=doc.get("channel_thumb_url")
        ),
        "views": doc.get("channel_views"),
        "subs": doc.get("channel_subs"),
        "description": doc.get("channel_description") or None,
        "active": doc.get("channel_active"),
    }


#: A search box this size is a sentence or two, not a document. Longer is refused by name
#: rather than truncated, because a silently shortened search is an answer to a question
#: nobody asked.
MAX_QUERY_CHARS = 200

#: Paging has to be deterministic: two hits with the same date and no tiebreaker can swap
#: places between pages, so a row is either shown twice or missed.
#:
#: `unmapped_type` is on every clause whose field a document may not carry (`player.duration`,
#: `media_size`, `stats.view_count`): the day one document in the index lacks the field the
#: mapping is still there, but the day the field is absent from the mapping the whole request
#: is a 400 -- and that would read as "nothing matched". It is declared, not inferred.
#:
#: `date_downloaded` and `youtube_id` are written by the importer on every document and are in
#: the index mapping unconditionally (`epoch_second` and `keyword`), so their clauses stay as
#: they were; a `missing: _last` on a mapped field is already the right tolerance.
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
    "duration": [
        {
            "player.duration": {
                "order": "desc",
                "missing": "_last",
                "unmapped_type": "long",
            }
        },
        {"date_downloaded": {"order": "desc", "missing": "_last"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "size": [
        {
            "media_size": {
                "order": "desc",
                "missing": "_last",
                "unmapped_type": "long",
            }
        },
        {"date_downloaded": {"order": "desc", "missing": "_last"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "views": [
        {
            "stats.view_count": {
                "order": "desc",
                "missing": "_last",
                "unmapped_type": "long",
            }
        },
        {"date_downloaded": {"order": "desc", "missing": "_last"}},
        {"youtube_id": {"order": "asc"}},
    ],
}

#: Base 1024, because that is the unit every size in this archive was written in. Ordered
#: small to large, each one 1024 times the one before.
_BYTE_UNITS = ("KB", "MB", "GB", "TB")


def human_size(value) -> str:
    """Bytes as a person reads them: `999 B`, `1.0 KB`, `1.5 GB`.

    A value the row does not carry is `"unknown"`, never `0 B`: a size nobody measured is not
    a size of zero, and this page has shown "0" for "not answered" before. The formatter lives
    here rather than in a shared module because it is one page's presentation of one number --
    `library` imports this function so the two screens round the same way.
    """
    if value is None or isinstance(value, bool):
        return "unknown"
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "unknown"
    if size < 0:
        return "unknown"
    if size < 1024:
        return f"{int(size)} B"

    shown = size / 1024
    unit = 0
    # 1,048,575 bytes is 1023.999 KB; printed as "1024.0 KB" it would name a number that
    # belongs to the next unit up, so step up instead of printing it.
    while round(shown, 1) >= 1024 and unit < len(_BYTE_UNITS) - 1:
        shown /= 1024
        unit += 1
    return f"{shown:.1f} {_BYTE_UNITS[unit]}"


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
        raise ValueError(f"unknown sort {sort!r} (use one of {', '.join(SORTS)})")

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
        # A flag, `1` or nothing: `exact=0` and `exact=` are both "all the words", which is
        # the state the box is drawn in. Anything else is not a third mode to invent.
        "exact": _get(query, "exact") == "1",
    }


def body(params: dict) -> dict:
    """The Elasticsearch body for a parsed request. Pure: no cluster, no clock."""
    must: list[dict] = []
    must_not: list[dict] = []

    terms = params.get("terms") or []
    if terms:
        if params.get("exact"):
            # The same words, but as a phrase: `multi_match` with `type: phrase` is
            # `match_phrase` run once per field with the title kept heavier, and one clause
            # means one score rather than a `bool`/`should` sum that rewards a title for
            # matching and a description for matching again.
            must.append(
                {
                    "multi_match": {
                        "query": " ".join(terms),
                        "fields": list(PHRASE_FIELDS),
                        "type": "phrase",
                    }
                }
            )
        else:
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
    missing channel id stays `None` so the template can print a name without a link.

    Every gap gets a word rather than a blank cell or a zero (upstream #1224): a document the
    index answered with fewer fields than this page knows how to read is still a document the
    search matched, and dropping the row would turn a match into a smaller count than the
    count printed above it.
    """
    shaped = []
    for hit in hits or []:
        doc = hit.get("_source") or {}
        player = doc.get("player") or {}
        channel = doc.get("channel") or {}
        channel_id = channel.get("channel_id") or None
        channel_name = channel.get("channel_name") or None
        if channel_name:
            channel_text = channel_name
        elif channel_id:
            # The id is what the archive has; naming the shape of it ("channel UC...") says
            # this is a fallback rather than a name someone chose.
            channel_text = f"channel {channel_id}"
        else:
            channel_text = "channel unknown"
        shaped.append(
            {
                "youtube_id": doc.get("youtube_id") or hit.get("_id"),
                "title": doc.get("title") or "(no title)",
                "vid_type": doc.get("vid_type") or "videos",
                "duration": player.get("duration"),
                "duration_str": player.get("duration_str"),
                # Served from the archive's own cache (`ui.src.thumbs`), the document's
                # own hotlink only when the cached file is absent -- the opt-in grid no
                # longer tells Google who is looking (handover decision, 2026-11-30).
                "vid_thumb_url": thumbs.serve_url(
                    doc.get("youtube_id") or hit.get("_id"),
                    fallback=doc.get("vid_thumb_url"),
                ),
                "media_size": doc.get("media_size"),
                # One formatter for both screens; `None` reads "unknown", not "0 B".
                "size_text": human_size(doc.get("media_size")),
                "date_downloaded": doc.get("date_downloaded"),
                "has_transcript": bool(doc.get("subtitles")),
                "channel_id": channel_id,
                "channel_name": channel_name,
                "channel_text": channel_text,
            }
        )
    return shaped


def grid_rows(rows) -> list[dict]:
    """Rows shaped for the shared `ui/_grid.html` partial, from either list that
    feeds it (`find.search`'s rows, or a channel's `catalog.channel` rows -- the
    same shape, both built by `find.rows`/`catalog._rows`). One mapping instead
    of two drifting copies: the thumb key, the length fallback and the transcript
    flag are the grid's business, not each screen's.
    """
    shaped = []
    for row in rows or []:
        shaped.append(
            {
                "youtube_id": row["youtube_id"],
                "title": row["title"],
                # Only read in the grid state; this is the whole privacy trade
                # (docs/UI-FIXES.md #5) and the page says it beside the toggle.
                "thumb": row.get("vid_thumb_url"),
                "duration": row.get("duration_str")
                or ("length unknown" if not row.get("duration") else None),
                "size_text": row.get("size_text"),
                "date_downloaded": row.get("date_downloaded"),
                "has_transcript": row.get("has_transcript"),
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

    # The fallback, and only the fallback: when the term search answered with nothing,
    # the typed text may still be a channel name the index tokenizes differently
    # ("teamphy6" against a channel stored as "TEAM PHY6"). It costs a script pass over
    # the ~11k channel documents, so a search that found rows never pays it, and a
    # search with no terms (has/type filters alone) has nothing to resolve.
    channel = None
    if params.get("terms") and total == 0:
        channel = channel_match(params["q"])

    return {
        "rows": found,
        "total": total,
        "relation": relation,
        "page": page,
        "size": PAGE_SIZE,
        "pages": pages,
        "last_page": last_page,
        "next_possible": next_possible,
        # Always carried when a term search ran, `None` or the channel: the page says a
        # channel matched rather than silently substituting its videos for results.
        "channel_match": channel,
    }


def query_string(params: dict, page: int | None = None) -> str:
    """The same search as a query string, with paging replaced.

    Defaults are left out so an unfiltered search reads `find/`, not `find/?sort=relevance`.
    `q` is encoded: a search for `cam & timing` has to survive being put back in an href.
    """
    pairs = []
    if params.get("q"):
        pairs.append(("q", params["q"]))
    if params.get("exact"):
        # A page two that drops the mode is a different, wider search wearing the same words.
        pairs.append(("exact", "1"))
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
