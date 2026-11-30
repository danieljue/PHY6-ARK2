"""`/v2/logs/` -- the log tail, read in the tail, and the ways it must not lie.

The screen is one read over the rotating file, so the tests point `TA_LOG_FILE`
at a temp file and write lines the way Django's formatter writes them
(`asctime LEVEL name message`, with a space inside the asctime -- which is why
the level is the third field, not the first). What is pinned:

* the tail arithmetic -- the default size, the whitelist, and a file that holds
  fewer lines than were asked for, where the page must say the smaller number
  rather than claim lines it did not show;
* the filters -- `q`, `warning`, `error` (which covers CRITICAL and a
  traceback body line) -- and the match count beside the total;
* `follow` -- the meta refresh tag present at 5 and 15, absent at 0 and by
  default, because auto-refresh without script is the tag or nothing;
* the honesty rules -- a missing file is the empty state (200), an unreadable
  file is a 503 naming the read, and the page carries no `<script>` anywhere;
* the gate -- anonymous to the login page, non-staff refused, POST refused,
  the policy audit green, the nav link present and reversible.

`common.logs.LOG_FILE` is read by `tail_log` at call time, so pointing the
module attribute at a temp file is the whole fixture; the view's own read goes
through `views_logs.read_tail`, which only the unreadable-file test replaces.
"""

from pathlib import Path
from types import ModuleType

import pytest
from common import logs
from django.conf import settings
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui import urls_logs, views_logs

pytestmark = pytest.mark.django_db

LOG_LINES = [
    "2026-11-29 10:00:01,123 INFO django.server " '"GET /api/video/ HTTP/1.1" 200 98',
    "2026-11-29 10:00:42,456 WARNING task.src.task_manager "
    "download_pending: retrying",
    "2026-11-29 10:01:03,789 ERROR download.src.throttled "
    "rate limited by the provider",
    "2026-11-29 10:01:44,0 CRITICAL task.src.watchdog " "worker heartbeat lost",
    "2026-11-29 10:02:11,5 INFO celery.app.trace " "Traceback (most recent call last):",
]


def _mounted_urls():
    """The shell's URLconf with `/logs/` mounted the way the integrator will mount it."""
    patterns = [path("logs/", include("ui.urls_logs"))] + list(ui_urls.urlpatterns)
    module = ModuleType("ui_logs_test_urls")
    module.urlpatterns = [path("v2/", include((patterns, "ui"), namespace="ui"))]
    return module


MOUNTED = _mounted_urls()


@pytest.fixture(autouse=True)
def shell(settings, monkeypatch, tmp_path):
    """The route mounted, and every page of the suite pointing at its own temp log.

    A path under `tmp_path` rather than one shared by the tree: xdist runs this
    file's tests in parallel, and one shared file would make every worker's tail
    a race the reader of the suite cannot see.
    """
    settings.ROOT_URLCONF = MOUNTED
    monkeypatch.setattr(logs, "LOG_FILE", str(tmp_path / "ta.log"))


def write_log(path: Path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def logfile(tmp_path, monkeypatch):
    """A real temp log file with five known lines; each test rewrites as needed."""
    path = tmp_path / "ta.log"
    write_log(path, LOG_LINES)
    monkeypatch.setattr(logs, "LOG_FILE", str(path))
    return path


@pytest.fixture(autouse=True)
def _start_time(settings, monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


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


def get(client, staff, params=None) -> tuple[int, str]:
    """One page load: the response code and its text, with the query attached."""
    client.force_login(staff)
    response = client.get(reverse("ui:logs"), params or {})
    return response.status_code, response.content.decode()


# --- who may look ---------------------------------------------------------------------


def test_an_anonymous_request_is_sent_to_the_login_page(client, logfile):
    response = client.get(reverse("ui:logs"))

    assert response.status_code == 302
    assert "/v2/auth/" in response.url
    assert "next=" in response.url


def test_a_non_administrator_is_refused(client, plain, logfile):
    client.force_login(plain)

    response = client.get(reverse("ui:logs"))

    assert response.status_code == 403


def test_the_logs_page_does_not_answer_a_post(client, staff, logfile):
    client.force_login(staff)

    response = client.post(reverse("ui:logs"))

    assert response.status_code == 405


def test_the_logs_route_is_read_only_and_passes_the_policy_audit():
    """`ui/urls.py` audits what it includes; this proves the route would pass."""
    from ui.src import policy

    report = dict(policy.audit(urls_logs.urlpatterns))

    assert set(report["ui:logs"]) == {"GET", "HEAD", "OPTIONS"}


# --- the tail arithmetic --------------------------------------------------------------


def test_the_default_tail_is_500_lines(client, staff, logfile):
    write_log(
        logfile, [f"2026-11-29 10:{i:02d}:00,0 INFO app line {i}" for i in range(600)]
    )

    status, body = get(client, staff)

    assert status == 200
    assert "last 500 line" in body
    assert "line 599" in body  # the newest, which a 500-line tail still holds
    assert "line 0</span>" not in body  # the oldest, which it does not


def test_the_tail_size_is_whitelisted(client, staff, logfile):
    write_log(
        logfile, [f"2026-11-29 10:{i:02d}:00,0 INFO app line {i}" for i in range(150)]
    )

    status, body = get(client, staff, {"lines": "100"})

    assert status == 200
    assert "last 100 line" in body
    assert "line 149" in body
    assert "line 0</span>" not in body


def test_an_off_list_tail_size_uses_the_default_and_prints_it(client, staff, logfile):
    """A malformed URL gets the default, and the page says 500 -- not 9, not 'all'."""
    status, body = get(client, staff, {"lines": "9"})

    assert status == 200
    assert "of 500 requested" in body


def test_a_tail_bigger_than_the_file_says_the_smaller_number(client, staff, logfile):
    """Five known lines, 2,000 asked for: "the last 2000" would name lines that do not exist."""
    status, body = get(client, staff, {"lines": "2000"})

    assert status == 200
    assert "last 5 lines" in body
    assert "the log holds only 5" in body
    assert "last 2000" not in body


# --- the filters ----------------------------------------------------------------------


def test_the_q_filter_is_a_case_insensitive_substring(client, staff, logfile):
    status, body = get(client, staff, {"q": "HEARTBEAT"})

    assert status == 200
    assert "worker heartbeat lost" in body
    assert "1 of 5 lines matched" in body
    assert "rate limited" not in body


def test_the_warning_filter_shows_warning_lines_only(client, staff, logfile):
    status, body = get(client, staff, {"level": "warning"})

    assert status == 200
    assert "download_pending: retrying" in body
    assert "1 of 5 lines matched" in body
    assert "rate limited by the provider" not in body


def test_the_error_filter_covers_error_critical_and_a_traceback(client, staff, logfile):
    status, body = get(client, staff, {"level": "error"})

    assert status == 200
    assert "rate limited by the provider" in body
    assert "worker heartbeat lost" in body
    assert "Traceback (most recent call last):" in body
    assert "3 of 5 lines matched" in body
    assert "download_pending: retrying" not in body


def test_unfiltered_the_page_says_every_line_is_shown(client, staff, logfile):
    status, body = get(client, staff)

    assert status == 200
    assert "All 5 lines are shown" in body


# --- follow, as a meta tag and never a script -----------------------------------------


@pytest.mark.parametrize("seconds", ["5", "15"])
def test_a_follow_interval_emits_the_meta_refresh_tag(client, staff, logfile, seconds):
    status, body = get(client, staff, {"follow": seconds})

    assert status == 200
    assert f'<meta http-equiv="refresh" content="{seconds}" />' in body


def test_follow_off_emits_no_refresh_tag(client, staff, logfile):
    status, body = get(client, staff)

    assert status == 200
    assert 'http-equiv="refresh"' not in body


def test_an_off_list_follow_interval_is_no_refresh(client, staff, logfile):
    status, body = get(client, staff, {"follow": "3"})

    assert status == 200
    assert 'http-equiv="refresh"' not in body


# --- the honesty rules ----------------------------------------------------------------


def test_a_missing_log_file_is_the_empty_state_and_not_an_error(client, staff, logfile):
    """`tail_log`'s own "no log file yet" line is what an unwritten log looks like."""
    logfile.unlink()

    status, body = get(client, staff)

    assert status == 200
    assert "No log file yet" in body
    assert "none have been written" in body


def test_an_unreadable_log_file_is_a_503_that_names_the_read(
    client, staff, logfile, monkeypatch
):
    def refused(num_lines):
        return f"(cannot read {logs.LOG_FILE}: permission denied)\n"

    monkeypatch.setattr(views_logs, "read_tail", refused)

    status, body = get(client, staff)

    assert status == 503
    assert "The log read failed" in body
    assert "cannot read" in body


def test_the_503_page_is_still_a_whole_page(client, staff, logfile, monkeypatch):
    """The failure render gets the same context as the healthy one.

    A context missing the form's choices would strip the selects off the page and
    strand the reader with a notice they cannot act on -- or worse, raise. The
    whole point of the 503 branch is that a page that cannot read still says so
    on a page that works.
    """
    monkeypatch.setattr(
        views_logs,
        "read_tail",
        lambda num_lines: f"(cannot read {logs.LOG_FILE}: no such file)\n",
    )

    status, body = get(client, staff, {"lines": "100", "q": "err", "level": "error"})

    assert status == 503
    assert "<label>Lines" in body and "<label>Level" in body and "<label>Follow" in body
    assert 'value="2000"' in body  # the lines whitelist survived the failure
    assert 'value="error" selected' in body and 'value="100" selected' in body
    assert 'value="err"' in body  # the filter the reader typed is still there


def test_an_unknown_level_is_refused_by_name(client, staff, logfile):
    status, body = get(client, staff, {"level": "trace"})

    assert status == 400
    assert "trace" in body
    assert "all, warning or error" in body


def test_hostile_log_lines_render_inert(client, staff, logfile):
    """A scan probe that reaches the log is text, never markup.

    URLs, User-Agents and crafted path segments land in this file every day; the
    page escapes through Django's autoescape, so a line carrying `<script>` or
    template syntax must arrive as characters, not elements or expansion.
    """
    write_log(
        logfile,
        [
            LOG_LINES[0],
            "2026-11-29 10:03:00,0 WARNING django.request "
            '<script>alert("x")</script> {{ settings.SECRET_KEY }}',
        ],
    )

    status, body = get(client, staff)

    assert status == 200
    assert "&lt;script&gt;alert" in body
    assert "<script>alert" not in body
    assert "{{ settings.SECRET_KEY }}" in body  # inert text, never expanded


def test_the_filters_survive_in_the_address(client, staff, logfile):
    """The form re-states the filter it was given; the refresh re-fetches the same URL.

    State lives in the query string, not a session: the select marks what the
    address asked for, so the meta refresh and a bookmark both carry it.
    """
    status, body = get(
        client, staff, {"lines": "100", "level": "warning", "q": "heartbeat"}
    )

    assert status == 200
    assert 'value="100" selected' in body
    assert 'value="warning" selected' in body
    assert 'value="heartbeat"' in body


def test_a_blank_line_in_the_log_is_not_counted_as_a_line(client, staff, logfile):
    write_log(logfile, [LOG_LINES[0], "", "   ", LOG_LINES[1]])

    status, body = get(client, staff)

    assert status == 200
    assert "All 2 lines are shown" in body


# --- no script, ever ------------------------------------------------------------------


def test_the_logs_page_carries_no_script(client, staff, logfile):
    status, body = get(client, staff, {"lines": "100", "level": "error", "follow": "5"})

    assert status == 200
    assert "<script" not in body
    assert "javascript:" not in body


def test_the_logs_template_never_grows_a_script_tag():
    """The page's own file, read as text: the rule lives in the source, not the render."""
    template = Path(
        settings.BASE_DIR, "ui", "templates", "ui", "logs", "page.html"
    ).read_text(encoding="utf-8")

    assert "<script" not in template
    assert "{#" not in template
    assert "{% comment %}" in template


def test_the_log_text_is_selectable_inside_a_pre(client, staff, logfile):
    status, body = get(client, staff)

    assert '<pre class="log-tail">' in body
    assert "worker heartbeat lost" in body


# --- the nav --------------------------------------------------------------------------


def test_the_nav_carries_the_logs_link_for_staff(client, staff, logfile):
    status, body = get(client, staff)

    assert reverse("ui:logs") in body
    assert ">Logs</a>" in body


def test_the_logs_link_reverses():
    assert reverse("ui:logs") == "/v2/logs/"


def test_the_nav_hides_the_logs_link_from_visitors_who_cannot_follow_it(
    client, plain, monkeypatch
):
    # The home page became a real screen that reads the index (and the strip's
    # Redis store, which fails to its sentence in-process here); the claim of
    # this test is only about the nav, so the index is answered empty in-process.
    from common.src.es_connect import ElasticWrap

    empty = (
        {"hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}},
        200,
    )

    def empty_answer(*args, **kwargs):
        return empty

    monkeypatch.setattr(ElasticWrap, "get", empty_answer)
    monkeypatch.setattr(ElasticWrap, "post", empty_answer)
    client.force_login(plain)

    response = client.get(reverse("ui:home"))

    assert 'href="/v2/logs/"' not in response.content.decode()
