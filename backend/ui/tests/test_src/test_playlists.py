"""The playlists screens (work package PLAYLISTS), against a stubbed index.

The stub is at the module boundary -- `ui.src.playlists.index` and `ui.src.playlists.one`
-- not at Elasticsearch: what matters is what the page says and which module it asked,
and a test that stands up a fake cluster to check a sentence is a test nobody will keep
honest. The data shapes are copied from the API's own writer
(`playlist.src.index.YoutubePlaylist`), because the point of the tests is that the page
reads the fields the archive actually stores.
"""

import pytest
from django.urls import reverse
from ui.src import playlists

pytestmark = pytest.mark.django_db

PLAYLIST_ID = "PL1234567890abcdef"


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
def archive(monkeypatch):
    """Two playlists on the index, and one playlist of three videos in stored order."""
    index_calls = []

    def fake_index(page=1):
        index_calls.append(page)
        return {
            "rows": [
                {
                    "playlist_id": "PLb",
                    "name": "Brakes",
                    "channel_id": "UC1",
                    "channel_name": "Sloppy Mechanics",
                    "count": 12,
                    "downloaded": 9,
                    "last_refresh": 1715376165,
                },
                {
                    "playlist_id": "PLa",
                    "name": "Engine building",
                    "channel_id": None,
                    "channel_name": None,
                    "count": 3,
                    "downloaded": 3,
                    "last_refresh": 1715376165,
                },
            ],
            "total": 2,
            "page": page,
            "size": 50,
            "pages": 1,
        }

    monkeypatch.setattr(playlists, "index", fake_index)

    def entry(i):
        titles = ("First video", "Second video", "Third video")
        return {
            "youtube_id": f"vid{i + 1}",
            "title": titles[i],
            "uploader": "Sloppy",
            "idx": i,
            "downloaded": i != 1,
        }

    entries = [entry(i) for i in range(3)]

    def fake_one(playlist_id, page=1):
        if playlist_id != PLAYLIST_ID:
            raise playlists.NotFound(
                f"the archive does not have a playlist with id {playlist_id}"
            )
        start = (page - 1) * playlists.PAGE_SIZE
        window = entries[start : start + playlists.PAGE_SIZE]
        return {
            "playlist_id": PLAYLIST_ID,
            "name": "Engine building",
            "description": None,
            "channel_id": "UC1",
            "channel_name": "Sloppy Mechanics",
            "last_refresh": 1715376165,
            "rows": [
                {
                    "position": start + i + 1,
                    "youtube_id": e["youtube_id"],
                    "title": e["title"],
                    "uploader": e["uploader"],
                    "downloaded": e["downloaded"],
                }
                for i, e in enumerate(window)
            ],
            "total": len(entries),
            "page": page,
            "size": 50,
            "pages": 1,
        }

    monkeypatch.setattr(playlists, "one", fake_one)
    return {"index_calls": index_calls}


# --- the playlists index --------------------------------------------------------------


def test_the_index_lists_every_playlist_with_its_counts(client, staff, archive):
    client.force_login(staff)

    response = client.get(reverse("ui:playlists"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "Brakes" in body and "Engine building" in body
    assert "Sloppy Mechanics" in body
    assert "12" in body and "9" in body  # stored vs downloaded
    assert "2024-05-10" in body  # epochdate on playlist_last_refresh


def test_the_index_rows_link_to_their_playlist(client, staff, archive):
    client.force_login(staff)

    body = client.get(reverse("ui:playlists")).content.decode()

    assert reverse("ui:playlist", kwargs={"playlist_id": "PLb"}) in body


def test_an_empty_index_is_a_sentence_not_a_table(client, staff, monkeypatch):
    monkeypatch.setattr(
        playlists,
        "index",
        lambda page=1: {"rows": [], "total": 0, "page": 1, "size": 50, "pages": 1},
    )
    client.force_login(staff)

    body = client.get(reverse("ui:playlists")).content.decode()

    assert "no playlists" in body.lower()
    assert "<table" not in body


def test_a_broken_index_is_a_503_not_an_empty_list(client, staff, monkeypatch):
    def broken(page=1):
        raise playlists.Unavailable("the index did not answer for the playlists")

    monkeypatch.setattr(playlists, "index", broken)
    client.force_login(staff)

    response = client.get(reverse("ui:playlists"))

    assert response.status_code == 503
    assert "did not answer" in response.content.decode()


def test_a_page_that_is_not_a_number_is_refused_out_loud(client, staff, archive):
    client.force_login(staff)

    response = client.get(reverse("ui:playlists") + "?page=lunch")

    assert response.status_code == 400
    assert "lunch" in response.content.decode()


def test_the_page_reaches_the_query(client, staff, archive):
    client.force_login(staff)

    client.get(reverse("ui:playlists") + "?page=2")

    assert archive["index_calls"] == [2]


def test_paging_links_carry_the_page(client, staff, monkeypatch):
    def paged(page=1):
        return {
            "rows": [
                {
                    "playlist_id": "PLb",
                    "name": "Brakes",
                    "channel_id": None,
                    "channel_name": None,
                    "count": 1,
                    "downloaded": 1,
                    "last_refresh": 1715376165,
                }
            ],
            "total": 120,
            "page": page,
            "size": 50,
            "pages": 3,
        }

    monkeypatch.setattr(playlists, "index", paged)
    client.force_login(staff)

    body = client.get(reverse("ui:playlists") + "?page=2").content.decode()

    assert "?page=1" in body and "?page=3" in body
    assert "page 2 of 3" in body


# --- one playlist ---------------------------------------------------------------------


def test_a_playlist_lists_its_videos_in_playlist_order(client, staff, archive):
    client.force_login(staff)

    body = client.get(
        reverse("ui:playlist", kwargs={"playlist_id": PLAYLIST_ID})
    ).content.decode()

    assert response_order(body) == ["First video", "Second video", "Third video"]
    assert "3</strong> videos" in body


def response_order(body: str) -> list[str]:
    """Titles in the order the body printed them."""
    titles = ("First video", "Second video", "Third video")
    return sorted(titles, key=body.find)


def test_each_downloaded_row_links_to_the_video_page(client, staff, archive):
    client.force_login(staff)

    body = client.get(
        reverse("ui:playlist", kwargs={"playlist_id": PLAYLIST_ID})
    ).content.decode()

    assert reverse("ui:video", kwargs={"video_id": "vid1"}) in body
    assert reverse("ui:video", kwargs={"video_id": "vid3"}) in body
    # An entry that is not downloaded has no video page, and says so instead of linking.
    assert reverse("ui:video", kwargs={"video_id": "vid2"}) not in body
    assert "not downloaded" in body


def test_a_row_offers_the_cited_second_form(client, staff, archive):
    client.force_login(staff)

    body = client.get(
        reverse("ui:playlist", kwargs={"playlist_id": PLAYLIST_ID})
    ).content.decode()

    # The form targets the video page with ?t=<n>: the address IS the citation.
    target = reverse("ui:video", kwargs={"video_id": "vid1"})
    assert f'<form class="jump" method="get" action="{target}"' in body
    assert 'name="t"' in body


def test_an_unknown_playlist_id_is_a_refusal_sentence_not_a_traceback(
    client, staff, archive
):
    client.force_login(staff)

    response = client.get(reverse("ui:playlist", kwargs={"playlist_id": "PLnope"}))

    assert response.status_code == 404
    assert "does not have a playlist with id PLnope" in response.content.decode()


def test_an_id_that_is_not_an_id_is_a_400(client, staff, monkeypatch):
    def refuse(playlist_id, page=1):
        raise playlists.Refused(f"that is not a playlist identifier: {playlist_id!r}")

    monkeypatch.setattr(playlists, "one", refuse)
    client.force_login(staff)

    response = client.get(reverse("ui:playlist", kwargs={"playlist_id": "has space"}))

    assert response.status_code == 400


def test_a_playlist_page_carries_its_paging(client, staff, archive):
    client.force_login(staff)

    body = client.get(
        reverse("ui:playlist", kwargs={"playlist_id": PLAYLIST_ID}) + "?page=1"
    ).content.decode()

    # One page here: no next link, and the window shows the stored positions.
    assert 'href="?page=2"' not in body


def test_a_broken_index_is_a_503_for_one_playlist_too(client, staff, monkeypatch):
    def broken(playlist_id, page=1):
        raise playlists.Unavailable("the index did not answer for this playlist")

    monkeypatch.setattr(playlists, "one", broken)
    client.force_login(staff)

    response = client.get(reverse("ui:playlist", kwargs={"playlist_id": PLAYLIST_ID}))

    assert response.status_code == 503


# --- the shell's rules ----------------------------------------------------------------


def test_the_pages_answer_get_and_nothing_else(client, staff, archive):
    client.force_login(staff)

    assert client.post(reverse("ui:playlists")).status_code == 405
    assert (
        client.post(
            reverse("ui:playlist", kwargs={"playlist_id": PLAYLIST_ID})
        ).status_code
        == 405
    )


def test_anonymous_readers_are_sent_to_sign_in(client, archive):
    response = client.get(reverse("ui:playlists"))

    assert response.status_code == 302
    assert "login" in response.url or response.url.startswith("/v2/auth/")
