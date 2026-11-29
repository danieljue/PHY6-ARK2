"""The Size fact on the watch page: measured from the disk, not copied from the index.

The index records that a file was downloaded; the disk is where its size either is or is
not knowable. Three answers must stay three (the same discipline as the transcript
states): a size, 'not on disk' (the archive is incomplete and an operator should be
told), and 'unknown' (the file is there but the measurement failed). A page that renders
the last two as the same word is the defect this file exists to prevent.
"""

import os

import pytest
from django.urls import reverse
from ui.src import catalog
from ui.views import VideoView

pytestmark = pytest.mark.django_db

DOC = {
    "youtube_id": "dQw4w9WgXcQ",
    "title": "Degreeing a cam without a wheel",
    "description": "",
    "published": "2026-11-18T00:00:00",
    "date_downloaded": 1715376165,
    "media_url": "UC123/dQw4w9WgXcQ.mp4",
    "vid_type": "videos",
    "tags": [],
    "subtitles": [],
    "duration": 1369,
    "duration_str": "22m 49s",
    "watched": False,
    "channel_id": "UC123",
    "channel_name": "Sloppy Mechanics",
    "channel_subs": 240000,
    "views": 249414,
    "likes": 6315,
}


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture(autouse=True)
def _no_words(monkeypatch):
    """One video, no transcript, no queue state: the page renders every time."""
    monkeypatch.setattr(
        catalog, "video", lambda video_id: dict(DOC, youtube_id=video_id)
    )
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {"text": "", "path": None, "error": None},
    )
    monkeypatch.setattr(catalog, "asr_state", lambda video_id: {"state": "none"})


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def _get(client, staff, monkeypatch, media_root):
    monkeypatch.setattr(VideoView, "media_root", str(media_root))
    client.force_login(staff)
    return client.get(reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}))


def test_a_known_file_renders_its_size_and_bytes(client, staff, tmp_path, monkeypatch):
    """642,000,000 bytes is 612 MiB: whole numbers below a gigabyte, 1024-based."""
    folder = tmp_path / "UC123"
    folder.mkdir()
    with open(folder / "dQw4w9WgXcQ.mp4", "wb") as handle:
        handle.truncate(642_000_000)

    response = _get(client, staff, monkeypatch, tmp_path)
    body = response.content.decode()

    assert response.status_code == 200
    assert '<dd title="642000000 bytes">612 MB</dd>' in body
    assert "<dd>unknown</dd>" not in body


def test_a_gigabyte_and_up_keeps_one_decimal(client, staff, tmp_path, monkeypatch):
    folder = tmp_path / "UC123"
    folder.mkdir()
    with open(folder / "dQw4w9WgXcQ.mp4", "wb") as handle:
        handle.truncate(1_500_000_000)

    body = _get(client, staff, monkeypatch, tmp_path).content.decode()

    assert '<dd title="1500000000 bytes">1.4 GB</dd>' in body


def test_a_media_url_with_no_file_says_not_on_disk(
    client, staff, tmp_path, monkeypatch
):
    """The index claims the file; the disk is the fact. 'Not on disk', never 'unknown'."""
    body = _get(client, staff, monkeypatch, tmp_path).content.decode()

    assert "<dd>not on disk</dd>" in body
    assert "unknown" not in body.split("<dt>Size</dt>")[1].split("</dd>")[0]


def test_no_media_url_at_all_is_also_not_on_disk(client, staff, tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "video", lambda video_id: dict(DOC, media_url=None))

    body = _get(client, staff, monkeypatch, tmp_path).content.decode()

    assert "<dd>not on disk</dd>" in body


def test_a_failed_stat_still_renders_the_page_and_says_unknown(
    client, staff, tmp_path, monkeypatch
):
    """Unmeasured is a different fact from missing: 'unknown', not 'not on disk'."""

    def refuse(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "stat", refuse)

    response = _get(client, staff, monkeypatch, tmp_path)
    body = response.content.decode()

    assert response.status_code == 200
    assert "<dd>unknown</dd>" in body
    assert "not on disk</dd>" not in body


def test_the_page_still_carries_no_script(client, staff, tmp_path, monkeypatch):
    body = _get(client, staff, monkeypatch, tmp_path).content.decode()

    # One script, and it does not drive the player: it reports playback position.
    assert body.count("<script") == 1 and "ui/enhance.js" in body


def test_the_page_still_carries_the_transcript_window_and_the_exports(
    client, staff, tmp_path, monkeypatch
):
    """A smoke assertion: the detail lives in test_video_transcript_window.py."""
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {
            "text": (
                "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nwe are degreeing the cam\n"
            ),
            "path": "/youtube/x.vtt",
            "error": None,
        },
    )

    body = _get(client, staff, monkeypatch, tmp_path).content.decode()

    assert 'class="statline"' in body
    assert "cues 1-1 of 1" in body
    assert reverse("ui:transcript_vtt", kwargs={"video_id": "dQw4w9WgXcQ"}) in body
    assert reverse("ui:transcript_srt", kwargs={"video_id": "dQw4w9WgXcQ"}) in body
    assert reverse("ui:transcript_txt", kwargs={"video_id": "dQw4w9WgXcQ"}) in body
