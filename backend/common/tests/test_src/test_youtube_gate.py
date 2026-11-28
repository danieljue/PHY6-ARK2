"""The gate is what keeps four celery slots from becoming four streams.

These tests pin the properties the archive depends on: only one holder at a time, reentry
for the same holder (a download fetches metadata inside its own hold), and a holder that
cannot keep the gate past its TTL or after it dies.
"""

import pytest
from common.src import ta_redis, youtube_gate
from common.src.youtube_gate import YouTubeGate


class _Clock:
    """Stand-in for the module's ``time``: monotonic and sleep move one timeline.

    The gate's two timers - how long a waiter tries, and how long a key lives - are both
    wall-clock. Faking the clock is what makes expiry testable without a two-minute
    sleep, and it keeps the test deterministic.
    """

    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def advance(self, seconds):
        self.now += seconds


class _FakeConn:
    """the redis calls the gate makes, with the semantics that matter

    ``ex`` is honoured against the fake clock: a key written with a TTL disappears on
    its own, which is the whole recovery path when the holder is killed.
    """

    def __init__(self, clock):
        self.clock = clock
        self.store = {}
        self.deadlines = {}
        self.expiries = []

    def _expire(self, key):
        deadline = self.deadlines.get(key)
        if deadline is not None and self.clock.monotonic() >= deadline:
            self.store.pop(key, None)
            self.deadlines.pop(key, None)

    def set(self, key, value, nx=False, ex=None):
        self._expire(key)
        if nx and key in self.store:
            return None
        self.store[key] = value
        self.expiries.append(ex)
        if ex:
            self.deadlines[key] = self.clock.monotonic() + ex
        return True

    def get(self, key):
        self._expire(key)
        return self.store.get(key)

    def delete(self, key):
        self.deadlines.pop(key, None)
        return 1 if self.store.pop(key, None) else 0


@pytest.fixture
def gate(monkeypatch):
    """a gate wired to a fake redis and a fake clock, with owners we can tell apart"""
    clock = _Clock()
    conn = _FakeConn(clock)

    def _owners():
        counter = 0
        while True:
            counter += 1
            yield f"worker-{counter}"

    owners = _owners()

    monkeypatch.setattr(ta_redis.redis, "from_url", lambda **kwargs: conn)
    monkeypatch.setattr(youtube_gate, "time", clock)
    monkeypatch.setattr(youtube_gate, "_owner", lambda: next(owners))
    youtube_gate._DEPTH.clear()

    def _build(wait=600, ttl=2400):
        return YouTubeGate(wait=wait, ttl=ttl)

    return _build, conn, clock


def test_a_free_gate_is_taken_immediately(gate):
    build, conn, _clock = gate
    with build() as held:
        assert held.acquired is True
        assert conn.store[held.key] == held.owner


def test_the_second_caller_is_refused_while_the_first_holds_it(gate):
    """this is the whole point: no overlapping requests at YouTube"""
    build, _conn, _clock = gate
    first = build()
    first.__enter__()
    second = build(wait=0)
    second.__enter__()
    assert second.acquired is False
    first.__exit__(None, None, None)
    assert second.acquired is False


def test_the_gate_is_released_for_the_next_caller(gate):
    build, _conn, _clock = gate
    with build() as first:
        assert first.acquired is True
    with build(wait=0) as second:
        assert second.acquired is True


def test_the_same_owner_may_enter_twice(gate):
    """a download fetches metadata inside its own hold; that must not deadlock"""
    build, conn, _clock = gate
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


def test_a_holder_that_died_mid_request_does_not_hold_the_gate(gate):
    """the TTL is the recovery path when a task is killed while holding it

    The holder here never runs ``__exit__`` - that is what a SIGKILL looks like. The
    gate stays closed until the TTL runs out (the lock doing its job) and must then open
    on its own, so the next waiter acquires instead of bouncing off a key nobody is
    left alive to delete.
    """
    build, conn, clock = gate
    dead = build(ttl=90)
    dead.__enter__()
    assert dead.acquired is True
    assert conn.expiries == [90], "the held key must carry the TTL that frees it"

    clock.advance(89)
    blocked = build(wait=0)
    blocked.__enter__()
    assert blocked.acquired is False, "the lock must still hold before the TTL"

    clock.advance(1)
    nxt = build(wait=0)
    nxt.__enter__()
    assert nxt.acquired is True
    assert conn.store[nxt.key] == nxt.owner


def test_a_waiter_gives_up_rather_than_blocking_a_slot_forever(gate):
    """a slot that waits for the whole run is a dead celery worker, not patience"""
    build, _conn, clock = gate
    build().__enter__()  # a live holder that keeps working
    waiter = build(wait=3)
    waiter.__enter__()
    assert waiter.acquired is False
    assert clock.slept == [1, 1, 1], "it waited the configured seconds, then left"
    assert waiter.waited == 0, "time spent is only reported once the gate is held"


def test_releasing_an_unheld_gate_deletes_nothing(gate):
    """a caller that never got the gate must not free someone else's"""
    build, conn, _clock = gate
    first = build()
    first.__enter__()
    refused = build(wait=0)
    refused.__enter__()
    assert refused.acquired is False
    refused.__exit__(None, None, None)
    assert first.key in conn.store


def test_an_exception_from_the_caller_still_releases(gate):
    build, conn, _clock = gate
    held = build()
    with pytest.raises(RuntimeError):
        with held:
            raise RuntimeError("download blew up")
    assert held.key not in conn.store
