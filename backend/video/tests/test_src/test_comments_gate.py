"""Comment work must survive a busy gate.

``RedisQueue.get_next`` pops, so a caller that decides not to handle an item has deleted
it unless it puts it back. The comment pass used to ``continue`` when the YouTube gate was
held by a download - which read as "leave it for later" and was in fact "throw it away":
the video never got its comments and nothing said so.
"""

from video.src import comments as comments_module


class _FakeQueue:
    """the three calls the loop makes, with pop semantics like redis"""

    def __init__(self, items):
        self.items = list(items)
        self.requeued = []

    def max_score(self):
        return len(self.items)

    def get_next(self):
        if not self.items:
            return None, None
        return self.items.pop(0)

    def requeue(self, item, idx):
        self.requeued.append((item, idx))


class _FakeGate:
    def __init__(self, acquired):
        self._acquired = acquired

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    @property
    def acquired(self):
        return self._acquired


class _FakeComments:
    fetch_failed = False

    built = []

    def __init__(self, youtube_id, config=None):
        self.youtube_id = youtube_id
        self.json_data = False

    def build_json(self):
        self.__class__.built.append(self.youtube_id)

    def upload_comments(self):
        return None


class _FakeConfig:
    """CommentList reads app config from elasticsearch on construction; tests do not"""

    config = {
        "downloads": {
            "comment_max": None,
            "comment_sort": "top",
            "integrate_ryd": False,
            "integrate_sponsorblock": False,
        }
    }


def _run(monkeypatch, items, gate_acquired):
    fake_queue = _FakeQueue(items)
    monkeypatch.setattr(comments_module, "AppConfig", _FakeConfig)
    monkeypatch.setattr(comments_module, "RedisQueue", lambda key: fake_queue)
    monkeypatch.setattr(
        comments_module, "YouTubeGate", lambda **kwargs: _FakeGate(gate_acquired)
    )
    monkeypatch.setattr(comments_module, "Comments", _FakeComments)
    monkeypatch.setattr(comments_module, "throttle_evade", lambda *args, **kwargs: None)
    _FakeComments.built = []

    indexer = comments_module.CommentList()
    indexer.index()
    return fake_queue


def test_a_busy_gate_puts_the_video_back(monkeypatch):
    """the item is not lost, and the loop stops instead of spinning"""
    queue = _run(monkeypatch, [("vid-1", 1), ("vid-2", 2)], gate_acquired=False)

    assert queue.requeued == [("vid-1", 1)]
    assert queue.items == [
        ("vid-2", 2)
    ], "the remaining items stay queued for next pass"
    assert _FakeComments.built == [], "nothing was fetched"


def test_a_free_gate_works_the_item(monkeypatch):
    _run(monkeypatch, [("vid-1", 1)], gate_acquired=True)

    assert _FakeComments.built == ["vid-1"]


def test_the_real_comments_object_has_fetch_failed_from_the_start():
    """The fake above has it as a class attribute, which is exactly why this went unnoticed.

    CommentList.index() reads `comment.fetch_failed` after build_json() returns. The real
    Comments class only assigned it on the extract-failed path, so every video that DID
    return comments -- and every video with comments turned off -- raised AttributeError
    there, ending the download task after the media was already committed.
    """
    comment = comments_module.Comments("dQw4w9WgXcQ", config=_FakeConfig.config)

    assert comment.fetch_failed is False
