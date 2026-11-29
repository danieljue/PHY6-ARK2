"""The player's transcript window: one page of cues, the links that walk them.

The live archive measured 31,972 gzip bytes for one video page because it shipped every
cue of a 75 KB transcript. This file pins the window: a page carries `size` cues and says
where it sits, the earlier/later links are links (not buttons, not JavaScript) and are
absent rather than inert at the ends, and a `?t=` deep link from the words screen still
lands on -- and highlights -- the cue it names, because every citation in the archive is a
second, not a cue number.

The catalog is monkeypatched, as in `test_video.py`: these tests are about what the page
says, not about Elasticsearch.
"""

from __future__ import annotations

import gzip
import re

import pytest
from django.conf import settings
from django.urls import reverse
from ui.src import catalog

pytestmark = pytest.mark.django_db

DOC = {
    "youtube_id": "dQw4w9WgXcQ",
    "title": "Degreeing a cam without a wheel",
    "description": "A short clip about cam timing.",
    "published": "2026-11-18T00:00:00",
    "date_downloaded": 1715376165,
    "media_url": "UC123/dQw4w9WgXcQ.mp4",
    "vid_type": "videos",
    "tags": ["engine"],
    "subtitles": [
        {"lang": "en", "source": "asr", "media_url": "UC123/dQw4w9WgXcQ.en.vtt"}
    ],
    "duration": 1369,
    "duration_str": "22m 49s",
    "watched": False,
    "channel_id": "UC123",
    "channel_name": "Sloppy Mechanics",
    "channel_subs": 240000,
    "views": 249414,
    "likes": 6315,
}


def _vtt(count: int, step: float = 4.0) -> str:
    """A transcript of `count` distinct cues, one every `step` seconds from 1 s.

    The text differs cue to cue, because the parser merges identical neighbours and a
    fixture that repeated itself would arrive at the page shorter than it was written.
    """
    blocks = []
    for n in range(count):
        start = 1 + n * step
        end = start + step - 1
        blocks.append(
            f"{int(start) // 3600:02d}:{int(start) % 3600 // 60:02d}:"
            f"{int(start) % 60:02d}.000 --> "
            f"{int(end) // 3600:02d}:{int(end) % 3600 // 60:02d}:"
            f"{int(end) % 60:02d}.000\n"
            f"cue number {n} of the long transcript, spoken plainly."
        )
    return "WEBVTT\n\n" + "\n\n".join(blocks) + "\n"


#: The real-archive shape: 1,200+ cue lines in a 75 KB .vtt. The page must carry one
#: window of it, not all of it.
LONG_COUNT = 1_200
LONG_VTT = _vtt(LONG_COUNT)


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def long_transcript(monkeypatch):
    """One video, 1,200 cues, files present -- the heavy page without the cluster."""
    monkeypatch.setattr(
        catalog, "video", lambda video_id: dict(DOC, youtube_id=video_id)
    )
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {
            "text": LONG_VTT,
            "path": "/youtube/UC123/x.en.vtt",
            "error": None,
        },
    )
    monkeypatch.setattr(catalog, "asr_state", lambda video_id: {"state": "none"})
    monkeypatch.setattr(
        catalog, "media_present", lambda doc, media_root="/youtube": True
    )


@pytest.fixture
def no_transcript(monkeypatch):
    """The same video, but the index has no words for it at all."""
    monkeypatch.setattr(
        catalog, "video", lambda video_id: dict(DOC, youtube_id=video_id, subtitles=[])
    )
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {"text": "", "path": None, "error": None},
    )
    monkeypatch.setattr(catalog, "asr_state", lambda video_id: {"state": "none"})
    monkeypatch.setattr(
        catalog, "media_present", lambda doc, media_root="/youtube": True
    )


def _video(client, staff, query=""):
    client.force_login(staff)
    return client.get(reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}) + query)


def _cue(body: str, n: int) -> str:
    """The text of cue `n` (1-based) of the long fixture."""
    return f"cue number {n - 1} of the long transcript"


# --- the window, and what a page costs ------------------------------------------------


def test_a_1200_cue_transcript_page_gzips_under_the_ceiling(
    client, staff, long_transcript
):
    response = _video(client, staff)

    assert response.status_code == 200
    measured = len(gzip.compress(response.content, compresslevel=9, mtime=0))
    assert measured < 6_000, f"the windowed page gzipped to {measured} bytes"
    # and it really is a window: the first cue, none from the next one
    body = response.content.decode()
    assert _cue(body, 1) in body
    assert _cue(body, 61) not in body


def test_the_default_window_is_the_first_60_cues(client, staff, long_transcript):
    body = _video(client, staff).content.decode()

    assert "cues 1-60 of 1,200" in body
    assert _cue(body, 1) in body and _cue(body, 60) in body
    assert _cue(body, 61) not in body


def test_a_middle_window_starts_where_it_is_asked(client, staff, long_transcript):
    body = _video(client, staff, query="?from=121").content.decode()

    assert "cues 121-180 of 1,200" in body
    assert _cue(body, 120) not in body
    assert _cue(body, 121) in body and _cue(body, 180) in body


def test_the_last_window_is_full_width_not_a_partial(client, staff, long_transcript):
    body = _video(client, staff, query="?from=1141").content.decode()

    assert "cues 1141-1200 of 1,200" in body
    assert _cue(body, 1141) in body and _cue(body, 1200) in body


# --- the ends: absent, not inert -------------------------------------------------------


def test_the_first_window_has_no_earlier_link(client, staff, long_transcript):
    body = _video(client, staff).content.decode()

    assert ">later</a>" in body
    assert ">earlier</a>" not in body


def test_the_last_window_has_no_later_link(client, staff, long_transcript):
    body = _video(client, staff, query="?from=1141").content.decode()

    assert ">earlier</a>" in body
    assert ">later</a>" not in body


# --- the deep link: ?t= names a second, the window must contain it --------------------


def test_a_deep_link_lands_on_the_window_containing_the_cue(
    client, staff, long_transcript
):
    # cue 700 starts at 1 + 699*4 = 2797 s, inside the window cues 661-720
    body = _video(client, staff, query="?t=2798").content.decode()

    assert "cues 661-720 of 1,200" in body
    assert "This window was chosen because it contains 46:38" in body
    assert body.count('class="cue current"') == 1
    assert _cue(body, 700) in body


def test_t_wins_when_it_disagrees_with_from(client, staff, long_transcript):
    body = _video(client, staff, query="?from=1&size=60&t=2798").content.decode()

    assert "cues 661-720 of 1,200" in body
    assert _cue(body, 700) in body


def test_a_deep_link_still_seeks_the_player(client, staff, long_transcript):
    body = _video(client, staff, query="?t=2798").content.decode()

    assert 'src="/media/stream/UC123/dQw4w9WgXcQ.mp4#t=2798"' in body


# --- clamping: a bad value costs a width, never the page -------------------------------


def test_from_beyond_the_end_clamps_to_the_last_window(client, staff, long_transcript):
    body = _video(client, staff, query="?from=9999").content.decode()

    assert "cues 1141-1200 of 1,200" in body
    assert _cue(body, 1200) in body
    assert ">earlier</a>" in body and ">later</a>" not in body


def test_a_non_numeric_from_starts_at_the_first_window(client, staff, long_transcript):
    body = _video(client, staff, query="?from=lunch").content.decode()

    assert "cues 1-60 of 1,200" in body
    assert _cue(body, 1) in body


def test_size_above_the_clamp_becomes_the_maximum(client, staff, long_transcript):
    body = _video(client, staff, query="?from=301&size=9999").content.decode()

    # size 300: the window asked for starts at 301 and stays there
    assert "cues 301-600 of 1,200" in body


def test_size_below_the_clamp_becomes_the_minimum(client, staff, long_transcript):
    body = _video(client, staff, query="?from=1&size=1").content.decode()

    assert "cues 1-20 of 1,200" in body


def test_a_non_numeric_size_becomes_the_default(client, staff, long_transcript):
    body = _video(client, staff, query="?size=lunch").content.decode()

    assert "cues 1-60 of 1,200" in body


# --- the page with no words -----------------------------------------------------------


def test_a_video_without_a_transcript_still_renders(client, staff, no_transcript):
    response = _video(client, staff)

    assert response.status_code == 200
    body = response.content.decode()
    assert "no transcript" in body.lower()
    assert "cues 1-60" not in body
    assert ">later</a>" not in body


# --- the no-code promise ---------------------------------------------------------------


def test_the_windowed_page_carries_no_code(client, staff, long_transcript):
    body = _video(client, staff, query="?from=121&size=40").content.decode()

    # One script, and it does not drive the player: it reports playback position.
    assert body.count("<script") == 1 and "ui/enhance.js" in body
    assert "onclick" not in body and "onchange" not in body and "hx-" not in body


# --- the walk: every cue reachable from the first window ------------------------------


def test_every_cue_is_reachable_by_walking_the_links(client, staff, long_transcript):
    client.force_login(staff)
    address = reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})

    seen = set()
    url = address  # the first window, no parameters at all
    hops = 0
    while url and hops <= LONG_COUNT:
        body = client.get(url).content.decode()
        match = re.search(r"cues (\d+)-(\d+) of ([\d,]+)", body)
        first, last = int(match.group(1)), int(match.group(2))
        total = int(match.group(3).replace(",", ""))
        assert total == LONG_COUNT
        seen.update(range(first, last + 1))
        later = re.search(r'href="\?from=(\d+)&size=(\d+)"[^>]*>later</a>', body)
        url = (
            address + f"?from={later.group(1)}&size={later.group(2)}" if later else None
        )
        hops += 1

    assert url is None, "the chain of later links never ended"
    assert seen == set(
        range(1, LONG_COUNT + 1)
    ), f"the walk covered {len(seen)} of {LONG_COUNT} cues in {hops} hops"


# --- paging out of a citation --------------------------------------------------------


def test_paging_away_from_a_deep_link_actually_moves_the_window(
    client, staff, long_transcript
):
    """A link that keeps the ?t= it arrived with is a link back to itself.

    ?t= outranks ?from=, so if the earlier/later hrefs carried the citation second, a page
    reached from the words screen would page straight back to the window it came from: the
    control would look live and do nothing. That was the first version of the template; the
    bug is invisible by reading the link and obvious by following it.
    """
    body = _video(client, staff, query="?t=2798").content.decode()
    assert "cues 661-720 of 1,200" in body

    later = re.search(r'href="(\?from=\d+&size=\d+[^"]*)">later</a>', body)
    assert later is not None, "a middle window must offer a later link"
    assert "t=" not in later.group(1), "the link must not carry the citation second"

    moved = _video(client, staff, query=later.group(1)).content.decode()
    assert "cues 721-780 of 1,200" in moved
    assert "This window was chosen because" not in moved
    assert 'class="cue current"' not in moved
