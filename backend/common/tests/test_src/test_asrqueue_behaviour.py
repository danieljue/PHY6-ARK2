"""The ASR handoff document, and the promise that asking twice is one job.

The browser cannot run whisper, so the queue row *is* the request: the transcription tool
polls Elasticsearch and nothing else connects the two sides. That makes the shape of the
document part of the contract - a row without a channel_id cannot be attributed, a row
written without a refresh is invisible to the read-back the button does immediately
after - and it makes double requests expensive in GPU hours, not in bytes.

``ElasticWrap`` is replaced by an in-memory index at the module boundary, with the write
semantics the real wrapper has: a rejected PUT raises.
"""

from datetime import datetime, timedelta

import pytest
from common.src import asrqueue

VIDEO_ID = "a" * 11
DOC_PATH = f"ta_asr_queue/_doc/{VIDEO_ID}"


class _Call:
    def __init__(self, es, path):
        self.es = es
        self.path = path

    def get(self, data=False, timeout=10, print_error=True):
        self.es.calls.append(("get", self.path))
        if self.path == asrqueue.INDEX:
            if self.es.index_exists:
                return ({"mappings": {}}, 200)
            return ({"error": "index_not_found_exception"}, 404)
        if self.path.endswith("_search"):
            return self.es.search_reply
        source = self.es.docs.get(self.path)
        if source is None:
            return ({}, 404)
        return ({"_source": source}, 200)

    def put(self, data=None, refresh=False, timeout=60):
        self.es.calls.append(("put", self.path, refresh))
        if self.es.reject_writes:
            # the real wrapper raises on any non-2xx, it does not return the status
            raise ValueError("failed to add item to index")
        if self.path == asrqueue.INDEX:
            self.es.index_exists = True
            self.es.mappings = data
            return ({"acknowledged": True}, 200)
        self.es.docs[self.path] = data
        return ({"result": "created"}, 201)


class _FakeES:
    """enough of the two indices to see a write and read it back"""

    def __init__(self):
        self.calls = []
        self.docs = {}
        self.index_exists = False
        self.mappings = None
        self.reject_writes = False
        self.search_reply = ({"hits": {"hits": [], "total": {"value": 0}}}, 200)

    def wrap(self, path):
        return _Call(self, path)

    def doc_writes(self):
        """writes to a document, not the index creation that precedes every request"""
        return [call for call in self.calls if call[0] == "put" and "/_doc/" in call[1]]


@pytest.fixture
def es(monkeypatch):
    fake = _FakeES()
    monkeypatch.setattr(asrqueue, "ElasticWrap", fake.wrap)
    return fake


VIDEO = {
    "youtube_id": VIDEO_ID,
    "title": "barrel nut torque",
    "channel": {"channel_name": "workshop", "channel_id": "c" * 11},
    "player": {"duration": 640},
}


class TestTheWrittenDocument:
    def test_it_carries_the_identity_the_tool_needs(self, es):
        result = asrqueue.request_transcription(VIDEO)

        assert result == {"video_id": VIDEO_ID, "status": "requested", "created": True}
        doc = es.docs[DOC_PATH]
        assert doc["youtube_id"] == VIDEO_ID
        assert doc["status"] == "requested"
        assert doc["title"] == "barrel nut torque"
        assert doc["channel"] == "workshop"
        assert doc["channel_id"] == "c" * 11
        assert doc["duration"] == 640
        assert doc["requested_by"] == "ui"

    def test_the_request_is_stamped_in_utc(self, es):
        asrqueue.request_transcription(VIDEO)

        stamp = datetime.fromisoformat(es.docs[DOC_PATH]["requested_at"])

        assert stamp.tzinfo is not None
        assert stamp.utcoffset() == timedelta(0)

    def test_the_write_is_refreshed_so_the_page_can_read_it_back(self, es):
        """an Elasticsearch write is invisible to a search until refresh; the button
        reads the row immediately after writing it"""
        asrqueue.request_transcription(VIDEO)

        assert es.doc_writes()[-1] == ("put", DOC_PATH, True)

    def test_a_different_caller_is_recorded(self, es):
        asrqueue.request_transcription(VIDEO, requested_by="worker")

        assert es.docs[DOC_PATH]["requested_by"] == "worker"

    def test_a_video_without_an_id_is_refused_before_it_is_written(self, es):
        with pytest.raises(ValueError):
            asrqueue.request_transcription({"title": "no id"})
        assert es.doc_writes() == []


class TestAskingTwiceIsOneJob:
    def test_the_second_request_writes_nothing_and_says_so(self, es):
        first = asrqueue.request_transcription(VIDEO)
        second = asrqueue.request_transcription(VIDEO)

        assert first["created"] is True
        assert second == {"video_id": VIDEO_ID, "status": "requested", "created": False}
        assert len(es.doc_writes()) == 1, "a second PUT is a second GPU job"

    @pytest.mark.parametrize("status", ["requested", "claimed", "done"])
    def test_a_job_already_in_hand_is_left_alone(self, es, status):
        es.docs[DOC_PATH] = {"youtube_id": VIDEO_ID, "status": status}

        result = asrqueue.request_transcription(VIDEO)

        assert result == {"video_id": VIDEO_ID, "status": status, "created": False}
        assert es.doc_writes() == []

    def test_a_failed_request_is_retried(self, es):
        """an error is a result to look at, not a permanent verdict on the video"""
        es.docs[DOC_PATH] = {"youtube_id": VIDEO_ID, "status": "error", "error": "oom"}

        result = asrqueue.request_transcription(VIDEO)

        assert result["created"] is True
        assert es.docs[DOC_PATH]["status"] == "requested"
        assert "error" not in es.docs[DOC_PATH], "a retry must not inherit the failure"

    def test_a_rejected_write_never_reads_as_queued(self, es):
        es.reject_writes = True

        with pytest.raises(ValueError):
            asrqueue.request_transcription(VIDEO)


class TestTheIndex:
    def test_a_missing_index_is_created_with_its_mappings(self, es):
        asrqueue.request_transcription(VIDEO)

        assert es.index_exists is True
        assert es.mappings == asrqueue.MAPPINGS
        assert es.mappings["mappings"]["properties"]["youtube_id"] == {
            "type": "keyword"
        }

    def test_an_existing_index_is_not_recreated(self, es):
        es.index_exists = True

        asrqueue.request_transcription(VIDEO)

        assert ("put", asrqueue.INDEX, False) not in es.calls


@pytest.fixture
def video(es):
    """seed the ta_video document the state read consults first"""

    def seed(subtitles=None):
        es.docs[f"ta_video/_doc/{VIDEO_ID}"] = {
            "youtube_id": VIDEO_ID,
            "subtitles": subtitles or [],
        }
        return es

    return seed


class TestWhatTheButtonIsTold:
    def test_a_video_with_captions_is_done_whatever_the_queue_says(self, video, es):
        """the caption track in ta_video is the truth; the queue row is only the
        explanation for why it is not there yet"""
        video([{"lang": "en", "source": "asr"}])
        es.docs[DOC_PATH] = {"youtube_id": VIDEO_ID, "status": "requested"}

        state = asrqueue.video_state(VIDEO_ID)

        assert state["state"] == "done"
        assert state["tracks"] == [{"lang": "en", "source": "asr"}]

    def test_a_finished_row_without_captions_is_no_speech(self, video, es):
        """the GPU finished and wrote nothing: telling the reader the words exist
        would be a lie about a video that has no speech in it"""
        video()
        es.docs[DOC_PATH] = {"youtube_id": VIDEO_ID, "status": "done"}

        assert asrqueue.video_state(VIDEO_ID)["state"] == "no-speech"

    def test_a_claimed_row_is_claimed(self, video, es):
        video()
        es.docs[DOC_PATH] = {"youtube_id": VIDEO_ID, "status": "claimed"}

        assert asrqueue.video_state(VIDEO_ID)["state"] == "claimed"

    def test_nobody_ever_asked_without_captions(self, video):
        video()

        assert asrqueue.video_state(VIDEO_ID)["state"] == "none"

    def test_an_unknown_video_is_unknown(self, es):
        assert asrqueue.video_state(VIDEO_ID)["state"] == "unknown"


class TestPending:
    def test_the_queue_is_hits_and_a_count(self, es):
        es.search_reply = (
            {
                "hits": {
                    "hits": [{"_source": {"youtube_id": VIDEO_ID}}],
                    "total": {"value": 41},
                }
            },
            200,
        )

        assert asrqueue.pending(limit=5) == {
            "count": 41,
            "requests": [{"youtube_id": VIDEO_ID}],
        }

    def test_an_absent_index_is_an_empty_queue(self, es):
        es.search_reply = ({"error": "index_not_found_exception"}, 404)

        assert asrqueue.pending() == {"count": 0, "requests": []}

    def test_a_broken_read_is_an_error_not_an_empty_queue(self, es):
        """an empty list would tell the worker there is nothing to do"""
        es.search_reply = ({"error": "boom"}, 503)

        with pytest.raises(RuntimeError):
            asrqueue.pending()
