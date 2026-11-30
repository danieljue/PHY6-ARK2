"""The home page's data: the newest downloads, and this reader's own positions.

Two reads, no third:

* `recent` -- one search over `ta_video`, newest download first, with a channel
  cardinality riding in the same request so the rail can say how many channels
  the archive holds without a second round trip;
* `positions` -- one Redis read of `{user_id}:progress:*`, the only place a
  playback position lives. The index (`ta_video.player`) carries a duration,
  a watched flag and a date, and no playhead at all, so "continue watching"
  here means exactly what the reader's own Redis records and nothing more.

The position records expire (`set_message` wrote them with a TTL), so an empty
strip is the honest state of an archive whose reader has no stored positions --
not evidence that nothing is half-watched. A Redis that does not answer is a
sentence in the rail, never a broken page and never silence that reads as
"nothing to continue".
"""

from __future__ import annotations

import json
import logging

from common.src.es_connect import ElasticWrap
from common.src.ta_redis import RedisArchivist
from ui.src import find
from ui.src.catalog import VIDEO_INDEX, Unavailable

logger = logging.getLogger(__name__)

#: Fixed, the same rule as find (`ui.src.find.PAGE_SIZE`): the address may not
#: choose a page size, so two readers comparing the same address see the same page.
PAGE_SIZE = 50

#: Elasticsearch refuses `from + size` past its result window, exactly as find
#: says it does: a page beyond this is refused with the value named, not clamped
#: to a different page than the address asked for.
MAX_PAGE = 200


def parse_page(query) -> int:
    """`?page=` as a whole number between 1 and MAX_PAGE, or `ValueError` naming it.

    `query` is anything with `.get` -- a `QueryDict` in the view, a dict in a test.
    """
    raw = query.get("page")
    raw = "" if raw is None else str(raw).strip()
    if not raw:
        return 1
    try:
        page = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"page must be a whole number: {raw!r}") from None
    if not 1 <= page <= MAX_PAGE:
        raise ValueError(f"page must be between 1 and {MAX_PAGE}: {raw!r}")
    return page


def recent(page: int) -> dict:
    """One page of the newest downloads, plus the archive's channel count.

    One request: the rows, the total (`track_total_hits`, so the count is exact)
    and a `cardinality` over `channel.channel_id` ride in the same body -- the
    rail's counts are facts the page already had to ask for, not a third read.
    Raises `Unavailable` when the index does not answer, the same refusal find
    raises and the view renders as a 503.
    """
    body = {
        "from": (page - 1) * PAGE_SIZE,
        "size": PAGE_SIZE,
        "track_total_hits": True,
        # The same field list find's table prints (`find.RESULT_FIELDS`), reused
        # rather than copied: one field list, so the two lists cannot disagree
        # about what a row carries.
        "_source": list(find.RESULT_FIELDS),
        # `date_downloaded` is an `epoch_second` date: a field sort needs no unit,
        # and the `youtube_id` tiebreaker keeps two same-second downloads from
        # swapping places between pages.
        "sort": [
            {"date_downloaded": {"order": "desc", "missing": "_last"}},
            {"youtube_id": {"order": "asc"}},
        ],
        "query": {"match_all": {}},
        "aggs": {"channels_seen": {"cardinality": {"field": "channel.channel_id"}}},
    }
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_search").post(body)
    if status != 200:
        raise Unavailable(
            f"the index did not answer for the newest downloads (status {status})"
        )

    hits_block = (data or {}).get("hits") or {}
    total = int(((hits_block.get("total") or {}).get("value") or 0))
    return {
        "rows": find.rows(hits_block.get("hits")),
        "total": total,
        "page": page,
        "size": PAGE_SIZE,
        "pages": max(1, -(-total // PAGE_SIZE)),
        # A page past the result window is refused by `parse_page`, so this page
        # is always inside the index's window and `next` exists while rows remain.
        "next_possible": page * PAGE_SIZE < total,
        "channels_seen": int(
            (((data or {}).get("aggregations") or {}).get("channels_seen") or {}).get(
                "value"
            )
            or 0
        ),
    }


#: A dead store, said out loud (R5): the strip is not "empty", the page could
#: not read it.
REDIS_UNREADABLE = (
    "the reader's playback positions could not be read, "
    "so the continue-watching strip cannot be shown"
)


def positions(user_id) -> tuple[list, str | None]:
    """This reader's playback positions: one Redis read, or the sentence that
    says it did not answer.

    The key pattern is `{user_id}:progress:*` -- the same records
    `video.views.VideoProgressView` writes and the API's continue filter reads
    (`query_building._build_continue_must`). Each record is the video's `player`
    dict plus `position`, `youtube_id` and `watched`. Any failure to answer --
    connection refused, timeout, a command the server rejects -- is caught here
    and returned as a sentence, because a strip this page cannot read must say
    so, not look empty.
    """
    try:
        records = RedisArchivist().list_items(f"{user_id}:progress:")
    except Exception as problem:  # noqa: BLE001 - a dead Redis is a sentence, not a 500
        logger.warning(f"[ui] home continue positions unreadable: {problem}")
        return [], REDIS_UNREADABLE
    return records or [], None


#: A strip search that did not answer -- said, not swallowed (R5).
_MSEARCH_FAILED = "the videos for the continue-watching strip did not answer"

#: The `_msearch` header for the one query the strip asks: the ids in one
#: request, never one GET per id.
_MSEARCH_HEAD = {"index": VIDEO_INDEX}


def _msearch_body(ids: list[str]) -> str:
    """The NDJSON body an `_msearch` over `ta_video` takes: a header line, then
    the query line. Pure."""
    query = {
        "query": {"ids": {"values": ids}},
        # The ids bound the answer; `size` is belt and braces so a body without
        # it cannot come back trimmed by a default.
        "size": len(ids),
        "_source": list(find.RESULT_FIELDS),
    }
    return "\n".join(json.dumps(part) for part in (_MSEARCH_HEAD, query)) + "\n"


def continue_rows(records: list) -> tuple[list, str | None]:
    """The continue-watching strip: the records' videos in ONE `_msearch`, in
    record order, with the position each was left at.

    Records whose id the index no longer has are dropped silently -- a position
    can outlive the video it names (expired TTL aside, an archive that moved on).
    A failed `_msearch` is a sentence for the strip, not a broken page: the
    recent grid below it already answered.
    """
    ids = [
        str(record["youtube_id"]).strip()
        for record in records or []
        if record.get("youtube_id")
    ]
    if not ids:
        return [], None

    answer, problem = _ids_answer(ids)
    if problem:
        return [], problem

    shaped = _shaped_hits(answer)
    kept = [
        _one_card(record, shaped)
        for record in records or []
        if record.get("youtube_id") in shaped
    ]
    return kept, None


def _ids_answer(ids: list[str]) -> tuple[dict | None, str | None]:
    """The `_msearch`'s one response block, or the refusal sentence."""
    data, status = ElasticWrap(f"{VIDEO_INDEX}/_msearch").post(
        _msearch_body(ids), ndjson=True
    )
    if status != 200:
        logger.warning(f"[ui] home continue msearch refused (status {status})")
        return None, _MSEARCH_FAILED

    answers = (data or {}).get("responses") or []
    if answers and answers[0].get("error"):
        logger.warning(f"[ui] home continue msearch errored: {answers[0]['error']}")
        return None, _MSEARCH_FAILED
    return answers[0], None


def _shaped_hits(answer: dict) -> dict:
    """The response's hits shaped by `find.rows`, keyed by id."""
    shaped = {}
    for hit in (answer.get("hits") or {}).get("hits") or []:
        for row in find.rows([hit]):
            shaped[row["youtube_id"]] = row
    return shaped


def _one_card(record: dict, shaped: dict) -> dict:
    """One strip card: the shaped row plus the position it was left at, the bar
    percentage, and the seek address. A row the index no longer has never gets
    here (dropped in `continue_rows`), never rendered half-formed."""
    row = shaped[record["youtube_id"]]
    pct = None
    try:
        at = int(record.get("position")) if record.get("position") is not None else None
    except (TypeError, ValueError):
        at = None
    if at is not None and row.get("duration"):
        try:
            pct = min(100, max(0, round(at * 100 / int(row["duration"]))))
        except (TypeError, ValueError, ZeroDivisionError):
            pct = None
    return {
        **row,
        # `find.rows` carries the poster as `vid_thumb_url`; the strip's template --
        # like the grid's -- reads `thumb`. Without this line every card fell back to
        # its initial, which is what the screenshot showed and no test caught: the
        # fixture set `thumb` directly, so the mapping was never exercised.
        "thumb": row.get("vid_thumb_url"),
        "at": at,
        "pct": pct,
        "has_bar": pct is not None,
        "has_pos": at is not None,
        # `/video/<id>/?t=<position>`: the watch page's own seek address.
        "href": (
            f"/v2/video/{row['youtube_id']}/?t={at}"
            if at is not None
            else f"/v2/video/{row['youtube_id']}/"
        ),
    }
