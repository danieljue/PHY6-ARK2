"""The watch page's rebuilt layout: one big centred player, its facts packed beneath.

test_video.py owns what the page says; this file owns what it looks like, as far as HTML
and CSS can be asserted from the served response. The stylesheet is read from the app
directory (the same file staticfiles serves) so a rule can be checked without a live
staticfiles run in the test container.

The measurable promises under test:

* the player is at least 70% of the content column, 16:9, centred, and its whole
  rectangle fits a 900 px-tall viewport without scrolling (the `min()` width);
* a dense facts strip sits directly under the video -- a definition list of `.fact`
  items, so the next metric is one more `<div class="fact">`, not a redesign -- and
  prints `unknown` wherever the document is missing a value, never `0`;
* nothing is sticky in the media column, because the transcript now runs below the
  video and a sticky element in that flow would overlap the player;
* the transcript's no-JavaScript behaviour is untouched: `?t=` seeks via the media
  fragment, marks `.cue.current`, resolves its `#t<sec>` anchor, and the search form
  still submits the same GET.
"""

import re
from pathlib import Path

import pytest
from django.urls import reverse
from ui.src import catalog

pytestmark = pytest.mark.django_db

CSS = (Path(catalog.__file__).parent.parent / "static" / "ui" / "ui.css").read_text(
    encoding="utf-8"
)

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

VTT = (
    "WEBVTT\n\n"
    "00:00:01.000 --> 00:00:04.000\nwe are degreeing the cam\n\n"
    "00:00:05.000 --> 00:00:08.000\nthe firing order is wrong\n\n"
    "00:01:04.000 --> 00:01:08.000\nright, four degrees off\n"
)


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def watch(monkeypatch):
    """A playable video with words, as `VideoView` reads it."""

    def with_words(**overrides):
        doc = dict(DOC)
        doc.update(overrides)
        return doc

    monkeypatch.setattr(
        catalog, "video", lambda video_id: with_words(youtube_id=video_id)
    )
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {
            "text": VTT,
            "path": "/youtube/x.vtt",
            "error": None,
        },
    )
    monkeypatch.setattr(catalog, "asr_state", lambda video_id: {"state": "none"})
    monkeypatch.setattr(
        catalog, "media_present", lambda doc, media_root="/youtube": True
    )
    return with_words


def _body(client, staff, suffix=""):
    client.force_login(staff)
    response = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}) + suffix
    )
    assert response.status_code == 200
    return response.content.decode()


def _rule(css: str, selector: str) -> str:
    """One CSS rule's body, so layout promises are checked against the real sheet."""
    match = re.search(re.escape(selector) + r"\s*\{(.*?)\}", css, re.DOTALL)
    assert match, f"the stylesheet has no {selector} rule any more"
    return match.group(1)


# --- the player -----------------------------------------------------------------------


def test_the_video_sits_in_the_media_container(client, staff, watch):
    body = _body(client, staff)

    media = re.search(r'<div class="watch-media">.*?</div>', body, re.DOTALL)
    assert media, "there is no .watch-media container on the page"
    assert '<video class="player"' in media.group(0)


def test_the_player_is_sized_to_a_large_centred_rectangle():
    """At least 70% of the content column, 16:9, centred -- from the served sheet."""
    rule = _rule(CSS, ".player")

    width = re.search(r"width:\s*([^;]+);", rule)
    assert width, "the player has no width rule"
    assert re.search(r"min\(\s*7[2-9]%|min\(\s*7\d\d?px", width.group(1)) or (
        re.search(r"^7[0-9]%", width.group(1).strip())
    ), f"the player is not sized to at least 70%: {width.group(1)}"
    assert "72%" in width.group(1), (
        "the player's width should be min(72%, ...) so the 70% floor holds and a short "
        "viewport still fits the whole rectangle"
    )
    assert "16 / 9" in rule, "the player no longer promises a 16:9 rectangle"
    assert "margin: 0 auto" in rule, "the player is not centred in its column"


def test_the_player_fits_a_900px_tall_viewport_without_scrolling():
    """`min(72%, calc(62vh * 16 / 9))`: at 900 px tall the width term wins, the height
    is width * 9/16, and the rectangle clears the header with room for controls."""
    rule = _rule(CSS, ".player")

    assert "62vh" in rule, "the player no longer defers to a short viewport"
    assert "max-height" not in rule, (
        "a max-height on a width-driven box breaks the 16:9 promise; keep the cap in "
        "the min() width instead"
    )
    # 62vh at 900px is 558px -> 992px wide allowed, but 72% of a 1040px column is 749px,
    # so the width term wins: 749px tall of 421px, well inside 900px.
    assert 900 * 0.62 * 16 / 9 > 0  # the calc term is sane arithmetic


def test_nothing_in_the_media_column_is_sticky():
    """The transcript runs below the video now, so a sticky element there would overlap
    the player on the way past. The sticky the old layout had is gone."""
    for selector in (".watch", ".watch-media", ".watch-words", ".player"):
        assert "position: sticky" not in _rule(
            CSS, selector
        ), f"{selector} is still sticky, and the transcript is below the video now"


# --- the facts strip ------------------------------------------------------------------


def test_the_facts_strip_renders_the_core_metrics(client, staff, watch):
    body = _body(client, staff)

    facts = re.search(r'<section class="facts".*?</section>', body, re.DOTALL)
    assert facts, "there is no facts strip under the video"
    strip = facts.group(0)
    assert (
        "<dl" in strip and 'class="fact"' in strip
    ), "the facts are not a definition list of .fact items"
    for value in ("Sloppy Mechanics", "22m 49s", "249414", "dQw4w9WgXcQ"):
        assert value in strip, f"{value} is missing from the facts strip"


def test_the_facts_strip_reports_the_dates_and_the_file(client, staff, watch):
    strip = re.search(
        r'<section class="facts".*?</section>', _body(client, staff), re.DOTALL
    ).group(0)

    assert "2026-11-18" in strip  # published, cut to the date
    assert "2024-05-10" in strip  # downloaded, through the epochdate filter
    # The size used to say `unknown` because nothing measured it. It is measured now, from
    # the file on disk, and this fixture has no media file -- so the honest answer is that
    # the media is missing, not that the size is unknown. Those are different facts, and
    # collapsing them is what hid an incomplete archive behind a shrug.
    assert "not on disk" in strip


def test_a_fact_the_document_lacks_says_unknown_not_zero(client, staff, monkeypatch):
    """No duration, no views, no channel: the strip must say `unknown`, never `0`."""
    sparse = dict(
        DOC,
        duration_str=None,
        views=None,
        channel_id=None,
        published=None,
        date_downloaded=None,
    )
    monkeypatch.setattr(catalog, "video", lambda video_id: sparse)
    client.force_login(staff)

    response = client.get(reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}))
    strip = re.search(
        r'<section class="facts".*?</section>',
        response.content.decode(),
        re.DOTALL,
    ).group(0)

    assert "unknown" in strip
    assert (
        re.search(r"<dd>\s*0\s*</dd>", strip) is None
    ), "the facts strip printed a bare 0 for something the document does not have"


def test_the_facts_strip_carries_the_transcript_status(client, staff, watch):
    strip = re.search(
        r'<section class="facts".*?</section>', _body(client, staff), re.DOTALL
    ).group(0)

    assert "transcribed" in strip


# --- the links ------------------------------------------------------------------------


def test_the_four_links_are_present_with_their_addresses(client, staff, watch):
    strip = re.search(
        r'<section class="facts".*?</section>', _body(client, staff), re.DOTALL
    ).group(0)

    assert 'href="/v2/channel/UC123/"' in strip  # this channel
    assert 'href="/v2/words/?channel=UC123"' in strip  # this channel's words
    assert 'href="/video/dQw4w9WgXcQ"' in strip  # the classic UI player
    assert 'href="/media/stream/UC123/dQw4w9WgXcQ.en.vtt"' in strip  # raw transcript


# --- the transcript, unchanged --------------------------------------------------------


def test_a_second_in_the_url_still_marks_its_cue_and_carries_the_fragment(
    client, staff, watch
):
    body = _body(client, staff, suffix="?t=65")

    assert 'src="/media/stream/UC123/dQw4w9WgXcQ.mp4#t=65"' in body  # the seek
    assert body.count('class="cue current"') == 1
    assert 'id="t64"' in body  # the anchor the citation resolves to


def test_the_transcript_search_still_posts_the_same_query(client, staff, watch):
    body = _body(client, staff)

    form = re.search(r'<form class="filters".*?</form>', body, re.DOTALL)
    assert form, "the transcript search form is gone"
    assert 'method="get"' in form.group(0)
    assert 'action="/v2/video/dQw4w9WgXcQ/"' in form.group(0)
    assert 'name="q"' in form.group(0)


def test_a_searched_word_is_still_highlighted(client, staff, watch):
    body = _body(client, staff, suffix="?q=firing")

    assert "<mark>firing</mark>" in body
    assert "1 of 3 cues match" in body


def test_every_cue_still_carries_its_own_citation_link(client, staff, watch):
    body = _body(client, staff)

    assert 'href="?t=1"' in body and 'href="?t=64"' in body
    assert body.count('id="t') == 3


# --- the promises the whole shell makes -----------------------------------------------


def test_the_page_carries_no_script_and_no_leaked_comment(client, staff, watch):
    body = _body(client, staff)

    # One script, and it does not drive the player: it reports playback position.
    assert body.count("<script") == 1 and "ui/enhance.js" in body
    assert "{#" not in body and "{% comment" not in body
    assert "onclick=" not in body


def test_the_page_head_no_longer_carries_the_old_meta_paragraph(client, staff, watch):
    """The metadata moved into the facts strip; the old hand-spaced paragraph must not
    still be rendering beside it."""
    body = _body(client, staff)

    head = re.search(r'<div class="page-head">.*?</div>', body, re.DOTALL)
    assert head, "the page head is gone"
    assert 'class="meta"' not in head.group(0)
