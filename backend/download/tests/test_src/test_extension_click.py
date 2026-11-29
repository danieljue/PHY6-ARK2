"""The browser extension's click, end to end.

The click is ``POST /api/download/?autostart=true`` with the video id in the
body. It used to do one thing - queue the video - which on a stack with
``auto_download`` off meant: the video joins the BACK of the queue and nothing
ever starts it, because ``download_pending`` refuses automatic runs. The click
now chains a front-of-queue bump and a force-start behind the extract step, so
the clicked video is the first pick of the next run.

Tests keep the same boundary as ``test_views_behaviour``: Elasticsearch is a
recorder, celery is a stand-in that captures what was chained or delayed. The
real ``PriorityBump`` runs against the recorder, so the stamp written is the
stamp that would reach the queue.
"""

import json

import download.tasks as download_tasks
import pytest
from django.conf import settings
from download import views as download_views
from download.src import priority
from download.tasks import _pending_ids, bump_to_front
from rest_framework.test import APIClient

LIST_URL = "/api/download/"

BODY = {"data": [{"youtube_id": "r69pqb3GcJY", "status": "pending"}]}


class _Staff:
    id = 1
    is_staff = True
    is_authenticated = True
    is_active = True


class _FakeTask:
    """a celery task stand-in that records how it was dispatched"""

    def __init__(self, name):
        self.name = name
        self.calls = []

    def si(self, *args, **kwargs):
        self.calls.append(("si", args, kwargs))
        return ("si", self.name, args, kwargs)

    def delay(self, *args, **kwargs):
        self.calls.append(("delay", args, kwargs))
        return type("Dispatch", (), {"id": f"{self.name}-id"})()


@pytest.fixture
def api(monkeypatch):
    extract = _FakeTask("extract_download")
    bump = _FakeTask("download_bump_front")
    chained = []

    class _ChainResult:
        id = "chain-id"

    class _Workflow:
        def apply_async(self):
            return _ChainResult()

    def fake_chain(*links):
        chained.extend(links)
        return _Workflow()

    monkeypatch.setattr(download_views, "extrac_dl", extract)
    monkeypatch.setattr(download_views, "bump_to_front", bump)
    monkeypatch.setattr(download_views, "chain", fake_chain)
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)

    client = APIClient()
    client.force_authenticate(user=_Staff())
    return client, extract, bump, chained


class TestTheClickPath:
    def test_an_autostart_click_queues_then_bumps(self, api):
        client, _extract, _bump, chained = api

        response = client.post(f"{LIST_URL}?autostart=true", BODY, format="json")

        assert response.status_code == 200
        assert response.json()["message"] == "add to queue task started"
        assert response.json()["task_id"] == "chain-id"
        # first link: the extract step with the click's own parameters
        assert chained[0] == (
            "si",
            "extract_download",
            ("r69pqb3GcJY",),
            {"auto_start": True, "flat": False, "force": False},
        )
        # second link: the bump, AFTER the extract, with the clicked ids
        assert chained[1] == ("si", "download_bump_front", (["r69pqb3GcJY"],), {})

    def test_the_click_contract_holds_for_older_builds(self, api):
        """without autostart the endpoint must keep dispatching plain
        extract_download, exactly what older extension builds expect"""
        client, extract, bump, chained = api

        response = client.post(f"{LIST_URL}", BODY, format="json")

        assert response.status_code == 200
        assert chained == [], "no autostart, no chain"
        assert extract.calls == [
            (
                "delay",
                ("r69pqb3GcJY",),
                {"auto_start": False, "flat": False, "force": False},
            )
        ]
        assert bump.calls == []

    def test_an_invalid_body_is_refused_before_anything_is_dispatched(self, api):
        """a missing status field is a 400, not a task with a surprise inside"""
        client, extract, bump, chained = api

        response = client.post(
            f"{LIST_URL}?autostart=true",
            {"data": [{"youtube_id": "r69pqb3GcJY"}]},
            format="json",
        )

        assert response.status_code == 400
        assert chained == []
        assert extract.calls == []
        assert bump.calls == []


class _EsRecorder:
    """every Elasticsearch call the click path makes, with canned replies"""

    def __init__(self):
        self.calls = []  # (module, path, method, data)
        self.mget_reply = ({"docs": []}, 200)

    def factory(self, module):
        """an ElasticWrap stand-in bound to one importing module"""
        recorder = self

        class _Call:
            def __init__(self, path):
                self.path = path

            def get(self, data=False, timeout=10, print_error=True):
                recorder.calls.append((module, self.path, "get", data))
                if self.path.endswith("_mapping"):
                    # dl_priority already declared: ensure_mapping short-circuits
                    return (
                        {
                            "ta_download_v2": {
                                "mappings": {"properties": {"dl_priority": {}}}
                            }
                        },
                        200,
                    )
                return ({}, 404)

            def post(self, data=None, ndjson=False, timeout=60):
                recorder.calls.append((module, self.path, "post", data))
                if self.path.endswith("_mget"):
                    return recorder.mget_reply
                if "_bulk" in self.path:
                    actions = len(data.strip().split("\n")) // 2
                    items = [
                        {"update": {"_id": str(k), "status": 200}}
                        for k in range(actions)
                    ]
                    return ({"items": items}, 200)
                return ({"items": [], "updated": 0}, 200)

        def wrap(path, *args, **kwargs):
            return _Call(path)

        return wrap

    def bulk_writes(self):
        return [data for _m, path, _method, data in self.calls if "_bulk" in path]


class TestBumpToFront:
    """the bump task: mget to find live pending docs, bulk to stamp them, then a
    forced run - that is what makes the click start as soon as a slot frees,
    even with the automatic switch off"""

    @pytest.fixture
    def recorder(self, monkeypatch):
        rec = _EsRecorder()
        forced = _FakeTask("download_pending")
        monkeypatch.setattr(priority, "ElasticWrap", rec.factory("priority"))
        monkeypatch.setattr(download_tasks, "ElasticWrap", rec.factory("tasks"))
        monkeypatch.setattr(download_tasks, "download_pending", forced)
        rec.forced = forced
        return rec

    def test_the_stamp_is_a_bump_that_outranks_every_rule(self, recorder):
        """dl_priority must land at or above BUMP_FLOOR with auto_start on: that
        is tier 1 of PriorityQueue.get_next, the slot any run picks first"""
        recorder.mget_reply = (
            {
                "docs": [
                    {
                        "_id": "r69pqb3GcJY",
                        "found": True,
                        "_source": {"status": "pending"},
                    }
                ]
            },
            200,
        )

        bump_to_front(["r69pqb3GcJY"])

        bulk = recorder.bulk_writes()
        assert bulk, "the bump must write"
        script = json.loads(bulk[0].split("\n")[1])["script"]
        assert script["params"]["value"] >= priority.BUMP_FLOOR
        assert "ctx._source.auto_start = true" in script["source"]
        # a person's gesture: start a run even with the automatic switch off
        assert recorder.forced.calls == [("delay", (), {"force": True})]

    def test_first_id_of_the_list_sorts_first(self, recorder):
        """several clicked ids keep the click's order: the first gets the largest
        stamp, because equal stamps would fall back to timestamp asc"""
        recorder.mget_reply = (
            {
                "docs": [
                    {
                        "_id": "aaaaaaaaaaa",
                        "found": True,
                        "_source": {"status": "pending"},
                    },
                    {
                        "_id": "bbbbbbbbbbb",
                        "found": True,
                        "_source": {"status": "pending"},
                    },
                ]
            },
            200,
        )

        bump_to_front(["aaaaaaaaaaa", "bbbbbbbbbbb"])

        lines = recorder.bulk_writes()[0].strip().split("\n")
        stamps = [json.loads(line)["script"]["params"]["value"] for line in lines[1::2]]
        assert stamps[0] > stamps[1]

    def test_a_click_on_something_not_in_the_queue_bumps_nothing(self, recorder):
        """already indexed, live, premium: the extract step kept nothing, so the
        bump must not fabricate queue work and must not force a run"""
        recorder.mget_reply = ({"docs": [{"_id": "r69pqb3GcJY", "found": False}]}, 200)

        assert bump_to_front(["r69pqb3GcJY"]) == 0

        assert recorder.bulk_writes() == []
        assert recorder.forced.calls == []

    def test_only_pending_rows_are_stamped(self, recorder):
        """a stale downloaded doc must not be resurrected into a re-download by
        a click that merely passed over its id"""
        recorder.mget_reply = (
            {
                "docs": [
                    {
                        "_id": "aaaaaaaaaaa",
                        "found": True,
                        "_source": {"status": "pending"},
                    },
                    {
                        "_id": "bbbbbbbbbbb",
                        "found": True,
                        "_source": {"status": "downloaded"},
                    },
                ]
            },
            200,
        )

        assert _pending_ids(["aaaaaaaaaaa", "bbbbbbbbbbb"]) == ["aaaaaaaaaaa"]
