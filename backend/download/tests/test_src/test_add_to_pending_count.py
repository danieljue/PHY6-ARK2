"""The count a queue add reports is the count Elasticsearch accepted.

``_bulk`` answers 200 for a request it merely read, and each item carries its own
result. Reporting the requested count meant the UI said "Added N videos" for a write
that stored nothing.
"""

import pytest
from download.src import queue as queue_module
from download.src.queue import PendingList


class FakeElastic:
    def __init__(self, response, status):
        self.response = response
        self.status = status

    def post(self, *args, **kwargs):
        return self.response, self.status


class FakeTask:
    def __init__(self):
        self.calls = []

    def send_progress(self, message_lines=None, progress=None, level="info"):
        self.calls.append((level, list(message_lines or [])))


def _stored(video_id):
    """one accepted item of a _bulk answer"""
    return {"index": {"_id": video_id, "status": 201}}


def _refused(video_id):
    """one refused item of a _bulk answer"""
    return {"index": {"_id": video_id, "error": {"type": "mapping_error"}}}


def _bulk(*items):
    refused = any("error" in item.get("index", {}) for item in items)
    return {"took": 1, "errors": refused, "items": list(items)}


@pytest.fixture
def pending(monkeypatch):
    """a PendingList with queued videos and a scripted _bulk answer"""

    def build(response, status=200, ids=("aaa", "bbb", "ccc")):
        monkeypatch.setattr(
            queue_module, "ElasticWrap", lambda path: FakeElastic(response, status)
        )
        handler = object.__new__(PendingList)
        handler.task = FakeTask()
        handler.auto_start = False
        handler.missing_videos = [{"youtube_id": i, "title": i} for i in ids]
        return handler

    return build


@pytest.fixture
def rules(monkeypatch):
    """every id a keyword rule was applied to"""
    seen = []

    class Rules:
        def apply(self, query):
            seen.append(query["terms"]["youtube_id"])

    monkeypatch.setattr(queue_module, "QueueRules", Rules)
    return seen


def test_a_full_write_reports_every_video(pending, rules):
    handler = pending(_bulk(_stored("aaa"), _stored("bbb"), _stored("ccc")))

    assert handler.add_to_pending() == 3
    assert handler.task.calls[-1] == (
        "info",
        ["Adding new videos to the queue completed.", "Added 3 videos."],
    )


def test_a_refused_write_reports_zero_not_the_requested_count(pending, rules):
    """A 200 with every item refused stored nothing, whatever was asked for."""
    handler = pending(_bulk(_refused("aaa"), _refused("bbb"), _refused("ccc")))

    assert handler.add_to_pending() == 0


def test_a_partial_write_reports_only_what_landed_and_says_so(pending, rules):
    handler = pending(_bulk(_stored("aaa"), _refused("bbb"), _stored("ccc")))

    assert handler.add_to_pending() == 2
    level, lines = handler.task.calls[-1]
    assert level == "error"
    assert "Stored 2 of 3." in lines


def test_a_rejected_bulk_request_reports_zero(pending, rules):
    handler = pending({"error": "cluster is read-only"}, status=503)

    assert handler.add_to_pending() == 0


def test_an_answer_without_items_does_not_claim_the_writes_happened(pending, rules):
    handler = pending({"took": 1})

    assert handler.add_to_pending() == 0


def test_rules_only_run_for_the_ids_that_were_stored(pending, rules):
    handler = pending(_bulk(_stored("aaa"), _refused("bbb")), ids=("aaa", "bbb"))

    handler.add_to_pending()

    assert rules == [["aaa"]]
