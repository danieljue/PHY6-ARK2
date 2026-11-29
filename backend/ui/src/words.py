"""The words screen: what the archive says, and the second it says it.

`common.src.deepsearch` already owns the caption query, the relaxation ladder and the
shaping of a fragment into a citable moment. This module is the screen's half of that
bargain: it reads the address, walks the ladder, and turns the answer into rows whose
links belong to this shell.

Three decisions are made here rather than in a template:

* the ladder is walked exactly as the API walks it -- phrase, then all the words, then any
  of the words -- and the rung that answered is carried out with the rows, because a loose
  answer that renders like a strict one is a lie the layout commits, not the reader;
* the link is rebuilt as `/v2/video/<id>/?t=<second>`. `deepsearch.player_link` answers
  `/video/<id>/?t=..`, which is the React app's URL space; each UI builds its own player
  address, and rendering that one here would send a reader out of the server-rendered
  shell through a door that looks like a row;
* `total_fragments` is reported as the index stated it. Above its result window the index
  answers a floor ("gte"), and then the page says "at least" -- a floor is not a count.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from common.src import coverage as caption_coverage
from common.src import deepsearch
from common.src.es_connect import ElasticWrap
from ui.src.catalog import Unavailable

#: Fixed, and not read from the address. Twenty moments is a screenful of lines, which is
#: what this page is for -- the address cannot ask for a hundred of them.
PAGE_SIZE = 20

#: Fragments asked for per rung. Four pages' worth, because `collapse_fragments` merges the
#: neighbouring five-cue chunks that carry the same sentences; asking for exactly the page
#: would come back with half a page of distinct moments.
ASK = PAGE_SIZE * 4

#: Elasticsearch serves `from + size` up to this many hits and refuses beyond it. It is the
#: index's number, not this page's preference, so the refusal below names it.
WINDOW = 10_000

#: The deepest page whose request still fits the window: (page - 1) * PAGE_SIZE + ASK.
MAX_PAGE = (WINDOW - ASK) // PAGE_SIZE + 1

#: A caption search box holds a phrase, not a document. Longer is refused by name rather
#: than truncated, because a silently shortened search answers a question nobody asked.
MAX_QUERY_CHARS = 200

#: The ladder, in the order the module and the API both try it.
RELAXATIONS = tuple(deepsearch.RELAXATIONS)

#: Rung -> the words a person reads. The page prints these, never the slug.
LABELS = {
    "phrase": "phrase match",
    "all-words": "all of the words",
    "any-words": "any of the words",
}

#: (rung, label) for the one control that pins a rung.
CHOICES = tuple((rung, LABELS[rung]) for rung in RELAXATIONS)

#: Identifiers, not text: a channel id or a YouTube id that carries a space or a quote is a
#: typo, and naming it is more useful than sending it to the index as a term.
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: A language subtag: `en`, `pt`, `pt-BR`.
_LANG = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,9}$")

#: Phrases a person in this archive would actually type, shown on the landing state as
#: links that run the search. Car repairs, because that is what the channels say.
EXAMPLES = ("knock sensor", "cam timing", "valve lash")


def _get(query, key: str) -> str:
    value = query.get(key)
    return "" if value is None else str(value).strip()


def parse_params(query) -> dict:
    """The address as a validated request, or a ValueError naming what it cannot honour.

    `query` is anything with `.get` -- a `QueryDict` in the view, a plain dict in a test.

    An empty `q` is not refused: it is the landing state, the page explaining itself
    before anything is searched. Only a value the page cannot honour is a ValueError.
    """
    text = _get(query, "q")
    if len(text) > MAX_QUERY_CHARS:
        raise ValueError(
            f"that search is {len(text)} characters; this page takes up to "
            f"{MAX_QUERY_CHARS}"
        )

    relax = _get(query, "relax")
    if relax and relax not in RELAXATIONS:
        raise ValueError(
            f"unknown relax {relax!r} (use one of {', '.join(RELAXATIONS)})"
        )

    return {
        "q": text,
        "relax": relax,
        "page": _page_number(_get(query, "page")),
        "channel": _identifier(_get(query, "channel"), "channel id"),
        "video": _identifier(_get(query, "video"), "video id"),
        "lang": _language(_get(query, "lang")),
    }


def _page_number(raw: str) -> int:
    """A page that the index can actually open, or a sentence naming the window."""
    if not raw:
        return 1
    try:
        page = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"page must be a whole number: {raw!r}") from None
    if page < 1:
        raise ValueError(f"page must be 1 or more: {raw!r}")
    if page > MAX_PAGE:
        raise ValueError(
            f"page {page} is past what the index will open: it serves at most "
            f"{WINDOW:,} moments to one search, {PAGE_SIZE} to a page, so the deepest "
            f"page here is {MAX_PAGE}"
        )
    return page


def _identifier(value: str, what: str) -> str:
    if value and not _ID.match(value):
        raise ValueError(f"that is not a {what}: {value!r}")
    return value


def _language(value: str) -> str:
    if value and not _LANG.match(value):
        raise ValueError(f"that is not a caption language: {value!r}")
    return value


def scope(params: dict, doc: dict | None = None) -> dict:
    """Which part of the archive this page is looking at, in words.

    The address carries `channel=` and `video=` unchanged; this is the sentence that says
    which of them is doing the narrowing, so a result is never read as archive-wide when it
    is one video's captions.
    """
    if params.get("video"):
        title = (doc or {}).get("title")
        text = f"one video — {title}" if title else f"one video — {params['video']}"
        return {
            "kind": "video",
            "text": text,
            "noun": "this video",
            "id": params["video"],
        }
    if params.get("channel"):
        return {
            "kind": "channel",
            "text": f"one channel — {params['channel']}",
            "noun": "this channel",
            "id": params["channel"],
        }
    return {
        "kind": "archive",
        "text": "the whole archive",
        "noun": "this archive",
        "id": None,
    }


def read_index(body: dict) -> dict:
    """One read of the caption index.

    Raises `Unavailable` naming the read when it does not answer: an index that failed and a
    phrase nobody said must never paint the same page.
    """
    data, status = ElasticWrap("ta_subtitle/_search").get(data=body, timeout=30)
    if status != 200:
        raise Unavailable(f"the caption index did not answer (status {status})")
    return data or {}


def search(params: dict) -> dict:
    """Walk the ladder and return one page of moments.

    The rung is tried in order and the walk stops at the first one with hits, which is the
    same rule the JSON endpoint follows -- but here the rung travels with the rows, because
    the page has to say it.
    """
    text = params["q"]
    ladder = [params["relax"]] if params.get("relax") else list(RELAXATIONS)
    offset = (params["page"] - 1) * PAGE_SIZE

    asked: list[str] = []
    data: dict = {}
    for rung in ladder:
        asked.append(rung)
        body = deepsearch.said_query(
            text,
            rung,
            lang=params.get("lang") or None,
            video_id=params.get("video") or None,
            channel_id=params.get("channel") or None,
            size=ASK,
            offset=offset,
        )
        data = read_index(body)
        hits = ((data.get("hits") or {}).get("hits")) or []
        if hits:
            return _answer(params, hits, data, rung, asked)

    return _answer(params, [], data, None, asked)


def _answer(params, hits, data, rung, asked) -> dict:
    """One rung's hits as rows, counts and paging facts."""
    text = params["q"]
    shaped = [
        deepsearch.shape_said_hit(
            hit.get("_source") or {}, hit.get("_score"), query=text
        )
        for hit in hits
    ]
    # Collapse first, cut second: one good moment must not fill the page with the four
    # neighbouring chunks that repeat its sentences.
    moments = deepsearch.collapse_fragments(shaped)[:PAGE_SIZE]
    rows = [row(moment) for moment in moments]
    total, relation = _total(data)
    page = params["page"]

    return {
        "rows": rows,
        "rung": rung,
        # With no hits at all the rung stays None, but a pinned rung still has a name --
        # the page says which one it asked for rather than printing nothing.
        "label": LABELS.get(rung) or LABELS.get(params.get("relax") or ""),
        "rungs_tried": asked,
        "count": len(rows),
        "videos": len({r["youtube_id"] for r in rows if r["youtube_id"]}),
        "total": total,
        "total_text": _label_total(total, relation),
        "relation": relation,
        "page": page,
        "size": PAGE_SIZE,
        "next_possible": _more(page, total, relation, len(rows)),
    }


def _total(data: dict) -> tuple[int | None, str]:
    """The index's own total and its own word for it: `eq` is a count, `gte` is a floor."""
    block = ((data or {}).get("hits") or {}).get("total")
    if isinstance(block, dict):
        value = block.get("value")
        relation = block.get("relation") or "eq"
    else:
        value, relation = block, "eq"
    if isinstance(value, bool) or not isinstance(value, int):
        return None, relation
    return value, relation


def _label_total(total: int | None, relation: str) -> str:
    """`at least N` when the index only promised a floor; `unknown`, never 0."""
    if total is None:
        return "unknown"
    return f"at least {total:,}" if relation == "gte" else f"{total:,}"


def _more(page: int, total: int | None, relation: str, rows: int) -> bool:
    """Whether a next page exists that this page can honestly offer.

    The total counts fragments, not moments, so it cannot say how many pages of collapsed
    moments there are -- this page therefore offers "next" and no page count at all.
    """
    if not rows or page >= MAX_PAGE:
        return False
    if relation == "gte" or total is None:
        return True
    return page * PAGE_SIZE < total


def row(moment: dict) -> dict:
    """One shaped moment as the table prints it, with this shell's own player address."""
    said = (moment.get("excerpt") or moment.get("text") or "").strip()
    seconds = int(float(moment.get("start_seconds") or 0))
    return {
        "youtube_id": moment.get("youtube_id") or "",
        "title": moment.get("title") or "(no title)",
        "channel": moment.get("channel") or "",
        "channel_id": moment.get("channel_id") or "",
        "seconds": seconds,
        "start": moment.get("start") or "",
        "said": said,
        # `precision` is the shaper admitting which second it found: the cue that holds the
        # phrase, or the start of the five-cue chunk it had to guess from.
        "exact": moment.get("precision") == "cue",
        # Built from the id and the second here. `moment["link"]` is the React app's
        # `/video/<id>/?t=..`, which is not this shell's address space; see `player_href`.
        "href": player_href(moment.get("youtube_id"), seconds),
        "lang": moment.get("lang"),
        "source": moment.get("source"),
    }


def player_href(youtube_id, seconds) -> str:
    """`/v2/video/<id>/?t=<second>` -- this shell's player, built here on purpose.

    `deepsearch.player_link` answers `/video/<id>/?t=..`: that is the React app's URL
    space, and each UI builds its own player address from the id and the second so a link
    rendered here stays in this shell. Do not render the shaper's `link` field.
    """
    if not youtube_id:
        return ""
    return f"/v2/video/{youtube_id}/?t={int(float(seconds or 0))}"


def coverage_of(params: dict) -> tuple[dict | None, str | None]:
    """How much of the archive a phrase search can reach, or a sentence saying it is unknown.

    Called in-process against `common.src.coverage`, the module behind the JSON
    `/api/coverage/` endpoint. A failed read is said out loud rather than rendered as zero
    videos: "no coverage" and "no index" are different facts.
    """
    if params.get("video"):
        return None, (
            "Coverage counts the whole archive's caption tracks, and this page is scoped "
            "to one video, so it makes no claim about it."
        )
    try:
        counts = caption_coverage.fetch_coverage(
            channel_id=params.get("channel") or None
        )
    except RuntimeError as problem:
        return None, f"The coverage count is unknown: {problem}."
    if not counts.get("videos"):
        return None, (
            "The coverage read came back holding no videos, so this page will not "
            "present a reach for it."
        )
    return {
        "caption_text": f"{counts.get('captioned') or 0:,}",
        "video_text": f"{counts.get('videos') or 0:,}",
        "silent_text": f"{counts.get('silent') or 0:,}",
        # Coverage counts caption tracks, not languages; a `lang=` narrowing is a different
        # set, and the sentence has to say so rather than borrow these numbers for it.
        "note": (
            " That count is over every caption language, not only the one asked for."
            if params.get("lang")
            else ""
        ),
    }, None


def address(params: dict, **overrides) -> str:
    """The same search as a query string, with some keys replaced.

    Defaults are left out, so an unscoped search reads `words/?q=..`. `q` is encoded: a
    phrase with an `&` in it has to survive being put back into an href.
    """
    merged = {**params, **overrides}
    pairs = [("q", merged.get("q") or "")]
    for key in ("channel", "video", "lang", "relax"):
        if merged.get(key):
            pairs.append((key, merged[key]))
    if int(merged.get("page") or 1) > 1:
        pairs.append(("page", str(merged["page"])))
    return urlencode(pairs)
