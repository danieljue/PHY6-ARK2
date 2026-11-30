"""The read side of the live download bar: shaping, honesty, and the route.

Three promises are pinned here. An ``active()`` answer is shaped once, in Python,
so the template does no arithmetic. A Redis that did not answer reads as unknown --
never as an empty, quiet "nothing downloading". And the snapshot the server
renders is what the poller steps forward: the same ids, the same caption sentence,
the route answering JSON with no-store to nobody but staff.
"""

import re
from datetime import datetime, timedelta, timezone

import pytest
from common.src.ta_redis import RedisArchivist
from django.conf import settings
from django.test import Client
from django.urls import reverse
from ui.src import live as live_ui

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


FIXED = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)


def _record(youtube_id="dQw4w9WgXcQ", **extra):
    base = {
        "youtube_id": youtube_id,
        "title": "Rebuilding a Holley carburettor",
        "channel_name": "Sloppy Mechanics",
        "status": "downloading",
        "phase": "video",
        "pct": 43.4,
        "bytes": 500_000,
        "total": 1_200_000,
        "speed": 1_200_000,
        "eta": 192,
        "frag": None,
        "ts": (FIXED - timedelta(seconds=2)).isoformat(),
    }
    base.update(extra)
    return base


# --- the shape -----------------------------------------------------------------------


def test_active_sorts_newest_first_and_shapes_rows():
    old = _record("aQw4w9WgXcQ", ts=(FIXED - timedelta(seconds=90)).isoformat())
    new = _record()
    snapshot = live_ui.active(records=lambda: [old, new], now=FIXED)

    assert snapshot["ok"] is True
    assert [row["id"] for row in snapshot["rows"]] == ["dQw4w9WgXcQ", "aQw4w9WgXcQ"]
    row = snapshot["rows"][0]
    assert row["title"] == "Rebuilding a Holley carburettor"
    assert row["channel"] == "Sloppy Mechanics"
    assert row["status"] == "downloading"
    assert row["phase"] == "video"
    assert row["pct"] == 43
    assert row["speed_human"] == "1.1 MB/s"
    assert row["eta_human"] == "3m 12s"
    assert row["age"] == 2
    assert row["line"] == "downloading · video 43% · 1.1 MB/s · eta 3m 12s"
    assert snapshot["by_id"]["dQw4w9WgXcQ"] is row
    assert snapshot["now_time"] == "12:00:00"


def test_a_row_without_a_title_falls_back_to_the_id():
    snapshot = live_ui.active(records=lambda: [_record(title=None)], now=FIXED)
    assert snapshot["rows"][0]["title"] == "dQw4w9WgXcQ"


def test_the_phase_word_is_dropped_when_unknown():
    snapshot = live_ui.active(records=lambda: [_record(phase="unknown")], now=FIXED)
    assert snapshot["rows"][0]["line"] == "downloading · 43% · 1.1 MB/s · eta 3m 12s"


def test_unknown_speed_and_eta_stay_out_of_the_sentence():
    snapshot = live_ui.active(
        records=lambda: [_record(speed=None, eta=None)], now=FIXED
    )
    assert snapshot["rows"][0]["speed_human"] is None
    assert snapshot["rows"][0]["eta_human"] is None
    assert snapshot["rows"][0]["line"] == "downloading · video 43%"


def test_a_finished_row_reads_as_finished():
    snapshot = live_ui.active(
        records=lambda: [_record(status="finished", pct=100, speed=None, eta=None)],
        now=FIXED,
    )
    assert snapshot["rows"][0]["line"] == "finished · 100%"


# --- honesty --------------------------------------------------------------------------


def test_an_unanswered_redis_reads_as_unknown_not_empty(monkeypatch):
    def refuse(self, query):
        raise ConnectionError("redis gone")

    monkeypatch.setattr(RedisArchivist, "list_keys", refuse)
    snapshot = live_ui.active()

    assert snapshot["ok"] is False
    assert snapshot["rows"] == []
    assert snapshot["now"]  # the page still says when it last asked


def test_a_paused_run_owns_its_own_sentence(monkeypatch):
    paused = {
        "date": (FIXED - timedelta(seconds=10)).isoformat(),
        "messages": ["Pausing", "Stepping away for about 4 min - Stop ends the pause"],
    }

    class FakeArchivist:
        def list_items(self, query):
            return [paused] if query.startswith("message:") else []

    monkeypatch.setattr(live_ui, "RedisArchivist", FakeArchivist)
    snapshot = live_ui.active(records=lambda: [_record()], now=FIXED)
    assert snapshot["paused"] == "Pausing"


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
        "auto_start": False,
        "message": None,
    },
    {
        "youtube_id": "aQw4w9WgXcQ",
        "title": "An earlier row",
        "channel_name": "Some Channel",
        "channel_id": "UC234",
        "status": "pending",
        "vid_type": "videos",
        "timestamp": 1795255200,
        "published": "2026-11-19T00:00:00",
        "dur_seconds": 600,
        "auto_start": False,
        "message": None,
    },
]


@pytest.fixture
def stubbed_queue(monkeypatch):
    """A queue that renders without Elasticsearch, the way test_queue_actions does."""
    from download.src import queue_page
    from ui import views

    monkeypatch.setattr(
        queue_page,
        "page_of_queue",
        lambda **kwargs: {
            "rows": ROWS,
            "total": len(ROWS),
            "page": kwargs.get("page", 1),
            "size": 50,
            "pages": 1,
        },
    )
    monkeypatch.setattr(
        queue_page,
        "queue_counts",
        lambda: {"ok": True, "total": 2, "by_status": {"pending": 2}},
    )
    monkeypatch.setattr(views, "auto_download_enabled", lambda: False)


# --- the route ------------------------------------------------------------------------


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def _snapshot(rows=()):
    return {
        "ok": True,
        "rows": list(rows),
        "by_id": {row["id"]: row for row in rows},
        "paused": None,
        "now": FIXED.isoformat(),
        "now_time": "12:00:00",
    }


def test_the_route_answers_json_and_never_caches(client, staff, monkeypatch):
    row = live_ui._row(_record(), FIXED)
    monkeypatch.setattr(live_ui, "active", lambda: _snapshot([row]))
    client.force_login(staff)
    response = client.get(reverse("ui:queue_live"))

    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    payload = response.json()
    assert payload["ok"] is True
    assert payload["rows"][0]["id"] == "dQw4w9WgXcQ"
    assert payload["rows"][0]["pct"] == 43
    assert payload["now"]


def test_the_route_refuses_a_reader_who_is_not_staff(django_user_model):
    user = django_user_model.objects.create_user(name="pleb", password="***")
    client = Client()
    client.force_login(user)
    assert client.get(reverse("ui:queue_live")).status_code == 403


def test_the_route_sends_an_anonymous_reader_to_login(client):
    response = client.get(reverse("ui:queue_live"))
    assert response.status_code == 302
    assert "next=" in response.url


# --- the rendered snapshot ------------------------------------------------------------


def test_the_queue_page_renders_the_snapshot(client, staff, monkeypatch, stubbed_queue):
    row = live_ui._row(_record(), FIXED)
    monkeypatch.setattr(live_ui, "active", lambda: _snapshot([row]))
    client.force_login(staff)
    body = client.get(reverse("ui:queue")).content.decode()

    assert 'data-live="dQw4w9WgXcQ"' in body
    assert 'aria-valuenow="43"' in body
    assert "downloading · video 43% · 1.1 MB/s · eta 3m 12s" in body
    assert 'data-live-badge="dQw4w9WgXcQ"' in body
    assert "Now downloading" in body
    assert reverse("ui:video", args=["dQw4w9WgXcQ"]) in body
    assert "as of 12:00:00" in body


def test_a_row_without_a_record_renders_no_bar(
    client, staff, monkeypatch, stubbed_queue
):
    row = live_ui._row(_record(), FIXED)
    monkeypatch.setattr(live_ui, "active", lambda: _snapshot([row]))
    client.force_login(staff)
    body = client.get(reverse("ui:queue")).content.decode()

    assert 'data-live="aQw4w9WgXcQ"' not in body  # the second queued row: silent


def test_nothing_downloading_says_so(client, staff, monkeypatch, stubbed_queue):
    monkeypatch.setattr(live_ui, "active", lambda: _snapshot([]))
    client.force_login(staff)
    body = client.get(reverse("ui:queue")).content.decode()

    assert "Nothing is transferring right now." in body


def test_an_unanswered_store_says_unknown(client, staff, monkeypatch, stubbed_queue):
    failed = _snapshot([])
    failed["ok"] = False
    monkeypatch.setattr(live_ui, "active", lambda: failed)
    client.force_login(staff)
    body = client.get(reverse("ui:queue")).content.decode()

    assert "did not answer" in body
    assert "not zero" in body


def test_a_paused_run_is_visible_beside_the_bar(
    client, staff, monkeypatch, stubbed_queue
):
    snapshot = _snapshot([live_ui._row(_record(), FIXED)])
    snapshot["paused"] = "Pausing"
    monkeypatch.setattr(live_ui, "active", lambda: snapshot)
    client.force_login(staff)
    body = client.get(reverse("ui:queue")).content.decode()

    assert "Pausing" in body


# --- the second script ----------------------------------------------------------------


def test_the_progress_script_is_queued_only_from_the_queue_page():
    """One template loads ui/progress.js, and it is the queue page's. Comments that
    only mention the file do not count: the carrier is a script tag."""
    from pathlib import Path

    import ui

    templates = Path(ui.__file__).parent / "templates" / "ui"
    carriers = [
        path.relative_to(templates).as_posix()
        for path in templates.rglob("*.html")
        if any(
            "progress.js" in line and "<script" in line
            for line in path.read_text(encoding="utf-8").splitlines()
        )
    ]
    assert carriers == ["queue/page.html"]


def test_the_poller_can_see_its_own_endpoint():
    """A module script has no document.currentScript, so the first version read
    `undefined`, returned, and left a bar that never moved -- with no error in the
    console and every server-side test green. The endpoint must come from a query
    of the document, and that is a thing to assert, not to remember.
    """
    from pathlib import Path

    import ui

    src = (Path(ui.__file__).parent / "static" / "ui" / "progress.js").read_text(
        encoding="utf-8"
    )
    # Judge the code, not the prose: the comment above the fix has to name the trap,
    # and a grep that counts comments fails on its own explanation.
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
    assert "document.currentScript" not in code
    assert 'querySelector("script[data-endpoint]")' in code
    # the tag it reads is the one the page renders, as a module
    page = (
        Path(ui.__file__).parent / "templates" / "ui" / "queue" / "page.html"
    ).read_text(encoding="utf-8")
    assert 'type="module"' in page and "data-endpoint=" in page


def test_the_caption_prints_an_overall_number_then_a_stream_number():
    """Two shapes for two honest numbers: an overall figure with the stream named
    after it, or the stream's own figure with its name before it."""
    from ui.src import live as live_src

    overall = {
        "id": "a",
        "status": "downloading",
        "phase": "audio",
        "pct": 62,
        "stream_pct": 4,
        "overall": True,
        "speed_human": "1.2 MB/s",
        "eta_human": "3m",
        "frag": None,
    }
    stream_only = dict(overall, overall=False, pct=4, stream_pct=4)

    assert live_src._line(overall).startswith("downloading · 62% · audio")
    assert live_src._line(stream_only).startswith("downloading · audio 4%")


def test_the_route_sends_every_field_the_poller_reads(client, staff, monkeypatch):
    """The route builds its row by hand, so a field added to the record and to the
    caption can be dropped here and nothing fails: the page still renders, and the
    script reads `undefined`. Assert the two sets are the same, both ways.
    """
    import re
    from pathlib import Path

    import ui
    from ui.src import live as live_src

    record = {
        "youtube_id": "aaaaaaaaaaa",
        "title": "t",
        "channel_name": "c",
        "status": "downloading",
        "phase": "video",
        "pct": 12,
        "stream_pct": 12,
        "overall": False,
        "speed": 1024.0,
        "eta": 30,
        "frag": None,
        "ts": "2026-11-30T04:00:00+00:00",
    }
    from datetime import datetime, timezone

    shaped = live_src._row(record, datetime.now(timezone.utc))
    monkeypatch.setattr(
        live_src, "active", lambda: {"ok": True, "now": "x", "rows": [shaped]}
    )
    client.force_login(staff)
    sent = set(client.get("/v2/queue/live/").json()["rows"][0])

    script = (Path(ui.__file__).parent / "static" / "ui" / "progress.js").read_text(
        encoding="utf-8"
    )
    read = set(re.findall(r"row\.([a-z_]+)", script))
    read |= {"id"}  # row.id comes from the dataset, not row.<name>

    assert (
        read <= sent
    ), f"the script reads fields the route does not send: {read - sent}"
    assert sent <= read | {
        "title",
        "channel",
        "href",
        "age",
        "frag",
        "eta_human",
    }, f"the route sends fields nothing reads: {sent - read}"


def test_an_idle_page_still_carries_the_skeleton(
    client, staff, monkeypatch, stubbed_queue
):
    """A page that loads while nothing downloads must still be able to grow a block.

    The container and the two <template>s used to live inside `if live.rows`, so an
    idle page gave the poller nowhere to clone into: the bar never appeared for a
    download that started after the page loaded, and the "Nothing is transferring"
    sentence stayed on screen claiming a false thing.
    """
    monkeypatch.setattr(live_ui, "active", lambda: _snapshot([]))
    client.force_login(staff)
    body = client.get(reverse("ui:queue")).content.decode()

    assert "data-live-blocks" in body
    assert 'id="live-tpl"' in body
    assert 'id="live-row-tpl"' in body
    assert "data-live-empty>" in body  # and visible: nothing is downloading

    row = live_ui._row(_record(), FIXED)
    monkeypatch.setattr(live_ui, "active", lambda: _snapshot([row]))
    busy = client.get(reverse("ui:queue")).content.decode()
    assert "data-live-empty hidden>" in busy
    assert 'id="live-tpl"' in busy


def test_the_poller_is_the_thing_that_hides_the_empty_sentence():
    from pathlib import Path

    import ui

    src = (Path(ui.__file__).parent / "static" / "ui" / "progress.js").read_text(
        encoding="utf-8"
    )
    assert 'querySelector("[data-live-empty]")' in src
    assert "empty.hidden = live.rows.length > 0" in src
