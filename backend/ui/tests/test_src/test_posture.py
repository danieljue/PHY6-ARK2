"""The exposure screen, and the rule that a probe which cannot run says unknown.

Two things are pinned here:

* `/v2/posture/` -- six rows, each measured at request time through injectable calls.
  Every probe is tested three ways: a fake that returns a value, one that returns the
  failing case, and one that raises -- and the raising one becomes `unknown` naming the
  exception, never a 500 and never a silent pass.
* the secret rule -- `TA_SECRET_KEY`'s value never reaches the page. The probe reads it
  and keeps only presence and length, and a test renders the page with the key set and
  asserts the string is absent from the body.

`ui/urls.py` belongs to the integrator in this wave, so the one line that mounts
`ui/urls_posture` is made here in exactly the shape it will be made there: one
`include`, inside the `ui` namespace, no `app_name` -- the pattern `test_status.py`
uses.
"""

from types import ModuleType

import pytest
from django.conf import settings
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui import urls_posture, views_posture
from ui.src import policy, posture

pytestmark = pytest.mark.django_db

SECRET_SENTINEL = "s3cr3t-value-never-for-rendering"


def _mounted_urls():
    """The shell's URLconf with `/posture/` mounted the way the integrator will mount it."""
    patterns = [path("posture/", include("ui.urls_posture"))] + list(
        ui_urls.urlpatterns
    )
    module = ModuleType("ui_posture_test_urls")
    module.urlpatterns = [path("v2/", include((patterns, "ui"), namespace="ui"))]
    return module


MOUNTED = _mounted_urls()


@pytest.fixture(autouse=True)
def mounted(settings):
    settings.ROOT_URLCONF = MOUNTED
    settings.TA_START = "0"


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


class Stub:
    """The real calls, replaceable per test; the view reads these when it renders."""

    def __init__(self, monkeypatch):
        self.boom: dict[str, Exception] = {}
        self.euid = 0
        self.secret = None
        self.redis_answer = True
        self.es_code = 200
        self.media_info = type("Stat", (), {"st_uid": 0})()
        self.media_writes = True
        self.ytdlp = "2026.10.26"

        monkeypatch.setattr(views_posture, "geteuid_now", self.geteuid_now)
        monkeypatch.setattr(views_posture, "secret_from_environ", self.secret_now)
        monkeypatch.setattr(
            views_posture, "redis_ping_without_credentials", self.redis_now
        )
        monkeypatch.setattr(views_posture, "es_status_without_credentials", self.es_now)
        monkeypatch.setattr(views_posture, "media_stat", self.media_stat)
        monkeypatch.setattr(views_posture, "media_writable", self.media_writable)
        monkeypatch.setattr(views_posture, "ytdlp_version_now", self.ytdlp_now)

    def _guard(self, name):
        if name in self.boom:
            raise self.boom[name]

    def geteuid_now(self):
        self._guard("uid")
        return self.euid

    def secret_now(self, *args):
        self._guard("secret")
        return self.secret

    def redis_now(self):
        self._guard("redis")
        return self.redis_answer

    def es_now(self):
        self._guard("es")
        return self.es_code

    def media_stat(self, path):
        self._guard("media")
        return self.media_info

    def media_writable(self, path):
        self._guard("media")
        return self.media_writes

    def ytdlp_now(self):
        self._guard("ytdlp")
        return self.ytdlp


@pytest.fixture
def stub(monkeypatch):
    return Stub(monkeypatch)


def rendered(client, staff) -> str:
    client.force_login(staff)
    return client.get(reverse("ui:posture")).content.decode()


# --- the route ------------------------------------------------------------------------


def test_the_posture_route_is_read_only_and_passes_the_policy_audit():
    """`ui/urls.py` audits what it includes; this proves the route would pass that audit."""
    report = dict(policy.audit(urls_posture.urlpatterns))

    assert set(report["ui:posture"]) == {"GET", "HEAD", "OPTIONS"}


def test_the_posture_page_does_not_answer_a_post(client, staff, stub):
    client.force_login(staff)

    response = client.post(reverse("ui:posture"))

    assert response.status_code == 405


def test_a_non_administrator_is_refused(client, plain, stub):
    client.force_login(plain)

    response = client.get(reverse("ui:posture"))

    assert response.status_code == 403


def test_an_anonymous_request_is_sent_to_the_login_page(client):
    response = client.get(reverse("ui:posture"))

    assert response.status_code == 302
    assert "/v2/auth/" in response.url


# --- the page ------------------------------------------------------------------------


def test_the_page_says_once_what_it_can_and_cannot_see(client, staff, stub):
    body = rendered(client, staff)

    assert "only what the app can see from inside its own container" in body
    assert "cannot" in body
    assert "host firewall" in body
    assert "the NAS" in body
    assert "the other containers" in body


def test_every_row_carries_a_measurement_sentence_and_a_verdict(client, staff, stub):
    """The page-level rule: a row without its `how` or without an outcome is a defect."""
    client.force_login(staff)
    response = client.get(reverse("ui:posture"))
    body = response.content.decode()

    assert response.status_code == 200
    rows = response.context["rows"]
    assert len(rows) == 6
    for row in rows:
        assert row["how"] in body, row["fact"]
        assert f'<span class="badge">{row["outcome"]}</span>' in body, row["fact"]
        assert row["consequence"] in body, row["fact"]
    for word in ("pass", "fail", "warn", "unknown"):
        assert word in body


def test_every_fact_name_renders(client, staff, stub):
    body = rendered(client, staff)

    for fact in (
        "Process uid",
        "Session signing key source",
        "Broker authentication",
        "Elasticsearch authentication",
        "Media directory",
        "yt-dlp version",
    ):
        assert fact in body


def test_the_secret_value_never_reaches_the_page(client, staff, stub, monkeypatch):
    """The whole secret rule: the key is read, its value is never rendered."""
    stub.secret = SECRET_SENTINEL
    monkeypatch.setenv(posture.SECRET_ENV_VAR, SECRET_SENTINEL)

    body = rendered(client, staff)

    assert SECRET_SENTINEL not in body
    assert f"present, {len(SECRET_SENTINEL)} characters" in body


def test_the_secret_row_fails_when_the_variable_is_absent(client, staff, stub):
    stub.secret = None

    body = rendered(client, staff)

    assert "sessions are signed with a key derived from the admin password" in body
    assert "absent from the environment" in body


def test_the_uid_row_fails_on_root_with_the_mount_sentence(client, staff, stub):
    stub.euid = 0

    body = rendered(client, staff)

    assert "0 (root)" in body
    assert "root shell on the 47 TB media mount" in body


def test_the_uid_row_passes_on_a_non_root_uid(client, staff, stub):
    stub.euid = 1000

    body = rendered(client, staff)

    assert ">1000</td>" in body


def test_an_open_broker_is_a_fail_and_a_refusing_broker_is_a_pass(client, staff, stub):
    stub.redis_answer = True

    body = rendered(client, staff)

    assert "PING answered with no credentials" in body

    stub.redis_answer = False

    body = rendered(client, staff)

    assert "PING refused with no credentials" in body


def test_an_open_cluster_is_a_fail_and_a_401_is_a_pass(client, staff, stub):
    stub.es_code = 200

    body = rendered(client, staff)

    assert "HTTP 200 without credentials" in body

    stub.es_code = 401

    body = rendered(client, staff)

    assert "HTTP 401 without credentials" in body


def test_the_media_row_shows_the_owner_uid_and_writability(client, staff, stub):
    stub.media_info = type("Stat", (), {"st_uid": 4711})()
    stub.media_writes = True

    body = rendered(client, staff)

    assert "owned by uid 4711" in body
    assert "writable by this process: yes" in body


def test_no_script_reaches_the_page(client, staff, stub):
    body = rendered(client, staff)

    assert "<script" not in body


def test_the_template_uses_comment_tags_and_never_the_one_line_form():
    """`{# #}` is valid only on one line; the house rule is `{% comment %}` everywhere."""
    from pathlib import Path

    template = Path(
        settings.BASE_DIR, "ui", "templates", "ui", "posture", "page.html"
    ).read_text(encoding="utf-8")

    assert "{#" not in template
    assert "<script" not in template
    assert "{% comment %}" in template


# --- a probe that raises is unknown, and names the exception -------------------------


def test_a_raising_probe_is_unknown_and_names_the_exception(client, staff, stub):
    stub.boom["redis"] = ConnectionError("broker unreachable")

    client.force_login(staff)
    response = client.get(reverse("ui:posture"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "unknown" in body
    assert "ConnectionError" in body
    # The other rows still carry their measurements.
    assert "0 (root)" in body


def test_a_raising_secret_probe_is_unknown_and_names_the_exception(client, staff, stub):
    stub.boom["secret"] = RuntimeError("environ unavailable")

    body = rendered(client, staff)

    assert "RuntimeError" in body
    assert "sessions are signed with a key derived from the admin password" not in body


# --- the probes, one by one, in the pure module ---------------------------------------


def test_probe_uid_on_root_fails():
    row = posture.probe_uid(lambda: 0)

    assert row["outcome"] == "fail"
    assert "root shell on the 47 TB media mount" in row["consequence"]


def test_probe_uid_off_root_passes():
    row = posture.probe_uid(lambda: 1000)

    assert row["outcome"] == "pass"


def test_probe_uid_raising_is_unknown():
    row = posture.probe_uid(_raises(PermissionError))

    assert row["outcome"] == "unknown"
    assert row["error"] == "PermissionError"


def test_probe_secret_key_present_passes_with_length_only():
    row = posture.probe_secret_key(lambda name: "k" * 44)

    assert row["outcome"] == "pass"
    assert row["value"] == "present, 44 characters"


def test_probe_secret_key_absent_fails():
    row = posture.probe_secret_key(lambda name: None)

    assert row["outcome"] == "fail"
    assert row["consequence"] == (
        "sessions are signed with a key derived from the admin password"
    )


def test_probe_secret_key_raising_is_unknown():
    row = posture.probe_secret_key(_raises(OSError))

    assert row["outcome"] == "unknown"
    assert row["error"] == "OSError"


def test_probe_redis_answered_is_a_fail():
    row = posture.probe_redis(lambda: True)

    assert row["outcome"] == "fail"


def test_probe_redis_refused_is_a_pass():
    row = posture.probe_redis(lambda: False)

    assert row["outcome"] == "pass"


def test_probe_redis_raising_is_unknown():
    row = posture.probe_redis(_raises(ConnectionError))

    assert row["outcome"] == "unknown"
    assert row["error"] == "ConnectionError"


def test_probe_elasticsearch_401_is_a_pass():
    row = posture.probe_elasticsearch(lambda: 401)

    assert row["outcome"] == "pass"


def test_probe_elasticsearch_200_is_a_fail():
    row = posture.probe_elasticsearch(lambda: 200)

    assert row["outcome"] == "fail"


def test_probe_elasticsearch_raising_is_unknown():
    row = posture.probe_elasticsearch(_raises(TimeoutError))

    assert row["outcome"] == "unknown"
    assert row["error"] == "TimeoutError"


def test_probe_media_writable_warns_and_names_the_owner():
    row = posture.probe_media(
        lambda path: type("Stat", (), {"st_uid": 1000})(),
        lambda path: True,
        "/youtube",
    )

    assert row["outcome"] == "warn"
    assert "uid 1000" in row["value"]


def test_probe_media_not_writable_passes():
    row = posture.probe_media(
        lambda path: type("Stat", (), {"st_uid": 1000})(),
        lambda path: False,
        "/youtube",
    )

    assert row["outcome"] == "pass"


def test_probe_media_raising_is_unknown():
    row = posture.probe_media(
        _raises(FileNotFoundError), lambda path, mode: False, "/nowhere"
    )

    assert row["outcome"] == "unknown"
    assert row["error"] == "FileNotFoundError"


def test_probe_ytdlp_read_is_a_pass():
    row = posture.probe_ytdlp(lambda: "2026.10.26")

    assert row["outcome"] == "pass"
    assert row["value"] == "2026.10.26"


def test_probe_ytdlp_raising_is_unknown_and_names_the_import_error():
    row = posture.probe_ytdlp(_raises(ImportError))

    assert row["outcome"] == "unknown"
    assert row["error"] == "ImportError"


def _raises(exception_type):
    """A callable that raises, for the unknown-path tests."""

    def raise_it(*args, **kwargs):
        raise exception_type("probe failed")

    return raise_it


# --- the wiring, as opposed to the probes ---------------------------------------------
#
# The tests above hand each probe a fake with the signature the *probe* asks for, which is
# right for testing classification and useless for testing the wires. These three exercise
# the real callables the view passes, because that is where the page said "unknown" on a
# container where every one of these facts was measurable.


def test_the_secret_probe_gets_the_variable_name_it_asks_for(monkeypatch):
    """`secret_from_environ` is called as getenv(NAME); a zero-argument getter raised."""
    monkeypatch.setenv(posture.SECRET_ENV_VAR, "x" * 86)

    assert views_posture.secret_from_environ(posture.SECRET_ENV_VAR) == "x" * 86
    # and by default it asks for the same name, so a caller with no argument still works
    assert views_posture.secret_from_environ() == "x" * 86


def test_the_media_row_receives_a_path_not_the_function_that_computes_it():
    """rows() passed the callable where probe_media expected a path, so stat() raised."""
    seen = {}

    def fake_stat(path):
        seen["path"] = path
        return type("Stat", (), {"st_uid": 0})()

    row = posture.probe_media(fake_stat, lambda path: True, "/youtube")
    assert row["outcome"] != posture.UNKNOWN
    assert seen["path"] == "/youtube"

    rows = posture.rows(
        geteuid=lambda: 0,
        getenv=lambda name: "x" * 86,
        redis_ping=lambda: False,
        es_status=lambda: 401,
        media_stat=fake_stat,
        media_writable=lambda path: True,
        media_path=lambda: "/youtube",
        ytdlp_version=lambda: "2026.11.23",
    )
    media = next(r for r in rows if r["fact"] == "Media directory")
    assert media["outcome"] != posture.UNKNOWN, media
    assert seen["path"] == "/youtube"


def test_a_broker_that_demands_auth_is_a_pass_not_an_unknown():
    """The refusal is the measurement. An AuthenticationError is the broker working."""

    class AuthenticationError(Exception):
        pass

    def refusing_ping():
        raise AuthenticationError(
            "HELLO must be called with the client already authenticated"
        )

    row = posture.probe_redis(refusing_ping)
    assert row["outcome"] == posture.PASS
    assert "demanded authentication" in row["value"]

    # and an unrelated failure is still unknown, naming its exception
    row = posture.probe_redis(lambda: (_ for _ in ()).throw(TimeoutError("no route")))
    assert row["outcome"] == posture.UNKNOWN
    assert row["error"] == "TimeoutError"


def test_the_media_row_works_whether_it_is_handed_a_path_or_a_function():
    """The view resolves the path and passes a string; a test may pass the function.

    Both shapes reached rows() in one afternoon, and the mismatch turned a measurable row
    into "unknown" on a container where the directory was right there.
    """
    stat_calls = []

    def fake_stat(path):
        stat_calls.append(path)
        return type("Stat", (), {"st_uid": 0})()

    for hand_over in ("/youtube", lambda: "/youtube"):
        rows = posture.rows(
            geteuid=lambda: 0,
            getenv=lambda name: "x" * 86,
            redis_ping=lambda: False,
            es_status=lambda: 401,
            media_stat=fake_stat,
            media_writable=lambda path: True,
            media_path=hand_over,
            ytdlp_version=lambda: "2026.11.23",
        )
        media = next(r for r in rows if r["fact"] == "Media directory")
        assert media["outcome"] != posture.UNKNOWN, (hand_over, media)
        assert "/youtube" in media["how"]

    assert stat_calls == ["/youtube", "/youtube"]


def test_the_real_wiring_produces_no_signature_error():
    """Pair the view's actual callables with rows() -- the test the stubs could not be.

    Four separate defects in this package were signature mismatches between a probe and the
    function the view hands it: a zero-arg getter called with a name, a path passed where a
    callable was wanted, a callable passed where a path was wanted, and a zero-arg stat called
    with a path. Each one rendered a row as "unknown" while every classification test passed,
    because those tests hand each probe a fake shaped like the probe.

    This walks the real wiring instead. It does not require the facts to be measurable in a
    test environment -- a missing directory or an unreachable broker is fine. It requires only
    that nothing fails because the call itself was wrong.
    """
    from ui import views_posture

    rows = posture.rows(
        geteuid=views_posture.geteuid_now,
        getenv=views_posture.secret_from_environ,
        redis_ping=views_posture.redis_ping_without_credentials,
        es_status=views_posture.es_status_without_credentials,
        media_stat=views_posture.media_stat,
        media_writable=views_posture.media_writable,
        media_path=views_posture.media_path,
        ytdlp_version=views_posture.ytdlp_version_now,
    )

    wiring_errors = {"TypeError", "AttributeError", "NameError", "KeyError"}
    broken = [r for r in rows if r.get("error") in wiring_errors]
    assert not broken, broken
