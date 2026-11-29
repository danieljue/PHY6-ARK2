"""The application settings and per-user settings pages (/v2/settings/, /user/).

The package makes four promises and these tests hold it to each. First, that it
shows the same document the API shows: the application page reads
`ta_config/_doc/appsettings` through `AppConfig()` and the user page reads
`ta_config/_doc/user_<id>` through `UserConfig`, and every writable field is on
its page with its current value and where it lives. Second, that a write is
honest: a valid POST writes through the same `update_config` the API uses and
redirects, and the re-read carries the value -- the round trip. Third, that a
rejected write is absent: an invalid POST answers 200, names the value, renders
no traceback, and the stored value comes back unchanged. Fourth, that the doors
are right: a non-staff user is refused on the application page, the user page
gives an account only its own document, and read-only mode answers the seatbelt's
503 with the writer untouched.

Both writers and both reads are replaced at this module's own names. No cluster,
no Elasticsearch, no restart.
"""

import pathlib
import re
import sys
import types

import pytest
from django.conf import settings
from django.test import Client
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui import views_settings_app
from ui.src import appsettings, seatbelt

pytestmark = pytest.mark.django_db


#: The mount under test: the REAL ui/urls.py, so every name the base template
#: reverses resolves here exactly as it does in production.
_URLCONF = types.ModuleType("settings_app_test_urlconf")
_URLCONF.urlpatterns = [
    path("v2/", include((list(ui_urls.urlpatterns), "ui"), namespace="ui")),
]
sys.modules.setdefault("settings_app_test_urlconf", _URLCONF)


@pytest.fixture(autouse=True)
def _urlconf(monkeypatch):
    monkeypatch.setattr(settings, "ROOT_URLCONF", "settings_app_test_urlconf")


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


class AppConfigStub:
    """The config read and the write, in one place. `recorded` holds every write."""

    recorded: list = []

    def __init__(self):
        self.config = {
            "downloads": {
                "auto_download": True,
                "limit_speed": None,
                "sleep_interval": 10,
                "format": None,
                "format_sort": None,
                "autodelete_days": None,
                "dl_order": None,
                "sleep_requests": 2,
                "sleep_subtitles": 3,
                "pause_one_in": 8,
                "videos_per_hour": 12,
                "throttledratelimit": None,
                "add_metadata": False,
                "subtitle": None,
                "subtitle_source": None,
                "subtitle_index": False,
                "comment_max": None,
                "comment_sort": "top",
                "cookie_import": False,
                "pot_provider_url": None,
                "extractor_lang": None,
                "integrate_ryd": False,
                "integrate_sponsorblock": False,
            },
            "subscriptions": {
                "channel_size": 50,
                "live_channel_size": 50,
                "shorts_channel_size": 50,
                "playlist_size": 50,
                "auto_start": False,
                "extract_flat": False,
            },
            "application": {"enable_snapshot": True, "enable_cast": False},
        }

    def update_config(self, data):
        AppConfigStub.recorded.append(data)
        for section, values in data.items():
            self.config.setdefault(section, {}).update(values)

    def patch(self, monkeypatch):
        stub = self

        class Factory:
            """A class whose instance is the stub, so AppConfig() returns one."""

            def __new__(cls):
                return stub

        monkeypatch.setattr(views_settings_app, "AppConfig", Factory)


class UserConfigStub:
    """Per-user config: one document per user id, keyed here. `recorded` too."""

    recorded: list = []

    documents: dict = {}

    def __init__(self, user_id: str):
        self._user_id = user_id
        self._config = UserConfigStub.documents.setdefault(
            user_id,
            {
                "stylesheet": "dark.css",
                "page_size": 25,
                "sort_by": "published",
                "sort_order": "desc",
                "view_style_home": "grid",
                "view_style_channel": "list",
                "view_style_downloads": "list",
                "view_style_playlist": "grid",
                "grid_items": 3,
                "file_size_unit": "binary",
                "hide_watched": False,
                "show_help_text": True,
            },
        )

    def update_config(self, to_update):
        UserConfigStub.recorded.append((self._user_id, dict(to_update)))
        self._config.update(to_update)

    @staticmethod
    def reset():
        UserConfigStub.recorded = []
        UserConfigStub.documents = {}


@pytest.fixture
def app_config(monkeypatch):
    AppConfigStub.recorded = []
    stub = AppConfigStub()
    stub.patch(monkeypatch)
    return stub


@pytest.fixture
def user_config(monkeypatch):
    UserConfigStub.reset()
    monkeypatch.setattr(views_settings_app, "UserConfig", UserConfigStub)
    return UserConfigStub


def input_value(body: str, key: str, value: str) -> bool:
    """Whether the form carries `key` with `value`, across the wrapped markup."""
    pattern = rf'id="id_{key}"[\s\S]{{0,120}}value="{re.escape(value)}"'
    return re.search(pattern, body) is not None


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


# --- the application settings page ------------------------------------------------


def app_get(client, staff):
    client.force_login(staff)
    return client.get(reverse("ui:settings_app"))


def app_post(client, staff, data):
    client.force_login(staff)
    return client.post(reverse("ui:settings_app"), data)


def test_the_read_renders_the_current_values(app_config, staff):
    response = app_get(Client(), staff)
    assert response.status_code == 200
    body = response.content.decode()
    assert "ta_config/_doc/appsettings" in body
    for key in appsettings.APP_KEYS:
        assert f'name="{key}"' in body
    assert input_value(body, "sleep_interval", "10")
    assert ">bestvideo" not in body  # a None format renders empty, not a word


def test_every_writable_key_has_an_effect_sentence(app_config, staff):
    body = app_get(Client(), staff).content.decode()
    for row in appsettings.app_rows(app_config.config):
        # The template HTML-escapes the effect sentences; compare escaped.
        effect = (
            row["effect"]
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        assert effect in body
        assert row["origin"] in body


def test_a_valid_post_writes_through_the_api_path_and_round_trips(app_config, staff):
    response = app_post(
        Client(),
        staff,
        {
            "auto_download": "on",
            "limit_speed": "800",
            "sleep_interval": "15",
            "format": "bestvideo[height<=720]+bestaudio",
            "format_sort": "res,fps",
            "autodelete_days": "",
            "channel_size": "75",
            "auto_start": "on",
            "enable_snapshot": "on",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("ui:settings_app")
    assert AppConfigStub.recorded == [
        {
            "downloads": {
                "auto_download": True,
                "limit_speed": 800,
                "sleep_interval": 15,
                "format": "bestvideo[height<=720]+bestaudio",
                "format_sort": "res,fps",
                "autodelete_days": None,
                "add_metadata": False,
                "subtitle_index": False,
                "cookie_import": False,
                "integrate_ryd": False,
                "integrate_sponsorblock": False,
            },
            "subscriptions": {
                "channel_size": 75,
                "auto_start": True,
                "extract_flat": False,
            },
            "application": {"enable_snapshot": True, "enable_cast": False},
        }
    ]
    # The round trip: what the page shows next is what was saved.
    body = app_get(Client(), staff).content.decode()
    assert input_value(body, "limit_speed", "800")
    assert input_value(body, "sleep_interval", "15")
    assert "bestvideo[height&lt;=720]+bestaudio" in body
    assert re.search(r'name="auto_start" type="checkbox"\s+checked', body)


def test_an_unticked_checkbox_is_written_as_off(app_config, staff):
    response = app_post(Client(), staff, {"channel_size": "60"})
    assert response.status_code == 302
    written = AppConfigStub.recorded[0]
    assert written["subscriptions"]["auto_start"] is False
    assert written["subscriptions"]["channel_size"] == 60
    assert written["downloads"]["auto_download"] is False
    assert written["application"]["enable_cast"] is False


def test_an_invalid_post_re_renders_with_the_reason_and_changes_nothing(
    app_config, staff
):
    before = {k: dict(v) for k, v in app_config.config.items()}
    response = app_post(
        Client(),
        staff,
        {"limit_speed": "eighty", "sleep_interval": "10", "channel_size": "50"},
    )
    assert response.status_code == 200
    body = response.content.decode()
    # The template HTML-escapes the refusal, so the apostrophes arrive escaped.
    assert "&#x27;eighty&#x27; is not a whole number of KB/s." in body
    assert "Nothing was saved" in body
    assert app_config.config == before
    assert AppConfigStub.recorded == []
    # The form is back, carrying the attempted value so the fix is a small edit.
    assert input_value(body, "limit_speed", "eighty")


def test_an_out_of_range_value_is_refused_by_name(app_config, staff):
    response = app_post(Client(), staff, {"channel_size": "99999"})
    assert response.status_code == 200
    assert "99999" in response.content.decode()
    assert AppConfigStub.recorded == []


def test_a_format_string_is_refused_when_it_is_not_one(app_config, staff):
    response = app_post(Client(), staff, {"format": "en; rm -rf /"})
    assert response.status_code == 200
    assert "rm -rf" in response.content.decode()
    assert AppConfigStub.recorded == []


def test_an_unknown_key_is_refused_naming_itself(app_config, staff):
    response = app_post(Client(), staff, {"not_a_setting": "7"})
    assert response.status_code == 200
    assert "not_a_setting" in response.content.decode()
    assert AppConfigStub.recorded == []


# --- the twenty ported keys, one valid and one refused write each ------------------

#: (key, section, kind, a valid value, the value it must coerce to, an invalid
#: value). One row per key the shell's port added to APP_FIELDS, so every key is
#: held to the same two promises: a valid write lands in the config document, and
#: an invalid write is refused with the value named.
PORTED_KEY_CASES = [
    ("live_channel_size", "subscriptions", "number", "25", 25, "1001"),
    ("shorts_channel_size", "subscriptions", "number", "8", 8, "1001"),
    ("extract_flat", "subscriptions", "checkbox", "on", True, "maybe"),
    ("dl_order", "downloads", "text", "car", "car", "car; drop"),
    ("sleep_requests", "downloads", "number", "5", 5, "61"),
    ("sleep_subtitles", "downloads", "number", "7", 7, "61"),
    ("pause_one_in", "downloads", "number", "12", 12, "1001"),
    ("videos_per_hour", "downloads", "number", "20", 20, "10001"),
    ("add_metadata", "downloads", "checkbox", "on", True, "maybe"),
    ("subtitle", "downloads", "text", "en,de", "en,de", "en; rm -rf /"),
    ("subtitle_source", "downloads", "select", "user", "user", "asr"),
    ("subtitle_index", "downloads", "checkbox", "on", True, "maybe"),
    ("comment_max", "downloads", "text", "10,20,0", "10,20,0", "ten"),
    ("comment_sort", "downloads", "select", "new", "new", "middle"),
    ("cookie_import", "downloads", "checkbox", "on", True, "maybe"),
    (
        "pot_provider_url",
        "downloads",
        "text",
        "http://bgutil:8080",
        "http://bgutil:8080",
        "ftp://bgutil:8080",
    ),
    ("throttledratelimit", "downloads", "number", "250", 250, "-1"),
    ("extractor_lang", "downloads", "text", "en,de", "en,de", "de; rm -rf /"),
    ("integrate_ryd", "downloads", "checkbox", "on", True, "maybe"),
    ("integrate_sponsorblock", "downloads", "checkbox", "on", True, "maybe"),
]


def _round_trip_holds(body: str, kind: str, key: str, value: str) -> bool:
    """Whether the re-rendered form carries the value the write stored."""
    if kind == "checkbox":
        return re.search(rf'name="{key}" type="checkbox"\s+checked', body) is not None
    if kind == "select":
        return re.search(rf'value="{value}"\s+selected', body) is not None
    return input_value(body, key, value)


@pytest.mark.parametrize(
    "case", PORTED_KEY_CASES, ids=[case[0] for case in PORTED_KEY_CASES]
)
def test_a_valid_write_lands_in_the_document(app_config, staff, case):
    key, section, kind, valid_value, expected, _invalid = case
    response = app_post(Client(), staff, {key: valid_value})
    assert response.status_code == 302
    assert AppConfigStub.recorded[0][section][key] == expected
    assert app_config.config[section][key] == expected
    body = app_get(Client(), staff).content.decode()
    assert _round_trip_holds(body, kind, key, valid_value)


@pytest.mark.parametrize(
    "case", PORTED_KEY_CASES, ids=[case[0] for case in PORTED_KEY_CASES]
)
def test_an_invalid_write_is_refused_naming_the_value(app_config, staff, case):
    key, section, _kind, _valid, _expected, invalid_value = case
    before = dict(app_config.config[section])
    response = app_post(Client(), staff, {key: invalid_value})
    assert response.status_code == 200
    body = response.content.decode()
    assert "Nothing was saved" in body
    assert invalid_value in body
    assert app_config.config[section] == before
    assert AppConfigStub.recorded == []


def test_the_ported_choice_lists_come_from_the_api_serializer():
    from appsettings.serializers import AppConfigDownloadsSerializer

    downloads = AppConfigDownloadsSerializer()
    for field in ("comment_sort", "subtitle_source"):
        assert appsettings.SELECT_CHOICES[field] == [
            str(choice) for choice in downloads.fields[field].choices
        ]


def test_every_application_key_exists_in_the_api_document():
    from appsettings.serializers import AppConfigSerializer

    serializer = AppConfigSerializer()
    for section, fields in appsettings.APP_FIELDS.items():
        api_fields = serializer.fields[section].fields
        for key, *_rest in fields:
            assert key in api_fields, f"{section}.{key} is not on the API"


def test_a_non_staff_user_is_refused_on_both_verbs(app_config, django_user_model):
    user = django_user_model.objects.create_user(name="reader", password="***")
    client = Client()
    client.force_login(user)
    got = client.get(reverse("ui:settings_app"))
    posted = client.post(reverse("ui:settings_app"), {"channel_size": "10"})
    assert got.status_code == 403
    assert posted.status_code == 403
    assert AppConfigStub.recorded == []


def test_read_only_mode_answers_the_seatbelt_and_writes_nothing(
    app_config, staff, monkeypatch
):
    monkeypatch.setenv(seatbelt.FLAG, "1")
    response = app_post(Client(), staff, {"channel_size": "60"})
    assert response.status_code == 503
    assert response.content.decode() == seatbelt.SENTENCE
    assert AppConfigStub.recorded == []


def test_a_broken_config_read_is_a_503_naming_the_document(
    app_config, staff, monkeypatch
):
    def no_config():
        raise ValueError("no config found at ta_config/_doc/appsettings")

    monkeypatch.setattr(views_settings_app, "config_response", no_config)
    response = app_get(Client(), staff)
    assert response.status_code == 503
    assert "config read (ta_config/_doc/appsettings)" in response.content.decode()


def test_csrf_is_enforced_and_a_tokenless_post_writes_nothing(app_config, staff):
    client = Client(enforce_csrf_checks=True)
    client.force_login(staff)
    response = client.post(reverse("ui:settings_app"), {"channel_size": "60"})
    assert response.status_code == 403
    assert AppConfigStub.recorded == []


# --- the per-user settings page ---------------------------------------------------


def user_get(client, user):
    client.force_login(user)
    return client.get(reverse("ui:settings_user"))


def user_post(client, user, data):
    client.force_login(user)
    return client.post(reverse("ui:settings_user"), data)


def test_the_user_read_renders_the_current_values(user_config, django_user_model):
    user = django_user_model.objects.create_user(name="me", password="***")
    body = user_get(Client(), user).content.decode()
    assert "ta_config/_doc/user_" in body
    for key, _coercer, _kind, _effect in appsettings.USER_FIELDS:
        assert f'name="{key}"' in body
    assert input_value(body, "page_size", "25")


def test_a_valid_post_persists_for_this_user_only(user_config, django_user_model):
    user = django_user_model.objects.create_user(name="me", password="***")
    response = user_post(
        Client(),
        user,
        {
            "stylesheet": "light.css",
            "page_size": "50",
            "sort_by": "views",
            "sort_order": "asc",
            "view_style_home": "table",
            "grid_items": "5",
            "hide_watched": "on",
            "show_help_text": "on",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("ui:settings_user")
    assert UserConfigStub.recorded[0][0] == user.id
    written = UserConfigStub.recorded[0][1]
    assert written["stylesheet"] == "light.css"
    assert written["page_size"] == 50
    assert written["hide_watched"] is True
    assert written["show_help_text"] is True
    # The round trip: reload, the saved values are what the form carries.
    body = user_get(Client(), user).content.decode()
    assert input_value(body, "page_size", "50")
    assert re.search(r'value="light.css"\s+selected', body)
    # The old choice is still offered, just no longer the chosen one.
    assert re.search(r'value="dark.css"', body)
    # The untouched defaults are still the defaults.
    assert UserConfigStub.documents[user.id]["view_style_channel"] == "list"


def test_an_invalid_user_post_shows_the_reason_and_changes_nothing(
    user_config, django_user_model
):
    user = django_user_model.objects.create_user(name="me", password="***")
    response = user_post(
        Client(), user, {"page_size": "zero", "stylesheet": "dark.css"}
    )
    assert response.status_code == 200
    body = response.content.decode()
    # The template HTML-escapes the refusal, so the apostrophes arrive escaped.
    assert "&#x27;zero&#x27; is not a whole number of items." in body
    assert "Nothing was saved" in body
    assert UserConfigStub.recorded == []
    assert UserConfigStub.documents[user.id]["page_size"] == 25


def test_an_offered_list_stylesheet_is_refused(user_config, django_user_model):
    user = django_user_model.objects.create_user(name="me", password="***")
    response = user_post(Client(), user, {"stylesheet": "night.css"})
    assert response.status_code == 200
    assert "night.css" in response.content.decode()
    assert UserConfigStub.recorded == []


def test_the_user_page_gives_an_account_its_own_document(
    user_config, django_user_model
):
    me = django_user_model.objects.create_user(name="me", password="***")
    other = django_user_model.objects.create_user(name="other", password="***")
    response = user_post(Client(), me, {"page_size": "40"})
    assert response.status_code == 302
    assert UserConfigStub.recorded[0][0] == me.id
    # The other account's page still shows its own defaults, not mine.
    body = user_get(Client(), other).content.decode()
    assert input_value(body, "page_size", "25")
    assert not input_value(body, "page_size", "40")


def test_read_only_mode_stops_the_user_write_too(
    user_config, django_user_model, monkeypatch
):
    user = django_user_model.objects.create_user(name="me", password="***")
    monkeypatch.setenv(seatbelt.FLAG, "1")
    response = user_post(Client(), user, {"page_size": "40"})
    assert response.status_code == 503
    assert response.content.decode() == seatbelt.SENTENCE
    assert UserConfigStub.recorded == []


# --- the shape the shell asks of this package -------------------------------------


def test_the_views_advertise_no_destructive_verb():
    for view in (
        views_settings_app.AppSettingsView,
        views_settings_app.UserSettingsView,
    ):
        assert set(view.http_method_names) == {"get", "head", "options", "post"}


def test_the_user_choices_come_from_the_same_sources_as_the_api():
    from common.src.helper import get_stylesheets
    from user.serializers import UserMeConfigSerializer
    from video.src.constants import OrderEnum, SortEnum

    serializer = UserMeConfigSerializer()
    assert list(appsettings.SELECT_CHOICES["stylesheet"]) == get_stylesheets()
    assert list(appsettings.SELECT_CHOICES["sort_by"]) == list(
        serializer.fields["sort_by"].choices
    )
    assert list(appsettings.SELECT_CHOICES["sort_order"]) == OrderEnum.values()
    assert set(SortEnum.names()) == set(
        str(c) for c in serializer.fields["sort_by"].choices
    )


def test_the_templates_speak_in_django_comments_only():
    here = pathlib.Path(__file__).resolve()
    for name in ("application.html", "user.html"):
        template = here.parents[2] / "templates/ui/settings/app" / name
        text = template.read_text(encoding="utf-8")
        assert "{#" not in text
        assert "{% comment %}" in text
        assert "<script" not in text.lower()
