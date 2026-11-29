"""The channel avatar (docs/UI-FIXES.md #4): an image, or the channel's initial.

The avatar is decoration on top of a page whose facts stand without it, so the tests pin
the three shapes it has -- a URL (rendered no-referrer and lazy, exactly like the video
thumbnails of #5), no URL (the initial, never a broken-image glyph or an empty box), and
an index that does not answer (still the page, without the image). They also pin the
rule that keeps the page honest about Google: the avatar is on the channel's own page
and nowhere else -- a list row would ask Google for the reader's IP once per row.
"""

import pytest
from django.urls import reverse
from ui.src import catalog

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


@pytest.fixture
def channel(monkeypatch):
    """A channel of one video and one channel document, answerable per test."""
    monkeypatch.setattr(
        catalog,
        "channel_facts",
        lambda channel_id: {
            "in_archive": 1,
            "with_transcript": 1,
            "without_transcript": 0,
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
        return {
            "rows": [
                {
                    "youtube_id": "aaa",
                    "title": "One video",
                    "vid_type": "videos",
                    "duration_str": "1m 40s",
                    "date_downloaded": 1715376165,
                    "has_transcript": True,
                    "channel_name": "Turnwright Machine Works",
                    "vid_thumb_url": None,
                }
            ],
            "total": 1,
            "page": 1,
            "size": size,
            "pages": 1,
        }

    monkeypatch.setattr(catalog, "channel", fake_channel)
    return monkeypatch


def channel_doc(thumb_url):
    return {
        "channel_id": "UC123",
        "channel_name": "Turnwright Machine Works",
        "thumb_url": thumb_url,
    }


def address() -> str:
    return reverse("ui:channel", kwargs={"channel_id": "UC123"})


def test_a_channel_with_a_thumbnail_url_renders_it(client, staff, channel):
    monkeypatch = channel
    monkeypatch.setattr(
        catalog,
        "channel_doc",
        lambda channel_id: channel_doc("https://yt3.example/a.jpg"),
    )
    client.force_login(staff)

    body = client.get(address()).content.decode()

    assert '<img class="avatar" src="https://yt3.example/a.jpg"' in body
    assert 'referrerpolicy="no-referrer"' in body
    assert 'loading="lazy"' in body


def test_a_channel_without_a_url_renders_the_initial(client, staff, channel):
    channel.setattr(catalog, "channel_doc", lambda channel_id: channel_doc(None))
    client.force_login(staff)

    body = client.get(address()).content.decode()

    assert "<img" not in body  # never a broken-image glyph
    assert '<span class="avatar avatar-letter"' in body
    assert ">T</span>" in body  # Turnwright Machine Works -> T


def test_an_avatar_read_that_fails_leaves_the_page_up(client, staff, channel):
    """The facts come from ta_video; an avatar read that cannot be answered costs the
    page its image, not its counts or its rows."""

    def refuses(channel_id):
        raise catalog.Unavailable("the channel index did not answer (status 503)")

    channel.setattr(catalog, "channel_doc", refuses)
    client.force_login(staff)

    body = client.get(address()).content.decode()

    assert 'class="avatar avatar-letter"' in body
    assert "Turnwright Machine Works" in body  # the page is still the page


def test_the_avatar_does_not_appear_in_list_rows(client, staff, channel):
    """One avatar, on the channel's own page. A grid row or a table row would ask
    Google for the reader's IP once per row, which is the cost #5 refuses."""
    channel.setattr(
        catalog,
        "channel_doc",
        lambda channel_id: channel_doc("https://yt3.example/a.jpg"),
    )
    client.force_login(staff)

    body = client.get(address()).content.decode()

    # The only images on the page are the avatar; the toggle's copy may name i.ytimg.com
    # (it explains the grid's cost), but no <img> carries it and no row does.
    assert body.count("<img") == 1
    assert 'class="avatar"' in body
