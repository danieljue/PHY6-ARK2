"""The queue's query, in one place.

Moved out of ``download/views.py`` when the second UI arrived: a server-rendered page and
the JSON endpoint must ask the queue the same question, and a copy of this logic in
another file is how two UIs start disagreeing about what "pending" means. Pure Python --
no Django, no request, no response -- so it can be tested without either.
"""

import re

# --- queue search -----------------------------------------------------------
# Searching a channel name must find that channel's queued videos, so the search
# box is never a title-only prefix match. Four forms, in the order people reach
# for them:
#
#   andy ward          -> title OR channel name, every word, any order
#   channel:andy ward  -> channel name only
#   title:lathe        -> title only
#   id:dQw4w9WgXcQ     -> exact video id
#
# Cross-field AND is the expectation ("lathe tony" should find This Old Tony's
# lathe videos), so the default clause is a multi_match with operator=and
# instead of one phrase per field.
_FIELD_PREFIX = re.compile(r"^(channel|title|id):\s*(.+)$", re.IGNORECASE)
SEARCH_FIELDS = ["title^3", "channel_name^2"]


def _field_clause(fields, value):
    """match every word of ``value`` inside ``fields``, any word order"""
    return {
        "bool": {
            "should": [
                {
                    "multi_match": {
                        "query": value,
                        "fields": fields,
                        "operator": "and",
                        # cross_fields, not best_fields: measured on the live
                        # queue, "driveway powernation" (a title word plus a
                        # channel word) returns 9 docs with cross_fields and 0
                        # with best_fields, because best_fields demands every
                        # term inside one field. Searching a channel name plus a
                        # title word is the whole point of this change.
                        "type": "cross_fields",
                    }
                },
                # phrase hits rank above scattered ones, and a mid-word prefix
                # ("Math Sorc") still finds the channel
                {
                    "multi_match": {
                        "query": value,
                        "fields": fields,
                        "type": "phrase_prefix",
                    }
                },
            ],
            "minimum_should_match": 1,
        }
    }


def queue_search_clause(raw):
    """turn one queue search string into one ES clause, or None if empty"""
    text = (raw or "").strip()
    if not text:
        return None

    match = _FIELD_PREFIX.match(text)
    if match:
        field, value = match.group(1).lower(), match.group(2).strip()
        if not value:
            return None
        if field == "channel":
            return _field_clause(["channel_name"], value)
        if field == "title":
            return _field_clause(["title"], value)
        return {"term": {"youtube_id": value}}

    return {
        "bool": {
            "should": [
                _field_clause(SEARCH_FIELDS, text),
                {"term": {"youtube_id": text}},
            ],
            "minimum_should_match": 1,
        }
    }


# --- queue order ------------------------------------------------------------
# ``queue`` reproduces the pre-existing order byte for byte (auto-start items
# first, then oldest added), so nothing that already worked changes. The date
# sorts are the ones the operator asked for: "what did this channel post
# newest?". ``missing: _last`` matters -- an item with an unknown publish date
# otherwise sorts as zero and buries real hits at the bottom of the list.
# A page-scoped bump resolves ids with the sort the operator is looking at, so
# every sort ends with ``youtube_id``: two rows that tie on every other key would
# otherwise come back in whatever order the shards felt like, and the bump would
# promote a slightly different page than the one on screen.
# unmapped_type, not just missing: a field that is absent from the mapping makes
# elasticsearch REJECT the sort (400 "No mapping found for [x] in order to sort on"),
# while a field that is present but null honours `missing`. dl_priority is created
# lazily by priority.ensure_mapping() and dur_seconds only when a row with a duration
# is indexed, so both can be absent on a fresh queue -- which used to mean a 500 on
# GET /api/download/?sort=priority rather than a sort order.
QUEUE_SORTS = {
    "queue": [
        {"auto_start": {"order": "desc"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    # what the download loop will actually do: explicit bumps first (largest
    # value wins), then anything a keyword rule promoted, then the strategy's
    # own order among the untouched rows.
    "priority": [
        {"dl_priority": {"order": "desc", "missing": "_last", "unmapped_type": "long"}},
        {"auto_start": {"order": "desc"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    # length ordering: a 12 hour lecture and a 40 second clip sort next to each
    # other otherwise, which makes "what can I fit in the next hour" impossible
    # to answer from the list. Rows with no reported length go last in both
    # directions instead of pretending to be 0 seconds long.
    "length-longest": [
        {"auto_start": {"order": "desc"}},
        {"dur_seconds": {"order": "desc", "missing": "_last", "unmapped_type": "long"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "length-shortest": [
        {"auto_start": {"order": "desc"}},
        {"dur_seconds": {"order": "asc", "missing": "_last", "unmapped_type": "long"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "added-newest": [
        {"auto_start": {"order": "desc"}},
        {"timestamp": {"order": "desc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "added-oldest": [
        {"auto_start": {"order": "desc"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "published-newest": [
        {"published": {"order": "desc", "missing": "_last"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "published-oldest": [
        {"published": {"order": "asc", "missing": "_last"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "title": [
        {"title.keyword": {"order": "asc", "missing": "_last"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "channel": [
        {"channel_name.keyword": {"order": "asc", "missing": "_last"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
}
