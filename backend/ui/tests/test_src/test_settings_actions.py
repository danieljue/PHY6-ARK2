"""The maintenance actions: three POSTs that can only ever add output.

Layered like `test_queue_actions.py`: the route is exercised through the Django test
client with the underlying work stubbed at the seams the views call
(`ui.src.maintenance.process_imports` / `resync_metadata` / `write_backup`, and the page's
three preview helpers), and every test asserts what the page reports is what the stub
actually produced. The refusal tests assert the work was never called at all -- a
read-only refusal that reached the work would not be a refusal.

The additive rule is held the same way the shell's policy holds it: every stub here
records, none of them deletes anything, and the backup stub stands in for a run whose
only effect is one new file.
"""

from __future__ import annotations

import types

import pytest
from django.conf import settings
from django.urls import include, path
from ui import urls as ui_urls
from ui.src import destructive, seatbelt
from ui.views_settings_actions import (
    BackupActionView,
    ImportsActionView,
    ResyncActionView,
)

urlpatterns = [path("", include((list(ui_urls.urlpatterns), "ui"), namespace="ui"))]

PAGE = "/v2/settings/maintenance/"
IMPORTS = "/v2/settings/maintenance/imports/"
RESYNC = "/v2/settings/maintenance/resync/"
BACKUP = "/v2/settings/maintenance/backup/"


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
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


@pytest.fixture
def stubbed(monkeypatch):
    """Every effect the page can trigger, recorded instead of acting."""
    record = types.SimpleNamespace(imports=0, resync=0, backups=0, audited=[])
    record.previews = {
        "imports_preview": {
            "folder": "/cache/import",
            "count": 3,
            "videos": [
                {"media": "clip1 [dQw4w9WgXcQ].mp4", "video_id": "dQw4w9WgXcQ"},
                {"media": "clip2 [abc12345678].mkv", "video_id": "abc12345678"},
                {"media": "clip3.webm", "video_id": "-"},
            ],
            "error": "",
        },
        "resync_preview": {
            "queued": {"video": 12, "channel": 1, "playlist": 0},
            "total": 13,
            "error": "",
        },
        "backup_preview": {
            "folder": "/cache/backup",
            "next_name": "ta_backup-20261129T120000-manual.zip",
            "existing": ["ta_backup-20261128T120000-manual.zip"],
            "count": 1,
            "error": "",
        },
    }
    record.results = {
        "imports": {"found": 3, "queued": "task-42", "folder": "/cache/import"},
        "resync": {
            "queued": {"video": 12, "channel": 1, "playlist": 0},
            "total": 13,
            "interval_days": 90,
        },
        "backup": {
            "filename": "ta_backup-20261129T120000-manual.zip",
            "path": "/cache/backup/ta_backup-20261129T120000-manual.zip",
            "folder": "/cache/backup",
        },
    }

    def stub(name, counter, results):
        def fake():
            if counter:
                setattr(record, counter, getattr(record, counter) + 1)
            return record.results.get(results) or record.previews[results]

        monkeypatch.setattr(f"ui.src.maintenance.{name}", fake)

    # previews do not count as actions: the page reads, it does not act.
    stub("imports_preview", None, "imports_preview")
    stub("resync_preview", None, "resync_preview")
    stub("backup_preview", None, "backup_preview")
    stub("process_imports", "imports", "imports")
    stub("resync_metadata", "resync", "resync")
    stub("write_backup", "backups", "backup")

    monkeypatch.setattr(
        destructive,
        "audit",
        lambda request, action, payload, outcome=None, detail=None: (
            record.audited.append((action, outcome))
        ),
    )
    return record


# --- the page ---------------------------------------------------------------------------


def test_the_page_lists_all_three_actions_with_what_they_do(client, staff, stubbed):
    client.force_login(staff)

    body = client.get(PAGE).content.decode()

    assert "Process imports" in body
    assert "Re-sync metadata" in body
    assert "Write a backup" in body
    assert "one job record" in body
    assert "new file" in body
    assert "can only ever" in body


def test_the_page_names_the_backup_destination_before_the_press(client, staff, stubbed):
    client.force_login(staff)

    body = client.get(PAGE).content.decode()

    assert "/cache/backup" in body
    assert "ta_backup-20261129T120000-manual.zip" in body
    assert "is one pack" in body


def test_each_action_is_a_form_post_not_a_link(client, staff, stubbed):
    client.force_login(staff)

    body = client.get(PAGE).content.decode()

    # three action forms, plus the sign-out form the shell's nav carries
    assert body.count('method="post"') == 4
    assert f'action="{IMPORTS}"' in body
    assert f'action="{RESYNC}"' in body
    assert f'action="{BACKUP}"' in body


# --- the seatbelt -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "route,action",
    [
        (IMPORTS, "ui.settings_imports"),
        (RESYNC, "ui.settings_resync"),
        (BACKUP, "ui.settings_backup"),
    ],
)
def test_a_read_only_archive_refuses_every_action_with_one_sentence_and_no_work(
    client, staff, stubbed, monkeypatch, route, action
):
    monkeypatch.setenv("TA_UI_READ_ONLY", "1")
    client.force_login(staff)

    response = client.post(route)

    assert response.status_code == 503
    assert seatbelt.SENTENCE in response.content.decode()
    assert stubbed.imports == 0
    assert stubbed.resync == 0
    assert stubbed.backups == 0
    assert stubbed.audited == [(action, "refused")]


# --- the happy paths --------------------------------------------------------------------


def test_process_imports_reports_the_job_it_created(client, staff, stubbed):
    client.force_login(staff)

    response = client.post(IMPORTS)

    assert response.status_code == 302
    assert response.url == PAGE
    assert stubbed.imports == 1
    body = client.get(response.url).content.decode()
    assert "3 importable video(s)" in body
    assert "task-42" in body
    assert "/cache/import" in body
    assert ("ui.settings_imports", "done") in stubbed.audited


def test_process_imports_with_an_empty_folder_creates_no_job_and_says_so(
    client, staff, stubbed, monkeypatch
):
    monkeypatch.setattr(
        "ui.src.maintenance.process_imports",
        lambda: {"found": 0, "queued": None, "folder": "/cache/import"},
    )
    client.force_login(staff)

    response = client.post(IMPORTS)

    assert response.status_code == 302
    body = client.get(response.url).content.decode()
    assert "no importable videos" in body
    assert "no job was created" in body


def test_resync_reports_the_ids_it_queued(client, staff, stubbed):
    client.force_login(staff)

    response = client.post(RESYNC)

    assert response.status_code == 302
    assert stubbed.resync == 1
    body = client.get(response.url).content.decode()
    assert "13 document(s)" in body
    assert "12 video(s)" in body
    assert ("ui.settings_resync", "done") in stubbed.audited


def test_backup_reports_the_path_it_wrote(client, staff, stubbed):
    client.force_login(staff)

    response = client.post(BACKUP)

    assert response.status_code == 302
    assert stubbed.backups == 1
    body = client.get(response.url).content.decode()
    assert (
        "Backup written to /cache/backup/ta_backup-20261129T120000-manual.zip" in body
    )
    assert ("ui.settings_backup", "done") in stubbed.audited


def test_a_failed_action_says_so_and_names_what_changed_nothing(
    client, staff, stubbed, monkeypatch
):
    def broken():
        stubbed.backups += 1
        raise RuntimeError("the index did not answer")

    monkeypatch.setattr("ui.src.maintenance.write_backup", broken)
    client.force_login(staff)

    response = client.post(BACKUP)

    assert response.status_code == 302
    body = client.get(response.url).content.decode()
    assert "the index did not answer" in body
    assert "Nothing was changed" in body
    assert ("ui.settings_backup", "failed") in stubbed.audited


# --- who may, and which verbs -----------------------------------------------------------


def test_a_non_administrator_cannot_run_an_action(client, plain, stubbed):
    client.force_login(plain)

    response = client.post(IMPORTS)

    assert response.status_code == 403
    assert stubbed.imports == 0


def test_anonymous_visitors_are_sent_to_the_login(client, stubbed):
    response = client.post(BACKUP)

    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/")
    assert stubbed.backups == 0


@pytest.mark.parametrize(
    "route",
    [IMPORTS, RESYNC, BACKUP],
)
def test_the_action_routes_answer_get_with_405(client, staff, stubbed, route):
    client.force_login(staff)

    response = client.get(route)

    assert response.status_code == 405
    assert stubbed.imports == 0
    assert stubbed.resync == 0
    assert stubbed.backups == 0


def test_every_action_view_declares_only_post_and_options():
    """The policy audit reads `http_method_names`; this pins what it will find."""
    for view in (ImportsActionView, ResyncActionView, BackupActionView):
        assert set(view.http_method_names) == {"post", "options"}


def test_no_script_tag_reaches_the_page(client, staff, stubbed):
    client.force_login(staff)

    body = client.get(PAGE).content.decode()

    assert "<script" not in body
    assert "onchange" not in body
