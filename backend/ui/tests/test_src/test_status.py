"""The operator's console, and the seatbelt that makes the flag worth setting.

Two things are pinned here, and they fail differently:

* `/v2/status/` -- four sections, each read, and the four ways this page could lie: a
  number printed as zero because the read failed, a stall claimed against an interval it
  never read, an age invented for a task that left no record, and a failed read rendered as
  an empty panel instead of a 503 that names it.
* the seatbelt -- `TA_UI_READ_ONLY` on, the two confirmations answer 503 with one sentence,
  no effect runs, and one audit line lands per attempt; the previews and the console keep
  working. Off, the gate behaves exactly as it did before, which `test_gate.py` also proves.

Nothing here reaches Elasticsearch, redis or a file: the four reads are replaced at the view
module's own functions (the pattern `test_asr.py` uses) and both effects are spies (the
pattern `test_gate.py` uses).

`ui/urls.py` belongs to the integrator in this wave, so the one line that mounts
`ui/urls_status` is made here in exactly the shape it will be made there: one `include`,
inside the `ui` namespace, no `app_name`.
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from django.conf import settings
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui import urls_status, views_status
from ui.src import destructive, gate, policy, seatbelt, status

pytestmark = pytest.mark.django_db

VIDEO_ID = "dQw4w9WgXcQ"
OTHER_ID = "0n3Th3rVid3o"
CHANNEL_ID = "UC123"

QUEUE_ROW = {
    "video_id": VIDEO_ID,
    "title": "Rebuilding a Holley carburettor",
    "channel_name": "Sloppy Mechanics",
    "channel_id": CHANNEL_ID,
    "status": "pending",
    "vid_type": "videos",
}

ARCHIVED = {
    "video_id": VIDEO_ID,
    "title": "Rebuilding a Holley carburettor",
    "channel_name": "Sloppy Mechanics",
    "channel_id": CHANNEL_ID,
    "status": "archived",
    "relative_path": f"{CHANNEL_ID}/{VIDEO_ID}.mp4",
    "path": f"/youtube/{CHANNEL_ID}/{VIDEO_ID}.mp4",
    "quarantine_path": f"/youtube/{CHANNEL_ID}/{VIDEO_ID}.mp4.deleted",
    "path_error": "",
    "present": True,
}


def _mounted_urls():
    """The shell's URLconf with `/status/` mounted the way the integrator will mount it."""
    patterns = [path("status/", include("ui.urls_status"))] + list(ui_urls.urlpatterns)
    module = ModuleType("ui_status_test_urls")
    module.urlpatterns = [path("v2/", include((patterns, "ui"), namespace="ui"))]
    return module


MOUNTED = _mounted_urls()


@pytest.fixture(autouse=True)
def shell(settings, monkeypatch):
    """The route mounted, the start stamp present, and the flag cleared before every test."""
    monkeypatch.delenv(seatbelt.FLAG, raising=False)
    settings.TA_START = "0"
    settings.ROOT_URLCONF = MOUNTED


@pytest.fixture
def staff(django_user_model):
    """`create_user` on this model takes name and password, so staff is set after."""
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def plain(django_user_model):
    return django_user_model.objects.create_user(name="guest", password="***")


@pytest.fixture
def isolated(monkeypatch):
    """Both reads stubbed, both effects recorded. No cluster, no removal."""
    calls = SimpleNamespace(ignore=[], delete=[])
    monkeypatch.setattr(
        gate, "queue_row", lambda video_id: {**QUEUE_ROW, "video_id": video_id}
    )
    monkeypatch.setattr(
        gate, "archived_video", lambda video_id: {**ARCHIVED, "video_id": video_id}
    )
    monkeypatch.setattr(
        gate, "ignore_effect", lambda video_id: calls.ignore.append(video_id)
    )
    monkeypatch.setattr(
        gate, "delete_effect", lambda video_id: calls.delete.append(video_id)
    )
    return calls


def queue_reply(by_status=None, total=None):
    """A `ta_download` search answer with the aggregation the page asks for."""
    by_status = (
        by_status if by_status is not None else {"pending": 240_000, "ignore": 12}
    )
    if total is None:
        total = sum(by_status.values())
    return {
        "hits": {"total": {"value": total}},
        "aggregations": {
            "by_status": {
                "buckets": [
                    {"key": key, "doc_count": count} for key, count in by_status.items()
                ]
            },
        },
    }


def record(name, status_word="SUCCESS", result="done", ago=timedelta(minutes=3)):
    """One task record as the worker writes it."""
    stamp = (datetime.now(timezone.utc) - ago).isoformat()
    return {
        "name": name,
        "task_id": "6b1f0a72-0000-4000-8000-000000000000",
        "status": status_word,
        "result": result,
        "date_done": stamp,
    }


class Stub:
    """The four reads, replaceable per test; the methods read these attributes when called."""

    def __init__(self, monkeypatch):
        self.health = ({"status": "green"}, 200)
        self.counts = {
            status.VIDEO_INDEX: ({"count": 205412}, 200),
            status.SUBTITLE_INDEX: ({"count": 198003}, 200),
            status.DOWNLOAD_INDEX: ({"count": 240117}, 200),
        }
        self.queue = (queue_reply(), 200)
        self.names = ["download_pending", "update_subscribed"]
        self.records = {
            "download_pending": [record("download_pending", result="3 videos added")],
            "update_subscribed": [
                record(
                    "update_subscribed",
                    status_word="FAILED",
                    result="channel fetch refused",
                    ago=timedelta(hours=9),
                )
            ],
        }
        self.beat = {
            "download_pending": {"cron": "*/20 * *", "seconds": 1200, "enabled": True},
            "update_subscribed": {"cron": "0 8 *", "seconds": 86400, "enabled": True},
        }
        self.boom = {}

        monkeypatch.setattr(views_status, "health_response", self.health_response)
        monkeypatch.setattr(views_status, "count_response", self.count_response)
        monkeypatch.setattr(views_status, "queue_response", self.queue_response)
        monkeypatch.setattr(views_status, "task_records", self.task_records)
        monkeypatch.setattr(views_status, "task_names", lambda: list(self.names))
        monkeypatch.setattr(views_status, "beat_rows", lambda names: self.beat)

    def health_response(self):
        if "health" in self.boom:
            raise self.boom["health"]
        return self.health

    def count_response(self, index):
        if index in self.boom:
            raise self.boom[index]
        return self.counts[index]

    def queue_response(self):
        if "queue" in self.boom:
            raise self.boom["queue"]
        return self.queue

    def task_records(self, name):
        if "tasks" in self.boom:
            raise self.boom["tasks"]
        return self.records.get(name, [])


@pytest.fixture
def stub(monkeypatch):
    return Stub(monkeypatch)


def rendered(client, staff) -> str:
    client.force_login(staff)
    return client.get(reverse("ui:status")).content.decode()


def _audit_lines(caplog) -> list:
    """Every audit line written during this test, in order."""
    return [
        entry.getMessage()
        for entry in caplog.records
        if "destructive-attempt" in entry.getMessage()
    ]


# --- the flag, as words in the environment -------------------------------------------


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "YES", "on", "On", " 1 "])
def test_these_words_mean_read_only(monkeypatch, raw):
    monkeypatch.setenv(seatbelt.FLAG, raw)

    assert seatbelt.read_only() is True


@pytest.mark.parametrize("raw", ["", "0", "false", "no", "off", "garbage", "2", " "])
def test_anything_else_leaves_the_shell_writable(monkeypatch, raw):
    monkeypatch.setenv(seatbelt.FLAG, raw)

    assert seatbelt.read_only() is False


def test_an_unset_flag_means_writable(monkeypatch):
    monkeypatch.delenv(seatbelt.FLAG, raising=False)

    assert seatbelt.read_only() is False


def test_the_flag_is_read_on_every_call_not_at_import(monkeypatch):
    """The module was imported long before this test; both answers come from that import."""
    monkeypatch.setenv(seatbelt.FLAG, "1")
    assert seatbelt.read_only() is True

    monkeypatch.setenv(seatbelt.FLAG, "0")
    assert seatbelt.read_only() is False

    monkeypatch.setenv(seatbelt.FLAG, "yes")
    assert seatbelt.read_only() is True


# --- who may look --------------------------------------------------------------------


def test_a_non_administrator_is_refused(client, plain, stub):
    client.force_login(plain)

    response = client.get(reverse("ui:status"))

    assert response.status_code == 403


def test_an_anonymous_request_is_sent_to_the_login_page(client):
    response = client.get(reverse("ui:status"))

    assert response.status_code == 302
    assert "/v2/auth/" in response.url


def test_the_status_page_does_not_answer_a_post(client, staff, stub):
    client.force_login(staff)

    response = client.post(reverse("ui:status"))

    assert response.status_code == 405


def test_the_status_route_is_read_only_and_passes_the_policy_audit():
    """`ui/urls.py` audits what it includes; this proves the route would pass that audit."""
    report = dict(policy.audit(urls_status.urlpatterns))

    assert set(report["ui:status"]) == {"GET", "HEAD", "OPTIONS"}


# --- the page, section by section ----------------------------------------------------


def test_the_status_page_renders_every_section(client, staff, stub):
    client.force_login(staff)

    response = client.get(reverse("ui:status"))
    body = response.content.decode()

    assert response.status_code == 200
    for heading in (
        "Elasticsearch",
        "Download queue",
        "Scheduled tasks",
        "Read-only mode",
    ):
        assert heading in body, heading


@pytest.mark.parametrize(
    "state,words",
    [
        ("green", "every shard is assigned"),
        ("yellow", "at least one replica is not"),
        ("red", "cannot be read"),
    ],
)
def test_each_health_word_is_shown_with_what_it_means(
    client, staff, stub, state, words
):
    stub.health = ({"status": state}, 200)

    body = rendered(client, staff)

    assert f"{state} — " in body
    assert words in body


def test_a_health_answer_without_a_status_is_unknown(client, staff, stub):
    stub.health = ({}, 200)

    body = rendered(client, staff)

    assert "unknown" in body
    assert "green" not in body


def test_the_three_document_counts_render(client, staff, stub):
    body = rendered(client, staff)

    for index, count in (
        (status.VIDEO_INDEX, "205412"),
        (status.SUBTITLE_INDEX, "198003"),
        (status.DOWNLOAD_INDEX, "240117"),
    ):
        assert index in body
        assert f"<dd>{count}</dd>" in body


def test_a_count_answer_without_a_number_is_unknown_and_not_zero(client, staff, stub):
    stub.counts[status.VIDEO_INDEX] = ({"error": "no total in this body"}, 200)

    client.force_login(staff)
    response = client.get(reverse("ui:status"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "<dd>unknown</dd>" in body
    assert "<dd>0</dd>" not in body


def test_the_queue_depth_is_shown_by_status(client, staff, stub):
    stub.queue = (queue_reply(by_status={"pending": 240_000, "ignore": 12}), 200)

    body = rendered(client, staff)

    assert "<dd>240012</dd>" in body
    assert "<dd>240000</dd>" in body
    assert '<span class="badge">pending</span>' in body
    assert '<span class="badge">ignore</span>' in body


def test_a_missing_status_aggregation_is_unknown_not_an_empty_queue(
    client, staff, stub
):
    stub.queue = ({"hits": {"total": {"value": 5}}, "aggregations": {}}, 200)

    client.force_login(staff)
    response = client.get(reverse("ui:status"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "without a status aggregation" in body
    assert "unknown" in body


# --- a failed read is a 503 that names itself ----------------------------------------


def test_a_failed_health_read_is_a_503_that_names_it(client, staff, stub):
    stub.boom["health"] = RuntimeError("connection refused")

    client.force_login(staff)
    response = client.get(reverse("ui:status"))
    body = response.content.decode()

    assert response.status_code == 503
    assert "Elasticsearch health read failed" in body
    assert "connection refused" in body


def test_a_failed_count_read_is_a_503_that_names_the_index(client, staff, stub):
    stub.counts[status.SUBTITLE_INDEX] = ({"error": "shard failed"}, 500)

    client.force_login(staff)
    response = client.get(reverse("ui:status"))
    body = response.content.decode()

    assert response.status_code == 503
    assert "ta_subtitle count read failed" in body
    # The other two counts still render: one failed read does not blank the section.
    assert "<dd>205412</dd>" in body


def test_a_failed_queue_read_is_a_503_that_names_it(client, staff, stub):
    stub.queue = ({"error": "shard failed"}, 503)

    client.force_login(staff)
    response = client.get(reverse("ui:status"))
    body = response.content.decode()

    assert response.status_code == 503
    assert "queue depth (ta_download) read failed" in body


def test_a_failed_task_read_is_a_503_that_names_it(client, staff, stub):
    stub.boom["tasks"] = RuntimeError("redis is not answering")

    client.force_login(staff)
    response = client.get(reverse("ui:status"))
    body = response.content.decode()

    assert response.status_code == 503
    assert "scheduled-task read failed" in body
    assert "redis is not answering" in body


# --- ages, in words ------------------------------------------------------------------


@pytest.mark.parametrize(
    "seconds,words",
    [
        (None, "unknown"),
        (0, "less than a second ago"),
        (45, "45 seconds ago"),
        (60, "1 minute ago"),
        (180, "3 minutes ago"),
        (3600, "1 hour ago"),
        (7200, "2 hours ago"),
        (86400, "1 day ago"),
        (172800, "2 days ago"),
    ],
)
def test_an_age_is_put_into_words(seconds, words):
    assert status.age_words(seconds) == words


@pytest.mark.parametrize(
    "cron,expected",
    [
        ("*/20 * *", 1200),
        ("0 * *", 3600),
        ("0 8 *", 86400),
        ("0 18 0", 7 * 86400),
        ("*/20 8 *", None),
        ("0 8 1,3", None),
        ("* * *", 60),
        ("", None),
        ("0 8", None),
    ],
)
def test_a_cron_shape_is_read_only_when_its_period_is_certain(cron, expected):
    assert status.cron_period(cron) == expected


def test_the_interval_is_read_from_the_beats_own_row():
    """The real read, against the real model: a 20-minute beat is 1200 seconds, and on."""
    from django_celery_beat.models import CrontabSchedule
    from task.models import CustomPeriodicTask

    schedule, _ = CrontabSchedule.objects.get_or_create(
        minute="*/20", hour="*", day_of_week="*"
    )
    CustomPeriodicTask.objects.create(
        name="download_pending", task="download_pending", crontab=schedule
    )

    rows = status.beat_rows(["download_pending", "run_backup"])

    assert rows["download_pending"]["seconds"] == 1200
    assert rows["download_pending"]["enabled"] is True
    # A name with no row is not scheduled here: unknown, not a default interval.
    assert rows["run_backup"] == {}


def test_a_beat_row_that_is_switched_off_says_so():
    from django_celery_beat.models import CrontabSchedule
    from task.models import CustomPeriodicTask

    schedule, _ = CrontabSchedule.objects.get_or_create(
        minute="0", hour="8", day_of_week="*"
    )
    CustomPeriodicTask.objects.create(
        name="update_subscribed",
        task="update_subscribed",
        crontab=schedule,
        enabled=False,
    )

    rows = status.beat_rows(["update_subscribed"])

    assert rows["update_subscribed"]["seconds"] == 86400
    assert rows["update_subscribed"]["enabled"] is False


# --- the scheduled tasks -------------------------------------------------------------


def test_a_task_row_carries_its_status_its_result_and_its_age(client, staff, stub):
    stub.records["download_pending"] = [
        record("download_pending", result="3 videos added", ago=timedelta(minutes=3))
    ]

    body = rendered(client, staff)

    assert "Downloading" in body
    assert "SUCCESS" in body
    assert "3 videos added" in body
    assert "3 minutes ago" in body


def test_a_task_that_left_no_record_does_not_get_an_invented_age(client, staff, stub):
    stub.records["download_pending"] = []

    body = rendered(client, staff)

    assert "no record at all" in body
    assert '<span class="badge">no record</span>' in body
    assert "unknown" in body


def test_the_newest_record_is_the_one_reported():
    records = [
        record(
            "download_pending",
            status_word="FAILED",
            result="old",
            ago=timedelta(days=2),
        ),
        record(
            "download_pending",
            status_word="SUCCESS",
            result="new",
            ago=timedelta(minutes=2),
        ),
    ]

    newest = status.last_record(records)

    assert newest["result"] == "new"


def test_a_running_record_dated_false_is_not_read_as_1970():
    """`date_done` is False until a run finishes; reading it as a stamp would age it 55 years."""
    running = {
        "name": "download_pending",
        "status": "PENDING",
        "result": None,
        "date_done": False,
        "date": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(),
    }

    row = status.task_rows(
        ["download_pending"],
        lambda name: [running],
        {"download_pending": {"seconds": 1200, "enabled": True}},
    )[0]

    assert row["status"] == "PENDING"
    assert row["stalled"] is False
    assert row["age"].endswith("seconds ago")


def test_a_stalled_beat_is_named_when_the_interval_is_known(client, staff, stub):
    stub.records["download_pending"] = [
        record("download_pending", ago=timedelta(hours=3))
    ]
    stub.beat["download_pending"] = {
        "cron": "*/20 * *",
        "seconds": 1200,
        "enabled": True,
    }

    body = rendered(client, staff)

    assert "The beat looks stalled" in body
    assert "3 hours ago" in body
    assert "the beat runs this every 20 minutes" in body
    assert 'class="notice bad"' in body


def test_a_fresh_task_is_not_called_stalled(client, staff, stub):
    stub.records["download_pending"] = [
        record("download_pending", ago=timedelta(minutes=5))
    ]
    stub.beat["download_pending"] = {
        "cron": "*/20 * *",
        "seconds": 1200,
        "enabled": True,
    }

    body = rendered(client, staff)

    assert "5 minutes ago" in body
    assert "The beat looks stalled" not in body


def test_a_task_whose_interval_cannot_be_read_prints_its_age_and_says_so(
    client, staff, stub
):
    """The whole honesty rule: an old age with no readable interval is an age, not a stall."""
    stub.records["download_pending"] = [
        record("download_pending", ago=timedelta(days=9))
    ]
    stub.beat["download_pending"] = {
        "cron": "0 */3 1,3,5",
        "seconds": None,
        "enabled": True,
    }

    client.force_login(staff)
    response = client.get(reverse("ui:status"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "9 days ago" in body
    assert "the interval is not known here" in body
    assert "The beat looks stalled" not in body


def test_a_task_with_no_beat_row_is_not_called_stalled(client, staff, stub):
    stub.records["download_pending"] = [
        record("download_pending", ago=timedelta(days=9))
    ]
    stub.beat.pop("download_pending")

    body = rendered(client, staff)

    assert "9 days ago" in body
    assert "no row in the beat" in body
    assert "The beat looks stalled" not in body


def test_a_task_switched_off_in_the_beat_is_not_called_stalled(client, staff, stub):
    stub.records["download_pending"] = [
        record("download_pending", ago=timedelta(days=9))
    ]
    stub.beat["download_pending"] = {
        "cron": "*/20 * *",
        "seconds": 1200,
        "enabled": False,
    }

    body = rendered(client, staff)

    assert "switched off in the beat" in body
    assert "The beat looks stalled" not in body


# --- the read-only section -----------------------------------------------------------


def test_the_read_only_section_says_on_in_words(client, staff, stub, monkeypatch):
    monkeypatch.setenv(seatbelt.FLAG, "yes")

    body = rendered(client, staff)

    assert "Read-only mode is <strong>on</strong>" in body
    assert "every destructive route refuses with a 503" in body


def test_the_read_only_section_says_off_in_words(client, staff, stub):
    body = rendered(client, staff)

    assert "Read-only mode is <strong>off</strong>" in body


# --- no scripts, no leaked template syntax -------------------------------------------


def test_the_status_page_carries_no_script(client, staff, stub):
    body = rendered(client, staff)

    assert "<script" not in body


def test_no_unrendered_template_syntax_reaches_the_page(client, staff, stub):
    body = rendered(client, staff)

    assert "{#" not in body
    assert "{%" not in body


def test_the_template_uses_comment_tags_and_never_the_one_line_form():
    """`{# #}` is valid only on one line; the house rule is `{% comment %}` everywhere."""
    template = Path(
        settings.BASE_DIR, "ui", "templates", "ui", "status", "page.html"
    ).read_text(encoding="utf-8")

    assert "{#" not in template
    assert "<script" not in template
    assert "{% comment %}" in template


# --- the seatbelt, on the routes that remove -----------------------------------------

CONFIRMATIONS = (
    ("ui:gate_ignore", "ignore", gate.ACTION_IGNORE),
    ("ui:gate_delete", "delete", gate.ACTION_DELETE),
)


@pytest.mark.parametrize("route,effect,action", CONFIRMATIONS)
def test_every_confirmation_refuses_with_the_sentence_in_read_only_mode(
    client, staff, isolated, monkeypatch, caplog, route, effect, action
):
    monkeypatch.setenv(seatbelt.FLAG, "1")
    client.force_login(staff)

    with caplog.at_level(logging.WARNING):
        response = client.post(reverse(route, args=[VIDEO_ID]))
    body = response.content.decode()

    assert response.status_code == 503
    assert seatbelt.SENTENCE in body
    assert getattr(isolated, effect) == []
    lines = _audit_lines(caplog)
    assert len(lines) == 1, lines
    assert '"outcome": "refused"' in lines[0]
    assert f'"action": "{action}"' in lines[0]
    assert seatbelt.FLAG in lines[0]


@pytest.mark.parametrize("route", ["ui:gate_ignore_preview", "ui:gate_delete_preview"])
def test_the_previews_still_render_in_read_only_mode(
    client, staff, isolated, monkeypatch, route
):
    monkeypatch.setenv(seatbelt.FLAG, "1")
    client.force_login(staff)

    response = client.get(reverse(route, args=[VIDEO_ID]))

    assert response.status_code == 200
    assert "<script" not in response.content.decode()


def test_a_real_token_is_stopped_by_the_seatbelt_before_the_gate_sees_it(
    client, staff, isolated, monkeypatch, caplog
):
    """Order is the point: the 503 is not a token refusal wearing a different hat."""
    monkeypatch.setenv(seatbelt.FLAG, "1")
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_DELETE, gate.payload(VIDEO_ID))

    with caplog.at_level(logging.WARNING):
        response = client.post(
            reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
        )

    assert response.status_code == 503
    assert isolated.delete == []
    lines = _audit_lines(caplog)
    assert len(lines) == 1, lines
    assert "read-only mode" in lines[0]
    assert '"outcome": "confirmed"' not in lines[0]


def test_a_post_with_no_token_in_read_only_mode_is_a_503_and_not_a_gate_refusal(
    client, staff, isolated, monkeypatch
):
    """A request that would have been a 400 is a 503: the flag alone decides the answer."""
    monkeypatch.setenv(seatbelt.FLAG, "1")
    client.force_login(staff)

    response = client.post(reverse("ui:gate_ignore", args=[VIDEO_ID]))

    assert response.status_code == 503
    assert "must be previewed" not in response.content.decode()
    assert isolated.ignore == []


def test_the_console_still_answers_in_read_only_mode(client, staff, stub, monkeypatch):
    monkeypatch.setenv(seatbelt.FLAG, "1")
    client.force_login(staff)

    response = client.get(reverse("ui:status"))

    assert response.status_code == 200
    assert "Read-only mode is <strong>on</strong>" in response.content.decode()


def test_with_the_flag_off_a_confirmed_delete_still_happens(
    client, staff, isolated, monkeypatch
):
    """The seatbelt must not change the gate when it is off -- `test_gate.py` is the long form."""
    monkeypatch.setenv(seatbelt.FLAG, "0")
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_DELETE, gate.payload(VIDEO_ID))

    response = client.post(
        reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
    )

    assert response.status_code == 302
    assert isolated.delete == [VIDEO_ID]


def test_an_unknown_video_id_is_still_refused_by_the_seatbelt_first(
    client, staff, isolated, monkeypatch
):
    """`OTHER_ID` never existed here: read-only mode must not depend on the target."""
    monkeypatch.setenv(seatbelt.FLAG, "1")
    client.force_login(staff)

    response = client.post(reverse("ui:gate_ignore", args=[OTHER_ID]))

    assert response.status_code == 503
    assert isolated.ignore == []
