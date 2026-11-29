"""The playlists screens (work package PLAYLISTS): the index and one playlist.

The index names come from the API's own code (`playlist.src.index.YoutubePlaylist`)
and from the mapping the cluster actually carries (`appsettings/index_mapping.json`):

* index ``ta_playlist``;
* a document is ``playlist_id``, ``playlist_name``, ``playlist_channel`` /
  ``playlist_channel_id``, ``playlist_last_refresh`` (epoch second) and
  ``playlist_entries`` -- a list of ``{youtube_id, title, uploader, idx, downloaded}``
  that IS the playlist order. There is no second index to join against: the order is
  stored, so it is read, and nothing here invents a sort of its own.

Two facts are kept apart, the way every other screen in this shell keeps them:

* an empty answer and a broken index are different answers -- the latter is
  ``catalog.Unavailable``, which the view renders as a 503 rather than an empty table;
* an id the archive does not have is ``catalog.NotFound`` -- 404 with a sentence that
  names the id, never a traceback.

The index page asks only for the entry subfields it counts, not the whole entries
list: a thousand-entry playlist would otherwise cross the wire four times per page of
rows. One playlist page does read the entries whole, because its order is its content.

Read-only by decision (V2-MECE-PLAN, PLAYLISTS): no create, rename, reorder or delete
route is offered here, and none is needed to read the archive.
"""

from __future__ import annotations

from common.src.es_connect import ElasticWrap
from ui.src.catalog import ID_SAFE, NotFound, Refused, Unavailable

#: The same index the API writes (`playlist.src.index.YoutubePlaylist.index_name`).
#: Named once here rather than spelled in every query string.
PLAYLIST_INDEX = "ta_playlist"

#: Fixed, and not choosable from the address: a page is always this many rows, so two
#: people comparing the same address are looking at the same list.
PAGE_SIZE = 50

#: Elasticsearch refuses `from + size` beyond its result window (10,000 by default);
#: 200 pages is the deepest this page can honestly go.
MAX_PAGE = 200

#: What the index page needs. The entries subfields are for counting only: a full
#: entries list is the playlist page's content, and the index page would be carrying
#: it a thousand rows at a time for one number each.
INDEX_FIELDS = [
    "playlist_id",
    "playlist_name",
    "playlist_channel",
    "playlist_channel_id",
    "playlist_last_refresh",
    "playlist_entries.idx",
    "playlist_entries.downloaded",
]


def parse_page(query) -> int:
    """The `page` value as a number, or a sentence saying what was wrong with it.

    `query` is anything with `.get` -- a `QueryDict` in the view, a plain dict in a test.
    """
    raw = query.get("page")
    if raw in (None, ""):
        return 1
    try:
        page = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ValueError(f"page must be a whole number: {raw!r}") from None
    if not 1 <= page <= MAX_PAGE:
        raise ValueError(f"page must be between 1 and {MAX_PAGE}: {raw!r}")
    return page


def _require_playlist_id(playlist_id: str) -> str:
    playlist_id = (playlist_id or "").strip()
    if not ID_SAFE.match(playlist_id):
        raise Refused(f"that is not a playlist identifier: {playlist_id!r}")
    return playlist_id


def _entries(doc: dict) -> list:
    """The stored entries, exactly as the playlist holds them. Order is the data."""
    entries = doc.get("playlist_entries")
    return entries if isinstance(entries, list) else []


def index(page: int = 1) -> dict:
    """One page of every playlist, by name, with its counts and last refresh.

    Sorted by `playlist_name.keyword` -- the normalised keyword subfield the mapping
    declares -- with the id as the tiebreaker so paging is deterministic. The playlist
    the index does not name is the one a person cannot find, so nothing is filtered by
    subscription or activity here: this is an inventory, not a subscriber's shelf.
    """
    page = max(1, int(page))
    body = {
        "from": (page - 1) * PAGE_SIZE,
        "size": PAGE_SIZE,
        "track_total_hits": True,
        "sort": [
            {"playlist_name.keyword": {"order": "asc", "missing": "_last"}},
            {"playlist_id": {"order": "asc"}},
        ],
        "_source": INDEX_FIELDS,
        "query": {"match_all": {}},
    }
    data, status = ElasticWrap(f"{PLAYLIST_INDEX}/_search").get(data=body)
    if status != 200:
        raise Unavailable(
            f"the index did not answer for the playlists (status {status})"
        )

    hits = ((data.get("hits") or {}).get("hits")) or []
    total = (((data.get("hits") or {}).get("total")) or {}).get("value") or 0
    rows = []
    for hit in hits:
        doc = hit.get("_source") or {}
        entries = _entries(doc)
        downloaded = sum(1 for e in entries if e.get("downloaded"))
        rows.append(
            {
                "playlist_id": hit.get("_id") or doc.get("playlist_id"),
                "name": doc.get("playlist_name") or "(no title)",
                "channel_id": doc.get("playlist_channel_id") or None,
                "channel_name": doc.get("playlist_channel") or None,
                "count": len(entries),
                "downloaded": downloaded,
                "last_refresh": doc.get("playlist_last_refresh"),
            }
        )
    return {
        "rows": rows,
        "total": total,
        "page": page,
        "size": PAGE_SIZE,
        "pages": max(1, -(-total // PAGE_SIZE)),
    }


def one(playlist_id: str, page: int = 1) -> dict:
    """One playlist, one window of its videos in playlist order.

    The window is a slice of the stored entries, so position `idx` and the address's
    `page` can never disagree: the order is the document's, sliced, not re-sorted.
    """
    playlist_id = _require_playlist_id(playlist_id)
    page = max(1, int(page))
    data, status = ElasticWrap(f"{PLAYLIST_INDEX}/_doc/{playlist_id}").get()
    if status == 404:
        raise NotFound(f"the archive does not have a playlist with id {playlist_id}")
    if status != 200:
        raise Unavailable(
            f"the index did not answer for this playlist (status {status})"
        )

    doc = (data or {}).get("_source") or {}
    entries = _entries(doc)
    total = len(entries)
    start = (page - 1) * PAGE_SIZE
    window = entries[start : start + PAGE_SIZE]

    rows = []
    for position, entry in enumerate(window, start=start):
        downloaded = bool(entry.get("downloaded"))
        rows.append(
            {
                "position": position + 1,
                "youtube_id": entry.get("youtube_id"),
                "title": entry.get("title") or "(no title)",
                "uploader": entry.get("uploader") or None,
                "downloaded": downloaded,
            }
        )

    channel_name = doc.get("playlist_channel") or None
    if not channel_name:
        for row in rows:
            if row["uploader"]:
                channel_name = row["uploader"]
                break

    return {
        "playlist_id": hit_id(doc, playlist_id),
        "name": doc.get("playlist_name") or "(no title)",
        "description": doc.get("playlist_description") or None,
        "channel_id": doc.get("playlist_channel_id") or None,
        "channel_name": channel_name,
        "last_refresh": doc.get("playlist_last_refresh"),
        "rows": rows,
        "total": total,
        "page": page,
        "size": PAGE_SIZE,
        "pages": max(1, -(-total // PAGE_SIZE)),
    }


def hit_id(doc: dict, playlist_id: str):
    """The id the page links with: the document's own, when it carries one."""
    return doc.get("playlist_id") or playlist_id
