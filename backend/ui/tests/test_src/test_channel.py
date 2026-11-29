"""The channel page as a place to act, not only a place to look (stories A4 + B1).

The catalog is monkeypatched the way `test_video.py` does it -- these tests are about what
the page offers and where the offer posts, not about Elasticsearch. What matters here is
that the action is the shell's ONE nomination route: a second writer of the ASR queue is
how two clients end up disagreeing about what "queued" means.

The channel-level action is deliberately absent, and a test holds it absent: the existing
`ui:video_transcribe` route answers one video per POST with a redirect, so a single button
cannot drive it N times honestly. That would need script (forbidden) or a second
nomination path that loops server-side without the route's per-video refusals -- partial
failure across N videos could then never be reported truthfully through one redirect.
"""

import pytest
from django.urls import reverse
from ui.src import catalog

pytestmark = pytest.mark.django_db

WORDS_URL = reverse("ui:video_transcribe", kwargs={"video_id": "bbb"})


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis answered
    at import time; without it every response is a 500 and the test measures the harness.
    """
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def plain(django_user_model):
    return django_user_model.objects.create_user(name="guest", password="x")


def _row(video_id, title, has_transcript):
    return {
        "youtube_id": video_id,
        "title": title,
        "vid_type": "videos",
        "duration": 100,
        "duration_str": "1m 40s",
        "date_downloaded": 1715376165,
        "published": None,
        "has_transcript": has_transcript,
        "channel_name": "Sloppy Mechanics",
    }


ROWS = [
    _row("aaa", "A video with words", True),
    _row("bbb", "A video without words", False),
    _row("ccc", "Another video without words", False),
]


@pytest.fixture
def archive(monkeypatch):
    """A channel of three, two of them without words."""
    monkeypatch.setattr(
        catalog,
        "channel_facts",
        lambda channel_id: {
            "in_archive": 10,
            "with_transcript": 8,
            "without_transcript": 2,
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
        return {"rows": list(ROWS), "total": 10, "page": page, "size": size, "pages": 3}

    monkeypatch.setattr(catalog, "channel", fake_channel)


def main_of(body: str) -> str:
    """The page's own markup, without the nav the base template puts around it."""
    start = body.find("<main")
    end = body.find("</main>")
    return body[start:end] if start != -1 and end != -1 else body


def _channel_body(client, user, archive, address=""):
    client.force_login(user)
    return client.get(
        reverse("ui:channel", kwargs={"channel_id": "UC123"}) + address
    ).content.decode()


def test_one_form_per_video_that_lacks_a_transcript(client, staff, archive):
    body = _channel_body(client, staff, archive)

    assert body.count(f'action="{WORDS_URL}"') == 1
    for video_id in ("bbb", "ccc"):
        assert reverse("ui:video_transcribe", kwargs={"video_id": video_id}) in body


def test_a_video_that_has_words_gets_no_form(client, staff, archive):
    body = _channel_body(client, staff, archive)

    aaa = reverse("ui:video_transcribe", kwargs={"video_id": "aaa"})
    assert f'action="{aaa}"' not in body


def test_the_form_posts_to_the_existing_transcribe_route(client, staff, archive):
    """The action is `ui:video_transcribe`'s own URL -- not a second nomination path."""
    body = _channel_body(client, staff, archive)

    assert f'<form method="post" action="{WORDS_URL}">' in body
    assert "csrfmiddlewaretoken" in body
    assert 'class="btn"' in body  # the same action button the watch page uses


def test_the_page_offers_no_channel_level_queue_button(client, staff, archive):
    """Not built on purpose: the route is one POST per video, so a single button cannot
    drive it N times without a script or a second nomination path. A page that claimed to
    queue a whole channel in one click would promise a per-video report it cannot give.
    """
    body = _channel_body(client, staff, archive)
    page = main_of(body)

    # Scoped to the page's own markup: the shell's nav carries a sign-out form on every
    # page, and counting it here would make the number say nothing about this screen.
    assert page.count("<form") == 2  # one per video without words, nothing at the top
    assert "Queue the" not in body  # no button claims a batch it cannot do


def test_read_only_mode_replaces_the_forms_with_a_sentence(
    client, staff, archive, monkeypatch
):
    """The real flag, set the way an operator sets it: in the environment."""
    monkeypatch.setenv("TA_UI_READ_ONLY", "1")
    body = _channel_body(client, staff, archive)
    page = main_of(body)

    assert "TA_UI_READ_ONLY" in body
    assert f'action="{WORDS_URL}"' not in page
    # No form is left on the page. The csrf middleware token that remains belongs to the
    # nav's sign-out form, which has to keep working when the archive is read-only.
    assert "<form" not in page


def test_a_reader_sees_who_can_act_not_a_button_that_refuses(client, plain, archive):
    body = _channel_body(client, plain, archive)

    assert f'action="{WORDS_URL}"' not in body
    assert "An administrator can ask for a transcript" in body


def test_the_page_still_names_every_video_and_its_state(client, staff, archive):
    body = _channel_body(client, staff, archive)

    assert "A video with words" in body
    assert "A video without words" in body
    assert 'class="badge ignore"' in body


def test_the_action_also_shows_on_the_needs_filter(client, staff, archive):
    """`?needs=1` is the walk-the-list view; that is exactly where the buttons belong."""
    body = _channel_body(client, staff, archive, address="?needs=1")

    assert f'action="{WORDS_URL}"' in body


def test_no_script_and_no_template_markup_leak(client, staff, archive):
    body = _channel_body(client, staff, archive)

    assert "<script" not in body
    assert "{#" not in body
    assert "{%" not in body
