"""The thumbnail grid (docs/UI-FIXES.md #5): opt-in, priced, server-rendered.

The grid's whole point is the trade it asks the reader to make: a thumbnail URL points
at i.ytimg.com, so rendering one tells Google the reader's IP and which video they are
looking at. These tests pin the shape of that trade -- never the default, `view=grid` in
the address so it is bookmarkable, `referrerpolicy="no-referrer"` and `loading="lazy"`
on every image, the cost stated in the page copy (not a comment), and an unknown
`view` refused by name.
"""

import pytest
from django.urls import reverse
from ui.src import find, thumbs

pytestmark = pytest.mark.django_db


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


THUMB = "https://i.ytimg.com/vi/aaa/hqdefault.jpg"


def hit(video_id, thumb):
    return {
        "_id": video_id,
        "_source": {
            "youtube_id": video_id,
            "title": f"A video called {video_id}" if video_id else "(no title)",
            "vid_type": "videos",
            "subtitles": [{"name": "en"}],
            "player": {"duration": 100, "duration_str": "1m 40s"},
            "date_downloaded": 1715376165,
            "channel": {"channel_id": "UC123", "channel_name": "Sloppy Mechanics"},
            "stats": {"view_count": 249414},
            "vid_thumb_url": thumb,
        },
    }


@pytest.fixture
def searched(monkeypatch):
    rows = find.rows(
        [hit("aaa", THUMB), hit("bbb", None)]  # one with a URL, one without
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


def text(response):
    return response.content.decode()


def test_the_table_is_the_default_and_asks_nothing(client, staff, searched):
    client.force_login(staff)

    body = text(client.get(reverse("ui:find") + "?q=cam"))

    assert "<table" in body
    assert "<img" not in body  # no thumbnail is rendered without asking for the grid


def test_the_grid_is_opt_in_and_names_its_cost(client, staff, searched):
    client.force_login(staff)

    body = text(client.get(reverse("ui:find") + "?q=cam&view=grid"))

    assert "<table" not in body
    assert "i.ytimg.com" in body  # the toggle copy states where the fallback comes from
    assert "learns your IP address" in body  # the cost, in the copy, not a comment


def test_every_grid_image_carries_no_referrer_and_lazy_loading(client, staff, searched):
    client.force_login(staff)

    body = text(client.get(reverse("ui:find") + "?q=cam&view=grid"))

    # Both rows render an image now: the archive's own poster URL, or the document's
    # own hotlink when no cached file exists (never a bare host in the img itself).
    assert body.count("<img") == 2  # one per row -- a URL is derived from the id
    assert 'referrerpolicy="no-referrer"' in body
    assert 'loading="lazy"' in body
    assert "/v2/thumb/aaa.jpg" not in body  # no cached file here: the doc's own hotlink
    assert "https://i.ytimg.com/vi/aaa/hqdefault.jpg" in body
    assert "https://i.ytimg.com/vi/bbb/mqdefault.jpg" in body


def test_a_cached_poster_is_served_from_this_server(
    client, staff, monkeypatch, tmp_path
):
    """When the cache has the file (`ui.src.thumbs`), the grid names this server, not
    Google -- and the image keeps its no-referrer and lazy attributes for the fallback.
    """
    poster_dir = tmp_path / "cache"  # VIDEO_DIR is the videos root...
    (poster_dir / "a").mkdir(
        parents=True
    )  # ...and the file lives in its first-char shard
    (poster_dir / "a" / "aaa.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(thumbs, "VIDEO_DIR", str(poster_dir))

    # Rows are shaped (and the poster stat happens) when the view runs, so the rows are
    # built here, after the cache is pointed at the tmp poster -- not in a fixture.
    rows = find.rows([hit("aaa", None), hit("bbb", None)])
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
    body = text(client.get(reverse("ui:find") + "?q=cam&view=grid"))

    assert body.count("<img") == 2
    assert '<img src="/v2/thumb/aaa.jpg"' in body
    assert "ytimg.com/vi/aaa" not in body  # the cached file wins over the hotlink


def test_the_view_is_a_link_a_reader_can_bookmark(client, staff, monkeypatch):
    """?view=grid in the address, carried by the pager: a grid page two must not fall
    back to the table."""

    def paged(params):
        return {
            "rows": find.rows([hit("aaa", THUMB)]),
            "total": 100,
            "relation": "eq",
            "page": 2,
            "size": find.PAGE_SIZE,
            "pages": 2,
            "last_page": find.MAX_PAGE,
            "next_possible": False,
            "channel_match": None,
        }

    monkeypatch.setattr(find, "search", paged)
    client.force_login(staff)

    body = text(client.get(reverse("ui:find") + "?q=cam&page=2&view=grid"))

    assert "<table" not in body  # still the grid at page two
    # The choice rides on the pager's links, so a page two can be bookmarked as a grid.
    assert "view=grid" in body


def test_an_unknown_view_is_a_400_that_names_it(client, staff, searched):
    client.force_login(staff)

    response = client.get(reverse("ui:find") + "?q=cam&view=mosaic")

    assert response.status_code == 400
    assert "mosaic" in text(response)
