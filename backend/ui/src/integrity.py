"""Does the archive still match what it claims? The reads behind `GET /v2/integrity/`.

Three sections, each with its own read, and one statement of the fence:

* **Counts** -- one `_count` per index the page counts, shown next to a baseline recorded
  in `baseline.json` beside this module. A difference is not automatically bad: when the
  index carries a date field the page also counts the documents added since the baseline
  date, and a difference exactly equal to that number is explained. Anything else is
  reported in counts and words, never as a percentage -- a percentage dresses a guess as
  a measurement.
* **Mapping drift** -- one `_mapping` per live `ta_*` index, compared against
  `appsettings/index_mapping.json`, the same template `appsettings.src.index_setup` uses.
  The dangerous direction is live-but-not-in-template: a template-driven reindex would
  drop those fields. The `PROTECTED_FIELDS` fence is applied first, so a field the fork
  writes outside the template is never reported as drift. This module reads; it never
  emits a removal.
* **Shards and aliases** -- the cluster's own health word, with the wording
  `ui.src.status` already uses, and, per index, whether the write alias points at the
  index the app writes to.
* **The fence** -- which fields are protected and why, in one sentence, so a future
  reader knows the list is load-bearing and not decoration.

A failed read is named and the number it would have shown prints `unknown`, never `0`,
exactly as the status page does. The reads are small module functions so a test can
replace them without Elasticsearch.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from common.src.es_connect import INDEX_MISSING_ERROR, ElasticWrap
from common.src.helper import get_mapping
from ui.src.catalog import thousands
from ui.src.status import UNKNOWN, count_of

logger = logging.getLogger(__name__)

BASELINE_FILE = Path(__file__).with_name("baseline.json")

#: (index, date field, label). The date field is what the "added since the baseline date"
#: count runs on, when the read works; an index without a date field this page can count
#: on would carry None and its differences would always be unexplained.
COUNTED = (
    ("ta_video", "date_downloaded", "Videos in the archive"),
    ("ta_download", "timestamp", "Rows in the download queue"),
    ("ta_subtitle", "subtitle_last_refresh", "Subtitle documents"),
    ("ta_comment", "comment_last_refresh", "Comment documents"),
    ("phy6_embed", "published", "Embedding documents"),
)

#: What a protected field is, in one sentence. Printed on the page next to the names.
FENCE_SENTENCE = (
    "these fields are written by the cue-map and caption-reindex passes after the index "
    "was created, so the template has never declared them; the fence keeps a mapping "
    "check from reporting them as drift, because acting on that report would reindex "
    "the archive and erase them"
)

BASELINE_NOTICE_ABSENT = (
    "the baseline file is absent, so no count has anything to be compared against"
)
BASELINE_NOTICE_MALFORMED = (
    "the baseline file could not be read, so every comparison is unknown"
)

#: Which screen in this shell actually shows each counted index. `ta_video` is the
#: archive the library page lists by channel; `ta_download` is the queue. The rest are
#: left without a link on purpose:
#: * `ta_subtitle` -- the only screen over that index is words, which searches caption
#:   text and refuses an empty `q`; a bare document count has no phrase to search, so
#:   the link would land on a 400. No link is more honest than a broken one.
#: * `ta_comment`, `phy6_embed` -- no screen in this shell lists comments or embedding
#:   documents, so there is nowhere honest to send the reader.
COUNT_SCREENS = {
    "ta_video": "ui:library",
    "ta_download": "ui:queue",
}

#: The fields the find screen's search box (`q`) actually runs over: `find.TERM_FIELDS`
#: with the boost weights taken off. A drift row naming one of these can send the reader
#: to find pre-filled; a field find only *sorts* on (`player.duration`, `media_size`,
#: `stats.view_count`) is not searchable text and gets no link.
FIND_TEXT_FIELDS = frozenset({"title", "description", "tags", "channel.channel_name"})

#: The caption text the words screen searches: `common.src.deepsearch` runs `q` over this
#: field and nothing else, so a drift row naming it links to words pre-filled.
TRANSCRIPT_FIELD = "subtitle_line"


def screen_of(index: str) -> str | None:
    """The reversed address of the screen that shows this counted index, or None."""
    name = COUNT_SCREENS.get(index)
    if not name:
        return None
    from django.urls import reverse

    return reverse(name)


def field_screen(index: str, field: str) -> str | None:
    """The screen that actually uses this field, pre-filled, or None.

    A mapping-drift row names a field; the link is only drawn when a screen in this
    shell genuinely searches that field: the caption text goes to the words screen, and
    anything the find screen's `q` runs over goes to find. Anything else -- a boolean
    flag, a cue array, a sort-only key -- has no screen that uses it, and sending the
    reader somewhere irrelevant would be worse than leaving the field unlinked.
    """
    from django.urls import reverse

    if index_base(index) == "subtitle" and field == TRANSCRIPT_FIELD:
        # Not the words screen. That screen searches what was *said*; "subtitle_line" is a
        # field name, not a phrase, so the search would return nothing and read as "this
        # archive has no captions" -- the opposite of what a drift on ta_subtitle means.
        # No screen lists cues by field, so this row stays unlinked and says so.
        return None
    if field in FIND_TEXT_FIELDS:
        return reverse("ui:find") + "?" + urlencode({"q": field})
    return None


# --- the four reads ------------------------------------------------------------------


def health_response():
    """One read: the cluster's own health."""
    return ElasticWrap("_cluster/health").get(timeout=5)


def count_response(index):
    """One read: how many documents one index holds."""
    return ElasticWrap(f"{index}/_count").get(timeout=5)


def count_since_response(index, date_field, epoch):
    """One read: documents whose date field is at or after the baseline moment."""
    body = {"query": {"range": {date_field: {"gte": epoch}}}}
    return ElasticWrap(f"{index}/_count").get(data=body, timeout=5)


def mapping_response(index):
    """One read: the fields one live index is actually mapped with."""
    return ElasticWrap(f"{index}/_mapping").get(timeout=10)


def aliases_response():
    """One read: which aliases exist and which index each points at."""
    return ElasticWrap("_alias").get(timeout=10)


# --- the fence ------------------------------------------------------------------------


def protected_fields() -> set[str]:
    """The load-bearing list, read from the module that enforces it.

    Imported here rather than at module top so this page cannot be the reason the
    URLconf pulls in the reindex machinery.
    """
    from appsettings.src.index_setup import PROTECTED_FIELDS

    return set(PROTECTED_FIELDS)


def fence_rows():
    """The protected names, in a stable order, with the one sentence of why."""
    names = sorted(protected_fields())
    return {"names": names, "why": FENCE_SENTENCE}


# --- the baseline ---------------------------------------------------------------------


def load_baseline():
    """The recorded counts, or a named notice.

    Returns `(baseline, notice)`. Absent and malformed are different words for the same
    honesty -- the page shows numbers it read and says the comparison is unknown -- but
    neither one is a 500, and neither one invents a baseline of zero.
    """
    if not BASELINE_FILE.exists():
        return None, BASELINE_NOTICE_ABSENT
    try:
        with open(BASELINE_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        logger.warning(f"[ui] integrity page: baseline unreadable: {error}")
        return None, BASELINE_NOTICE_MALFORMED
    counts = data.get("counts")
    taken = data.get("taken")
    if not isinstance(counts, dict) or not isinstance(taken, str):
        return None, BASELINE_NOTICE_MALFORMED
    return {"counts": counts, "taken": taken}, None


def baseline_epoch(taken: str) -> int | None:
    """The baseline date as the epoch second the added-since count runs against."""
    try:
        taken_date = date.fromisoformat(taken)
    except (TypeError, ValueError):
        return None
    return int(
        datetime(
            taken_date.year, taken_date.month, taken_date.day, tzinfo=timezone.utc
        ).timestamp()
    )


# --- section 1: counts ---------------------------------------------------------------


def _added(index: str, date_field: str, epoch: int | None):
    """Documents added since the baseline moment, or None when it cannot be counted."""
    if epoch is None:
        return None, None
    try:
        data, code = count_since_response(index, date_field, epoch)
    except Exception as error:
        logger.warning(f"[ui] integrity page: {index} added-since read failed: {error}")
        return None, f"The added-since read for {index} failed: {error}"
    if code == 404 and INDEX_MISSING_ERROR in str(data):
        return 0, None
    if code != 200:
        logger.warning(
            f"[ui] integrity page: {index} added-since read failed (status {code})"
        )
        return None, f"The added-since read for {index} failed (status {code})"
    return count_of(data), None


def _count(index: str):
    """(count or None, failure or None) for one index, as the status page reads counts."""
    try:
        data, code = count_response(index)
    except Exception as error:
        logger.warning(f"[ui] integrity page: {index} count read failed: {error}")
        return None, f"The {index} count read failed: {error}"
    if code == 404 and INDEX_MISSING_ERROR in str(data):
        return 0, None
    if code != 200:
        logger.warning(
            f"[ui] integrity page: {index} count read failed with status {code}"
        )
        return None, f"The {index} count read failed (status {code})"
    return count_of(data), None


def _comparison(live, added, baseline, taken: str) -> str:
    """Why this count differs from the baseline, in counts and words.

    A difference equal to the number added since the baseline date is explained by that
    number. Anything else -- including a difference on an index with no date field this
    page can count on -- is `unexplained`, and says both numbers rather than a rate.
    Every number is printed through `thousands`, so a count reads as 238,456 and a count
    that could not be read reads as unknown.
    """
    if live is None or baseline is None:
        return UNKNOWN
    if live == baseline:
        return f"matches the baseline of {thousands(baseline)} taken {taken}"
    delta = live - baseline
    if added is None:
        return (
            f"unexplained: {thousands(live)} live against a baseline of "
            f"{thousands(baseline)} taken {taken}"
        )
    if delta == added:
        word = "more" if delta >= 0 else "fewer"
        return (
            f"{thousands(live)} against a baseline of {thousands(baseline)} taken "
            f"{taken}; explained: {thousands(added)} documents {word} were added "
            "since the baseline date"
        )
    return (
        f"unexplained: {thousands(live)} against a baseline of {thousands(baseline)} "
        f"taken {taken}, and the {thousands(added)} added since the baseline date do "
        f"not account for a difference of {thousands(live - baseline)}"
    )


def count_rows(live_counts: dict, added_counts: dict, baseline: dict | None):
    """One row per counted index: the live number, the baseline, and the explanation.

    Each row carries the address of the screen that shows that index, or None when the
    shell has no honest destination for it (see COUNT_SCREENS).
    """
    taken = (baseline or {}).get("taken") or UNKNOWN
    recorded = (baseline or {}).get("counts") or {}
    rows = []
    for index, date_field, label in COUNTED:
        live = live_counts.get(index)
        added = added_counts.get(index)
        rows.append(
            {
                "index": index,
                "label": label,
                "live": thousands(live),
                "baseline": (
                    UNKNOWN if index not in recorded else thousands(recorded[index])
                ),
                "taken": taken,
                "comparison": _comparison(live, added, recorded.get(index), taken),
                "date_field": date_field,
                "href": screen_of(index),
            }
        )
    return rows


# --- section 2: mapping drift ---------------------------------------------------------


def index_base(index: str) -> str | None:
    """`ta_video_v2` -> `video`, `ta_subtitle` -> `subtitle`; None for a foreign index."""
    if not index.startswith("ta_"):
        return None
    base = index.removeprefix("ta_")
    if base.rsplit("_v", 1)[-1].isdigit() and "_v" in base:
        base = base.rsplit("_v", 1)[0]
    return base


def template_fields() -> dict[str, set[str]]:
    """The top-level fields each template index declares, from the template itself."""
    fields = {}
    for entry in get_mapping():
        # `expected_map` *is* the properties dict: `index_setup` wraps it in
        # `mappings.properties` when it creates the index, and the file does not.
        fields[entry["index_name"]] = set(entry.get("expected_map") or {})
    return fields


def live_fields(data) -> set[str] | None:
    """The top-level fields one `_mapping` answer carries, or None when it does not."""
    if not isinstance(data, dict):
        return None
    for body in data.values():
        properties = ((body or {}).get("mappings") or {}).get("properties")
        if isinstance(properties, dict):
            return set(properties)
    return None


def drift_rows(live_mappings: dict) -> list[dict]:
    """One row per live `ta_*` index: live-only fields and template-only fields.

    The fence is applied before the dangerous list is drawn, so a field the fork writes
    outside the template is named as fenced, never as drift. Nothing here emits a
    removal: the page states what a reindex would drop, and stops there.

    Each field is shaped as `{"field": name, "href": ...}`, where `href` is the screen
    that genuinely uses that field (see `field_screen`) or None: most drift fields have
    no screen that shows them, and the row still names the field without a link.
    """
    templates = template_fields()
    fence = protected_fields()
    rows = []
    for index in sorted(live_mappings):
        base = index_base(index)
        if base is None:
            continue
        live = live_mappings.get(index)
        fields = live_fields(live) if live is not None else None
        template = templates.get(base)
        if fields is None or template is None:
            rows.append(
                {
                    "index": index,
                    "live_only": [],
                    "template_only": [],
                    "fenced": [],
                    "note": (
                        "the mapping read did not answer with fields"
                        if template is None
                        else "the live mapping could not be read"
                    ),
                }
            )
            continue
        difference = fields - template
        rows.append(
            {
                "index": index,
                "live_only": _field_rows(index, difference - fence),
                "template_only": _field_rows(index, template - fields),
                "fenced": sorted(difference & fence),
                "note": "",
            }
        )
    return rows


def _field_rows(index: str, fields) -> list[dict]:
    """Named fields with the screen that uses each one, or None beside it."""
    return [
        {"field": field, "href": field_screen(index, field)} for field in sorted(fields)
    ]


# --- section 3: shards and aliases ---------------------------------------------------


def alias_rows(alias_data) -> list[dict]:
    """One row per live index: shard state in words, and where the write alias points."""
    indices = sorted(
        index
        for index in (alias_data or {})
        if isinstance(index, str)
        and (index.startswith("ta_") or index.startswith("phy6_"))
    )
    rows = []
    for index in indices:
        base = index_base(index)
        aliases = (alias_data.get(index) or {}).get("aliases") or {}
        write_alias = f"ta_{base}" if base else ""
        if not base:
            note = (
                "this index is not one the app's template manages, "
                "so there is no write alias to check"
            )
        elif index == f"ta_{base}":
            note = f"written by its own name {index}; no alias is needed"
        elif write_alias in aliases:
            note = f"the write alias {write_alias} points here"
        else:
            note = (
                f"NO write alias points here: the app writes to {write_alias}, and that "
                "name does not resolve to this index"
            )
        rows.append({"index": index, "alias_note": note})
    return rows


def health_words(data) -> dict:
    """The cluster's health word and meaning, in the status page's own wording."""
    from ui.src import status

    return status.cluster_health(data)
