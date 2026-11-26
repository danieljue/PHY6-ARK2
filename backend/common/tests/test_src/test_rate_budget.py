"""The hourly ceiling: what bounds volume, as opposed to spacing.

Spacing keeps requests apart and the gate keeps them non-overlapping, but neither bounds
how many fetches leave this address in a day. These tests pin that the allowance is spent
exactly, that refusing a video does not consume allowance, and that a redis failure can
never stop a download.
"""

import pytest

from common.src import ta_redis
from common.src.rate_budget import RateBudget


class _FakeConn:
    """the six calls the budget makes"""

    def __init__(self):
        self.store = {}
        self.expiries = {}
        self.broken = False

    def get(self, key):
        return self.store.get(key)

    def incr(self, key):
        if self.broken:
            raise ConnectionError("redis is down")
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    def decr(self, key):
        self.store[key] = int(self.store.get(key, 0)) - 1
        return self.store[key]

    def expire(self, key, seconds):
        self.expiries[key] = seconds
        return True

    def ttl(self, key):
        return self.expiries.get(key, -2)


@pytest.fixture
def budget(monkeypatch):
    conn = _FakeConn()
    monkeypatch.setattr(ta_redis.redis, "from_url", lambda **kwargs: conn)

    def _build(per_hour=3):
        return RateBudget(per_hour=per_hour)

    return _build, conn


def test_the_allowance_is_spent_exactly(budget):
    """three takes from a three-per-hour allowance, and the fourth is refused"""
    build, _ = budget
    instance = build(3)
    assert [instance.take() for _ in range(3)] == [True, True, True]
    assert instance.take() is False


def test_a_new_window_closes_in_an_hour(budget):
    """a stuck counter cannot last forever"""
    build, conn = budget
    instance = build(3)
    instance.take()
    assert conn.expiries[instance.key] == 3600


def test_refusing_a_video_does_not_spend_allowance(budget):
    """a run that keeps asking must not drain an hour it never used"""
    build, conn = budget
    instance = build(2)
    instance.take()
    instance.take()
    for _ in range(5):
        assert instance.take() is False
    assert int(conn.store[instance.key]) == 2


def test_zero_means_uncapped(budget):
    """an operator can switch the ceiling off from settings alone"""
    build, conn = budget
    instance = build(0)
    assert all(instance.take() for _ in range(10))
    assert conn.store == {}


def test_a_redis_failure_never_blocks_a_download(budget, monkeypatch):
    """a broken counter must not stop the archive, and must say so"""
    build, conn = budget
    instance = build(1)
    conn.broken = True
    assert instance.take() is True


def test_used_reports_the_current_count(budget):
    build, _ = budget
    instance = build(5)
    instance.take()
    instance.take()
    assert instance.used() == 2
