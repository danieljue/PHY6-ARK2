"""The shell's queue screen, rendered.

These tests ask the page the questions the study says the old UI could not answer:
does a row appear without any client-side work, does a broken index look different from
an empty queue, does a URL that cannot be honoured say so, and does the switch flip
exactly one thing.
"""

import pytest
from django.urls import reverse
from download.src import queue_page
from ui import views

pytestmark = pytest.mark.django_db

ROWS = [
    {
        "youtube_id": "dQw4w9WgXcQ",
        "title": "Rebuilding a Holley carburettor",
        "channel_name": "Sloppy Mechanics",
        "channel_id": "UC123",
        "status": "pending",
        "vid_type": "videos",
        "timestamp": "2026-11-20T10:00:00",
        "published": "2026-11-18T00:00:00",
        "dur_seconds": 3321,
        "auto_start": True,
        "message": None,
    }
]


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis answered
    at import time; without it every response is a 500 and the test measures the harness.
    """
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    """`create_user` on this model takes only name and password, so staff is set after."""
    user = django_user_model.objects.create_user(name="op", password="x")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def plain(django_user_model):
    return django_user_model.objects.create_user(name="guest", password="x")


@pytest.fixture
def stubbed(monkeypatch):
    """A queue that answers predictably, and a switch that records instead of acting."""
    from types import SimpleNamespace

    calls = SimpleNamespace(page={}, set=[], dispatched=[])

    def fake_page(**kwargs):
        calls.page = kwargs
        return {
            "rows": ROWS,
            "total": 1,
            "page": kwargs.get("page", 1),
            "size": 50,
            "pages": 1,
        }

    monkeypatch.setattr(queue_page, "page_of_queue", fake_page)
    monkeypatch.setattr(
        queue_page,
        "queue_counts",
        lambda: {"ok": True, "total": 412, "by_status": {"pending": 412}},
    )
    monkeypatch.setattr(views, "auto_download_enabled", lambda: True)
    monkeypatch.setattr(
        views, "set_auto_download", lambda enabled: calls.set.append(enabled)
    )

    import task.tasks as task_tasks

    class _Dispatched:
        id = "task-1"

    class _FakeTask:
        """A celery task stands in for the real one: the view calls `.delay`, so the fake
        has to expose `.delay` rather than be the callable itself."""

        def delay(self, **kwargs):
            calls.dispatched.append(kwargs)
            return _Dispatched()

    monkeypatch.setattr(task_tasks, "download_pending", _FakeTask())
    return calls


def test_a_row_is_rendered_by_the_server(client, staff, stubbed):
    client.force_login(staff)

    response = client.get(reverse("ui:queue"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "Rebuilding a Holley carburettor" in body
    assert "Sloppy Mechanics" in body
    assert "55m 21s" in body  # the duration filter, not the raw 3321
    assert "412" in body  # the rail's count
    assert "dQw4w9WgXcQ" in body  # the row links to the watch page
    # Two scripts on this one page, and only this page: enhance.js (the shell's
    # shared layer, for the filters' submit-on-change selects) and progress.js
    # (the live bar's poller, the queue page's sanctioned second script).
    assert body.count("<script") == 2
    assert "ui/enhance.js" in body
    assert "ui/progress.js" in body


def test_the_filters_in_the_address_are_the_filters_that_are_asked(
    client, staff, stubbed
):
    client.force_login(staff)

    client.get(
        reverse("ui:queue")
        + "?filter=pending&q=lathe&sort=title&page=2&size=25&vid_type=videos"
    )

    asked = stubbed.page
    assert asked["query_filter"] == "pending"
    assert asked["search"] == "lathe"
    assert asked["sort"] == "title"
    assert asked["page"] == 2
    assert asked["size"] == 25
    assert asked["vid_type"] == "videos"


def test_a_sort_this_page_does_not_have_is_refused_out_loud(client, staff, stubbed):
    client.force_login(staff)

    response = client.get(reverse("ui:queue") + "?sort=whatever")

    assert response.status_code == 400
    assert "unknown sort" in response.content.decode()


def test_an_unreachable_index_does_not_look_like_an_empty_queue(
    client, staff, monkeypatch
):
    """The study's C3-1. Two different facts must not paint the same picture."""

    def refuse(**kwargs):
        raise queue_page.PageRefused("the queue index did not answer (status 503)")

    monkeypatch.setattr(queue_page, "page_of_queue", refuse)
    monkeypatch.setattr(
        queue_page, "queue_counts", lambda: {"ok": False, "total": 0, "by_status": {}}
    )
    monkeypatch.setattr(views, "auto_download_enabled", lambda: True)
    client.force_login(staff)

    response = client.get(reverse("ui:queue"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "did not answer" in body
    assert "unknown — not zero" in body
    assert "The queue is genuinely empty" not in body


def test_turning_the_switch_off_changes_one_thing_and_redirects(client, staff, stubbed):
    client.force_login(staff)

    response = client.post(reverse("ui:queue_auto"), {"enabled": "off"})

    assert response.status_code == 302
    assert response.url == reverse("ui:queue")
    assert stubbed.set == [False]
    assert stubbed.dispatched == []  # off does not start anything


def test_turning_it_on_starts_a_run(client, staff, stubbed):
    client.force_login(staff)

    response = client.post(reverse("ui:queue_auto"), {"enabled": "on"})

    assert response.status_code == 302
    assert stubbed.set == [True]
    assert stubbed.dispatched == [{"force": True}]


def test_the_switch_is_not_a_get(client, staff, stubbed):
    client.force_login(staff)

    response = client.get(reverse("ui:queue_auto"))

    assert response.status_code == 405
    assert stubbed.set == []


def test_no_template_comment_leaks_onto_the_page(client, staff, stubbed):
    """Django reads `{# ... #}` as a comment on one line only; the same syntax wrapped
    across two lines renders as text, and a page that shows its own source comments is a
    page nobody reviewed. This was live for one deploy -- the rail displayed the note
    about CSRF tokens -- so it is pinned rather than remembered."""
    client.force_login(staff)

    body = client.get(reverse("ui:queue")).content.decode()

    assert "{#" not in body
    assert "#}" not in body
    assert "{%" not in body


def test_a_non_administrator_cannot_flip_it(client, plain, stubbed):
    client.force_login(plain)

    response = client.post(reverse("ui:queue_auto"), {"enabled": "on"})

    assert response.status_code == 403
    assert stubbed.set == []


def test_a_value_the_switch_does_not_have_is_refused(client, staff, stubbed):
    client.force_login(staff)

    response = client.post(reverse("ui:queue_auto"), {"enabled": "maybe"})

    assert response.status_code == 302
    assert stubbed.set == []


def test_anonymous_visitors_are_sent_to_the_login(client):
    response = client.get(reverse("ui:queue"))

    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/")
