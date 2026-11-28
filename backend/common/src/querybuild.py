"""A query builder for the video index: flexible, but not a hole in the wall.

The point is to let a caller *compose* a query -- filters, aggregations, sorting -- out
of the fields that actually exist, instead of us hardcoding a handful of endpoints. What
it deliberately cannot do: run scripts, wildcard an index name, ask for unlimited pages,
or name a field that does not exist (every rejection lists what is allowed instead).

The response always echoes the Elasticsearch body that was executed, so a caller can
see exactly what their spec became rather than trusting a black box.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path


class QueryError(ValueError):
    """A spec we refuse to run, with a message that says what would work."""


#: Where the index mapping lives, relative to this file. That file is the one definition
#: of which fields Elasticsearch can search, so it is read rather than restated here.
MAPPING_FILE = (
    Path(__file__).resolve().parents[2] / "appsettings" / "index_mapping.json"
)
VIDEO_INDEX = "video"


@lru_cache(maxsize=1)
def _field_mapping() -> dict:
    """Dotted field name -> its mapping entry, for the video index.

    A mapping file that cannot be read is not fatal: it only narrows the curated lists
    below, and an unreadable file must not empty the builder.
    """
    try:
        with open(MAPPING_FILE, "r", encoding="utf-8") as handle:
            index_config = json.load(handle).get("index_config") or []
    except (OSError, ValueError):
        return {}

    for index in index_config:
        if index.get("index_name") != VIDEO_INDEX:
            continue
        fields: dict = {}

        def walk(node: dict, prefix: str = "") -> None:
            for name, body in (node or {}).items():
                if not isinstance(body, dict):
                    continue
                if body.get("properties"):
                    walk(body["properties"], f"{prefix}{name}.")
                elif body.get("type"):
                    fields[f"{prefix}{name}"] = body

        walk(index.get("expected_map") or {})
        return fields

    return {}


def _indexed(fields: set) -> frozenset:
    """The subset of ``fields`` Elasticsearch can answer a filter on.

    A field mapped ``index: false`` is stored in ``_source`` and nowhere else. A term
    filter on one is rejected by Elasticsearch outright ("cannot search on field ...
    since it is not indexed"), which reached the caller as a 502 on a spec our own error
    message had recommended. A field the mapping does not mention is kept: this narrows
    the curated lists, it does not replace them.
    """
    mapping = _field_mapping()
    return frozenset(
        field for field in fields if mapping.get(field, {}).get("index") is not False
    )


#: Fields that exist in the document at all, searchable or not.
UNINDEXED_FIELDS = frozenset(
    field for field, body in _field_mapping().items() if body.get("index") is False
)

# Field types come from the live mapping of ta_video, not from guesswork. The curated
# sets say what the builder offers; the ``_indexed`` pass removes what the mapping says
# cannot be filtered on.
KNOWN_TERM_FIELDS = {
    "youtube_id",
    "vid_type",
    "media_url",
    "vid_thumb_url",
    "channel.channel_id",
    "channel.channel_tabs",
    "subtitles.lang",
    "subtitles.source",
    "subtitles.ext",
    "subtitles.name",
    "subtitles.media_url",
    "subtitles.url",
    "streams.type",
    "sponsorblock.segments.category",
}
TERM_FIELDS = _indexed(KNOWN_TERM_FIELDS)
KNOWN_MATCH_FIELDS = {
    "title",
    "description",
    "category",
    "tags",
    "playlist",
    "channel.channel_name",
    "channel.channel_description",
    "sponsorblock.segments.description",
    # Mapped ``text`` (analysed), so only a match filter can use it: a term query on
    # ``h264`` would look for one single token and find nothing.
    "streams.codec",
}
MATCH_FIELDS = _indexed(KNOWN_MATCH_FIELDS)
DATE_FIELDS = {
    "published",
    "date_downloaded",
    "player.watched_date",
    "vid_last_refresh",
    "channel.channel_last_refresh",
    "sponsorblock.last_refresh",
}
NUM_FIELDS = {
    "player.duration",
    "stats.view_count",
    "stats.like_count",
    "stats.dislike_count",
    "stats.average_rating",
    "comment_count",
    "media_size",
    "channel.channel_subs",
    "channel.channel_views",
    "streams.height",
    "streams.width",
    "streams.bitrate",
}
BOOL_FIELDS = {
    "active",
    "player.watched",
    "channel.channel_active",
    "channel.channel_subscribed",
    "sponsorblock.is_enabled",
    "sponsorblock.has_unlocked",
}
EXISTS_FIELDS = (
    KNOWN_TERM_FIELDS | KNOWN_MATCH_FIELDS | DATE_FIELDS | NUM_FIELDS | BOOL_FIELDS
)
#: Aggregating on an analysed text field fails in ES; only these are offered.
AGG_TERMS_FIELDS = TERM_FIELDS
SORTABLE = {
    "published",
    "date_downloaded",
    "player.duration",
    "stats.view_count",
    "stats.like_count",
    "comment_count",
    "media_size",
    "channel.channel_subs",
    "_score",
}

MAX_SIZE = 200
#: Elasticsearch's default ``index.max_result_window``: from + size must not exceed it.
MAX_RESULT_WINDOW = 10000
MAX_FROM = MAX_RESULT_WINDOW
MAX_BUCKETS = 100

#: What a caller gets per hit unless they ask for raw documents.
DEFAULT_SOURCE = [
    "youtube_id",
    "title",
    "published",
    "date_downloaded",
    "player.duration",
    "player.watched",
    "stats.view_count",
    "comment_count",
    "media_size",
    "channel.channel_id",
    "channel.channel_name",
    "vid_type",
]


def _kinds_for(field: str) -> list:
    """Which filter kinds a field accepts, so a suggestion can say how to use it."""
    kinds = []
    if field in TERM_FIELDS:
        kinds.append("term")
    if field in MATCH_FIELDS:
        kinds.append("match")
    if field in DATE_FIELDS or field in NUM_FIELDS:
        kinds.append("range")
    if field in BOOL_FIELDS:
        kinds.append("bool")
    return kinds


def _allowed_list(allowed) -> str:
    """Every field a filter kind accepts, for a rejection that names what would work."""
    return ", ".join(sorted(allowed))


def _suggest(field: str, allowed) -> list:
    """Near-misses are the common mistake: 'watched' for 'player.watched'.

    Searched across every known *searchable* field, not just the allowed set for this
    filter kind: usually the caller named a real field and used the wrong filter on it.
    A stored-but-unindexed field is never suggested, because no filter can use it.
    """
    pool = (set(allowed) | EXISTS_FIELDS) - UNINDEXED_FIELDS
    tail = field.split(".")[-1]
    hits = [
        candidate
        for candidate in sorted(pool)
        if tail and (tail in candidate or candidate.endswith("." + tail))
    ]
    return hits[:5]


def _int(value, label: str) -> int:
    """An integer parameter, refused with a QueryError instead of a 500.

    ``int("abc")`` used to reach the view as an unhandled ValueError, so a mistyped
    ``size`` was a server error rather than a sentence saying what was wrong.
    """
    if isinstance(value, bool):
        raise QueryError(f"{label} must be an integer, not a boolean")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise QueryError(f"{label} must be an integer, got {value!r}") from None


def _mapping(spec: dict, key: str) -> dict:
    """A filter block, refused when it is not an object of field -> value."""
    block = spec.get(key)
    if block is None:
        return {}
    if not isinstance(block, dict):
        raise QueryError(f"{key!r} must be an object of field: value")
    return block


def _require(field: str, allowed, label: str) -> str:
    if field in allowed:
        return field
    if field in UNINDEXED_FIELDS:
        # Not a typo and not the wrong filter kind: the field is stored but not indexed,
        # so Elasticsearch cannot answer the query at all. Silence here (or a whitelist
        # that includes it) is how a filter became a 502 instead of an answer.
        raise QueryError(
            f"{field!r} is stored but not indexed (index: false in the video mapping), "
            f"so a {label} filter on it can never match. Filter on: "
            f"{_allowed_list(allowed)}"
        )
    suggestions = _suggest(field, allowed)
    if suggestions:
        detail = ", ".join(
            (
                f"{candidate} (use {_kinds_for(candidate)[0]})"
                if _kinds_for(candidate)
                else candidate
            )
            for candidate in suggestions
        )
        raise QueryError(
            f"{field!r} is not a {label} field of ta_video. Did you mean: {detail}?"
        )
    sample = ", ".join(sorted(allowed)[:10])
    if len(allowed) > 10:
        sample += f" (first 10 of {len(allowed)})"
    raise QueryError(f"{field!r} is not a {label} field of ta_video. Allowed: {sample}")


def _clause(field: str, value, kind: str) -> dict:
    """One filter clause, with the field checked against its type set."""
    if kind == "term":
        if field in MATCH_FIELDS:
            # Analysed text has no exact term to match against; a term query here
            # silently returns nothing, which is worse than an error.
            raise QueryError(
                f"{field!r} is analysed text -- use the 'match' filter, not 'term'"
            )
        _require(field, TERM_FIELDS, "term")
        if isinstance(value, (list, tuple)):
            if not value:
                raise QueryError(f"term {field!r} got an empty list")
            return {"terms": {field: list(value)}}
        return {"term": {field: value}}

    if kind == "match":
        _require(field, MATCH_FIELDS, "match")
        if not isinstance(value, str) or not value.strip():
            raise QueryError(f"match {field!r} needs a non-empty string")
        return {"match": {field: value}}

    if kind == "range":
        _require(field, DATE_FIELDS | NUM_FIELDS, "range")
        if not isinstance(value, dict) or not value:
            raise QueryError(f"range {field!r} needs {{gte/gt/lte/lt: value}}")
        for key in value:
            if key not in ("gte", "gt", "lte", "lt"):
                raise QueryError(f"range {field!r} has unknown bound {key!r}")
        return {"range": {field: dict(value)}}

    if kind == "bool":
        _require(field, BOOL_FIELDS, "boolean")
        if not isinstance(value, bool):
            raise QueryError(
                f"bool {field!r} needs true or false, got {type(value).__name__}"
            )
        return {"term": {field: value}}

    raise QueryError(f"unknown filter kind {kind!r}")


def _aggregations(spec: dict) -> dict:
    aggs = {}
    for name, body in (spec.get("agg") or {}).items():
        if not isinstance(name, str) or not body:
            raise QueryError("each aggregation needs a name and a body")
        if not isinstance(body, dict) or len(body) != 1:
            raise QueryError(f"aggregation {name!r} must have exactly one type")
        kind, options = next(iter(body.items()))
        options = dict(options or {})

        if kind == "terms":
            field = _require(
                options.get("field", ""), AGG_TERMS_FIELDS, "terms-aggregatable"
            )
            size = _int(options.get("size", 10), f"aggregation {name!r} size")
            if size < 1 or size > MAX_BUCKETS:
                raise QueryError(f"terms size must be 1..{MAX_BUCKETS}")
            aggs[name] = {"terms": {"field": field, "size": size}}
        elif kind == "date_histogram":
            field = _require(options.get("field", ""), DATE_FIELDS, "date")
            interval = options.get("interval", "month")
            if interval not in ("day", "week", "month", "year"):
                raise QueryError("date_histogram interval must be day/week/month/year")
            aggs[name] = {
                "date_histogram": {"field": field, "calendar_interval": interval}
            }
        elif kind in ("stats", "avg", "sum", "min", "max", "cardinality"):
            field = _require(
                options.get("field", ""), NUM_FIELDS | AGG_TERMS_FIELDS, "numeric"
            )
            aggs[name] = {kind: {"field": field}}
        elif kind == "ranges":
            field = _require(options.get("field", ""), NUM_FIELDS, "numeric")
            ranges = options.get("ranges")
            if not isinstance(ranges, list) or not ranges or len(ranges) > 20:
                raise QueryError("ranges needs a list of 1..20 range objects")
            aggs[name] = {"range": {"field": field, "ranges": ranges}}
        else:
            raise QueryError(
                f"aggregation type {kind!r} is not supported. "
                "Use terms, date_histogram, stats, avg, sum, min, max, cardinality or ranges."
            )
    return aggs


def build_query(spec: dict) -> dict:
    """Turn a spec into an Elasticsearch body, or raise with a reason it will not run."""
    if not isinstance(spec, dict):
        raise QueryError("spec must be a JSON object")

    size = _int(spec.get("size", 20), "size")
    # 0 is legitimate and useful: aggregations alone, no documents fetched.
    if size < 0 or size > MAX_SIZE:
        raise QueryError(f"size must be 0..{MAX_SIZE}")
    offset = _int(spec.get("from", 0), "from")
    if offset < 0 or offset > MAX_FROM:
        raise QueryError(f"from must be 0..{MAX_FROM}")
    # Deep paging: Elasticsearch refuses a request whose from + size passes
    # index.max_result_window with a 500, and the view reported that as a 502 -- an
    # ordinary "one page too far" request presented as a broken endpoint. Say which
    # page it was and where the wall is.
    if offset + size > MAX_RESULT_WINDOW:
        page = offset // size + 1 if size else 1
        raise QueryError(
            f"page {page} would need results beyond the {MAX_RESULT_WINDOW} window "
            f"(from {offset} + size {size}); ask for a smaller page or narrow the filter"
        )

    must, should, must_not = [], [], []
    have_filter = False

    for field, value in _mapping(spec, "term").items():
        must.append(_clause(field, value, "term"))
        have_filter = True
    for field, value in _mapping(spec, "match").items():
        must.append(_clause(field, value, "match"))
        have_filter = True
    for field, value in _mapping(spec, "range").items():
        must.append(_clause(field, value, "range"))
        have_filter = True
    for field, value in _mapping(spec, "bool").items():
        must.append(_clause(field, value, "bool"))
        have_filter = True
    for field in spec.get("exists") or []:
        must.append({"exists": {"field": _require(field, EXISTS_FIELDS, "known")}})
        have_filter = True
    for field in spec.get("missing") or []:
        must_not.append({"exists": {"field": _require(field, EXISTS_FIELDS, "known")}})
        have_filter = True
    for field, value in _mapping(spec, "any").items():
        should.append(_clause(field, value, "term"))
        have_filter = True

    if not have_filter:
        # An unfiltered aggregation is legitimate; an unfiltered page is a scan.
        if not spec.get("agg"):
            raise QueryError(
                "refusing to run an unfiltered query -- give at least one filter or an aggregation"
            )

    bool_query = {}
    if must:
        bool_query["must"] = must
    if should:
        bool_query["should"] = should
        bool_query["minimum_should_match"] = 1
    if must_not:
        bool_query["must_not"] = must_not

    body = {
        "size": size,
        "from": offset,
        # Without this Elasticsearch stops counting at 10,000 and reports
        # "relation: gte" -- so "how many videos lack captions?" answers 10,000. The
        # whole point of an aggregation endpoint is exact counts.
        "track_total_hits": True,
        "query": {"bool": bool_query} if bool_query else {"match_all": {}},
    }

    sort = spec.get("sort") or [{"date_downloaded": "desc"}]
    if not isinstance(sort, list):
        sort = [sort]
    clean_sort = []
    for item in sort:
        if not isinstance(item, dict) or len(item) != 1:
            raise QueryError("sort must be a list of {field: 'asc'|'desc'} objects")
        field, direction = next(iter(item.items()))
        if direction not in ("asc", "desc"):
            raise QueryError(f"sort direction for {field!r} must be asc or desc")
        if field != "_score":
            _require(field, SORTABLE, "sortable")
        clean_sort.append({field: {"order": direction}})
    body["sort"] = clean_sort

    aggs = _aggregations(spec)
    if aggs:
        body["aggregations"] = aggs

    if spec.get("raw"):
        pass
    else:
        requested = spec.get("source")
        if requested:
            fields = [_require(f, EXISTS_FIELDS, "known") for f in requested]
        else:
            fields = DEFAULT_SOURCE
        body["_source"] = fields

    return body


def _dig(source: dict, dotted: str):
    """Read ``player.duration`` out of a nested document."""
    current = source
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
        if current is None:
            return None
    return current


def shape_response(data: dict, base_url: str, body: dict, raw: bool = False) -> dict:
    """Flatten ES's envelope into something an agent can use directly.

    Dotted field names are honoured: asking for ``player.duration`` returns a
    ``player.duration`` key, not a nested ``{"player": {"duration": ...}}`` tree. The
    spec speaks in dotted names, so the answer should too.
    """
    hits_block = data.get("hits") or {}
    total = hits_block.get("total")
    matched_exactly = True
    if isinstance(total, dict):
        matched_exactly = total.get("relation") == "eq"
        total = total.get("value")

    requested = body.get("_source")
    hits = []
    for hit in hits_block.get("hits") or []:
        source = hit.get("_source") or {}
        video_id = _dig(source, "youtube_id") or hit.get("_id")
        row = {"youtube_id": video_id, "score": hit.get("_score")}
        if raw:
            row["_source"] = source
        elif isinstance(requested, list):
            for field in requested:
                row[field] = _dig(source, field)
        else:
            row.update(source)
        if video_id:
            row["player_url"] = f"{base_url.rstrip('/')}/video/{video_id}/"
        hits.append(row)

    out = {
        "total": total,
        "matched_exactly": matched_exactly,
        "count": len(hits),
        "hits": hits,
        "query_executed": body,
    }
    aggregations = data.get("aggregations")
    if aggregations:
        out["aggregations"] = aggregations
    return out
