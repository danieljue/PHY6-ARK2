"""The supplement markers must not grow forever.

_mark() writes each id into a redis hash with HSET and no expiry, and the sweep honoured a
stamp only for the length of its window -- the field itself stayed. Dead ids are kept 30 days
and cooldowns 6 hours, so on a 205k-video archive the hashes only ever grew, and _skip_ids()
read all of both with HGETALL twice per sweep. The expired fields are now deleted as they are
found, which does not depend on HEXPIRE (redis 7.4+) because the stack does not pin a version.
"""

import time

from task.src import supplement


class _Conn:
    """a redis hash store that also records what was deleted"""

    def __init__(self, data):
        self.data = {key: dict(value) for key, value in data.items()}
        self.deleted = []

    def hgetall(self, key):
        return {
            name.encode(): str(stamp).encode()
            for name, stamp in self.data.get(key, {}).items()
        }

    def hdel(self, key, *fields):
        self.deleted.extend(fields)
        for field in fields:
            self.data.get(key, {}).pop(field, None)


class _Redis:
    def __init__(self, conn):
        self.conn = conn


def test_expired_markers_are_deleted_instead_of_accumulating(monkeypatch):
    now = int(time.time())
    conn = _Conn(
        {
            supplement.COOLDOWN_KEY: {
                "fresh": now - 10,
                "stale": now - supplement.COOLDOWN_SECONDS - 5,
            },
            supplement.DEAD_KEY: {
                "dead-old": now - supplement.DEAD_SECONDS - 5,
                "dead-new": now - 60,
            },
        }
    )
    monkeypatch.setattr(supplement, "RedisBase", lambda: _Redis(conn))

    assert supplement._skip_ids() == {"fresh", "dead-new"}

    assert set(conn.deleted) == {"stale", "dead-old"}
    assert "stale" not in conn.data[supplement.COOLDOWN_KEY]
    assert "dead-old" not in conn.data[supplement.DEAD_KEY]
    # the live ones are untouched: pruning must not restart a cooldown or a dead verdict
    assert set(conn.data[supplement.COOLDOWN_KEY]) == {"fresh"}
    assert set(conn.data[supplement.DEAD_KEY]) == {"dead-new"}


def test_a_sweep_with_nothing_expired_deletes_nothing(monkeypatch):
    now = int(time.time())
    conn = _Conn(
        {
            supplement.COOLDOWN_KEY: {"a": now},
            supplement.DEAD_KEY: {"b": now},
        }
    )
    monkeypatch.setattr(supplement, "RedisBase", lambda: _Redis(conn))

    assert supplement._skip_ids() == {"a", "b"}
    assert conn.deleted == []
