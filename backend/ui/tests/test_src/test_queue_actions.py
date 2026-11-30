"""Download now, per row, and filters as submit-on-change selects.

The POST is asked the questions a state change deserves: does it start exactly the
sanctioned mechanism, does it refuse when read-only, does it tell the truth about a run
already in flight, does a reload re-post it, and does an id the queue does not have get
a named refusal. The dropdowns are asked whether they carry the current value, whether
the current value is marked, and whether the no-JS path (the Apply button, the row's
own button) is still a real form the browser can submit.
"""

import sys
import types

import pytest
from django.conf import settings
from django.test import override_settings
from django.urls import path
from download.src import queue_page
from download.src.queue_interact import PendingInteract
from ui import views, views_queue_actions
from ui.src import seatbelt
from ui.views_queue_actions import QueueDownloadView

pytestmark = pytest.mark.django_db

ROWS = [
    {
        "youtube_id": "dQw4w9WgXcQ",
        "title": "Rebuilding a Holley carburettor",
        "channel_name": "Sloppy Mechanics",
        "channel_id": "UC123",
        "status": "pending",
        "vid_type": "videos",
        "timestamp": 1795168800,
        "published": "2026-11-18T00:00:00",
        "dur_seconds": 3321,
        "auto_start": True,
        "message": None,
    },
    {
        "youtube_id": "ignored01",
        "title": "An ignored row",
        "channel_name": "Some Channel",
        "channel_id": "UC234",
        "status": "ignore",
        "vid_type": "videos",
        "timestamp": 1795255200,
        "published": "2026-11-19T00:00:00",
        "dur_seconds": 600,
        "auto_start": False,
        "message": None,
    },
    {
        "youtube_id": "done00001",
        "title": "A row that is neither",
        "channel_name": "Some Channel",
        "channel_id": "UC234",
        "status": "downloaded",
        "vid_type": "videos",
        "timestamp": 1795341600,
        "published": "2026-11-20T00:00:00",
        "dur_seconds": 900,
        "auto_start": False,
        "message": None,
    },
]


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis
    answered at import time; without it every response is a 500."""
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


class _Dispatched:
    id = "task-1"


class _FakeTask:
    """A celery task stands in for the real one: the view calls `.delay`."""

    def delay(self, **kwargs):
        calls.dispatched.append(kwargs)
        return _Dispatched()


class _FakeManager:
    pending = False

    def __init__(self, *args, **kwargs):
        pass

    def is_pending(self, task):
        return _FakeManager.pending


@pytest.fixture
def stubbed(monkeypatch):
    """A queue that answers predictably, and every effect recorded instead of acting."""
    global calls  # noqa: PLW0603 - the fake task above closes over it
    calls = types.SimpleNamespace(
        page={}, statuses=[], dispatched=[], audited=[], rows={}
    )
    calls.rows = {row["youtube_id"]: dict(row) for row in ROWS}

    def fake_page(**kwargs):
        calls.page = kwargs
        return {
            "rows": ROWS,
            "total": len(ROWS),
            "page": kwargs.get("page", 1),
            "size": 50,
            "pages": 1,
        }

    monkeypatch.setattr(queue_page, "page_of_queue", fake_page)
    monkeypatch.setattr(
        queue_page,
        "queue_counts",
        lambda: {"ok": True, "total": 3, "by_status": {"pending": 1, "ignore": 1}},
    )
    monkeypatch.setattr(views, "auto_download_enabled", lambda: False)

    def fake_get_item(self):
        row = calls.rows.get(self.youtube_id)
        if row is None:
            return None, 404
        return dict(row), 200

    def fake_update_status(self):
        calls.statuses.append((self.youtube_id, self.status))
        if self.status == "pending":
            calls.rows[self.youtube_id]["status"] = "pending"

    monkeypatch.setattr(PendingInteract, "get_item", fake_get_item)
    monkeypatch.setattr(PendingInteract, "update_status", fake_update_status)

    monkeypatch.setattr("task.tasks.download_pending", _FakeTask())

    import task.src.task_manager as task_manager_module

    monkeypatch.setattr(task_manager_module, "TaskManager", _FakeManager)

    from ui.src import destructive

    monkeypatch.setattr(
        destructive,
        "audit",
        lambda request, action, payload, outcome=None, detail=None: calls.audited.append(
            action
        ),
    )
    return calls


@pytest.fixture
def queue_urls():
    """A URLconf that wires this module beside the real shell urls, so `reverse` and the
    templates both resolve. The integrator's include in ui/urls.py replaces this."""
    module = types.ModuleType("fake_queue_action_urls")
    from django.urls import include
    from ui import urls as ui_urls

    module.urlpatterns = [
        path("", include(ui_urls)),
        path(
            "queue/<str:video_id>/download/",
            QueueDownloadView.as_view(),
            name="queue_download",
        ),
    ]
    sys.modules["fake_queue_action_urls"] = module
    with override_settings(ROOT_URLCONF="fake_queue_action_urls"):
        yield module
    sys.modules.pop("fake_queue_action_urls", None)


def _post(client, video_id, qs=""):
    return client.post(
        f"/queue/{video_id}/download/",
        {"qs": qs},
    )


def test_the_happy_post_starts_the_sanctioned_run(client, staff, stubbed, queue_urls):
    client.force_login(staff)

    response = _post(client, "dQw4w9WgXcQ", "filter=pending&q=lathe&sort=title")

    assert response.status_code == 302
    assert response.url == "/queue/?filter=pending&q=lathe&sort=title"
    assert stubbed.statuses == [("dQw4w9WgXcQ", "pending")]
    assert stubbed.dispatched == [{"force": True}]


def test_the_redirect_lands_where_the_operator_was(client, staff, stubbed, queue_urls):
    """A reload cannot re-post, and the filters survive the round trip."""
    client.force_login(staff)

    response = _post(client, "dQw4w9WgXcQ", "sort=title&filter=ignore&page=2&size=25")

    assert response.status_code == 302
    assert response.url == "/queue/?sort=title&filter=ignore&page=2&size=25"


def test_an_ignored_row_is_unignored_and_says_so(client, staff, stubbed, queue_urls):
    """The sentence must say the click un-ignores, so the operator is not surprised."""
    client.force_login(staff)

    response = _post(client, "ignored01")

    assert response.status_code == 302
    assert stubbed.statuses == [("ignored01", "pending")]
    assert stubbed.dispatched == [{"force": True}]
    body = client.get(response.url).content.decode()
    assert "un-ignored" in body


def test_read_only_refuses_with_the_same_sentence_and_no_call(
    client, staff, stubbed, queue_urls, monkeypatch
):
    monkeypatch.setenv("TA_UI_READ_ONLY", "1")
    client.force_login(staff)

    response = _post(client, "dQw4w9WgXcQ")

    assert response.status_code == 503
    assert seatbelt.SENTENCE in response.content.decode()
    assert stubbed.statuses == []
    assert stubbed.dispatched == []
    assert stubbed.audited == ["ui.queue_download"]


def test_an_id_the_queue_does_not_have_is_refused_by_name(
    client, staff, stubbed, queue_urls
):
    client.force_login(staff)

    response = _post(client, "nope12345")

    assert response.status_code == 404
    assert "nope12345" in response.content.decode()
    assert stubbed.statuses == []
    assert stubbed.dispatched == []


def test_a_status_starting_does_not_make_sense_on_is_refused(
    client, staff, stubbed, queue_urls
):
    client.force_login(staff)

    response = _post(client, "done00001")

    assert response.status_code == 302
    assert stubbed.statuses == []
    assert stubbed.dispatched == []
    body = client.get(response.url).content.decode()
    assert "downloaded" in body


def test_a_run_already_working_starts_no_second_one(
    client, staff, stubbed, queue_urls, monkeypatch
):
    """The row still changes; the second downloader does not. The message says why."""
    stubbed  # noqa: B018 - fixture setup
    import task.src.task_manager as task_manager_module

    _FakeManager.pending = True
    monkeypatch.setattr(task_manager_module, "TaskManager", _FakeManager)
    client.force_login(staff)

    try:
        response = _post(client, "dQw4w9WgXcQ")
    finally:
        _FakeManager.pending = False

    assert response.status_code == 302
    assert stubbed.statuses == [("dQw4w9WgXcQ", "pending")]
    assert stubbed.dispatched == []
    body = client.get(response.url).content.decode()
    assert "already working" in body
    assert "no second run" in body


def test_a_non_administrator_cannot_start_a_download(
    client, plain, stubbed, queue_urls
):
    client.force_login(plain)

    response = _post(client, "dQw4w9WgXcQ")

    assert response.status_code == 403
    assert stubbed.statuses == []
    assert stubbed.dispatched == []


def test_anonymous_visitors_are_sent_to_the_login(client, stubbed, queue_urls):
    response = _post(client, "dQw4w9WgXcQ")

    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/")
    assert stubbed.dispatched == []


def test_the_route_is_post_only(client, staff, stubbed, queue_urls):
    client.force_login(staff)

    response = client.get("/queue/dQw4w9WgXcQ/download/")

    assert response.status_code == 405
    assert stubbed.dispatched == []


def test_a_tampered_qs_field_cannot_smuggle_unknown_keys(
    client, staff, stubbed, queue_urls
):
    client.force_login(staff)

    response = _post(client, "dQw4w9WgXcQ", "filter=pending&bogus=1")

    assert response.status_code == 302
    assert response.url == "/queue/?filter=pending"
    assert "bogus" not in response.url


def test_only_rows_where_starting_makes_sense_get_the_button(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert body.count("Download now") == 2  # the pending row and the ignored row


def test_the_ignored_rows_button_says_what_it_will_do_before_the_click(
    client, staff, stubbed
):
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert "Sets this ignored row back to pending" in body


def test_the_buttons_carry_the_operators_filters(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/?filter=pending&q=lathe&sort=title").content.decode()

    assert 'name="qs" value="filter=pending&amp;q=lathe&amp;sort=title"' in body


def test_filters_are_selects_that_submit_on_change(client, staff, stubbed):
    """One dropdown per control, on a form the script auto-submits on change."""
    client.force_login(staff)

    body = client.get("/v2/queue/?filter=pending&sort=title&error=1").content.decode()

    for name in ("filter", "sort", "error"):
        assert f'name="{name}"' in body
    assert "data-autosubmit" in body


def test_the_current_value_is_the_selected_option(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/?filter=pending&sort=title&error=1").content.decode()

    assert '<option value="pending" selected>pending</option>' in body
    assert '<option value="title" selected>title</option>' in body
    assert '<option value="1" selected>with errors</option>' in body
    # and no group marks two options at once
    for name in ("filter", "sort", "error"):
        segment = body.split(f'name="{name}"', 1)[1].split("</select>", 1)[0]
        assert segment.count("selected") == 1


def test_the_options_carry_the_values_the_view_parses(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert '<option value="" selected>all</option>' in body
    assert ">pending</option>" in body
    assert ">ignored</option>" in body
    assert ">with errors</option>" in body
    assert ">clean only</option>" in body


def test_the_form_is_a_real_form_so_no_script_still_filters(client, staff, stubbed):
    """With scripting off, Apply still submits the same GET form, selects included."""
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    form = body.split('class="filters"')[1]
    assert 'method="get"' in form.split("<form ")[0]
    assert '<button type="submit">Apply</button>' in form.split("</form>")[0]


def test_the_queue_page_ships_exactly_its_two_scripts(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    # enhance.js (the shared layer) and progress.js (the live bar's poller) --
    # the queue page is the one page allowed a second script (test_enhance.py).
    assert body.count("<script") == 2
    assert "ui/enhance.js" in body
    assert "ui/progress.js" in body
    assert (
        "onchange" not in body
    )  # the behaviour is an addEventListener, not an attribute


def test_no_template_comment_leaks_onto_the_page(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert "{#" not in body
    assert "#}" not in body
    assert "{%" not in body


def test_the_row_s_button_is_still_a_button(client, staff, stubbed):
    """Download now is one action, not one option of many: it stays a plain button."""
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    for label in (">all<", ">pending<", ">title<", ">with errors<"):
        assert label in body


# --- bulk actions: a selection, and a page moved to the front -----------------------


class _BulkBump:
    """`PriorityBump` stands in as a recorder: what was bumped, and how."""

    def __init__(self):
        pass

    def by_ids(self, youtube_ids, value=None, download_now=True):
        calls.bumped.append((list(youtube_ids), download_now))
        return len(youtube_ids)


def _bulk_post(client, data):
    return client.post("/queue/bulk/", data)


@pytest.fixture
def bulk_recorder(monkeypatch, stubbed):
    """Every bulk effect recorded instead of acting: the bump and the mget read."""
    calls.bumped = []
    calls.mgets = []
    monkeypatch.setattr(views_queue_actions, "PriorityBump", _BulkBump)
    return calls


def test_front_bumps_exactly_the_pending_rows_in_the_posted_order(
    client, staff, stubbed, bulk_recorder, queue_urls, monkeypatch
):
    """A stale or downloaded tick is dropped and the count is said out loud."""

    def fake_mget(ids):
        calls.mgets.append(list(ids))
        return {"dQw4w9WgXcQ": "pending", "done00001": "downloaded"}

    monkeypatch.setattr(views_queue_actions, "_mget", fake_mget)
    client.force_login(staff)

    response = _bulk_post(
        client,
        {
            "do": "front",
            "qs": "filter=pending&page=2&size=25",
            "ids": ["dQw4w9WgXcQ", "nope99999", "done00001", "dQw4w9WgXcQ"],
        },
    )

    assert response.status_code == 302
    assert response.url == "/queue/?filter=pending&page=2&size=25"
    # one _mget, and the duplicate tick collapses: one id kept, order preserved
    assert calls.mgets == [["dQw4w9WgXcQ", "nope99999", "done00001"]]
    assert calls.bumped == [(["dQw4w9WgXcQ"], False)]
    body = client.get(response.url).content.decode()
    assert "in the order they were ticked" in body
    assert "1 of 3" in body
    assert "the rest are not pending" in body


def test_front_with_no_ids_redirects_with_an_error_and_no_write(
    client, staff, stubbed, bulk_recorder, queue_urls
):
    client.force_login(staff)

    response = _bulk_post(client, {"do": "front"})

    assert response.status_code == 302
    assert calls.bumped == []
    body = client.get(response.url).content.decode()
    assert "Nothing was ticked" in body


def test_front_over_the_bulk_cap_is_refused_by_sentence(
    client, staff, stubbed, bulk_recorder, queue_urls
):
    """The cap is a refusal, not a clamp: 201 ticks move nothing."""
    client.force_login(staff)

    response = _bulk_post(
        client, {"do": "front", "ids": [f"bulk{n:06d}xx" for n in range(201)]}
    )

    assert response.status_code == 302
    assert calls.bumped == []
    assert calls.mgets == []
    body = client.get(response.url).content.decode()
    assert "201" in body


def test_front_page_re_reads_the_page_and_bumps_its_pending_rows(
    client, staff, stubbed, bulk_recorder, queue_urls, monkeypatch
):
    """The ticking is ignored; the page is re-read with the posted filters."""

    def fake_page(**kwargs):
        calls.page = kwargs
        return {
            "rows": [dict(ROWS[1]), dict(ROWS[0]), dict(ROWS[2])],
            "total": 3,
            "page": 3,
            "size": 25,
            "pages": 1,
        }

    monkeypatch.setattr(queue_page, "page_of_queue", fake_page)
    client.force_login(staff)

    response = _bulk_post(
        client,
        {"do": "front-page", "qs": "filter=pending&sort=title&page=3&size=25"},
    )

    assert response.status_code == 302
    assert calls.page == {
        "query_filter": "pending",
        "channel": None,
        "vid_type": None,
        "search": None,
        "error": None,
        "sort": "title",
        "page": 3,
        "size": 25,
    }
    # the pending row only, in displayed order: the ignored and downloaded rows stay put
    assert calls.bumped == [(["dQw4w9WgXcQ"], False)]
    body = client.get(response.url).content.decode()
    assert "page 3" in body


def test_front_page_with_a_tampered_qs_is_a_message_never_a_500(
    client, staff, stubbed, bulk_recorder, queue_urls
):
    client.force_login(staff)

    response = _bulk_post(client, {"do": "front-page", "qs": "sort=nonsense"})

    assert response.status_code == 302
    assert calls.bumped == []
    body = client.get(response.url).content.decode()
    assert "unknown sort" in body


def test_front_page_with_no_pending_rows_writes_nothing(
    client, staff, stubbed, bulk_recorder, queue_urls, monkeypatch
):
    monkeypatch.setattr(
        queue_page,
        "page_of_queue",
        lambda **kwargs: {"rows": [], "total": 0, "page": 1, "size": 50, "pages": 1},
    )
    client.force_login(staff)

    response = _bulk_post(client, {"do": "front-page"})

    assert response.status_code == 302
    assert calls.bumped == []
    body = client.get(response.url).content.decode()
    assert "no pending rows" in body


def test_download_sets_the_ticked_rows_pending_and_dispatches_one_run(
    client, staff, stubbed, bulk_recorder, queue_urls, monkeypatch
):
    def fake_mget(ids):
        return {"ignored01": "ignore", "done00001": "downloaded"}

    monkeypatch.setattr(views_queue_actions, "_mget", fake_mget)
    client.force_login(staff)

    response = _bulk_post(
        client,
        {"do": "download", "ids": ["ignored01", "done00001"]},
    )

    assert response.status_code == 302
    assert calls.bumped == [(["ignored01"], True)]
    assert calls.dispatched == [{"force": True}]
    body = client.get(response.url).content.decode()
    assert "a run has been asked for" in body
    assert "these rows at the front" in body


def test_download_while_a_run_is_already_working_dispatches_nothing(
    client, staff, stubbed, bulk_recorder, queue_urls, monkeypatch
):
    import task.src.task_manager as task_manager_module

    monkeypatch.setattr(
        views_queue_actions, "_mget", lambda ids: {"ignored01": "ignore"}
    )
    _FakeManager.pending = True
    monkeypatch.setattr(task_manager_module, "TaskManager", _FakeManager)
    client.force_login(staff)

    try:
        response = _bulk_post(client, {"do": "download", "ids": ["ignored01"]})
    finally:
        _FakeManager.pending = False

    assert response.status_code == 302
    assert calls.bumped == [(["ignored01"], True)]
    assert calls.dispatched == []
    body = client.get(response.url).content.decode()
    assert "already working" in body
    assert "no second run" in body


def test_an_unknown_action_is_a_message_and_no_write(
    client, staff, stubbed, bulk_recorder, queue_urls
):
    client.force_login(staff)

    response = _bulk_post(client, {"do": "purge", "ids": ["dQw4w9WgXcQ"]})

    assert response.status_code == 302
    assert calls.bumped == []
    assert calls.mgets == []


def test_a_tampered_qs_field_cannot_smuggle_unknown_keys_bulk(
    client, staff, stubbed, bulk_recorder, queue_urls, monkeypatch
):
    monkeypatch.setattr(
        views_queue_actions, "_mget", lambda ids: {"dQw4w9WgXcQ": "pending"}
    )
    client.force_login(staff)

    response = _bulk_post(
        client,
        {"do": "download", "qs": "filter=pending&bogus=1", "ids": ["dQw4w9WgXcQ"]},
    )

    assert response.status_code == 302
    assert response.url == "/queue/?filter=pending"
    assert "bogus" not in response.url


def test_a_non_administrator_cannot_use_the_bulk_actions(
    client, plain, stubbed, bulk_recorder, queue_urls, monkeypatch
):
    monkeypatch.setattr(
        views_queue_actions, "_mget", lambda ids: {"dQw4w9WgXcQ": "pending"}
    )
    client.force_login(plain)

    response = _bulk_post(client, {"do": "front", "ids": ["dQw4w9WgXcQ"]})

    assert response.status_code == 403
    assert calls.bumped == []
    assert calls.dispatched == []


def test_anonymous_visitors_are_sent_to_the_login_for_bulk(
    client, stubbed, bulk_recorder, queue_urls
):
    response = _bulk_post(client, {"do": "front", "ids": ["dQw4w9WgXcQ"]})

    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/")
    assert calls.bumped == []


def test_the_bulk_route_is_post_only(client, staff, stubbed, bulk_recorder, queue_urls):
    client.force_login(staff)

    response = client.get("/queue/bulk/")

    assert response.status_code == 405


def test_read_only_refuses_the_bulk_actions_first(
    client, staff, stubbed, bulk_recorder, queue_urls, monkeypatch
):
    monkeypatch.setenv("TA_UI_READ_ONLY", "1")
    client.force_login(staff)

    response = _bulk_post(client, {"do": "front", "ids": ["dQw4w9WgXcQ"]})

    assert response.status_code == 503
    assert seatbelt.SENTENCE in response.content.decode()
    assert calls.audited == ["ui:queue_bulk"]
    assert calls.bumped == []
    assert calls.mgets == []


def test_the_bulk_form_is_rendered_once_with_its_three_buttons(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert body.count('id="queue-bulk"') == 1
    for value in ("front", "front-page", "download"):
        assert f'name="do" value="{value}"' in body


def test_checkboxes_submit_with_the_bulk_form_not_their_own(client, staff, stubbed):
    """form="queue-bulk": the per-row forms stay valid, the ticking still rides along."""
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert body.count('form="queue-bulk"') == 2  # the pending row and the ignored row


def test_a_downloaded_row_has_no_checkbox(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert 'value="done00001"' not in body


def test_the_per_row_download_forms_survive_the_bulk_column(client, staff, stubbed):
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert body.count("Download now") == 2


def test_the_added_column_renders_a_date_not_an_epoch(client, staff, stubbed):
    """The queue's `timestamp` is an epoch int in the index, not the ISO string these
    fixtures used to carry. The deployed page proved the difference: the column read
    `1795825017` while every test passed, because the fixture had been kinder than the
    mapping. A fixture that disagrees with live data is a test of the fixture."""
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert "2026-11-20" in body
    assert "1795168800" not in body


def test_the_live_endpoint_reaches_the_poller_by_name(client, staff, stubbed):
    """The attribute is read by progress.js, so it must be a real path, not "".

    An `as` assignment at a child template's top level never executes -- Django
    renders only the blocks it inherits -- which is how the first version shipped
    `data-endpoint=""`: every test agreed the tag existed, the poller fetched the
    page itself, and the bar never moved. This asks the page for the value.
    """
    client.force_login(staff)

    body = client.get("/v2/queue/").content.decode()

    assert 'data-endpoint="/v2/queue/live/"' in body
    assert 'data-endpoint=""' not in body
