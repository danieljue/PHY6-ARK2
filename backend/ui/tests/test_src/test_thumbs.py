"""The archive's own poster cache, served at /v2/thumb/.

The proof this route earns its place: a served poster is byte-identical to the file the
downloader cached, an absent file is a 404 that names what is missing (a partial archive
is its normal state, not an error), and no caller-chosen string ever reaches a path join
-- the id guards in `ui.src.thumbs` answer before one does. The channel artwork route
proves the kind is an allow-list, not part of the filename's trust.
"""

import pytest
from django.urls import reverse
from ui.src import thumbs

pytestmark = pytest.mark.django_db

VIDEO_ID = "dQw4w9WgXcQ"
CHANNEL_ID = "UC" + "a" * 22
POSTER_BYTES = b"poster-bytes-0123456789"
ARTWORK_BYTES = b"artwork-bytes-fedcba9876"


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
def cache_dir(tmp_path, monkeypatch):
    """A private cache with one video poster and one channel artwork written into it."""
    monkeypatch.setenv("TA_CACHE_DIR", str(tmp_path))
    videos = tmp_path / "videos" / VIDEO_ID[0]
    videos.mkdir(parents=True)
    (videos / f"{VIDEO_ID}.jpg").write_bytes(POSTER_BYTES)
    channels = tmp_path / "channels"
    channels.mkdir()
    (channels / f"{CHANNEL_ID}_thumb.jpg").write_bytes(ARTWORK_BYTES)

    monkeypatch.setattr(thumbs, "VIDEO_DIR", str(tmp_path / "videos"))
    monkeypatch.setattr(thumbs, "CHANNEL_DIR", str(channels))
    return tmp_path


def test_a_served_poster_is_the_cached_file_byte_for_byte(client, staff, cache_dir):
    client.force_login(staff)

    response = client.get(reverse("ui:thumb", args=[VIDEO_ID]))

    assert response.status_code == 200
    assert response["Content-Type"] == "image/jpeg"
    assert response["Cache-Control"] == "private, max-age=604800, immutable"
    assert b"".join(response.streaming_content) == POSTER_BYTES


def test_an_absent_poster_is_a_404_that_names_what(client, staff, cache_dir):
    client.force_login(staff)

    response = client.get(reverse("ui:thumb", args=["aaaaaaaaaaa"]))

    assert response.status_code == 404
    assert b"no poster for aaaaaaaaaaa" in response.content


@pytest.mark.parametrize(
    "video_id",
    ["../../etc/passwd", "..%2F..%2Fetc%2Fpasswd", "a" * 40, "with/slash", ""],
)
def test_an_id_that_fails_its_alphabet_never_joins_a_path(
    client, staff, cache_dir, video_id
):
    """404 or 400, never a file: the guard answers before anything is joined."""
    client.force_login(staff)

    assert thumbs.video_path(video_id) is None

    if video_id:
        response = client.get(f"/v2/thumb/{video_id}.jpg")
        assert response.status_code in (400, 404)


def test_a_wrong_artwork_kind_is_a_404(client, staff, cache_dir):
    client.force_login(staff)

    # A direct path, not reverse(): the route itself refuses the unknown kind, so the
    # 404 has to be asked for by the address a reader would actually type.
    response = client.get(f"/v2/thumb/channel/{CHANNEL_ID}_portrait.jpg")

    assert response.status_code == 404
    assert b"portrait artwork" in response.content


def test_channel_artwork_is_served_and_its_kind_allow_list_enforced(
    client, staff, cache_dir
):
    client.force_login(staff)

    thumb = client.get(reverse("ui:channel_thumb", args=[CHANNEL_ID, "thumb"]))
    banner = client.get(reverse("ui:channel_thumb", args=[CHANNEL_ID, "banner"]))

    assert thumb.status_code == 200
    assert b"".join(thumb.streaming_content) == ARTWORK_BYTES
    assert banner.status_code == 404  # no banner file was written into the cache


def test_an_anonymous_request_is_sent_to_sign_in(client):
    response = client.get(reverse("ui:thumb", args=[VIDEO_ID]))

    assert response.status_code == 302
    assert response["Location"].startswith("/v2/auth/")


def test_the_tag_answers_the_local_url_the_hotlink_and_nothing(
    cache_dir,
):
    from django.template.loader import engines

    django_engine = engines["django"]
    template = django_engine.from_string("{% load ui %}[{% thumb_src row %}]")

    present = template.render({"row": {"youtube_id": VIDEO_ID}})
    absent = template.render({"row": {"youtube_id": "aaaaaaaaaaa"}})
    no_id = template.render({"row": {}})
    bare_id = template.render({"row": VIDEO_ID})

    assert present == f"[/v2/thumb/{VIDEO_ID}.jpg]"
    assert "i.ytimg.com/vi/aaaaaaaaaaa" in absent
    assert no_id == "[]"
    assert bare_id == f"[/v2/thumb/{VIDEO_ID}.jpg]"


def test_a_rendered_find_grid_names_this_server_for_a_cached_file(
    client, staff, monkeypatch, cache_dir
):
    """The template seam, end to end: /v2/find/ in grid state renders the local URL
    when the cache has the file and the hotlink when it does not."""
    from ui.src import find

    def hit(video_id, thumb):
        return {
            "_id": video_id,
            "_source": {
                "youtube_id": video_id,
                "title": f"A video called {video_id}",
                "vid_type": "videos",
                "subtitles": [{"name": "en"}],
                "player": {"duration": 100, "duration_str": "1m 40s"},
                "date_downloaded": 1715376165,
                "channel": {"channel_id": CHANNEL_ID, "channel_name": "A channel"},
                "stats": {"view_count": 1},
                "vid_thumb_url": thumb,
            },
        }

    rows = find.rows(
        [hit(VIDEO_ID, "https://i.ytimg.com/vi/x/hqdefault.jpg"), hit("bbb", None)]
    )
    monkeypatch.setattr(
        find,
        "search",
        lambda params: {
            "rows": rows,
            "total": 2,
            "relation": "eq",
            "page": 1,
            "size": find.PAGE_SIZE,
            "pages": 1,
            "last_page": find.MAX_PAGE,
            "next_possible": False,
            "channel_match": None,
        },
    )
    client.force_login(staff)

    body = client.get(reverse("ui:find") + "?q=cam&view=grid").content.decode()

    assert f'<img src="/v2/thumb/{VIDEO_ID}.jpg"' in body
    assert "ytimg.com/vi/" + VIDEO_ID not in body
    assert "https://i.ytimg.com/vi/bbb/mqdefault.jpg" in body
