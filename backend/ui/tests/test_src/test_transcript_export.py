"""The transcript as a file: what a download must contain, and what it must not pretend.

The catalog is monkeypatched exactly as `test_video.py` does it: the point of every test
here is what the view says and which module it asks, not whether Elasticsearch runs. The
URLconf is this module itself -- it mounts `ui.urls_transcript_file` the way `ui/urls.py`
will, one `include()` into the `ui` namespace, so the routes the tests reverse are the
routes the integrator will ship.
"""

from __future__ import annotations

import re
from types import ModuleType

import pytest
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui.src import catalog
from ui.src import transcript as transcripts
from ui.src.transcript_export import build_srt, build_txt, build_vtt
from ui.urls_transcript_file import urlpatterns as export_urls

pytestmark = pytest.mark.django_db


def _mounted_urls():
    """The shell's URLconf with `/v2/video/<id>/transcript.*` mounted as the integrator
    will: one `include()` beside the shell's own module-level patterns, in `ui`."""
    patterns = list(ui_urls.urlpatterns) + list(export_urls)
    module = ModuleType("ui_transcript_export_test_urls")
    module.urlpatterns = [path("v2/", include((patterns, "ui"), namespace="ui"))]
    return module


DOC = {
    "youtube_id": "dQw4w9WgXcQ",
    "title": "Degreeing a cam without a wheel",
    "media_url": "UC123/dQw4w9WgXcQ.mp4",
    "subtitles": [
        {"lang": "en", "source": "asr", "media_url": "UC123/dQw4w9WgXcQ.en.vtt"}
    ],
    "duration": 1369,
}

VTT = (
    "\ufeffWEBVTT\r\n\r\n"
    "00:00:01.000 --> 00:00:04.000 align:start position:0%\r\n"
    "<c>we are <b>degreeing</b> the cam</c>\r\n\r\n"
    "00:00:05.000 --> 00:00:08.000\r\n"
    "the firing order is wrong\r\n\r\n"
    "00:01:04.000 --> 00:01:08.000\r\n"
    "right, four degrees off\r\n"
)

CUES = transcripts.parse(VTT)

STAMP = re.compile(r"\d{2}:\d{2}:\d{2}[.,]\d{3}")


@pytest.fixture(autouse=True)
def routes(settings):
    # The real mount, one include() into the ui namespace -- the line the integrator adds.
    settings.ROOT_URLCONF = _mounted_urls()


@pytest.fixture(autouse=True)
def _start_time(settings):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    settings.TA_START = "0"


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def archive(monkeypatch):
    monkeypatch.setattr(
        catalog, "video", lambda video_id: dict(DOC, youtube_id=video_id)
    )
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {
            "text": VTT,
            "path": "/youtube/UC123/dQw4w9WgXcQ.en.vtt",
            "error": None,
        },
    )


def url(video_id="dQw4w9WgXcQ", fmt="vtt"):
    return reverse(f"ui:transcript_{fmt}", kwargs={"video_id": video_id})


def _get(client, staff, archive, fmt="vtt", video_id="dQw4w9WgXcQ"):
    client.force_login(staff)
    return client.get(url(video_id, fmt))


# --- the documents themselves ---------------------------------------------------------


def test_the_vtt_round_trips_through_the_app_parser(archive):
    """Same cues, same starts, after the export is read back the way the page reads it."""
    body = build_vtt(CUES)
    reread = transcripts.parse(body)

    assert body.startswith("WEBVTT\n")
    assert len(reread) == len(CUES) == 3
    assert [cue.start for cue in reread] == [cue.start for cue in CUES]
    assert [cue.text for cue in reread] == [cue.text for cue in CUES]


def test_vtt_timestamps_are_hh_mm_ss_mmm(archive):
    body = build_vtt(CUES)
    for line in body.splitlines():
        if "-->" in line:
            start, end = line.split(" --> ")
            assert STAMP.fullmatch(start) and STAMP.fullmatch(end)
        else:
            assert "-->" not in line  # no cue settings, nothing else on the line


def test_srt_is_numbered_with_comma_decimals(archive):
    body = build_srt(CUES)
    blocks = body.strip().split("\n\n")

    assert len(blocks) == 3
    assert blocks[0].splitlines()[0] == "1"
    assert blocks[2].splitlines()[0] == "3"
    assert blocks[0].splitlines()[1] == "00:00:01,000 --> 00:00:04,000"
    assert "00:00:01,000" in body and "00:00:01.000" not in body


def test_txt_has_no_arrows_and_one_line_per_cue(archive):
    body = build_txt(CUES)
    lines = body.splitlines()

    assert "-->" not in body
    assert len(lines) == len(CUES) == 3
    assert lines[0] == "we are degreeing the cam"


def test_line_endings_are_newline_only(archive):
    for body in (build_vtt(CUES), build_srt(CUES), build_txt(CUES)):
        assert "\r" not in body
        assert body.endswith("\n")


# --- markup, repeated lines and the cue the parser refuses ----------------------------


def test_markup_is_stripped_in_every_format(archive):
    """Decision: the page shows cleaned text, so the export carries cleaned text too --
    including VTT. Re-attaching YouTube markup to re-merged cues would be markup that
    positions words the source no longer lines up with."""
    for body in (build_vtt(CUES), build_srt(CUES), build_txt(CUES)):
        assert "<c>" not in body and "<b>" not in body
        assert "degreeing the cam" in body


def test_identical_neighbours_are_merged_once_not_repeated(archive):
    repeating = (
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.000\nstill talking\n\n"
        "00:00:03.000 --> 00:00:06.000\nstill talking\n"
    )
    cues = transcripts.parse(repeating)

    assert len(cues) == 1
    body = build_vtt(cues)
    assert body.count("still talking") == 1
    assert "00:00:01.000 --> 00:00:06.000" in body


def test_a_cue_with_a_bad_timestamp_is_dropped_not_zeroed(archive):
    bad = (
        "WEBVTT\n\n"
        "yesterday --> tomorrow\nthis one never happened\n\n"
        "00:00:05.000 --> 00:00:08.000\nthe firing order is wrong\n"
    )
    cues = transcripts.parse(bad)

    assert len(cues) == 1
    body = build_vtt(cues)
    assert "this one never happened" not in body
    assert "00:00:00.000" not in body


# --- the served responses -------------------------------------------------------------


def test_content_type_and_disposition_per_format(client, staff, archive):
    expected = {
        "vtt": "text/vtt",
        "srt": "application/x-subrip",
        "txt": "text/plain; charset=utf-8",
    }
    for fmt, content_type in expected.items():
        response = _get(client, staff, archive, fmt=fmt)

        assert response.status_code == 200
        assert response["Content-Type"] == content_type
        assert response["Content-Disposition"] == (
            f'attachment; filename="dQw4w9WgXcQ.{fmt}"'
        )
        assert response["X-Content-Type-Options"] == "nosniff"


def test_the_vtt_served_is_the_page_transcript(client, staff, archive):
    response = _get(client, staff, archive)

    body = response.content.decode()
    assert body.startswith("WEBVTT\n")
    assert "00:00:01.000 --> 00:00:04.000" in body
    assert "degreeing the cam" in body
    # what the file claims to weigh is what it weighs
    assert int(response["Content-Length"]) == len(body.encode())


def test_a_video_with_no_transcript_is_a_404_naming_the_state(
    client, staff, monkeypatch
):
    monkeypatch.setattr(catalog, "video", lambda video_id: dict(DOC, subtitles=[]))
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {"text": "", "path": None, "error": None},
    )
    client.force_login(staff)

    for fmt in ("vtt", "srt", "txt"):
        response = client.get(url(fmt=fmt))
        assert response.status_code == 404
        assert "no transcript has been generated for this video yet" in (
            response.content.decode()
        )


def test_a_track_that_parses_to_nothing_is_the_same_404(
    client, staff, archive, monkeypatch
):
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {
            "text": "",
            "path": "/youtube/x.vtt",
            "error": None,
        },
    )
    client.force_login(staff)

    response = client.get(url())
    assert response.status_code == 404
    assert (
        "no transcript has been generated for this video yet"
        in response.content.decode()
    )


def test_an_unknown_video_is_a_404(client, staff, monkeypatch):
    def refuse(video_id):
        raise catalog.NotFound(f"the archive does not have a video with id {video_id}")

    monkeypatch.setattr(catalog, "video", refuse)
    client.force_login(staff)

    response = client.get(url(video_id="d0e5notexist"))
    assert response.status_code == 404
    assert "the archive does not have" in response.content.decode()


def test_a_caption_file_missing_from_disk_is_a_503(client, staff, archive, monkeypatch):
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {
            "text": "",
            "path": "/youtube/UC123/dQw4w9WgXcQ.en.vtt",
            "error": "the caption file named in the index is not on disk (UC123/x.vtt)",
        },
    )
    client.force_login(staff)

    response = client.get(url())
    assert response.status_code == 503
    assert "not on disk" in response.content.decode()


def test_a_failed_index_read_is_a_503(client, staff, monkeypatch):
    def refused(video_id):
        raise catalog.Unavailable("the index did not answer for a video with id x")

    monkeypatch.setattr(catalog, "video", refused)
    client.force_login(staff)

    response = client.get(url())
    assert response.status_code == 503
    assert "the index did not answer" in response.content.decode()


def test_an_anonymous_visitor_is_redirected_to_login(client, archive):
    response = client.get(url())
    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/")
