"""The transcript settings page (/v2/asr/settings/).

The page makes three promises and these tests hold it to all of them. First, that it
shows only knobs that take effect: the caption keys are read per video by
`video/src/subtitle.py` through a fresh `AppConfig()`, and the pause between
subtitle fetches is read when `download/src/yt_dlp_base.py` builds its yt-dlp
options, so the page writes all four through `AppConfig().update_config` and says
so -- and everything else is named, valued, and given the restart sentence without
an input. The pause tests assert on the options dict the real `YtWrap` builds, not
on a stand-in for the clamp. Second, that a write is either honest or absent: a
valid POST writes and redirects, a garbage value is a 400 naming the value
with nothing written, and read-only mode answers the seatbelt's 503 with the writer
untouched. Third, that the refusals are loud: a failed read is a 503 naming the read,
never a page of zeros.

Both queue reads are replaced at the view module level, as `test_asr.py` does; the
config read and the writer are replaced at this module's own names. No cluster, no
Elasticsearch, no restart.
"""

import logging
import pathlib
import sys
import types

import pytest
from django.conf import settings
from django.test import Client
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui import views_asr, views_asr_settings
from ui.src import seatbelt

pytestmark = pytest.mark.django_db


#: The mount under test. It used to be a hardcoded list of sibling routes, because ui/urls.py
#: could not be imported while the policy allow-list entry was the integrator's to add: the
#: audit refuses to load a URLconf it has not named. That entry exists now, so this mounts the
#: REAL ui/urls.py -- which means every name the base template reverses resolves here exactly
#: as it does in production, instead of the list drifting one nav item behind (which is what
#: broke these tests the moment a new nav link landed).
_URLCONF = types.ModuleType("asr_settings_test_urlconf")
_URLCONF.urlpatterns = [
    path("v2/", include((list(ui_urls.urlpatterns), "ui"), namespace="ui")),
]
sys.modules.setdefault("asr_settings_test_urlconf", _URLCONF)


@pytest.fixture(autouse=True)
def _urlconf(monkeypatch):
    monkeypatch.setattr(settings, "ROOT_URLCONF", "asr_settings_test_urlconf")


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


def queue_reply(by_status=None, waiting=None):
    """A queue search response shaped like `asrstatus.shape_queue` expects."""
    by_status = by_status or {"requested": 2, "done": 5}
    waiting_hits = []
    if waiting is not None:
        waiting_hits = [{"_source": {"youtube_id": "abc", "requested_at": waiting}}]
    return {
        "hits": {
            "total": {"value": sum(by_status.values())},
            "hits": [],
        },
        "aggregations": {
            "by_status": {
                "buckets": [
                    {"key": key, "doc_count": count} for key, count in by_status.items()
                ]
            },
            "oldest_waiting": {
                "doc_count": len(waiting_hits),
                "oldest": {"value": None},
                "row": {"hits": {"hits": waiting_hits}},
            },
            "oldest_claimed": {
                "doc_count": 0,
                "oldest": {"value": None},
                "rows": {"hits": {"hits": []}},
            },
        },
    }


def work_reply(count):
    return {"hits": {"total": {"value": count}, "hits": []}}


class ConfigStub:
    """The config read and the write, in one place. `recorded` holds every write."""

    recorded: list = []

    def __init__(self):
        self.config = {
            "downloads": {
                "subtitle": "en, de",
                "subtitle_source": "user",
                "subtitle_index": False,
                "sleep_subtitles": 3,
            }
        }

    def update_config(self, data):
        ConfigStub.recorded.append(data)

    def patch(self, monkeypatch):
        stub = self

        class Factory:
            """A class whose instance is the stub, so AppConfig() returns one."""

            def __new__(cls):
                return stub

        monkeypatch.setattr(views_asr_settings, "AppConfig", Factory)


@pytest.fixture
def config_stub(monkeypatch):
    ConfigStub.recorded = []
    stub = ConfigStub()
    stub.patch(monkeypatch)
    return stub


@pytest.fixture
def reads(monkeypatch):
    """Both queue reads, healthy until a test breaks one."""
    monkeypatch.setattr(
        views_asr, "queue_response", lambda: (queue_reply(waiting=None), 200)
    )
    monkeypatch.setattr(views_asr, "work_response", lambda: (work_reply(4242), 200))


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def page(client, staff):
    client.force_login(staff)
    return client.get(reverse("ui:asr_settings"))


# --- who may see and use the page -------------------------------------------------


def test_an_anonymous_visit_is_sent_to_sign_in(reads, config_stub):
    response = Client().get(reverse("ui:asr_settings"))
    assert response.status_code == 302
    assert "/v2/auth/" in response["Location"]


def test_a_signed_in_non_staff_gets_403_not_the_page(
    reads, config_stub, django_user_model
):
    user = django_user_model.objects.create_user(name="reader", password="***")
    client = Client()
    client.force_login(user)
    response = client.get(reverse("ui:asr_settings"))
    assert response.status_code == 403


def test_a_non_staff_post_writes_nothing(reads, config_stub, django_user_model):
    user = django_user_model.objects.create_user(name="reader", password="***")
    client = Client()
    client.force_login(user)
    response = client.post(reverse("ui:asr_settings"), {"subtitle": "fr"})
    assert response.status_code == 403
    assert ConfigStub.recorded == []


def test_staff_gets_the_page(reads, config_stub, staff):
    response = page(Client(), staff)
    assert response.status_code == 200


# --- what the page renders --------------------------------------------------------


def _content(client, staff):
    return page(client, staff).content.decode()


def test_each_writable_knob_is_shown_with_value_and_origin(reads, config_stub, staff):
    body = _content(Client(), staff)
    assert "en, de" in body
    assert "user" in body
    assert "config document ta_config/_doc/appsettings" in body
    for key in views_asr_settings.WRITABLE_KEYS:
        assert f'name="{key}"' in body


def test_each_read_only_knob_is_named_with_the_restart_sentence(
    reads, config_stub, staff, monkeypatch
):
    monkeypatch.setenv(seatbelt.FLAG, "1")
    body = _content(Client(), staff)
    assert seatbelt.FLAG in body
    assert "(not set)" not in body
    assert body.count("takes effect on the next restart") >= 3
    assert "The transcription tool" in body
    assert "not readable from this application" in body
    assert "STALE_CLAIM_SECONDS" in body
    assert "30 minutes" in body


def test_read_only_knobs_render_no_input(reads, config_stub, staff):
    body = _content(Client(), staff)
    for name in (
        seatbelt.FLAG,
        "Transcription tool configuration",
        "Stale-claim threshold",
    ):
        assert f'name="{name}"' not in body
    assert '<input id="id_subtitle"' in body
    assert 'name="subtitle_index"' in body
    assert body.count("<select") == 1


def test_the_queue_numbers_sit_on_the_same_screen(reads, config_stub, staff):
    body = _content(Client(), staff)
    assert "ta_asr_queue" in body
    assert "4242" in body
    for status in ("requested", "claimed", "done", "error", "no-speech"):
        assert f">{status}<" in body


def test_an_unreadable_waiting_stamp_says_unknown_not_zero(reads, config_stub, staff):
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            views_asr,
            "queue_response",
            lambda: (queue_reply(waiting="not a stamp"), 200),
        )
        body = _content(Client(), staff)
    finally:
        monkeypatch.undo()
    assert "unknown" in body
    assert "<strong>0" not in body


def test_the_page_carries_no_script(reads, config_stub, staff):
    assert "<script" not in _content(Client(), staff).lower()


def test_the_template_speaks_in_django_comments_only():
    # Resolved from this file, not the working directory. The cwd-relative version only
    # passed because pytest was started inside backend/; run from the repo root it failed with
    # FileNotFoundError, which is the sort of "pass" that hides a test that never read the file
    # it claims to check.
    here = pathlib.Path(__file__).resolve()
    template = here.parents[2] / "templates/ui/asr/settings.html"
    text = template.read_text(encoding="utf-8")
    assert "{#" not in text
    assert "{% comment %}" in text


# --- the pause the downloader actually reads ---------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        (-5, 0),
        (999, 30),
        ("7", 7),
        (0, 0),
        (30, 30),
        (None, 3),
        ("", 3),
        ("abc", 3),
    ],
)
def test_the_pause_clamps_and_defaults(raw, expected):
    from download.src.yt_dlp_base import sleep_subtitles as pause

    assert pause(raw) == expected


def test_an_unparseable_pause_is_reported_as_such(caplog):
    from download.src.yt_dlp_base import sleep_subtitles as pause

    with caplog.at_level(logging.WARNING):
        assert pause("abc") == 3
    assert "'abc'" in caplog.text


def _built_options(monkeypatch, pause_value):
    """The options dict the real YtWrap builds, with only the Redis cookie read
    stubbed out (no cluster)."""
    from download.src import yt_dlp_base

    class Redis:
        def get_message_str(self, _key):
            return ""

    monkeypatch.setattr(yt_dlp_base, "RedisArchivist", Redis)
    downloads = {"cookie_import": False}
    if pause_value is not None:
        downloads["sleep_subtitles"] = pause_value
    wrap = yt_dlp_base.YtWrap({"quiet": True}, config={"downloads": downloads})
    return wrap.obs


def test_the_built_yt_dlp_options_carry_the_configured_pause(monkeypatch):
    assert _built_options(monkeypatch, "9")["sleep_subtitles"] == 9


def test_an_unset_pause_builds_the_default(monkeypatch):
    assert _built_options(monkeypatch, None)["sleep_subtitles"] == 3


def test_an_unreadable_pause_builds_the_default(monkeypatch):
    assert _built_options(monkeypatch, "abc")["sleep_subtitles"] == 3


def test_the_pause_changes_nothing_else_in_the_options(monkeypatch):
    from download.src import yt_dlp_base

    obs = _built_options(monkeypatch, "9")
    expected = dict(
        yt_dlp_base.YtWrap.OBS_BASE,
        sleep_subtitles=9,
        quiet=True,
        cookiefile=obs["cookiefile"],
        extractor_args={"youtubepot-bgutilhttp": {"disable": ["True"]}},
    )
    assert obs == expected


# --- the pause on the page ---------------------------------------------------------


def test_the_pause_is_a_real_input_with_its_origin(reads, config_stub, staff):
    body = _content(Client(), staff)
    assert '<input id="id_sleep_subtitles"' in body
    assert 'name="sleep_subtitles"' in body
    assert "downloads.sleep_subtitles" in body
    assert "The pause in seconds between subtitle requests" in body


def test_the_page_still_carries_no_inert_note(reads, config_stub, staff):
    assert "inert" not in _content(Client(), staff).lower()


def test_a_saved_garbage_pause_says_what_is_in_force(reads, config_stub, staff):
    config_stub.config["downloads"]["sleep_subtitles"] = "abc"
    body = _content(Client(), staff)
    assert "not what the downloader is using" in body
    assert "falls back to 3 seconds" in body


# --- writes -----------------------------------------------------------------------


def _post(client, staff, data):
    client.force_login(staff)
    return client.post(reverse("ui:asr_settings"), data)


def test_a_valid_post_writes_and_redirects(reads, config_stub, staff):
    response = _post(
        Client(),
        staff,
        {"subtitle": "en, fr", "subtitle_source": "auto", "subtitle_index": "on"},
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("ui:asr_settings")
    assert ConfigStub.recorded == [
        {
            "downloads": {
                "subtitle": "en, fr",
                "subtitle_source": "auto",
                "subtitle_index": True,
            }
        }
    ]


def test_an_empty_caption_list_writes_none(reads, config_stub, staff):
    data = {"subtitle": "", "subtitle_source": "", "subtitle_index": ""}
    response = _post(Client(), staff, data)
    assert response.status_code == 302
    write = ConfigStub.recorded[0]["downloads"]
    assert write["subtitle"] is None
    assert write["subtitle_source"] is None
    assert write["subtitle_index"] is False


def test_a_followed_redirect_serves_the_page(reads, config_stub, staff):
    response = _post(
        Client(),
        staff,
        {"subtitle": "en", "subtitle_source": "user", "subtitle_index": "off"},
    )
    followed = Client()
    followed.force_login(staff)
    assert followed.get(response["Location"]).status_code == 200


def test_a_garbage_language_value_is_a_400_naming_it_and_writes_nothing(
    reads, config_stub, staff
):
    data = {
        "subtitle": "en; rm -rf /",
        "subtitle_source": "user",
        "subtitle_index": "on",
    }
    response = _post(Client(), staff, data)
    assert response.status_code == 400
    assert "en; rm -rf /" in response.content.decode()
    assert ConfigStub.recorded == []


def test_a_garbage_source_value_is_a_400_and_writes_nothing(reads, config_stub, staff):
    response = _post(
        Client(),
        staff,
        {"subtitle": "en", "subtitle_source": "both", "subtitle_index": "on"},
    )
    assert response.status_code == 400
    assert "both" in response.content.decode()
    assert ConfigStub.recorded == []


def test_a_garbage_index_value_is_a_400_and_writes_nothing(reads, config_stub, staff):
    response = _post(
        Client(),
        staff,
        {"subtitle": "en", "subtitle_source": "user", "subtitle_index": "maybe"},
    )
    assert response.status_code == 400
    assert "maybe" in response.content.decode()
    assert ConfigStub.recorded == []


def test_a_garbage_sleep_value_is_a_400_and_writes_nothing(reads, config_stub, staff):
    response = _post(
        Client(),
        staff,
        {
            "sleep_subtitles": "abc",
            "subtitle": "en",
            "subtitle_source": "user",
            "subtitle_index": "on",
        },
    )
    assert response.status_code == 400
    assert "abc" in response.content.decode()
    assert ConfigStub.recorded == []


def test_an_out_of_range_sleep_value_is_a_400_and_writes_nothing(
    reads, config_stub, staff
):
    response = _post(Client(), staff, {"sleep_subtitles": "99"})
    assert response.status_code == 400
    assert "99" in response.content.decode()
    assert ConfigStub.recorded == []


def test_a_number_sleep_value_is_stored(reads, config_stub, staff):
    response = _post(Client(), staff, {"sleep_subtitles": "7"})
    assert response.status_code == 302
    assert ConfigStub.recorded == [{"downloads": {"sleep_subtitles": 7}}]


def test_an_unknown_key_is_a_400_naming_it(reads, config_stub, staff):
    response = _post(
        Client(),
        staff,
        {
            "sleep_interval": "5",
            "subtitle": "en",
            "subtitle_source": "user",
            "subtitle_index": "on",
        },
    )
    assert response.status_code == 400
    assert "sleep_interval" in response.content.decode()
    assert ConfigStub.recorded == []


def test_read_only_mode_answers_the_503_sentence_and_writes_nothing(
    reads, config_stub, staff, monkeypatch
):
    monkeypatch.setenv(seatbelt.FLAG, "1")
    response = _post(
        Client(),
        staff,
        {"subtitle": "en", "subtitle_source": "user", "subtitle_index": "on"},
    )
    assert response.status_code == 503
    assert response.content.decode() == seatbelt.SENTENCE
    assert ConfigStub.recorded == []


def test_csrf_is_enforced_and_a_tokenless_post_writes_nothing(
    reads, config_stub, staff
):
    client = Client(enforce_csrf_checks=True)
    response = _post(
        client,
        staff,
        {"subtitle": "en", "subtitle_source": "user", "subtitle_index": "on"},
    )
    assert response.status_code == 403
    assert ConfigStub.recorded == []


def test_the_page_gets_a_csrf_token(reads, config_stub, staff):
    assert "csrfmiddlewaretoken" in _content(Client(), staff)


# --- failed reads -----------------------------------------------------------------


def test_a_broken_queue_read_is_a_503_naming_the_queue(config_stub, staff, monkeypatch):
    monkeypatch.setattr(views_asr, "queue_response", lambda: ({"error": "boom"}, 503))
    monkeypatch.setattr(views_asr, "work_response", lambda: (work_reply(1), 200))
    response = page(Client(), staff)
    assert response.status_code == 503
    assert "queue (ta_asr_queue)" in response.content.decode()


def test_a_broken_work_read_is_a_503_naming_the_video_index(
    config_stub, staff, monkeypatch
):
    monkeypatch.setattr(views_asr, "queue_response", lambda: (queue_reply(), 200))
    monkeypatch.setattr(views_asr, "work_response", lambda: ({"error": "boom"}, 502))
    response = page(Client(), staff)
    assert response.status_code == 503
    assert "work left (ta_video)" in response.content.decode()


def test_a_raising_queue_read_is_a_503_not_a_crash(config_stub, staff, monkeypatch):
    def refuse():
        raise RuntimeError("cluster gone")

    monkeypatch.setattr(views_asr, "queue_response", refuse)
    monkeypatch.setattr(views_asr, "work_response", lambda: (work_reply(1), 200))
    response = page(Client(), staff)
    assert response.status_code == 503
    assert "cluster gone" in response.content.decode()


def test_a_broken_config_read_is_a_503_naming_the_document(
    config_stub, staff, monkeypatch
):
    monkeypatch.setattr(views_asr, "queue_response", lambda: (queue_reply(), 200))
    monkeypatch.setattr(views_asr, "work_response", lambda: (work_reply(1), 200))

    def no_config():
        raise ValueError("no config found at ta_config/_doc/appsettings")

    monkeypatch.setattr(views_asr_settings, "config_response", no_config)
    response = page(Client(), staff)
    assert response.status_code == 503
    assert "config read (ta_config/_doc/appsettings)" in response.content.decode()


# --- the policy the integrator will allow-list ------------------------------------


def test_the_view_advertises_no_destructive_verb():
    assert set(views_asr_settings.AsrSettingsView.http_method_names) == {
        "get",
        "head",
        "options",
        "post",
    }


def test_the_post_calls_the_seatbelt_before_the_writer(
    reads, config_stub, staff, monkeypatch
):
    calls = []
    monkeypatch.setattr(views_asr_settings.seatbelt, "read_only", lambda: True)

    def spy(request, action, payload=None):
        calls.append(action)
        from django.http import HttpResponse

        return HttpResponse(seatbelt.SENTENCE, status=503)

    monkeypatch.setattr(views_asr_settings.seatbelt, "refuse", spy)
    response = _post(
        Client(),
        staff,
        {"subtitle": "en", "subtitle_source": "user", "subtitle_index": "on"},
    )
    assert calls == [views_asr_settings.ACTION]
    assert response.status_code == 503
    assert ConfigStub.recorded == []
