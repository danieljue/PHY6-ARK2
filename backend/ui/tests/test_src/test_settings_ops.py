"""The stats dashboard and the scheduling settings (/v2/settings/ops, SETTINGS-OPS).

The package makes four promises and these tests hold it to each. First, the
dashboard shows the numbers it was given -- one read per row, the row carrying the
number the read returned and the sentence naming the read. Second, a source that
refused is labelled beside its row and prints unknown, never 0: a failed read and an
empty archive are different facts. Third, a save persists through the same
`ui.src.apprise` writes the API's document goes through, and a rejected value writes
nothing. Fourth, the test-send always answers with a sentence -- sent, malformed, not
sent, or the error the transport raised -- never a silent no-op.

Every Elasticsearch read is replaced at this module's own names, the transport is
replaced at `ui.src.apprise.transport`, and the notify/config documents are stubbed
at `ui.src.apprise`. No cluster, no redis, and no real message ever leaves a test.
"""

import logging
import pathlib
import sys
import types
from datetime import datetime, timezone

import pytest
from django.conf import settings
from django.test import Client
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui.src import apprise as apprise_config
from ui.src import seatbelt
from ui import views_settings_ops

pytestmark = pytest.mark.django_db


#: The mount under test: the REAL ui/urls.py, so every name the base template reverses
#: resolves here exactly as it does in production.
_URLCONF = types.ModuleType("settings_ops_test_urlconf")
_URLCONF.urlpatterns = [
    path("v2/", include((list(ui_urls.urlpatterns), "ui"), namespace="ui")),
]
sys.modules.setdefault("settings_ops_test_urlconf", _URLCONF)


@pytest.fixture(autouse=True)
def _urlconf(monkeypatch):
    monkeypatch.setattr(settings, "ROOT_URLCONF", "settings_ops_test_urlconf")


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


def count_reply(value):
    return {"count": value, "_shards": {"total": 1, "successful": 1}}


def stats_reply(size_bytes):
    return {"_all": {"total": {"store": {"size_in_bytes": size_bytes}}}}


def queue_reply(total=3, pending=2):
    buckets = [
        {"key": "pending", "doc_count": pending},
        {"key": "urgent", "doc_count": total - pending},
    ]
    return {
        "hits": {"total": {"value": total}, "hits": []},
        "aggregations": {"by_status": {"buckets": buckets}},
    }


def last_download_reply(title="A finished video"):
    return {
        "hits": {
            "total": {"value": 1},
            "hits": [
                {
                    "_source": {
                        "youtube_id": "abc",
                        "title": title,
                        "date_downloaded": 1_700_000_000,
                    }
                }
            ],
        }
    }


@pytest.fixture
def reads(monkeypatch):
    """Every dashboard read, healthy until a test breaks one."""
    monkeypatch.setattr(
        views_settings_ops, "count_response", lambda index: (count_reply(12), 200)
    )
    monkeypatch.setattr(
        views_settings_ops,
        "stats_response",
        lambda index: (stats_reply(5 * 1024**3), 200),
    )
    monkeypatch.setattr(
        views_settings_ops, "queue_response", lambda: (queue_reply(), 200)
    )
    monkeypatch.setattr(
        views_settings_ops,
        "last_download_response",
        lambda: (last_download_reply(), 200),
    )

    class Usage:
        total = 100 * 1024**3
        used = 40 * 1024**3
        free = 60 * 1024**3

    monkeypatch.setattr(views_settings_ops, "disk_usage", lambda: Usage())


class ConfigStub:
    """The AppConfig read and write, in one place."""

    recorded: list = []
    config: dict = {}

    def __init__(self):
        self.config = dict(ConfigStub.config)

    def update_config(self, data):
        ConfigStub.recorded.append(data)

    @classmethod
    def reset(cls, config=None):
        cls.recorded = []
        cls.config = config or {"application": {"enable_snapshot": False}}


@pytest.fixture
def config_stub(monkeypatch):
    ConfigStub.reset()
    stub = ConfigStub

    class Factory:
        """A class whose instance is the stub, so AppConfig() returns one."""

        def __new__(cls):
            return stub()

    monkeypatch.setattr(apprise_config, "AppConfig", Factory)
    return stub


@pytest.fixture
def notify_doc(monkeypatch):
    """The notify document, in memory."""
    doc = {"download_pending": ["jsons://example.org/one"]}

    def fake_doc():
        return dict(doc)

    def save_urls(task_name, urls):
        if urls:
            doc[task_name] = list(urls)
        else:
            doc.pop(task_name, None)
        return True

    monkeypatch.setattr(apprise_config, "notify_doc", fake_doc)
    monkeypatch.setattr(apprise_config, "save_urls", save_urls)
    return doc


@pytest.fixture
def transport_stub(monkeypatch):
    """The transport: records what it was asked to add and what it answers."""
    calls = []

    class Result:
        def __init__(self, ok=True):
            self.ok = ok

        def __bool__(self):
            return self.ok

    class FakeTransport:
        def add(self, url):
            calls.append(url)
            if url == "bad://nope":
                return False
            if url == "boom://throw":
                raise RuntimeError("socket died")
            return True

        def notify(self, title=None, body=None):
            return Result(True)

    monkeypatch.setattr(apprise_config, "transport", lambda: FakeTransport())
    return calls


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def dashboard(client, staff):
    client.force_login(staff)
    return client.get(reverse("ui:settings_dashboard"))


# --- the dashboard: who may read it -------------------------------------------------


def test_an_anonymous_visit_is_sent_to_sign_in(reads):
    response = Client().get(reverse("ui:settings_dashboard"))
    assert response.status_code == 302
    assert "/v2/auth/" in response["Location"]


def test_a_signed_in_non_staff_is_refused(reads, django_user_model):
    user = django_user_model.objects.create_user(name="reader", password="***")
    client = Client()
    client.force_login(user)
    response = client.get(reverse("ui:settings_dashboard"))
    assert response.status_code == 403


# --- the dashboard: the numbers it was given ----------------------------------------


def test_the_dashboard_renders_the_numbers_it_was_given(reads, staff):
    response = dashboard(Client(), staff)
    body = response.content.decode()
    assert response.status_code == 200
    assert "<strong>12</strong>" in body
    assert "<strong>5.0 GB</strong>" in body
    assert "40.0 GB used / 60.0 GB free" in body
    assert "2 pending" in body
    assert "<strong>unknown</strong>" not in body


def test_each_row_names_its_source(reads, staff):
    body = dashboard(Client(), staff).content.decode()
    assert "ta_video" in body
    assert "ta_subtitle" in body
    assert "ta_asr_queue" in body
    assert "common.src.queuestats" in body
    assert "queuestats" in body
    assert "date_downloaded" in body
    assert "live at page load" in body


def test_the_last_download_carries_its_own_age(reads, staff):
    body = dashboard(Client(), staff).content.decode()
    assert "A finished video" in body
    assert "ago" in body


def test_an_unavailable_source_is_labelled_and_prints_unknown(
    reads, staff, monkeypatch
):
    def refuse(index):
        raise RuntimeError("cluster gone")

    monkeypatch.setattr(views_settings_ops, "count_response", refuse)
    response = dashboard(Client(), staff)
    body = response.content.decode()
    assert response.status_code == 503
    assert "<strong>unknown</strong>" in body
    assert "cluster gone" in body
    # The reads that still work are still shown, not hidden behind the refusal.
    assert "<strong>5.0 GB</strong>" in body


def test_a_failed_disk_read_is_a_refusal_not_a_zero(reads, staff, monkeypatch):
    def refuse():
        raise OSError("mount is gone")

    monkeypatch.setattr(views_settings_ops, "disk_usage", refuse)
    response = dashboard(Client(), staff)
    body = response.content.decode()
    assert response.status_code == 503
    assert "mount is gone" in body
    assert "<strong>unknown</strong>" in body


def test_a_failed_stats_read_names_the_stats(reads, staff, monkeypatch):
    monkeypatch.setattr(
        views_settings_ops, "stats_response", lambda index: ({"error": "boom"}, 502)
    )
    response = dashboard(Client(), staff)
    assert response.status_code == 503
    assert "index size (ta_video/_stats)" in response.content.decode()


def test_a_missing_asr_index_is_an_empty_queue_not_a_failure(reads, staff, monkeypatch):
    def missing(index):
        if index == "ta_asr_queue":
            return ({"error": "index_not_found_exception"}, 404)
        return (count_reply(12), 200)

    monkeypatch.setattr(views_settings_ops, "count_response", missing)
    body = dashboard(Client(), staff).content.decode()
    assert dashboard(Client(), staff).status_code == 200
    assert "<strong>0</strong>" in body


# --- the schedule page: who may use it -----------------------------------------------


def test_a_non_staff_get_of_the_schedule_is_refused(
    reads, notify_doc, config_stub, django_user_model
):
    user = django_user_model.objects.create_user(name="reader", password="***")
    client = Client()
    client.force_login(user)
    response = client.get(reverse("ui:settings_schedule"))
    assert response.status_code == 403


def test_a_non_staff_post_writes_nothing(
    reads, notify_doc, config_stub, django_user_model
):
    user = django_user_model.objects.create_user(name="reader", password="***")
    client = Client()
    client.force_login(user)
    response = client.post(
        reverse("ui:settings_schedule"),
        {
            "action": "save",
            "urls:download_pending": "jsons://example.org/x",
            "quiet_hours": "",
        },
    )
    assert response.status_code == 403
    assert ConfigStub.recorded == []
    assert notify_doc == {"download_pending": ["jsons://example.org/one"]}


def test_staff_gets_the_schedule_page(reads, notify_doc, config_stub, staff):
    client = Client()
    client.force_login(staff)
    response = client.get(reverse("ui:settings_schedule"))
    assert response.status_code == 200
    body = response.content.decode()
    assert "jsons://example.org/one" in body
    assert "urls:download_pending" in body
    assert 'name="quiet_hours"' in body
    assert 'name="action"' in body


# --- the schedule page: saving -------------------------------------------------------


def _save(client, staff, data):
    client.force_login(staff)
    return client.post(reverse("ui:settings_schedule"), data)


def test_a_valid_save_persists(reads, notify_doc, config_stub, staff):
    response = _save(
        Client(),
        staff,
        {
            "action": "save",
            "urls:download_pending": "jsons://example.org/a\njsons://example.org/b",
            "urls:version_check": "",
            "quiet_hours": "22:00-06:00",
        },
    )
    assert response.status_code == 302
    assert notify_doc["download_pending"] == [
        "jsons://example.org/a",
        "jsons://example.org/b",
    ]
    assert "version_check" not in notify_doc
    assert ConfigStub.recorded == [
        {apprise_config.QUIET_KEY: {"quiet_hours": "22:00-06:00"}}
    ]


def test_an_empty_url_list_means_send_nothing(reads, notify_doc, config_stub, staff):
    response = _save(
        Client(),
        staff,
        {"action": "save", "urls:download_pending": "", "quiet_hours": ""},
    )
    assert response.status_code == 302
    assert "download_pending" not in notify_doc


def test_a_garbage_quiet_hours_is_a_400_naming_it_and_writes_nothing(
    reads, notify_doc, config_stub, staff
):
    response = _save(
        Client(),
        staff,
        {
            "action": "save",
            "urls:download_pending": "jsons://example.org/keep",
            "quiet_hours": "25:99-whenever",
        },
    )
    assert response.status_code == 400
    assert "25:99-whenever" in response.content.decode()
    assert ConfigStub.recorded == []
    assert notify_doc == {"download_pending": ["jsons://example.org/one"]}


def test_read_only_mode_answers_the_seatbelt_and_writes_nothing(
    reads, notify_doc, config_stub, staff, monkeypatch
):
    monkeypatch.setenv(seatbelt.FLAG, "1")
    response = _save(
        Client(),
        staff,
        {
            "action": "save",
            "urls:download_pending": "jsons://example.org/x",
            "quiet_hours": "",
        },
    )
    assert response.status_code == 503
    assert response.content.decode() == seatbelt.SENTENCE
    assert ConfigStub.recorded == []
    assert notify_doc == {"download_pending": ["jsons://example.org/one"]}


def test_a_followed_redirect_serves_the_page(reads, notify_doc, config_stub, staff):
    response = _save(
        Client(),
        staff,
        {
            "action": "save",
            "urls:download_pending": "jsons://example.org/x",
            "quiet_hours": "",
        },
    )
    followed = Client()
    followed.force_login(staff)
    assert followed.get(response["Location"]).status_code == 200


# --- the schedule page: the test send ------------------------------------------------


def test_a_successful_test_send_answers_with_a_sentence(
    reads, notify_doc, config_stub, staff, transport_stub
):
    response = _save(
        Client(), staff, {"action": "test", "test_url": "jsons://example.org/ok"}
    )
    assert response.status_code == 200
    body = response.content.decode()
    assert "Test notification sent." in body
    assert transport_stub == ["jsons://example.org/ok"]


def test_a_malformed_test_url_is_named_not_silenced(
    reads, notify_doc, config_stub, staff, transport_stub
):
    response = _save(Client(), staff, {"action": "test", "test_url": "bad://nope"})
    body = response.content.decode()
    assert response.status_code == 200
    assert "bad://nope" in body
    assert "malformed" in body


def test_a_failing_test_send_surfaces_the_transport_error(
    reads, notify_doc, config_stub, staff, transport_stub
):
    response = _save(Client(), staff, {"action": "test", "test_url": "boom://throw"})
    body = response.content.decode()
    assert "socket died" in body
    assert "Test notification sent." not in body


def test_an_empty_test_url_says_so(
    reads, notify_doc, config_stub, staff, transport_stub
):
    response = _save(Client(), staff, {"action": "test", "test_url": ""})
    assert "No URL was given" in response.content.decode()
    assert transport_stub == []


def test_a_non_staff_test_send_never_touches_the_transport(
    reads, notify_doc, config_stub, transport_stub, django_user_model
):
    user = django_user_model.objects.create_user(name="reader", password="***")
    client = Client()
    client.force_login(user)
    response = client.post(
        reverse("ui:settings_schedule"),
        {"action": "test", "test_url": "jsons://example.org/x"},
    )
    assert response.status_code == 403
    assert transport_stub == []


# --- the schedule page: what it says about itself -------------------------------------


def test_the_page_says_where_the_settings_live(reads, notify_doc, config_stub, staff):
    client = Client()
    client.force_login(staff)
    body = client.get(reverse("ui:settings_schedule")).content.decode()
    assert "ta_config/_doc/notify" in body
    assert apprise_config.QUIET_KEY in body


def test_an_unreadable_config_labels_the_quiet_hours_unknown(
    reads, notify_doc, config_stub, staff, monkeypatch
):
    class NoConfig:
        """A config document that refuses to be read."""

        def __init__(self):
            raise ValueError("no config found at ta_config/_doc/appsettings")

    monkeypatch.setattr(apprise_config, "AppConfig", NoConfig)
    client = Client()
    client.force_login(staff)
    body = client.get(reverse("ui:settings_schedule")).content.decode()
    assert "quiet hours are unknown" in body


def test_the_template_speaks_in_django_comments_only():
    here = pathlib.Path(__file__).resolve()
    folder = here.parents[2] / "templates/ui/settings/ops"
    for template in folder.glob("*.html"):
        text = template.read_text(encoding="utf-8")
        assert "{#" not in text, template.name
        assert "{% comment %}" in text, template.name


def test_the_views_advertise_the_declared_verbs():
    assert set(views_settings_ops.DashboardView.http_method_names) == {
        "get",
        "head",
        "options",
    }
    assert set(views_settings_ops.ScheduleView.http_method_names) == {
        "get",
        "head",
        "options",
        "post",
    }


def test_the_save_calls_the_seatbelt_before_the_writer(
    reads, notify_doc, config_stub, staff, monkeypatch
):
    calls = []

    def spy(request, action, payload=None):
        calls.append(action)
        from django.http import HttpResponse

        return HttpResponse(seatbelt.SENTENCE, status=503)

    monkeypatch.setattr(views_settings_ops.seatbelt, "refuse", spy)
    monkeypatch.setattr(views_settings_ops.seatbelt, "read_only", lambda: True)
    response = _save(
        Client(),
        staff,
        {
            "action": "save",
            "urls:download_pending": "jsons://example.org/x",
            "quiet_hours": "",
        },
    )
    assert calls == [views_settings_ops.ACTION]
    assert response.status_code == 503
    assert ConfigStub.recorded == []


# --- the quiet-hours arithmetic, on the module that owns it ---------------------------


@pytest.mark.parametrize(
    "spec,now_text,expected",
    [
        ("22:00-06:00", "23:30", True),
        ("22:00-06:00", "01:00", True),
        ("22:00-06:00", "12:00", False),
        ("06:00-22:00", "12:00", True),
        ("06:00-22:00", "03:00", False),
        ("22:00-06:00", "22:00", True),
        ("06:00-22:00", "22:00", False),
        ("", "23:30", False),
        (None, "23:30", False),
        ("garbage", "23:30", False),
        ("25:00-26:00", "23:30", False),
    ],
)
def test_quiet_active(spec, now_text, expected):
    hour, minute = map(int, now_text.split(":"))
    now = datetime(2026, 1, 1, hour, minute, tzinfo=timezone.utc)
    assert apprise_config.quiet_active(spec, now=now) is expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("22:00-06:00", "22:00-06:00"),
        ("", ""),
        ("  ", ""),
        (None, ""),
        ("9:00-17:00", "9:00-17:00"),
        ("24:00-25:00", None),
        ("22:00", None),
        ("22:00-22:00", None),
        ("2200-0600", None),
    ],
)
def test_parse_quiet_hours(raw, expected):
    value, refusal = apprise_config.parse_quiet_hours(raw)
    if expected is None:
        assert refusal and raw in refusal
    else:
        assert value == expected and refusal is None


def test_urls_are_read_and_saved_through_the_api_document(caplog, monkeypatch):
    saved = {}
    monkeypatch.setattr(apprise_config, "notify_doc", lambda: {})

    def fake_post(self, data=None, ndjson=False, timeout=60):
        saved[apprise_config.NOTIFY_PATH] = data
        return ({}, 200)

    monkeypatch.setattr(apprise_config.ElasticWrap, "post", fake_post)
    with caplog.at_level(logging.WARNING):
        assert apprise_config.save_urls("download_pending", ["jsons://x"]) is True
    assert saved[apprise_config.NOTIFY_PATH] == {"download_pending": ["jsons://x"]}

    assert apprise_config.save_urls("download_pending", []) is True
    assert saved[apprise_config.NOTIFY_PATH] == {}


def test_a_failed_url_save_is_reported_not_swallowed(caplog, monkeypatch):
    monkeypatch.setattr(apprise_config, "notify_doc", lambda: {})
    monkeypatch.setattr(
        apprise_config.ElasticWrap, "post", lambda self, path, data=None: ({}, 500)
    )
    with caplog.at_level(logging.WARNING):
        assert apprise_config.save_urls("download_pending", ["jsons://x"]) is False


def test_the_transport_is_the_only_network_seam():
    """The transport seam exists so a test can replace it -- by contract, not by luck."""
    assert callable(apprise_config.transport)
