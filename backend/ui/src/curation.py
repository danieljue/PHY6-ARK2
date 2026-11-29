"""The batch-curation preview: exactly what one selector would affect, and nothing else.

This module is both halves of the roadmap's batch-curation feature. The read half is the
preview screen: a selector is parsed into plain values, turned into one Elasticsearch body,
and the answer is shaped into the counts a page can state. The write half is the apply: a
quarantine move behind a confirmation token the preview minted -- `effect_payload`,
`count`, `page_body` and `quarantine_effect` below. Nothing it does deletes anything: no
document is removed, no file is unlinked; the effect is a rename into a dated folder with
a manifest of the original paths.

BUDGET: the whole page costs **1 read** -- one `POST ta_video/_search` whose body carries
both the 50-row sample (`size: 50`) and, in the same response, the channel breakdown and
the byte totals as aggregations. Counted the way `test_budgets.py` counts reads
(`CEILINGS[...]["reads"]`), this screen would report `"reads": 1`. The `aggs` and the
`hits` travel together on purpose: a second round trip to count what the first one already
returned is the failure mode the budget file exists to catch.

Selector semantics, stated where the page can repeat them:

* an empty selector -- no recognised key with a value -- means *everything*. The page says
  so and shows the archive totals rather than refusing;
* an unknown querystring key is ignored, and it does not make the selector "non-empty";
* a value that cannot be used (`days=abc`) is ignored **with a sentence** in `notes`,
  never a 500: a typo in an address is a reading mistake, not a broken page;
* `channel=` is one key for two facts: a value shaped like a YouTube channel id
  (`UC...`) is matched exactly on `channel.channel_id`; anything else is a name fragment
  matched on `channel.channel_name`.

`media_size` is in the index mapping (`appsettings/index_mapping.json`) and the find
screen already prints it, so bytes are summed where the index measured them. A selector
whose documents never carry the field reads "size unknown" -- a sum over nothing is 0, and
0 bytes is a claim this page does not make.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path

from common.src.env_settings import EnvironmentSettings
from common.src.es_connect import ElasticWrap
from common.src.sidecar import media_path
from ui.src.catalog import VIDEO_INDEX, Unavailable
from ui.src.find import human_size
from ui.src.find import rows as shape_rows

#: The sample table is 50 rows, fixed like every other list in the shell. The true total
#: travels beside it in `hits.total`, so the cap is stated, not hidden.
SAMPLE_SIZE = 50

#: The per-channel breakdown is a top-10 by match count, cut by the aggregation itself.
CHANNEL_BUCKETS = 10

#: The action name the confirmation token is signed over. The preview mints it and the
#: apply route verifies the same constant, which is what makes their digests agree.
ACTION = "curate.quarantine"

#: Applying a selector is a quarantine move: every matching media file is renamed into one
#: dated folder under the media root, beside a manifest of the original paths. Nothing is
#: deleted, nothing is unindexed, and restoring is a rename back per the manifest.
QUARANTINE_DIRNAME = "quarantine"
MANIFEST_NAME = "manifest.json"

#: How many documents one listing read of the effect returns. These reads happen *inside*
#: the confirmed write, after the token has been proven; the route's own pre-write budget
#: is the count re-check alone (one read).
QUARANTINE_PAGE = 200

#: The selector keys the token digest is taken over. `parse_selector` is deterministic in
#: these, so the same address previews and applies the same effect; `notes` and
#: `selector_text` are description and never travel in the digest.
SELECTOR_KEYS = (
    "channel",
    "channel_is_id",
    "days",
    "watched",
    "transcript",
    "min_duration",
)

#: A YouTube channel id, not a name fragment. `UC` plus the 22-odd characters YouTube
#: appends; anything shorter or differently shaped is read as a name to search for.
CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{10,}$")

#: What a sample row needs. Reuses the find screen's field list by shaping hits with
#: `find.rows`, so the two tables cannot disagree about what a row is.
_SOURCE_FIELDS = [
    "youtube_id",
    "title",
    "vid_type",
    "subtitles",
    "player",
    "media_size",
    "date_downloaded",
    "channel.channel_id",
    "channel.channel_name",
]

_DAY_SECONDS = 86_400

_WATCHED_TRUE = ("true", "1", "yes")
_WATCHED_FALSE = ("false", "0", "no")
_TRANSCRIPT_HAS = ("has", "with", "yes")
_TRANSCRIPT_MISSING = ("missing", "none", "no")


def _get(query, key: str) -> str:
    value = query.get(key)
    return "" if value is None else str(value).strip()


def _whole(raw: str, label: str, notes: list) -> int | None:
    """A non-negative count, or None with a sentence. Never an exception."""
    try:
        number = int(raw)
    except (TypeError, ValueError):
        notes.append(f"{label}={raw!r} was ignored: not a whole number")
        return None
    if number < 1:
        notes.append(f"{label}={raw!r} was ignored: it is not one or more")
        return None
    return number


def _parse_days(query, notes: list) -> int | None:
    raw = _get(query, "days")
    return _whole(raw, "days", notes) if raw else None


def _parse_min_duration(query, notes: list) -> int | None:
    raw = _get(query, "min_duration")
    return _whole(raw, "min_duration", notes) if raw else None


def _parse_watched(query, notes: list) -> bool | None:
    raw = _get(query, "watched").lower()
    if not raw:
        return None
    if raw in _WATCHED_TRUE:
        return True
    if raw in _WATCHED_FALSE:
        return False
    notes.append(f"watched={raw!r} was ignored: use true or false")
    return None


def _parse_transcript(query, notes: list) -> str:
    raw = _get(query, "transcript").lower()
    if not raw:
        return "any"
    if raw in _TRANSCRIPT_HAS:
        return "has"
    if raw in _TRANSCRIPT_MISSING:
        return "missing"
    notes.append(f"transcript={raw!r} was ignored: use has or missing")
    return "any"


def parse_selector(query) -> dict:
    """The address as a selector: plain values plus the sentences for what was dropped.

    `query` is anything with `.get` -- a `QueryDict` in the view, a plain dict in a test.
    Unknown keys never reach a note: a page that complains about every stray `&utm_...`
    would be noise. Only a recognised key with an unusable value earns a sentence.
    """
    notes: list[str] = []

    channel = _get(query, "channel")
    days = _parse_days(query, notes)
    watched = _parse_watched(query, notes)
    transcript = _parse_transcript(query, notes)
    min_duration = _parse_min_duration(query, notes)

    is_empty = not any(
        [
            bool(channel),
            days is not None,
            watched is not None,
            transcript != "any",
            min_duration is not None,
        ]
    )

    selector_text: list[str] = []
    if channel:
        if CHANNEL_ID.match(channel):
            selector_text.append(f"channel id {channel}")
        else:
            selector_text.append(f"channels named “{channel}”")
    if days is not None:
        selector_text.append(f"older than {days} days")
    if watched is True:
        selector_text.append("already watched")
    elif watched is False:
        selector_text.append("not watched yet")
    if transcript == "has":
        selector_text.append("with a transcript")
    elif transcript == "missing":
        selector_text.append("missing a transcript")
    if min_duration is not None:
        selector_text.append(f"longer than {min_duration} seconds")

    return {
        "channel": channel,
        "channel_is_id": bool(CHANNEL_ID.match(channel)),
        "days": days,
        "watched": watched,
        "transcript": transcript,
        "min_duration": min_duration,
        "notes": notes,
        "is_empty": is_empty,
        "selector_text": selector_text,
    }


def _channel_clause(params: dict) -> dict | None:
    """A channel id is an exact term; a name is a match, because an operator types a name."""
    channel = params.get("channel")
    if not channel:
        return None
    if params.get("channel_is_id"):
        return {"term": {"channel.channel_id": channel}}
    return {"match": {"channel.channel_name": {"query": channel}}}


def _filters(params: dict, now: float) -> tuple[list[dict], list[dict]]:
    """The must / must_not pair, split out of `body` so neither grows as selectors arrive."""
    must: list[dict] = []
    must_not: list[dict] = []

    channel = _channel_clause(params)
    if channel:
        must.append(channel)

    days = params.get("days")
    if days:
        # An integer and an explicit format. The mapping is `epoch_second`, but a float
        # serialises as 1.7644e9 and Elasticsearch then fails to parse it as epoch_millis
        # ("failed to parse date field [1.764417701198198E9]") -- a 503 from a filter that
        # looked fine against a stubbed index. State the unit rather than let it be
        # inferred, and send a whole number of seconds.
        cutoff = int(now - days * _DAY_SECONDS)
        must.append(
            {"range": {"date_downloaded": {"lt": cutoff, "format": "epoch_second"}}}
        )

    watched = params.get("watched")
    if watched is not None:
        # `player.watched` is the flag the continue screen reads. A document without the
        # field matches neither half, which is the honest answer for "never marked".
        must.append({"term": {"player.watched": watched}})

    transcript = params.get("transcript")
    if transcript == "has":
        must.append({"exists": {"field": "subtitles.name"}})
    elif transcript == "missing":
        must_not.append({"exists": {"field": "subtitles.name"}})

    min_duration = params.get("min_duration")
    if min_duration:
        must.append({"range": {"player.duration": {"gte": min_duration}}})

    return must, must_not


def _query(params: dict, now: float) -> dict:
    """The query every half of this module asks: preview, count and the effect's listing."""
    must, must_not = _filters(params, now)

    clause: dict = {}
    if must:
        clause["must"] = must
    if must_not:
        clause["must_not"] = must_not
    return {"bool": clause} if clause else {"match_all": {}}


def body(params: dict, now: float | None = None) -> dict:
    """The one Elasticsearch body: sample, breakdown and totals in a single request.

    Pure given `now`: the age filter is a range on `date_downloaded` (epoch seconds, as
    the importer writes it), so the clock is an argument and a test can pin it. `now=None`
    falls back to the real clock, which is what the view asks for.
    """
    if now is None:
        now = time.time()

    return {
        "from": 0,
        "size": SAMPLE_SIZE,
        "track_total_hits": True,
        "_source": list(_SOURCE_FIELDS),
        "sort": [
            {"date_downloaded": {"order": "desc", "missing": "_last"}},
            {"youtube_id": {"order": "asc"}},
        ],
        "query": _query(params, now),
        # The same response answers every question the page prints: the top-10 channel
        # buckets with their own byte sums, and the selector-wide byte total. One read.
        "aggs": {
            "channels": {
                "terms": {
                    "field": "channel.channel_id",
                    "size": CHANNEL_BUCKETS,
                    "min_doc_count": 1,
                    "order": [{"_count": "desc"}, {"_key": "asc"}],
                },
                "aggs": {
                    "media_size_sum": {"sum": {"field": "media_size"}},
                    "sized": {"value_count": {"field": "media_size"}},
                    "name": {
                        "top_hits": {"size": 1, "_source": ["channel.channel_name"]}
                    },
                },
            },
            "total_size": {"sum": {"field": "media_size"}},
            "sized": {"value_count": {"field": "media_size"}},
        },
    }


def _metric(node) -> int | None:
    """A single-value metric, or None. `None` prints "unknown"/"size unknown", never 0."""
    if not isinstance(node, dict):
        return None
    value = node.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _total_text(total, relation: str) -> str:
    if total is None:
        return "unknown"
    prefix = "at least " if relation == "gte" else ""
    return f"{prefix}{total:,}"


def _bytes_text(total, sized, count) -> str:
    """Bytes as words, honest about what the index measured.

    "size unknown" when the sum was not answered or when no matching document carries
    `media_size` (a sum over nothing is 0, and 0 bytes is a claim); "at least N" when only
    some of the matching documents carry a size, because the sum is then a floor.
    """
    if total is None or not sized:
        return "size unknown"
    if count and sized < count:
        return f"at least {human_size(total)}"
    return human_size(total)


def _channel_name(bucket: dict) -> str:
    hits = (((bucket.get("name") or {}).get("hits") or {}).get("hits")) or []
    name = ((hits[0].get("_source") or {}).get("channel") or {}).get("channel_name")
    return name or bucket["key"]


def _channels(buckets) -> list[dict]:
    shaped = []
    for bucket in buckets or []:
        if not isinstance(bucket, dict) or not bucket.get("key"):
            continue
        videos = bucket.get("doc_count")
        shaped.append(
            {
                "channel_id": bucket["key"],
                "name": _channel_name(bucket),
                "videos": videos,
                "videos_text": "unknown" if videos is None else f"{videos:,}",
                "bytes_text": _bytes_text(
                    _metric(bucket.get("media_size_sum")),
                    _metric(bucket.get("sized")),
                    videos,
                ),
            }
        )
    return shaped


def shape(response: dict) -> dict:
    """The search response as the page's data. Pure: a body in, a context out."""
    hits_block = ((response or {}).get("hits")) or {}
    total_block = hits_block.get("total") or {}
    total = total_block.get("value")
    relation = total_block.get("relation") or "eq"
    aggs = (response or {}).get("aggregations") or {}

    rows = shape_rows(hits_block.get("hits"))
    return {
        "total": total,
        "total_text": _total_text(total, relation),
        "relation": relation,
        "rows": rows,
        "shown": len(rows),
        "channels": _channels((aggs.get("channels") or {}).get("buckets")),
        "bytes_text": _bytes_text(
            _metric(aggs.get("total_size")), _metric(aggs.get("sized")), total
        ),
    }


def fetch(params: dict, now: float | None = None) -> dict:
    """Ask the index once and shape the answer. Raises `Unavailable` when it did not."""
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(body(params, now=now))
    if status != 200:
        raise Unavailable(
            f"the index did not answer for this selector (status {status})"
        )
    return shape(data)


# --- the apply half ---------------------------------------------------------------------


def effect_payload(params: dict, count: int | None) -> dict:
    """What a confirmation token is bound to: the normalised selector and its count.

    This is the whole identity of the effect, in the form `destructive.effect_digest`
    signs. A token minted by a preview of 3 videos carries 3 here; if the archive holds
    400 when the apply re-counts, the digest differs and `destructive.verify_token`
    refuses it as a changed effect.
    """
    return {
        "selector": {key: params.get(key) for key in SELECTOR_KEYS},
        "count": count,
    }


def count_body(params: dict, now: float | None = None) -> dict:
    """The count re-check: the selector's question with no sample and no aggregations."""
    if now is None:
        now = time.time()
    return {"size": 0, "track_total_hits": True, "query": _query(params, now)}


def count(params: dict, now: float | None = None) -> int | None:
    """Ask the index once how many documents match now. Raises `Unavailable` if it did not.

    This is the one read the apply route makes before it writes anything: the count a
    fresh preview would state, re-asked so a stale confirmation cannot act on an archive
    that has changed underneath it.
    """
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(
        count_body(params, now=now)
    )
    if status != 200:
        raise Unavailable(f"the index did not answer for this count (status {status})")
    total = ((data or {}).get("hits") or {}).get("total") or {}
    return _metric(total)


def page_body(
    params: dict, size: int, search_after: list | None = None, now: float | None = None
) -> dict:
    """One listing read of the confirmed effect: only the two fields a move needs."""
    if now is None:
        now = time.time()
    page: dict = {
        "size": size,
        "track_total_hits": False,
        "_source": ["youtube_id", "media_url"],
        # The same order as the preview, so search_after pages are stable.
        "sort": [
            {"date_downloaded": {"order": "desc", "missing": "_last"}},
            {"youtube_id": {"order": "asc"}},
        ],
        "query": _query(params, now),
    }
    if search_after is not None:
        page["search_after"] = search_after
    return page


def media_root() -> str:
    """Where the archive's media lives. A function so a test can point it at a temp dir."""
    return EnvironmentSettings.MEDIA_DIR


def _list_matches(
    params: dict, now: float, page_size: int | None = None
) -> Iterator[dict]:
    """Every matching document's id and media_url, paged with `search_after`, yielded.

    These reads are part of the confirmed write, not the route's pre-write budget: a move
    cannot be performed on paths nobody asked for. It stops on a short page, an empty one,
    or a response that does not carry sort values (a page that cannot be continued safely
    is not a page to guess from).

    It YIELDS rather than returning a list, and that is a safety property, not a style
    choice: the caller moves each document as it arrives, so a page that fails further in
    leaves the earlier moves already done -- and therefore already described by the manifest
    the caller writes on the way out. Collecting first would mean a failure in the middle of
    a 238,000-row listing moved nothing, which makes the "reversible even when the listing
    dies" promise decorative. It also keeps the whole result set out of memory.
    """
    size = page_size or QUARANTINE_PAGE
    search_after: list | None = None
    while True:
        data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(
            page_body(params, size, search_after=search_after, now=now)
        )
        if status != 200:
            raise Unavailable(
                f"the index did not answer while listing matches (status {status})"
            )
        hits = ((data or {}).get("hits") or {}).get("hits") or []
        if not hits:
            return
        for hit in hits:
            yield hit.get("_source") or {}
        if len(hits) < size:
            return
        search_after = hits[-1].get("sort")
        if not search_after:
            return


def _move_one(doc: dict, root, qdir: Path) -> tuple[dict, str | None]:
    """Move one matching document's media file, or explain why it was not moved.

    Returns `(entry, destination)`; `destination` is None when nothing moved, and the entry
    then carries a `reason`. Every refusal is a skip, never a failure: one unreadable path
    must not abandon the other 237,999.
    """
    video_id = doc.get("youtube_id") or ""
    rel = doc.get("media_url") or ""
    entry = {"video_id": video_id, "media_url": rel}

    if not rel:
        entry["reason"] = "no media_url on the document"
        return entry, None
    try:
        source = media_path(rel, str(root))
    except ValueError as error:
        entry["reason"] = f"refused path: {error}"
        return entry, None
    if not os.path.isfile(source):
        entry["reason"] = "no file at that path (already moved, or never there)"
        return entry, None

    target = qdir / Path(rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(source, target)
    except OSError as error:
        entry["reason"] = f"rename failed: {error}"
        return entry, None
    return {"video_id": video_id, "from": source, "to": str(target)}, str(target)


def _write_manifest(qdir: Path, params: dict, now: float, moved, skipped) -> None:
    """Write the manifest that makes the move reversible -- on every exit path.

    Called from the caller's `finally`, so it describes what actually moved even when the
    listing died half-way: restore is a rename of each `to` back onto its `from`.
    """
    manifest = {
        "action": ACTION,
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "selector": effect_payload(params, None)["selector"],
        "restore": "rename each `to` back onto its `from`",
        "moved": moved,
        "skipped": skipped,
    }
    (qdir / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=True, indent=1), encoding="utf-8"
    )


def quarantine_effect(
    params: dict,
    root: str | None = None,
    now: float | None = None,
    page_size: int | None = None,
) -> dict:
    """The confirmed effect: rename every matching media file into one dated folder.

    Nothing is deleted and the index is not written: each file is moved with `os.rename`
    into `<root>/quarantine/curate-<stamp>/`, keeping its relative path, and the folder
    carries a manifest of the original paths so restoring is a rename back. Sidecars,
    thumbnails and every other file are left exactly where they are. A file that cannot be
    moved is skipped with a reason, never removed; the manifest is written even when the
    listing fails part-way, so what did move is always reversible.
    """
    if now is None:
        now = time.time()
    if root is None:
        root = media_root()

    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
    base = Path(root) / QUARANTINE_DIRNAME
    qdir = base / f"curate-{stamp}"
    serial = 0
    while qdir.exists():
        serial += 1
        qdir = base / f"curate-{stamp}-{serial}"
    qdir.mkdir(parents=True)

    moved: list[dict] = []
    skipped: list[dict] = []
    try:
        for doc in _list_matches(params, now, page_size):
            entry, destination = _move_one(doc, root, qdir)
            if destination is None:
                skipped.append(entry)
            else:
                moved.append(entry)
    finally:
        _write_manifest(qdir, params, now, moved, skipped)

    return {
        "dir": str(qdir),
        "manifest": str(qdir / MANIFEST_NAME),
        "moved": moved,
        "skipped": skipped,
    }
