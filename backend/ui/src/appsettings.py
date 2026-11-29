"""The shape of the application-settings and per-user-preferences forms.

This module is the table, the views are the page: every key this package can write
lives in one of the two tables below, with its coercion and the one sentence about
what changing it does. Nothing here invents a key: the application keys all exist in
`CONFIG_DEFAULTS` in `appsettings/src/config.py` (the document the API reads and
writes, `ta_config/_doc/appsettings`), and the user keys all exist in
`_DEFAULT_USER_SETTINGS` in `user/src/user_config.py` (the document
`ta_config/_doc/user_<id>`). The choices are not copied either: `sort_by` reads
`SortEnum`, `sort_order` reads `OrderEnum`, `stylesheet` reads the same
`get_stylesheets()` the API's `UserMeConfigSerializer` reads, so the form and the
API refuse the same words.

One coercion per key, in a table: the branching lives in small functions instead of
one that flake8 counts at complexity 15 and a reader has to hold in their head at
once. A failed coercion returns a refusal that names the value the browser sent,
because "invalid input" helps nobody debug a settings form.
"""

from __future__ import annotations

import re

from common.src.helper import get_stylesheets
from video.src.constants import OrderEnum, SortEnum

#: What a checkbox posts when it is ticked. An unticked checkbox posts nothing,
#: which every flag coercer treats as off -- the same deal the config document
#: itself strikes with a missing key.
_ON = frozenset({"on", "true", "1", "yes", "checked"})

#: What a format expression may contain. yt-dlp format strings carry selectors,
#: brackets, comparisons and arithmetic; refusing punctuation nobody needs is
#: cheaper than explaining to yt-dlp why it got a shell word.
_FORMAT = r"^[A-Za-z0-9 _+*/.,()\[\]<>!=\-]*$"
#: What a format-sort expression may contain: field names, commas, plus and minus.
_FORMAT_SORT = r"^[A-Za-z0-9,+_\-]*$"


#: What a yt-dlp comment limit list may contain: the four comma separated numbers
#: the extractor's youtube:max_comments argument takes, in the order comments.py
#: splits them.
_COMMENT_MAX = r"^[0-9]+(,[0-9]+)*$"
#: What a language-code list may contain: yt-dlp subtitle selectors and the
#: extractor language codes are comma separated tokens of letters, digits,
#: hyphens, dots and the wildcards those selectors accept.
_LANG_LIST = r"^[A-Za-z0-9\-_.]+(,[A-Za-z0-9\-_.]+)*$"
#: What a download strategy name may contain: the names the strategy registry
#: resolves are identifiers; anything else falls back at read time.
_DL_ORDER = r"^[A-Za-z0-9_\-]*$"
#: What a provider URL may contain: the proof-of-origin token provider is named
#: by an http(s) base URL yt-dlp appends paths to.
_URL = r"^https?://[^\s]+$"

# The four shapes above are deliberately stricter than the API. The serializer accepts any
# string for comment_max, subtitle, extractor_lang, dl_order and pot_provider_url, and each
# value is then handed to something that cannot use an arbitrary string: comments.py splits
# comment_max on commas into numbers, yt-dlp parses the subtitle and extractor-language
# selectors, the strategy registry resolves dl_order by name, and an HTTP client fetches the
# provider URL. A form that accepted what the consumer cannot use would write a configuration
# that fails later, at download time, with a message naming neither the field nor the value.
# So the API stays the looser contract and the form refuses the impossible input early; a
# stricter form can only ever reject, never write something the API would not have written.


def _flag(text: str, raw: str) -> tuple[object, str | None]:
    if text.lower() in _ON:
        return True, None
    if text == "":
        return False, None
    return None, f"'{raw}' is not on or off."


def _int_in(low: int, high: int, allow_empty: bool, unit: str):
    """A number coercer bounded to `low..high`; empty means None when allowed."""

    def coerce(text: str, raw: str) -> tuple[object, str | None]:
        if text == "":
            if allow_empty:
                return None, None
            return None, f"'{unit}' may not be left empty."
        try:
            number = int(text)
        except ValueError:
            return None, f"'{raw}' is not a whole number of {unit}."
        if not low <= number <= high:
            return None, f"'{raw}' is outside {low}..{high} {unit}."
        return number, None

    return coerce


def _one_of(choices: list[str], empty_ok: bool):
    """A choice coercer over a live list, so the form and the API agree."""

    def coerce(text: str, raw: str) -> tuple[object, str | None]:
        if text == "":
            if empty_ok:
                return None, None
            return None, "Choose one of the offered values."
        if text in choices:
            return text, None
        return None, f"'{raw}' is not one of {', '.join(sorted(choices))}."

    return coerce


def _api_choice_values(field: str) -> list[str]:
    """The choices the API's downloads serializer carries for `field`, read live.

    `comment_sort` and `subtitle_source` are ChoiceFields on
    `AppConfigDownloadsSerializer`; reading the choices off the serializer is what
    keeps this form refusing exactly the words the API refuses.
    """
    from appsettings.serializers import AppConfigDownloadsSerializer

    field = AppConfigDownloadsSerializer().fields[field]
    return [str(choice) for choice in getattr(field, "choices", [])]


def _regex(pattern: str, what: str, empty_ok: bool):
    def coerce(text: str, raw: str) -> tuple[object, str | None]:
        if text == "":
            if empty_ok:
                return None, None
            return None, f"'{what}' may not be left empty."
        if re.match(pattern, text):
            return text, None
        return None, f"'{raw}' is not a valid {what}."

    return coerce


#: The application keys this package writes, grouped exactly the way the config
#: document groups them: `downloads`, `subscriptions`, `application`. Each entry is
#: (key in the document, coercer, input kind, the sentence about the effect). The
#: form field name is the key; the sections are distinct namespaces in the POST the
#: same way they are in the document, so one name never means two things.
APP_FIELDS: dict[str, list[tuple]] = {
    "downloads": [
        (
            "dl_order",
            _regex(_DL_ORDER, "download strategy name", True),
            "text",
            "Which download strategy picks the next video from the queue; a name the "
            "strategy registry does not know falls back to upstream first-in-first-out.",
        ),
        (
            "auto_download",
            _flag,
            "checkbox",
            "May the scheduler start a download run by itself? A run a person starts "
            "is always allowed.",
        ),
        (
            "sleep_requests",
            _int_in(0, 60, True, "seconds"),
            "number",
            "The pause in seconds between requests inside a single video download; 0 "
            "hurries every request.",
        ),
        (
            "sleep_subtitles",
            _int_in(0, 60, True, "seconds"),
            "number",
            "The pause in seconds after fetching a subtitle file before the next "
            "request; 0 hurries.",
        ),
        (
            "pause_one_in",
            _int_in(0, 1000, True, "videos"),
            "number",
            "Roughly one request in this many gets an extra human-length pause, to "
            "break up the request rhythm; 0 disables the pause.",
        ),
        (
            "videos_per_hour",
            _int_in(0, 10000, True, "videos"),
            "number",
            "The ceiling on videos started per hour across the queue; 0 means no "
            "hourly ceiling.",
        ),
        (
            "limit_speed",
            _int_in(0, 1_000_000, True, "KB/s"),
            "number",
            "The download speed ceiling in KB/s; left empty the downloader does not "
            "throttle itself.",
        ),
        (
            "throttledratelimit",
            _int_in(0, 1_000_000, True, "KB/s"),
            "number",
            "Restart a download that falls below this speed in KB/s rather than limp "
            "on; left empty a slowed download is never restarted.",
        ),
        (
            "sleep_interval",
            _int_in(0, 3600, True, "seconds"),
            "number",
            "The pause in seconds between downloads; 0 downloads flat out.",
        ),
        (
            "add_metadata",
            _flag,
            "checkbox",
            "Have yt-dlp write the video metadata alongside the media when it "
            "downloads.",
        ),
        (
            "subtitle",
            _regex(_LANG_LIST, "subtitle language list", True),
            "text",
            "Which subtitle languages to download, e.g. en or en,de; left empty no "
            "subtitles are fetched.",
        ),
        (
            "subtitle_source",
            _one_of(_api_choice_values("subtitle_source"), True),
            "select",
            "Whether a subtitle track is taken from the captions the uploader "
            "published or the ones YouTube auto-generates.",
        ),
        (
            "subtitle_index",
            _flag,
            "checkbox",
            "Index the downloaded subtitle text so subtitle lines are searchable in "
            "the archive.",
        ),
        (
            "comment_max",
            _regex(_COMMENT_MAX, "comment limit list", True),
            "text",
            "How many comments to fetch per video as "
            "max-comments,max-parents,max-replies,max-replies-per-thread; left empty "
            "no comments are fetched.",
        ),
        (
            "comment_sort",
            _one_of(_api_choice_values("comment_sort"), True),
            "select",
            "Which end of the comment thread is fetched first when comments are "
            "downloaded.",
        ),
        (
            "cookie_import",
            _flag,
            "checkbox",
            "Send the cookies imported on the downloads page with YouTube requests, "
            "to reach age-gated and members-only videos the account can see.",
        ),
        (
            "pot_provider_url",
            _regex(_URL, "proof-of-origin provider URL", True),
            "text",
            "Where the proof-of-origin token provider yt-dlp talks to answers, e.g. "
            "http://bgutil:8080; left empty the local default is tried.",
        ),
        (
            "extractor_lang",
            _regex(_LANG_LIST, "language code list", True),
            "text",
            "Ask YouTube for videos in these language codes (comma separated) even "
            "when the page language differs.",
        ),
        (
            "integrate_ryd",
            _flag,
            "checkbox",
            "Fetch the dislike count from the Return YouTube Dislike API where it "
            "answers.",
        ),
        (
            "integrate_sponsorblock",
            _flag,
            "checkbox",
            "Ask SponsorBlock for segment timestamps and store them with the indexed "
            "video.",
        ),
        (
            "format",
            _regex(_FORMAT, "yt-dlp format expression", True),
            "text",
            "What yt-dlp picks when it downloads, e.g. "
            "bestvideo[height<=720]+bestaudio; left empty the downloader picks its "
            "own default.",
        ),
        (
            "format_sort",
            _regex(_FORMAT_SORT, "yt-dlp format-sort expression", True),
            "text",
            "How yt-dlp ranks equal formats, e.g. res,fps; left empty no sorting "
            "preference is passed.",
        ),
        (
            "autodelete_days",
            _int_in(1, 3650, True, "days"),
            "number",
            "Videos older than this many days are dropped from the index on the next "
            "rescan; left empty nothing is ever dropped.",
        ),
    ],
    "subscriptions": [
        (
            "channel_size",
            _int_in(1, 1000, False, "videos"),
            "number",
            "How many videos of each subscribed channel a subscription scan takes, "
            "newest first.",
        ),
        (
            "live_channel_size",
            _int_in(0, 1000, True, "videos"),
            "number",
            "How many of the live streams of a subscribed channel a scan takes; 0 "
            "takes none.",
        ),
        (
            "shorts_channel_size",
            _int_in(0, 1000, True, "videos"),
            "number",
            "How many shorts of a subscribed channel a scan takes; 0 takes none.",
        ),
        (
            "extract_flat",
            _flag,
            "checkbox",
            "Have subscription scans list videos by id only, which is faster but "
            "learns less about each video before the download decision.",
        ),
        (
            "playlist_size",
            _int_in(1, 1000, False, "videos"),
            "number",
            "How many videos of each subscribed playlist a scan takes, newest first.",
        ),
        (
            "auto_start",
            _flag,
            "checkbox",
            "Do newly found subscription videos start downloading automatically, or "
            "wait to be asked?",
        ),
    ],
    "application": [
        (
            "enable_snapshot",
            _flag,
            "checkbox",
            "Keep Elasticsearch snapshots of the config and index setups.",
        ),
        ("enable_cast", _flag, "checkbox", "Offer the cast button on the watch page."),
    ],
}

#: Every writable application field name, flattened, in the order the form shows them.
APP_KEYS: list[str] = [key for fields in APP_FIELDS.values() for key, *_ in fields]

#: Section lookup, so a POST key finds its namespace without a search.
APP_SECTION: dict[str, str] = {
    key: section for section, fields in APP_FIELDS.items() for key, *_ in fields
}

#: The per-user keys this package writes, with their input kinds and effect
#: sentences. The choice lists are the serializer's lists, read live.
USER_FIELDS: list[tuple] = [
    (
        "stylesheet",
        _one_of(get_stylesheets(), False),
        "select",
        "Which of the stylesheets the app ships the interface is drawn with.",
    ),
    (
        "page_size",
        _int_in(1, 10000, False, "items"),
        "number",
        "How many rows the list pages show, up to the search window's ceiling.",
    ),
    (
        "sort_by",
        _one_of(SortEnum.names(), False),
        "select",
        "What lists are ordered by.",
    ),
    (
        "sort_order",
        _one_of(OrderEnum.values(), False),
        "select",
        "Whether the newest or the oldest comes first.",
    ),
    (
        "view_style_home",
        _one_of(["grid", "list", "table"], False),
        "select",
        "How the home page lays out its videos.",
    ),
    (
        "view_style_channel",
        _one_of(["grid", "list"], False),
        "select",
        "How a channel page lays out its videos.",
    ),
    (
        "view_style_downloads",
        _one_of(["grid", "list"], False),
        "select",
        "How the downloads queue is laid out.",
    ),
    (
        "view_style_playlist",
        _one_of(["grid", "list"], False),
        "select",
        "How a playlist page is laid out.",
    ),
    (
        "grid_items",
        _int_in(3, 7, False, "columns"),
        "number",
        "How many columns a grid view uses.",
    ),
    (
        "file_size_unit",
        _one_of(["binary", "metric"], False),
        "select",
        "Whether file sizes read 1.0 GiB or 1.0 GB.",
    ),
    ("hide_watched", _flag, "checkbox", "Keep already watched videos off the lists."),
    (
        "show_help_text",
        _flag,
        "checkbox",
        "Show the short help sentences under the page titles.",
    ),
]

#: Keys every browser posts that are not settings. `csrfmiddlewaretoken` is
#: Django's own.
NON_SETTING_KEYS = frozenset({"csrfmiddlewaretoken"})


def coerce_post(fields: dict[str, tuple], raw_post) -> tuple[dict, list[str]]:
    """A POST body against a field table: the writes, and the refusals.

    `fields` maps field name to (section, coercer, kind); `raw_post` is the
    request's POST mapping. A key the table does not know is a refusal, not a
    silent drop -- the same rule `views_asr_settings` keeps. Checkbox fields are
    written even when the browser omitted them: an unticked checkbox posts
    nothing, and a form that leaves a flag untouched because it was unticked
    cannot ever turn one off. Returns (writes, refusals) where writes is
    `{section: {key: value}}` ready for the config writer.
    """
    writes: dict[str, dict] = {}
    refusals: list[str] = []
    touched: set[str] = set()
    for key, raw in raw_post.items():
        if key in NON_SETTING_KEYS:
            continue
        entry = fields.get(key)
        if entry is None:
            refusals.append(f"'{key}' is not a setting this page writes.")
            continue
        section, coercer, _kind = entry
        value, failure = coercer((raw or "").strip(), raw)
        if failure:
            refusals.append(failure)
        else:
            writes.setdefault(section, {})[key] = value
            touched.add(key)
    for key, (section, _coercer, kind) in fields.items():
        if kind == "checkbox" and key not in touched:
            writes.setdefault(section, {})[key] = False
    return writes, refusals


def app_rows(config: dict, overrides: dict[str, str] | None = None) -> list[dict]:
    """The application form's rows, one per writable key, document order.

    Each row carries the current value from the config document, the key it lives
    at in that document, and the effect sentence. `overrides` carries the values a
    refused POST attempted, so the form the person sees back is the form they sent.
    """
    overrides = overrides or {}
    rows = []
    for section, fields in APP_FIELDS.items():
        stored = config.get(section) or {}
        for key, _coercer, kind, effect in fields:
            value = overrides.get(key, stored.get(key))
            shown = value
            if kind == "checkbox" and overrides and key not in overrides:
                shown = False
            rows.append(
                {
                    "key": key,
                    "section": section,
                    "kind": kind,
                    "value": shown,
                    "text": "" if shown is None else shown,
                    "choices": SELECT_CHOICES.get(key, []),
                    "origin": f"config document ta_config/_doc/appsettings, "
                    f"key {section}.{key}",
                    "effect": effect,
                }
            )
    return rows


def user_rows(config: dict, overrides: dict[str, str] | None = None) -> list[dict]:
    """The per-user form's rows, same deal as `app_rows` from the user document."""
    overrides = overrides or {}
    rows = []
    for key, _coercer, kind, effect in USER_FIELDS:
        value = overrides.get(key, config.get(key))
        shown = value
        if kind == "checkbox" and overrides and key not in overrides:
            shown = False
        rows.append(
            {
                "key": key,
                "kind": kind,
                "value": shown,
                "text": "" if shown is None else shown,
                "checked": bool(shown),
                "choices": SELECT_CHOICES.get(key, []),
                "effect": effect,
            }
        )
    return rows


#: The choices a select row offers, by field name. Read live from the same sources
#: the API serializer reads, so the form cannot drift from the API's refusals.
SELECT_CHOICES: dict[str, list[str]] = {
    "stylesheet": get_stylesheets(),
    "sort_by": SortEnum.names(),
    "sort_order": OrderEnum.values(),
    "view_style_home": ["grid", "list", "table"],
    "view_style_channel": ["grid", "list"],
    "view_style_downloads": ["grid", "list"],
    "view_style_playlist": ["grid", "list"],
    "file_size_unit": ["binary", "metric"],
    "comment_sort": _api_choice_values("comment_sort"),
    "subtitle_source": _api_choice_values("subtitle_source"),
}
