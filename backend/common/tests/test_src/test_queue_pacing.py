"""The pacing panel's numbers.

The Download page shows these, so they have to survive a redis that is slow, empty or
unreachable - a page that errors because bookkeeping is missing is worse than a page that
omits two numbers.
"""

from common.src import queuestats, ta_redis


class _FakeConn:
    def __init__(self, store=None, ttls=None, broken=False):
        self.store = store or {}
        self.ttls = ttls or {}
        self.broken = broken

    def get(self, key):
        if self.broken:
            raise ConnectionError("redis is down")
        return self.store.get(key)

    def ttl(self, key):
        if self.broken:
            raise ConnectionError("redis is down")
        return self.ttls.get(key, -2)

    def exists(self, key):
        if self.broken:
            raise ConnectionError("redis is down")
        return 1 if key in self.store else 0


def _patch(monkeypatch, conn, limit=12):
    monkeypatch.setattr(ta_redis.redis, "from_url", lambda **kwargs: conn)
    monkeypatch.setattr(ta_redis.RedisBase, "NAME_SPACE", "ta:", raising=False)

    class _Cfg:
        config = {"downloads": {"videos_per_hour": limit}}

    monkeypatch.setattr("appsettings.src.config.AppConfig", _Cfg)


def test_the_ceiling_is_reported_with_its_reset(monkeypatch):
    """used/limit/resets_in is what the page prints"""
    conn = _FakeConn(
        store={"ta:phy6:downloads:window": 7}, ttls={"ta:phy6:downloads:window": 1850}
    )
    _patch(monkeypatch, conn)

    out = queuestats.pacing()

    assert out["ceiling"] == {"used": 7, "limit": 12, "resets_in": 1850}
    assert out["gate"]["held"] is False


def test_a_held_gate_is_reported(monkeypatch):
    """the page can say why nothing is moving"""
    conn = _FakeConn(store={"ta:lock:youtube": "1"}, ttls={"ta:lock:youtube": 600})
    _patch(monkeypatch, conn)

    out = queuestats.pacing()

    assert out["gate"]["held"] is True
    assert out["gate"]["ttl"] == 600


def test_an_empty_window_reads_as_zero_not_an_error(monkeypatch):
    """no downloads yet this hour is a normal state"""
    conn = _FakeConn()
    _patch(monkeypatch, conn)

    out = queuestats.pacing()

    assert out["ceiling"]["used"] == 0
    assert out["ceiling"]["resets_in"] == 0


def test_a_broken_redis_degrades_instead_of_raising(monkeypatch):
    """the panel is decoration; it must never take the page down"""
    _patch(monkeypatch, _FakeConn(broken=True))

    out = queuestats.pacing()

    assert out["ceiling"]["used"] == 0
    assert out["gate"]["held"] is False


def test_a_finished_row_without_a_track_is_not_called_done(monkeypatch):
    """the GPU finishing is not the same as the words existing"""
    from common.src import asrqueue

    class _FakeES:
        """stands in for ElasticWrap(path).get()"""

        def __init__(self, payload):
            self.payload = payload

        def get(self):
            return self.payload

    def _fake_wrap(path):
        if path.startswith("ta_video"):
            return _FakeES(({"_source": {"subtitles": []}}, 200))
        return _FakeES(
            (
                {"_source": {"status": "done", "finished_at": "2026-11-26T08:12:00Z"}},
                200,
            )
        )

    monkeypatch.setattr(asrqueue, "ElasticWrap", _fake_wrap)

    state = asrqueue.video_state("U-d_lDQOckY")

    assert state["state"] == "no-speech"
    assert state["finished_at"] == "2026-11-26T08:12:00Z"


def test_a_video_with_a_track_is_done_regardless_of_the_row(monkeypatch):
    """the caption track is the truth: the row is only an explanation"""
    from common.src import asrqueue

    class _FakeES:
        def __init__(self, payload):
            self.payload = payload

        def get(self):
            return self.payload

    def _fake_wrap(path):
        return _FakeES(
            ({"_source": {"subtitles": [{"lang": "en", "source": "asr"}]}}, 200)
        )

    monkeypatch.setattr(asrqueue, "ElasticWrap", _fake_wrap)

    assert asrqueue.video_state("whatever")["state"] == "done"
