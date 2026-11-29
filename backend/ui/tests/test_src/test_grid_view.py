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
from ui.src import find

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
            "title": f"A video called {video_id}",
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
    assert "i.ytimg.com" not in body.replace(
        "Thumbnails are fetched from i.ytimg.com", ""
    )  # the toggle copy names the host; no image src does
    assert "<img" not in body  # no thumbnail is rendered without asking for the grid


def test_the_grid_is_opt_in_and_names_its_cost(client, staff, searched):
    client.force_login(staff)

    body = text(client.get(reverse("ui:find") + "?q=cam&view=grid"))

    assert "<table" not in body
    assert "i.ytimg.com" in body  # the toggle copy states where thumbnails come from
    assert "tells Google your IP" in body  # the cost, in the copy, not a comment


def test_every_grid_image_carries_no_referrer_and_lazy_loading(client, staff, searched):
    client.force_login(staff)

    body = text(client.get(reverse("ui:find") + "?q=cam&view=grid"))

    assert body.count("<img") == 1  # one thumbnail URL among two rows
    assert 'referrerpolicy="no-referrer"' in body
    assert 'loading="lazy"' in body
    # The row with no URL gets its initial (from its title), never a broken image and
    # never an empty box.
    assert 'class="grid-thumb grid-thumb-none"' in body
    assert ">A</a>" in body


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
