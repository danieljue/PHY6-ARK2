"""The watch page, the channel page, and the nomination (stories A1-A5, B1).

The catalog is monkeypatched rather than faked at the Elasticsearch layer: these tests are
about what the page says and which module it asks, and a test that stands up a fake cluster
to check a sentence is a test nobody will keep honest.

What matters here is the difference between states. "No transcript" is four different facts
-- never asked, queued, claimed, finished with no speech -- and a page that renders all four
as the same sentence is the defect this file exists to prevent.
"""

import pytest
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
    user = django_user_model.objects.create_user(name="op", password="x")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def plain(django_user_model):
    return django_user_model.objects.create_user(name="guest", password="x")


@pytest.fixture
def archive(monkeypatch):
    """A video with words, a channel of three, and a nomination that records itself."""
    calls = {"nominated": [], "channel": []}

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
    monkeypatch.setattr(
        catalog,
        "nominate",
        lambda doc, requested_by="ui": calls["nominated"].append(
            (doc["youtube_id"], requested_by)
        )
        or {"video_id": doc["youtube_id"], "status": "requested", "created": True},
    )
    monkeypatch.setattr(
        catalog,
        "channel_facts",
        lambda channel_id: {
            "in_archive": 10,
            "with_transcript": 7,
            "without_transcript": 3,
            "newest": 1715376165,
        },
    )

    def fake_channel(
        channel_id,
        page=1,
        size=50,
        needs_transcript=False,
        sort="added",
        direction="desc",
    ):
        calls["channel"].append((channel_id, page, size, needs_transcript))
        rows = [
            {
                "youtube_id": "aaa",
                "title": "A video with words",
                "vid_type": "videos",
                "duration": 100,
                "duration_str": "1m 40s",
                "date_downloaded": 1715376165,
                "published": None,
                "has_transcript": True,
                "channel_name": "Sloppy Mechanics",
            },
            {
                "youtube_id": "bbb",
                "title": "A video without words",
                "vid_type": "videos",
                "duration": None,
                "duration_str": None,
                "date_downloaded": 1715376000,
                "published": None,
                "has_transcript": False,
                "channel_name": "Sloppy Mechanics",
            },
        ]
        return {"rows": rows, "total": 10, "page": page, "size": size, "pages": 3}

    monkeypatch.setattr(catalog, "channel", fake_channel)
    return calls


# --- the watch page ------------------------------------------------------------------


def test_the_transcript_is_rendered_with_its_seconds(client, staff, archive):
    client.force_login(staff)

    response = client.get(reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}))
    body = response.content.decode()

    assert response.status_code == 200
    assert "Degreeing a cam without a wheel" in body
    assert "Sloppy Mechanics" in body
    assert "we are degreeing the cam" in body
    assert "?t=1" in body and "0:01" in body  # the citation anchor
    assert "3 cues" in body
    # Exactly one script, and it is the progress heartbeat: the page must stay a document.
    # test_enhance.py holds the invariant that no second template gains one.
    assert body.count("<script") == 1
    assert "ui/enhance.js" in body
    assert 'data-progress-url="' in body
    assert 'data-csrf="' in body
    assert "2024-05-10" in body  # epochdate: date_downloaded is an epoch int


def test_searching_the_transcript_filters_it_server_side(client, staff, archive):
    client.force_login(staff)

    url = reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}) + "?q=firing"

    body = client.get(url).content.decode()

    # The matched word is wrapped in <mark>, so the sentence is checked around it.
    assert "order is wrong" in body
    assert "1 of 3 cues match" in body
    assert "we are degreeing the cam" not in body
    assert "<mark>firing</mark>" in body


def test_a_second_in_the_url_marks_the_cue_that_is_playing(client, staff, archive):
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}) + "?t=65"
    ).content.decode()

    assert 'class="cue current"' in body
    # the cue at 64 s is the one marked, and it is the only one
    assert body.count('class="cue current"') == 1


def test_a_second_that_is_not_a_number_is_refused_out_loud(client, staff, archive):
    client.force_login(staff)

    response = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}) + "?t=lunch"
    )

    assert response.status_code == 400
    assert "lunch" in response.content.decode()


def test_an_id_that_is_not_an_id_is_a_400_not_a_404(client, staff, monkeypatch):
    def refuse(video_id):
        raise catalog.Refused(f"that is not a video identifier: {video_id!r}")

    monkeypatch.setattr(catalog, "video", refuse)
    client.force_login(staff)

    response = client.get(reverse("ui:video", kwargs={"video_id": "has space"}))

    assert response.status_code == 400


def test_a_video_the_archive_does_not_have_is_a_404_that_says_so(
    client, staff, monkeypatch
):
    def missing(video_id):
        raise catalog.NotFound(f"the archive does not have a video with id {video_id}")

    monkeypatch.setattr(catalog, "video", missing)
    client.force_login(staff)

    response = client.get(reverse("ui:video", kwargs={"video_id": "nope"}))

    assert response.status_code == 404
    assert "does not have a video" in response.content.decode()


# --- the player (A1: watch and read at once) ------------------------------------------


def test_the_page_carries_a_player_pointed_at_the_ranged_endpoint(
    client, staff, archive
):
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert '<video class="player" controls preload="metadata"' in body
    assert 'src="/media/stream/UC123/dQw4w9WgXcQ.mp4"' in body
    assert 'poster="/media/thumb/video/dQw4w9WgXcQ.jpg"' in body
    # The player is the browser's, not ours. The single script on the page exists only to
    # report playback position back; it does not create or drive the player.
    assert body.count("<script") == 1
    assert "ui/enhance.js" in body


def test_a_cited_second_opens_the_player_there(client, staff, archive):
    """No JavaScript seeks this: the media fragment does, on load."""
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}) + "?t=65"
    ).content.decode()

    assert 'src="/media/stream/UC123/dQw4w9WgXcQ.mp4#t=65"' in body
    assert "Playing from 1:05" in body
    assert "start from the beginning" in body


def test_the_player_is_absent_when_the_file_is_not_on_disk(
    client, staff, archive, monkeypatch
):
    """The index is a claim; the disk is the fact (story B4). A player for a missing file is
    a broken rectangle that teaches nothing."""
    monkeypatch.setattr(
        catalog, "media_present", lambda doc, media_root="/youtube": False
    )
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert "<video" not in body
    assert "is not on disk" in body
    assert "UC123/dQw4w9WgXcQ.mp4" in body  # names the file that is missing


# --- no words yet: four states, four sentences (A4, A5) ------------------------------


@pytest.mark.parametrize(
    "state,phrase",
    [
        ("none", "no transcript"),
        ("requested", "queued"),
        ("claimed", "claimed"),
        ("no-speech", "no speech"),
    ],
)
def test_each_queue_state_says_something_different(
    client, staff, archive, monkeypatch, state, phrase
):
    monkeypatch.setattr(catalog, "video", lambda video_id: dict(DOC, subtitles=[]))
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {"text": "", "path": None, "error": None},
    )
    monkeypatch.setattr(catalog, "asr_state", lambda video_id: {"state": state})
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert phrase in body.lower()


def test_a_caption_file_that_is_missing_is_not_the_same_as_no_transcript(
    client, staff, archive, monkeypatch
):
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {
            "text": "",
            "path": "/youtube/UC123/x.en.vtt",
            "error": "the caption file named in the index is not on disk (UC123/x.en.vtt)",
        },
    )
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert "not on disk" in body


# --- nomination (A4) -----------------------------------------------------------------


def test_a_nomination_records_a_request_through_the_api_module(
    client, staff, archive, monkeypatch
):
    monkeypatch.setattr(catalog, "video", lambda video_id: dict(DOC, subtitles=[]))
    client.force_login(staff)

    url = reverse("ui:video_transcribe", kwargs={"video_id": "dQw4w9WgXcQ"})

    response = client.post(url, follow=True)

    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == reverse(
        "ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}
    )
    assert archive["nominated"] == [("dQw4w9WgXcQ", "ui")]
    assert "Nominated" in response.content.decode()


def test_a_video_that_already_has_words_is_not_nominated(client, staff, archive):
    client.force_login(staff)

    response = client.post(
        reverse("ui:video_transcribe", kwargs={"video_id": "dQw4w9WgXcQ"}), follow=True
    )

    assert archive["nominated"] == []
    assert "already has a caption track" in response.content.decode()


def test_a_reader_cannot_nominate(client, plain, archive):
    client.force_login(plain)

    response = client.post(
        reverse("ui:video_transcribe", kwargs={"video_id": "dQw4w9WgXcQ"})
    )

    assert response.status_code == 403
    assert archive["nominated"] == []


def test_nomination_is_not_a_get(client, staff, archive):
    client.force_login(staff)

    response = client.get(
        reverse("ui:video_transcribe", kwargs={"video_id": "dQw4w9WgXcQ"})
    )

    assert response.status_code == 405
    assert archive["nominated"] == []


def test_an_already_claimed_request_says_so_instead_of_pretending(
    client, staff, archive, monkeypatch
):
    monkeypatch.setattr(catalog, "video", lambda video_id: dict(DOC, subtitles=[]))
    monkeypatch.setattr(
        catalog,
        "nominate",
        lambda doc, requested_by="ui": {
            "video_id": "x",
            "status": "claimed",
            "created": False,
        },
    )
    client.force_login(staff)

    body = client.post(
        reverse("ui:video_transcribe", kwargs={"video_id": "dQw4w9WgXcQ"}), follow=True
    ).content.decode()

    assert "already claimed" in body


# --- the channel page (B1) -----------------------------------------------------------


def test_a_channel_shows_what_is_here_and_what_has_no_words(client, staff, archive):
    client.force_login(staff)

    body = client.get(
        reverse("ui:channel", kwargs={"channel_id": "UC123"})
    ).content.decode()

    assert "Sloppy Mechanics" in body
    assert "10" in body and "7 with a transcript" in body and "3 without" in body
    assert "A video with words" in body
    assert "A video without words" in body


def test_the_needs_a_transcript_filter_reaches_the_query(client, staff, archive):
    client.force_login(staff)

    client.get(reverse("ui:channel", kwargs={"channel_id": "UC123"}) + "?needs=1")

    assert archive["channel"][-1] == ("UC123", 1, 50, True)


def test_a_channel_with_nothing_in_the_archive_is_a_404(client, staff, monkeypatch):
    def missing(channel_id):
        raise catalog.NotFound("the archive has no videos from channel UC999")

    monkeypatch.setattr(catalog, "channel_facts", missing)
    client.force_login(staff)

    response = client.get(reverse("ui:channel", kwargs={"channel_id": "UC999"}))

    assert response.status_code == 404
