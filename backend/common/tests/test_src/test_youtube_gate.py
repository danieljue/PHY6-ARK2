"""The gate is what keeps four celery slots from becoming four streams.

These tests pin the properties the archive depends on: only one holder at a time, reentry
for the same holder (a download fetches metadata inside its own hold), and a holder that
cannot keep the gate past its TTL or after it dies.
"""

import pytest

from common.src import ta_redis
from common.src import youtube_gate
from common.src.youtube_gate import YouTubeGate


class _FakeConn:
    """the redis calls the gate makes, with the semantics that matter"""

    def __init__(self):
        self.store = {}
        self.expiries = []

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = value
        self.expiries.append(ex)
        return True

    def get(self, key):
        return self.store.get(key)

    def delete(self, key):
        return 1 if self.store.pop(key, None) else 0


@pytest.fixture
def gate(monkeypatch):
    """a gate wired to a fake redis, with owners we can tell apart"""
    conn = _FakeConn()
    owners = iter(["worker-1", "worker-2", "worker-3", "worker-4", "worker-5", "worker-6"])

    monkeypatch.setattr(ta_redis.redis, "from_url", lambda **kwargs: conn)
    monkeypatch.setattr(youtube_gate.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(youtube_gate, "_owner", lambda: next(owners))
    youtube_gate._DEPTH.clear()

    def _build(wait=600, ttl=2400):
        return YouTubeGate(wait=wait, ttl=ttl)

    return _build, conn


def test_a_free_gate_is_taken_immediately(gate):
    build, conn = gate
    with build() as held:
        assert held.acquired is True
        assert conn.store[held.key] == held.owner


def test_the_second_caller_is_refused_while_the_first_holds_it(gate):
    """this is the whole point: no overlapping requests at YouTube"""
    build, _ = gate
    first = build()
    first.__enter__()
    second = build(wait=0)
    second.__enter__()
    assert second.acquired is False
    first.__exit__(None, None, None)
    assert second.acquired is False


def test_the_gate_is_released_for_the_next_caller(gate):
    build, _ = gate
    with build() as first:
        assert first.acquired is True
    with build(wait=0) as second:
        assert second.acquired is True


def test_the_same_owner_may_enter_twice(gate):
    """a download fetches metadata inside its own hold; that must not deadlock"""
    build, conn = gate
    outer = build()
    outer.__enter__()
    inner = build(wait=0)
    inner.owner = outer.owner  # the same thread, re-entering
    inner.__enter__()
    assert inner.acquired is True
    assert inner.reentered is True
    inner.__exit__(None, None, None)
    # the inner release must not free the gate the outer still holds
    assert outer.key in conn.store
    outer.__exit__(None, None, None)
    assert outer.key not in conn.store


def test_a_dead_holder_cannot_lock_youtube_out_forever(gate):
    """the TTL is the recovery path when a task is killed while holding it"""
    build, conn = gate
    build(ttl=90).__enter__()
    assert conn.expiries == [90]


def test_releasing_an_unheld_gate_deletes_nothing(gate):
    """a caller that never got the gate must not free someone else's"""
    build, conn = gate
    first = build()
    first.__enter__()
    refused = build(wait=0)
    refused.__enter__()
    assert refused.acquired is False
    refused.__exit__(None, None, None)
    assert first.key in conn.store


def test_an_exception_from_the_caller_still_releases(gate):
    build, conn = gate
    held = build()
    with pytest.raises(RuntimeError):
        with held:
            raise RuntimeError("download blew up")
    assert held.key not in conn.store
