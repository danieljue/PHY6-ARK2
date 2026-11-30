"""What a page of the shell costs: bytes over the wire, and reads against the index.

The promise this interface makes is that a page is one response: no bundle, no hydration,
no fetch after paint. That promise has a price, and the price is measurable in two
currencies -- the gzip bytes a page carries, and the number of Elasticsearch requests it
makes before it can render. Both are easy to spend quietly: one more rail note, one more
`_count()` call, and every load of every screen pays for it forever.

So each page is rendered through the Django test client, with `ElasticWrap.get`/`.post`
replaced by a counter that answers from canned bodies. The views and the data modules run
for real -- that is what makes the request count mean anything -- and the socket is gone,
so no test here reaches Elasticsearch. The two disk questions the watch page asks (is the
caption file there, is the media file there) are answered by fixtures, because /youtube
does not exist on the machine running the suite.

The ceilings live in one dict at the top. They are not round numbers chosen for comfort:
each one is a little above what this code measured when the file was written, so the next
page that grows fails here, in review, with its own name and byte count -- instead of
arriving on a phone over a rural connection a release later.
"""

from __future__ import annotations

import gzip
import re
from datetime import datetime, timedelta, timezone

import pytest
from common.src.es_connect import ElasticWrap
from django.conf import settings
from django.urls import reverse

pytestmark = pytest.mark.django_db

VIDEO_ID = "dQw4w9WgXcQ"

#: Gzip bytes per page, and the Elasticsearch reads each page is allowed to make.
#:
#: Each ceiling is set a little above what the current code measures (the measured bytes
#: are in the commit that added this file). Raising one is a deliberate diff: it appears
#: in review beside the template or query change that caused it, which is the only place
#: the cost of that change is visible.
#:
#: `reads` is what the view actually needs, counted, not estimated:
#:   * queue    -- three: one page of rows, one `size: 0` counts aggregation for the rail
#:                 (both against `ta_download`), and one `GET ta_config/_doc/appsettings`,
#:                 because `download.src.auto.auto_download_enabled` reads the whole config
#:                 document to render one switch. That third read is the chattiest thing in
#:                 the shell and is written down here rather than hidden; removing it is a
#:                 product change (cache the switch or serve the flag from redis), not a
#:                 test change.
#:   * find     -- one search over `ta_video`; an empty box asks nothing at all;
#:   * library  -- one aggregation over `ta_video`; the page is cut in Python, which is
#:                 why the sort window is deeper rather than a second request;
#:   * continue -- one search over `ta_video`; `flag_usage` is a second read only when the
#:                 pile is empty (see `test_an_empty_continue_page_costs_exactly_two_reads`);
#:   * asr      -- one queue search plus one work-left count, two different indexes, both
#:                 shown on the page as different numbers;
#:   * video    -- two document gets -- one for the video, one for its comment thread
#:                 (`ta_comment/_doc/<id>`) -- plus, only when a thread actually came
#:                 back, one `ta_config` read for the pane's sort and width, the same
#:                 whole-document read the queue page already pays for its switch. A
#:                 video with no comments still costs the one read it always did. The
#:                 transcript read and the media check are disk, and `asr_state` is
#:                 not asked when the document already has words.
CEILINGS = {
    # measured 2,337 bytes and 3 reads; the row action added a form per row (a POST button,
    # a hidden querystring field and a CSRF token), and the filter selects became anchor
    # chips, so the page carries more markup for the same rows.
    # measured 2,957 after the filter chips became submit-on-change selects (the operator's
    # ask: one dropdown per control, refreshed on change): the selects and their aria
    # labels plus the one shared script tag (ui/enhance.js) the behaviour needs. The
    # chips' per-option URLs are gone, so the growth is the script link, not options.
    # Measured 3,050 after the table headings became sortable (docs/UI-FIXES.md #3): four
    # headings, three of them links that carry the queue's own sort values in the
    # address. No second query -- the sort the page already honours.
    # Measured 3,839 after the queue gained its bulk actions (a pick column of one
    # checkbox per pending/ignored row -- the measured page has 50 of them -- plus the
    # bulk bar above the table: three POST buttons with their stated effects, the
    # operator's filters riding hidden, and a per-click note). No second read.
    # Measured 3,947 once the page said what it can now do: the rail's sentence states
    # the three gestures (start, reorder, page-to-front) and where ignore/remove live
    # instead, the Added column renders the epoch the index actually holds as a date,
    # and the count is grouped by intcomma. 4,040 is that measurement plus the ~90 B
    # slack -- the same rule as every ceiling here; the 3,839 before it was measured
    # with the rail's older, now-false sentence.
    # Measured 4,242 once the queue page carried the live download progress: the
    # "Now downloading" rail card (snapshot, blocks, as-of line, the paused run's
    # message), the row-side bar/badge/caption cells with their data- hooks, two
    # <template> skeletons for the poller, and the second script tag. In this
    # harness the progress store does not answer, so the card reads "did not
    # answer" -- the lightest state the page can render. 4,330 is that plus the
    # ~90 B of slack every ceiling here carries.
    # Re-measured on the tree where the live bar and the home page both landed: queue
    # 4,251 (the poller's two templates, the bars, their captions, the empty sentence's
    # hidden flag), so 4,350 is measured + ~99. The whole shell is 32,557 of 32,650.
    "queue": {"gzip": 4_350, "reads": 3},
    # measured 3,057 bytes and 1 read, and 3,276 by the time the nav and row actions had
    # settled. The shell then gained two things that ride on every page -- a favicon link and
    # the house mark (the section sign) in the header -- measured at 3,342 together, so 66
    # bytes of it is the header, not this page. Dropping the nav's duplicate Queue crumb took
    # it back to 3,326.
    # The ceiling carries ~90 bytes of slack, not 24: gzip's output length moves by tens of
    # bytes between zlib builds for byte-identical input, and a ceiling set just above one
    # machine's measurement fails on another's. Nobody learns anything from that failure.
    # Measured 3,538 after the headings became sortable (docs/UI-FIXES.md #3): three
    # heading links (Added toggles through find's own newest/oldest values, Length and
    # Size carry their one supported direction) plus the view toggle with its privacy
    # copy (docs/UI-FIXES.md #5), which is on the page in both states so the trade is
    # stated before the reader chooses. The grid itself adds nothing to this default
    # measurement: no thumbnail URL is rendered unless the address asks for ?view=grid.
    # Ceiling raised to 3,650: the toggle copy now says posters come from the archive's
    # own cache (it said i.ytimg.com, which stopped being true when the thumb route
    # landed) and that sentence is 9 bytes wider. Measured 3,556 on the merged tree;
    # 3,560 was measured + 4, which is the fitted-ceiling trap this file has already
    # paid for twice.
    "find": {"gzip": 3_650, "reads": 1},
    # measured 2,378 bytes and 1 read, then 2,894 after the "Needs a transcript" column:
    # one number and one link per channel, from the sub-aggregation the page already fetched
    # (still 1 read). The growth is a column of facts, not a second query.
    # measured 3,098 after the nav gained Channels, Playlists, Settings and sign-out
    # Measured 3,165 after the headings became sortable (docs/UI-FIXES.md #3): Bytes and
    # Without toggle (asc/desc both real, `?dir=` on the address), Videos links to its
    # count order; the Channel name stays a label because this page's name order is a
    # windowed one it cannot honestly serve as a link.
    # 3,202 by the time the page's own default order marked its column -- this page always
    # arrives sorted, so the arrow, the aria-sort and the toggled link are on every load,
    # which they were not when the 3,165 was measured. The ceiling keeps ~90 bytes of slack
    # for the same reason the find page did: gzip's length moves by tens of bytes between
    # zlib builds, and a ceiling fitted to one machine fails on another for no information.
    "library": {"gzip": 3_290, "reads": 1},
    # measured 2,633 bytes and 1 read
    # measured 2,883 (same nav growth)
    # Measured 2,978 after the headings became sortable (docs/UI-FIXES.md #3): Length
    # and Archived toggle, both directions real on fields the index maps; Title and
    # Channel stay labels -- this pile is one must_not search and neither column has an
    # order the module offers.
    # Raised from 3,000 to 3,090 (the usual ~90 of slack) when the nav gained the Logs
    # link: one anchor on every staff page, measured 3,004 together with this page's
    # own growth. This was the ceiling sitting only a couple of bytes above its last
    # measurement, and the nav line was the straw that found it.
    "continue": {"gzip": 3_090, "reads": 1},
    # measured 2,409 bytes and 2 reads
    # measured 2,733 (same nav growth, on the smallest page -- +133 is proportionally big)
    "asr": {"gzip": 2_850, "reads": 2},
    # measured 3,541 bytes before the watch rebuild and 3,771 after it; the gap is the
    # facts strip (a definition list of video facts plus its links), which is content
    # the page is supposed to carry, not bloat. Since the transcript is windowed the page
    # no longer grows with the caption file: a 1,200-cue fixture measures 2,520 bytes and
    # the live page that used to be 31,972 bytes now measures 4,420 for a 60-cue window.
    # The live number is the honest one to size the ceiling by -- its cues are real
    # auto-captions, two lines each, where the fixture's are one line -- so the ceiling is
    # set just above it rather than at the fixture's weight.
    # Measured 3,185 bytes before the comment pane joined the page and 3,598 after it
    # (a three-comment fixture with a reply, a like count and a linkified timecode in
    # the thread and the description): +413, still under the live-page-sized ceiling.
    "video": {"gzip": 4_600, "reads": 3},
    # measured 2,540 bytes. One search: a 50-row sample plus the channel terms aggregation
    # ride in the same request body, so the preview is one read however wide the selector.
    "curate": {"gzip": 2_800, "reads": 1},
    # 0 reads through the shared wrapper on purpose: the posture probes must NOT send the
    # app's credentials, so they go round the wrapper rather than through it. Its one
    # unauthenticated ES request is the measurement, not a data read.
    "posture": {"gzip": 3_400, "reads": 0},
    # Added when the words page gained its landing state (UI fixes #8): the page was not
    # measured at all before, because with an empty q it refused with a 400 and carried
    # no weight worth counting. It now renders a landing page, so it belongs here.
    # Measured 2,563 bytes and 2 reads: one `ta_subtitle` ladder search for the query
    # (measured with a real q, the way the page is actually loaded) plus the in-process
    # coverage read (`ta_video` aggregation) every words page makes. The ceiling sits
    # just above the measurement, like the others.
    "words": {"gzip": 2_600, "reads": 2},
    # measured 4,391 bytes with a full 500-line tail rendered through the same
    # harness the other pages use (the test below swaps read_tail for 500 lines in
    # the real LOG_FORMAT -- the unstubbed render measures the empty state, since
    # the test container has no log file, and that is not the page people load).
    # Zero reads by construction: the page's one read is a file, not Elasticsearch.
    # The ceiling carries ~90 bytes of slack for the same reason every other entry
    # does -- zlib's output length moves by tens of bytes between builds for
    # byte-identical input.
    "logs": {"gzip": 4_480, "reads": 0},
    # The home page joined the shell as a real screen (the front door stopped
    # being a redirect to the queue). One `ta_video` search -- the 50 newest plus
    # the channel cardinality that rides in the same body; the continue-watching
    # strip's Redis read is stubbed here to its empty state, which is the honest
    # default (the live store currently holds no positions, so the strip is
    # ABSENT on the page people load, and the ceiling is measured in that state;
    # a Redis that answers with records, or one that fails with its sentence,
    # grows the page and is this ceiling's own next test). Measured 2,859 bytes;
    # 2,950 is that plus the ~90 B of slack every ceiling here carries.
    "home": {"gzip": 2_950, "reads": 1},
}

#: Every page together, gzipped, as one number. Individual ceilings stop a page from
#: doubling; this stops the interface from growing a megabyte one 8 kB screen at a time,
#: which no single page's ceiling would ever catch. Measured at 16,355 bytes with six
#: screens, 21,075 with eight: /v2/curate/ (2,084) and /v2/posture/ (2,053) are new
#: content, not creep, and both are read-only screens an operator asks for by name.
# Raised from 22,000 when the nav grew: Channels, Playlists, a real Settings link
# (it used to be the bare string /settings) and a POST sign-out form that every page
# carries. That is ~100 bytes a page on eight pages, measured, not assumed.
# Raised from 24,000 by the measured 2,563 bytes of the words page when it joined this
# file -- a landing state plus results (UI fixes #8), measured, not assumed. The budget
# still exists to catch a page that doubles; it is not a target to spend.
# Raised from 26,563 to 26,800 by the measured growth of the sortable headings
# (docs/UI-FIXES.md #3): find +~200 (heading links plus the view toggle's privacy
# copy), library +67, continue +95, queue +93. Measured together at 26,725.
# Raised from 26,900 by two packages that landed together. The queue's bulk actions
# grew that page by ~790 bytes (the pick column's 50 checkboxes and the bulk bar); the
# logs page joined the shell at ~1,610 bytes in the harness's empty state -- the
# container has no log file, and the full-tail weight is bounded by the per-page
# ceiling above, which is the number that scales with the tail, not this total. The
# whole-shell number exists to catch the index-driven screens creeping together; the
# logs page carries no Elasticsearch read at all. Measured together at 29,328 -- queue
# 3,946, find 3,547, library 3,228, continue 3,000, asr 2,805, video 3,588, curate
# 2,730, posture 2,318, words 2,561, logs 1,605 -- with the same ~90 B of slack every
# ceiling here carries. The queue grew after the merge because its rail stopped
# claiming the page cannot act on a row; that sentence was worth 94 bytes.
# Raised from 29,420 when the queue page gained the live download progress (rail
# card, row bars and captions, the two poller templates, the second script tag):
# queue measured 4,241, whole shell 29,633, and 29,730 is that plus the usual
# ~90 B of slack. The other pages moved by single bytes of zlib drift.
# Raised from 29,730 when the home page became a real screen and every page's
# nav grew its Home link (the brand now leads home too): home measured 2,859 in
# the empty-strip state, the ten other pages each grew a few bytes of nav, and
# the eleven together measured 32,562 -- 32,650 is that plus the usual ~90 B.
TOTAL_GZIP_BUDGET = 32_650

PAGES = tuple(CEILINGS)

CHANNELS = (
    ("UC_sloppy", "Sloppy Mechanics"),
    ("UC_lathe", "Turnwright Machine Works"),
    ("UC_garage", "Two Car Garage"),
)

SUBJECTS = (
    "Holley 4150 idle circuit, part {n}",
    "Degreeing a cam without a wheel, take {n}",
    "Rebuilding the lathe spindle, day {n}",
    "Rust removal with electrolysis, pass {n}",
    "Wiring the shop sub-panel, step {n}",
    "TIG welding thin sheet, attempt {n}",
)


def _video_id(n: int) -> str:
    return f"dQw4w9WgXc{n:02d}"


def _title(n: int) -> str:
    return SUBJECTS[n % len(SUBJECTS)].format(n=n)


def _source(n: int, **extra) -> dict:
    """One `ta_video` document as the pages read it: varied, and no more than they ask."""
    channel_id, channel_name = CHANNELS[n % len(CHANNELS)]
    doc = {
        "youtube_id": _video_id(n),
        "title": _title(n),
        "description": f"Notes and measurements for {_title(n)}.",
        "vid_type": "videos",
        "published": f"2026-0{1 + n % 9}-1{n % 9}T14:00:00",
        "date_downloaded": 1715376165 - n * 3600,
        "media_url": f"{channel_id}/{_video_id(n)}.mp4",
        "tags": ["shop", "engine", "lathe"],
        "player": {
            "duration": 600 + n * 37,
            "duration_str": f"{10 + n // 6}m {n % 60:02d}s",
            "watched": False,
        },
        "channel": {
            "channel_id": channel_id,
            "channel_name": channel_name,
            "channel_subs": 240_000,
        },
        "stats": {"view_count": 249_414 - n, "like_count": 6_315 - n},
    }
    doc.update(extra)
    return doc


def _hits(count: int, **extra) -> list:
    return [{"_id": _video_id(n), "_source": _source(n, **extra)} for n in range(count)]


#: `download.src.queue_page.page_of_queue` -- 50 rows, one page of a large queue.
QUEUE_PAGE = {
    "hits": {"total": {"value": 2_412}, "hits": _hits(50, status="pending")},
}

#: `download.src.queue_page.queue_counts` -- the rail, counted and not fetched.
QUEUE_COUNTS = {
    "hits": {"total": {"value": 2_412}},
    "aggregations": {
        "by_status": {
            "buckets": [
                {"key": "pending", "doc_count": 2_301},
                {"key": "ignore", "doc_count": 111},
            ]
        }
    },
}

#: `ui.src.find.search` -- 50 results out of 3,412.
FIND_RESPONSE = {
    "hits": {"total": {"value": 3_412, "relation": "eq"}, "hits": _hits(50)},
}

#: `ui.src.words.read_index`'s answer: one page of moments from the caption index. The
#: sources are the same shape the ladder shaper expects, and there are enough of them
#: that the page renders a real table rather than an empty one.
WORDS_RESPONSE = {
    "hits": {
        "total": {"value": 4_318, "relation": "gte"},
        "hits": [
            {
                "_score": 4.2,
                "_source": {
                    "youtube_id": _video_id(n),
                    "title": _title(n),
                    "subtitle_channel": CHANNELS[n % len(CHANNELS)][1],
                    "subtitle_channel_id": CHANNELS[n % len(CHANNELS)][0],
                    "subtitle_line": f"{_title(n)}: the measurement that follows.",
                    "subtitle_start": "00:12:34.500",
                    "subtitle_end": "00:12:37.500",
                    "subtitle_lang": "en",
                    "subtitle_source": "asr",
                    "subtitle_index": n,
                },
            }
            for n in range(12)
        ],
    }
}

#: `common.src.coverage.fetch_coverage`'s answer for the words page's landing facts:
#: how many of the archive's videos carry a caption track at all.
COVERAGE_RESPONSE = {
    "hits": {"total": {"value": 238_425}},
    "aggregations": {
        "captioned": {
            "doc_count": 206_810,
            "by_source": {"buckets": [{"key": "asr", "doc_count": 198_402}]},
        },
        "silent": {"doc_count": 31_615},
    },
}


def _bucket(n: int) -> dict:
    channel_id, channel_name = CHANNELS[n % len(CHANNELS)]
    videos = 900 - n * 7
    with_words = videos - n
    named = {"_source": {"channel": {"channel_name": channel_name}}}
    return {
        "key": f"{channel_id}_{n:02d}",
        "doc_count": videos,
        "with_transcript": {"doc_count": with_words},
        "without_transcript": {"doc_count": videos - with_words},
        "newest": {"value": (1715376165 - n * 3600) * 1000},
        "name": {"hits": {"hits": [named]}},
    }


#: `ui.src.library.fetch` -- the one aggregation the channel index is built from.
LIBRARY_RESPONSE = {
    "hits": {"total": {"value": 238_425, "relation": "eq"}, "hits": []},
    "aggregations": {
        "channels": {
            "sum_other_doc_count": 0,
            "buckets": [_bucket(n) for n in range(50)],
        },
        "total_channels": {"value": 812},
        "without_transcript": {"doc_count": 45_211},
    },
}

#: `ui.src.watchstate.search` -- 50 unmarked videos out of 238,327.
CONTINUE_RESPONSE = {
    "hits": {"total": {"value": 238_327, "relation": "eq"}, "hits": _hits(50)},
    "aggregations": {"no_transcript": {"doc_count": 45_211}},
}

#: `ui.src.watchstate.flag_usage` -- asked only when the pile came back empty.
FLAG_USAGE = {
    "hits": {"total": {"value": 238_425}},
    "aggregations": {
        "with_flag": {"doc_count": 238_373},
        "marked_watched": {"doc_count": 98},
    },
}


def _minutes_ago(minutes: int) -> str:
    moment = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return moment.isoformat()


def _millis(raw: str) -> int:
    return int(datetime.fromisoformat(raw).timestamp() * 1000)


def _asr_queue_response() -> dict:
    """`ui.src.asrstatus.shape_queue`'s input: counts, two oldest stamps, newest rows."""
    waiting = _minutes_ago(160)
    claimed = _minutes_ago(95)
    rows = [
        {
            "_id": _video_id(n),
            "_source": {
                "youtube_id": _video_id(n),
                "title": _title(n),
                "status": "requested" if n % 3 else "error",
                "requested_at": _minutes_ago(160 - n * 7),
            },
        }
        for n in range(8)
    ]
    claims = [
        {
            "_id": _video_id(2),
            "_source": {
                "youtube_id": _video_id(2),
                "title": _title(2),
                "status": "claimed",
                "claimed_at": claimed,
                "claimed_by": "gpu-2",
            },
        }
    ]
    return {
        "hits": {"total": {"value": 41}, "hits": rows},
        "aggregations": {
            "by_status": {
                "buckets": [
                    {"key": "requested", "doc_count": 32},
                    {"key": "claimed", "doc_count": 1},
                    {"key": "error", "doc_count": 8},
                ]
            },
            "oldest_waiting": {
                "doc_count": 32,
                "oldest": {"value": _millis(waiting)},
                "row": {
                    "hits": {
                        "hits": [
                            {
                                "_source": {
                                    "youtube_id": _video_id(9),
                                    "title": _title(9),
                                    "requested_at": waiting,
                                }
                            }
                        ]
                    }
                },
            },
            "oldest_claimed": {
                "doc_count": 1,
                "oldest": {"value": _millis(claimed)},
                "rows": {"hits": {"hits": claims}},
            },
        },
    }


#: `ui.src.asrstatus.work_body`'s answer: videos still without any words at all.
ASR_WORK = {"hits": {"total": {"value": 45_211}, "hits": []}}

#: `ui.src.catalog.video`'s answer: one document that has a caption track.
VIDEO_DOC = {
    "_source": _source(
        3,
        subtitles=[
            {"lang": "en", "source": "asr", "media_url": "UC_lathe/dQw4w9WgXc03.en.vtt"}
        ],
    )
}

#: `appsettings.src.config.AppConfig` -- the queue page reads the whole config document on
#: every load just to render the state of one switch (`downloads.auto_download`), and the
#: watch page reads it when its comment thread came back, to order and cut the pane.
APP_CONFIG = {
    "_source": {
        "downloads": {
            "auto_download": True,
            "comment_max": "100,20,10,5",
            "comment_sort": "top",
        }
    }
}

#: `ui.src.comments.thread`'s answer: one document per video, the flat list the
#: downloader indexed -- two parents, one with a reply under it. The texts carry a
#: timecode and a URL because the pane runs them through the linkifier, and the
#: measured gzip should pay for what the page really renders.
COMMENT_DOC = {
    "_source": {
        "youtube_id": VIDEO_ID,
        "comment_channel_id": "UC_lathe",
        "comment_last_refresh": 1_715_376_165,
        "comment_comments": [
            {
                "comment_author": "Sloppy Mechanics",
                "comment_author_id": "UC123",
                "comment_author_is_uploader": True,
                "comment_author_thumbnail": "https://yt3.ggpht.com/ytc/photo.jpg",
                "comment_id": "c1",
                "comment_is_favorited": False,
                "comment_likecount": 12,
                "comment_parent": "root",
                "comment_text": "great point at 12:34 -- see http://example.com/tool",
                "comment_time_text": "2024-05-10",
                "comment_timestamp": 754,
            },
            {
                "comment_author": "LatheFan",
                "comment_author_id": "UC999",
                "comment_author_is_uploader": False,
                "comment_author_thumbnail": "https://yt3.ggpht.com/ytc/fan.jpg",
                "comment_id": "c2",
                "comment_is_favorited": False,
                "comment_likecount": 0,
                "comment_parent": "c1",
                "comment_text": "mine reads <b>0:45</b> instead",
                "comment_time_text": "2024-05-10 18:02",
                "comment_timestamp": 45,
            },
            {
                "comment_author": "Turnwright",
                "comment_author_id": "UC777",
                "comment_author_is_uploader": False,
                "comment_author_thumbnail": "https://yt3.ggpht.com/ytc/other.jpg",
                "comment_id": "c3",
                "comment_is_favorited": False,
                "comment_likecount": 4,
                "comment_parent": "root",
                "comment_text": "which cam did you use?",
                "comment_time_text": "2024-05-11",
                "comment_timestamp": 1_000_000,
            },
        ],
    }
}

VTT = "WEBVTT\n\n" + "\n\n".join(
    f"00:{n // 60:02d}:{n % 60:02d}.000 --> 00:{n // 60:02d}:{(n % 60) + 3:02d}.000\n"
    f"{_title(n)}: this is cue {n}, and the measurement that follows it."
    for n in range(120)
)


#: The path of a call without its host: `None/ta_video/_search` and
#: `http://es:9200/ta_video/_search` both read as `ta_video/_search` in a failure message.
_PATH = re.compile(r"(ta_[a-z_]+/.*)")


def _index_path(url: str) -> str:
    found = _PATH.search(url)
    return found.group(1) if found else url


class FakeIndex:
    """Elasticsearch, replaced where it is called and counted where it is asked.

    `get` and `post` are plain functions assigned to `ElasticWrap`, so the class keeps
    answering on instances and every module's `ElasticWrap(...)` reaches this one place.
    The call is recorded before the answer is returned: a page that asks twice is counted
    twice, which is the point of the exercise.
    """

    def __init__(self):
        self.calls = []
        #: One test needs a different answer for the same path (an empty pile); it sets
        #: this rather than replacing a method, so the count still happens in one place.
        self.override = None

    def get(self, wrap, data=False, timeout=10, print_error=True):
        return self._answer(wrap.url, data)

    def post(self, wrap, data=False, ndjson=False, timeout=60):
        return self._answer(wrap.url, data)

    def _answer(self, url: str, data) -> tuple:
        body = data if isinstance(data, dict) else {}
        self.calls.append(_index_path(url))
        if self.override is not None:
            return self.override(url, body)
        if "/ta_download/_search/" in url:
            return (QUEUE_COUNTS if "aggs" in body else QUEUE_PAGE), 200
        if "/ta_asr_queue/_search" in url:
            return _asr_queue_response(), 200
        if "/ta_config/_doc/appsettings" in url:
            return APP_CONFIG, 200
        if "/ta_comment/_doc/" in url:
            return COMMENT_DOC, 200
        if "/ta_subtitle/_search" in url:
            return WORDS_RESPONSE, 200
        if "/ta_video/_doc/" in url:
            return VIDEO_DOC, 200
        if "/ta_video/_search" in url:
            return _video_answer(body), 200
        raise AssertionError(f"a page asked an index this test does not know: {url}")


def _video_answer(body: dict) -> dict:
    """Which `ta_video` question this body is, by the aggregation it carries."""
    aggs = body.get("aggs") or {}
    if "captioned" in aggs:
        return COVERAGE_RESPONSE
    if "channels" in aggs:
        return LIBRARY_RESPONSE
    if "no_transcript" in aggs:
        return CONTINUE_RESPONSE
    if "with_flag" in aggs:
        return FLAG_USAGE
    if body.get("size") == 0 and "sort" not in body:
        return ASR_WORK
    return FIND_RESPONSE


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture(autouse=True)
def _home_positions_empty(monkeypatch):
    """The home page's continue-watching store, answered empty in-process.

    The strip's one read is Redis, not Elasticsearch, and the socket is gone in
    this harness. Stubbed to the empty state, which is what the live store holds
    today (zero `{user_id}:progress:*` keys) and therefore the state the home
    ceiling is measured in. Patching the home module's own seam -- not
    `RedisArchivist` -- leaves every other reader of Redis exactly as it was.
    """
    from ui.src import home as home_data

    monkeypatch.setattr(home_data, "positions", lambda user_id: ([], None))


@pytest.fixture
def staff(django_user_model):
    """`create_user` takes only name and password here, so staff is set after."""
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def index(monkeypatch):
    """The counter in place of the cluster. Nothing in this file opens a socket.

    Plain functions rather than bound methods: a bound method assigned to a class is not
    re-bound when an instance calls it, so `wrap` would never arrive.
    """
    fake = FakeIndex()

    def fake_get(wrap, data=False, timeout=10, print_error=True):
        return fake.get(wrap, data)

    def fake_post(wrap, data=False, ndjson=False, timeout=60):
        return fake.post(wrap, data)

    monkeypatch.setattr(ElasticWrap, "get", fake_get)
    monkeypatch.setattr(ElasticWrap, "post", fake_post)
    return fake


@pytest.fixture
def transcript(monkeypatch):
    """The watch page's two disk questions, answered without touching /youtube.

    `load_transcript` and `media_present` are not Elasticsearch reads: one opens a caption
    file, the other stats the media file. The suite does not have either file, and the page
    it would render without them (a missing-file notice) is not the page whose weight this
    file is promising, so both are answered here.
    """
    from ui.src import catalog

    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {
            "text": VTT,
            "path": "/youtube/UC_lathe/x.en.vtt",
            "error": None,
        },
    )
    monkeypatch.setattr(
        catalog, "media_present", lambda doc, media_root="/youtube": True
    )


def _address(page: str) -> str:
    if page == "video":
        return reverse("ui:video", kwargs={"video_id": VIDEO_ID})
    if page == "find":
        # A search, not the empty box: the empty box issues no read at all, so it would
        # measure a page that is not the one people load.
        return reverse("ui:find") + "?q=cam+timing"
    if page == "words":
        # Same rule as find: the landing state makes one coverage read, but a words
        # page people load carries a query, so the weight is measured with one.
        return reverse("ui:words") + "?q=cam+timing"
    return reverse(f"ui:{page}")


def _fetch(client, index, page):
    """Render one page and return the response together with the reads it made."""
    index.calls.clear()
    response = client.get(_address(page))
    return response, list(index.calls)


def _gz(payload: bytes) -> int:
    """The bytes this response costs on the wire, at gzip's usual level."""
    return len(gzip.compress(payload, compresslevel=9, mtime=0))


@pytest.fixture
def rendered(client, staff, index, transcript):
    """Every page's body, measured once per test that needs them."""

    def render(page):
        client.force_login(staff)
        response, calls = _fetch(client, index, page)
        assert response.status_code == 200, (
            f"the {page} page answered {response.status_code}, so its weight cannot be "
            f"measured; the fixtures in this file owe it a renderable answer"
        )
        return response.content, calls

    return render


# --- the weight of one page ---------------------------------------------------------


@pytest.mark.parametrize("page", PAGES)
def test_a_page_stays_under_its_own_gzip_ceiling(rendered, page):
    body, _ = rendered(page)
    measured = _gz(body)
    ceiling = CEILINGS[page]["gzip"]

    assert measured <= ceiling, (
        f"the {page} page now gzips to {measured} bytes, over its {ceiling}-byte "
        f"ceiling. If the weight is intended, raise CEILINGS['{page}']['gzip'] in a "
        f"reviewed diff; if it is not, find what was added to the response."
    )


@pytest.mark.parametrize("page", PAGES)
def test_only_the_pages_that_need_one_carry_a_script(rendered, page):
    """The response is the page; the single exception is the progress heartbeat.

    Playback needs no code -- the player is the browser's. What the SPA did that a document
    cannot is record where playback got to, so the watch page loads exactly one script for
    that and nothing else. Every other screen must still ship none.
    """
    body, _ = rendered(page)
    text = body.decode()

    if page == "video":
        assert text.count("<script") == 1
        assert "ui/enhance.js" in text
        return

    if page == "queue":
        # The queue's filters are submit-on-change selects (the shared layer) and
        # its live bars are the shell's third behaviour: ui/progress.js, the one
        # extra script the queue page is allowed. Nothing else on it is scripted.
        assert text.count("<script") == 2
        assert "ui/enhance.js" in text
        assert "ui/progress.js" in text
        return

    assert "<script" not in text, (
        f"the {page} page carries a <script> tag. This shell is server-rendered and "
        f"promises no client-side code; a script in the response breaks that promise "
        f"and cannot be measured by the gzip ceiling alone."
    )


@pytest.mark.parametrize("page", PAGES)
def test_no_template_comment_leaks_onto_the_page(rendered, page):
    """Django reads `{# ... #}` on one line only; wrapped over two it renders as text."""
    body, _ = rendered(page)
    text = body.decode()

    assert "{#" not in text and "{% comment" not in text, (
        f"the {page} page is showing its own template comments. Django only strips a "
        f"`{{# ... #}}` comment that fits on one line; check the templates this page "
        f"extends and includes for a comment broken across lines."
    )


# --- the reads behind one page ------------------------------------------------------


@pytest.mark.parametrize("page", PAGES)
def test_a_page_makes_exactly_the_reads_it_needs(rendered, page):
    _, calls = rendered(page)
    expected = CEILINGS[page]["reads"]

    assert len(calls) == expected, (
        f"the {page} page asked Elasticsearch {len(calls)} time(s), and this file says "
        f"it needs {expected}: {calls}. An extra read is a second round trip on every "
        f"load; fold it into the query the page already makes, or change the count here "
        f"with the reason written beside it."
    )


def test_an_empty_continue_page_costs_exactly_two_reads(client, staff, index):
    """The empty pile asks `flag_usage` a second question, and only then.

    That is the one place a page is allowed more than the number in `CEILINGS`: an empty
    list cannot say whether the archive is finished or has never used the flag, and
    choosing between those two sentences needs a second, different query.
    """
    client.force_login(staff)
    index.calls.clear()
    empty = dict(CONTINUE_RESPONSE, hits={"total": {"value": 0}, "hits": []})

    def answer(url, body):
        if "with_flag" in (body.get("aggs") or {}):
            return FLAG_USAGE, 200
        return empty, 200

    index.override = answer
    response = client.get(reverse("ui:continue"))

    assert response.status_code == 200
    assert len(index.calls) == 2, (
        f"an empty continue page made {len(index.calls)} read(s) and it needs exactly "
        f"two: the listing, then `flag_usage` to tell 'all watched' from 'never used'. "
        f"Anything else means the page is asking the index a question it can answer "
        f"from what it already has: {index.calls}."
    )


def test_the_shell_as_a_whole_fits_in_one_budget(rendered):
    """Every screen's gzip, added up. No page can creep up without moving this number."""
    sizes = {page: _gz(rendered(page)[0]) for page in PAGES}
    total = sum(sizes.values())

    assert total <= TOTAL_GZIP_BUDGET, (
        f"the {len(sizes)} shell pages now gzip to {total} bytes together, over the "
        f"{TOTAL_GZIP_BUDGET}-byte budget: {sizes}. One screen at a time is how an "
        f"interface becomes a megabyte; trim the heaviest page, or raise "
        f"TOTAL_GZIP_BUDGET in a reviewed diff that says which page grew and why."
    )


# --- the logs page, measured with the tail it promises -------------------------------


def _synthetic_tail(n: int = 500) -> str:
    """`n` lines in the real LOG_FORMAT, varied the way a real log is.

    The gzip number CEILINGS carries must mean the page people load, and that
    page is a full default tail -- not the empty state this file's unstubbed
    harness renders because no log file exists in the test container.
    """
    lines = []
    for i in range(n):
        level, name, message = (
            (
                "INFO",
                "download.src.queue",
                f"added dQw4w9WgXc{i:03d} to the download queue",
            )
            if i % 4 == 0
            else (
                (
                    "INFO",
                    "django.server",
                    f'"GET /api/video/dQw4w9WgXc{i:03d}/ HTTP/1.1" 200 9_815',
                )
                if i % 4 == 1
                else (
                    ("WARNING", "task.src.task_manager", "download_pending: retrying")
                    if i % 4 == 2
                    else (
                        "ERROR",
                        "download.src.throttled",
                        "rate limited by the provider",
                    )
                )
            )
        )
        lines.append(
            f"2026-11-29 10:{i // 60:02d}:{i % 60:02d},123 {level} {name} {message}"
        )
    return "\n".join(lines) + "\n"


def test_the_logs_page_is_measured_with_a_full_tail_and_costs_no_index(
    client, staff, index, monkeypatch
):
    """The real number behind CEILINGS['logs'], and the zero-read promise."""
    from ui import views_logs

    monkeypatch.setattr(views_logs, "read_tail", lambda num_lines: _synthetic_tail())

    client.force_login(staff)
    index.calls.clear()
    response = client.get(reverse("ui:logs"))

    assert response.status_code == 200
    measured = _gz(response.content)
    ceiling = CEILINGS["logs"]["gzip"]

    assert measured <= ceiling, (
        f"the logs page now gzips to {measured} bytes with its full default tail, "
        f"over its {ceiling}-byte ceiling. If the weight is intended, raise "
        f"CEILINGS['logs']['gzip'] in a reviewed diff; if it is not, find what was "
        f"added to the response."
    )
    assert len(index.calls) == 0, (
        f"the logs page asked Elasticsearch {len(index.calls)} time(s): {index.calls}. "
        f"Its one read is a file; an index read here would be a page growing a second "
        f"backend silently."
    )
