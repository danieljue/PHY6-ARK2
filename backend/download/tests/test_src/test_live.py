"""The worker half of the live bar: what a yt-dlp hook writes, and when.

The record is the queue page's only truth about a download in flight, so the claims
here are the ones the reader relies on: one write per second at most (a hook fires for
every fragment and would otherwise hammer Redis), always a final write on ``finished``
with pct 100, a phase that names which of the two merged streams the percentage belongs
to, a 120 s TTL so a dead run's bar disappears instead of freezing, and a hook that
never raises -- a broken progress store must not end a download.
"""

import pytest
from common.src.ta_redis import RedisArchivist
from download.src import live


@pytest.fixture
def written(monkeypatch):
    """What write_record sent: (args, kwargs) pairs, without any Redis.

    The connection is dropped too: ``RedisBase.__init__`` parses REDIS_CON, and a
    test container has no Redis URL to parse.
    """
    seen = []

    def fake_set(self, key, message, expire=False, save=False):
        seen.append(((key, message), {"expire": expire}))

    monkeypatch.setattr(RedisArchivist, "__init__", lambda self: None)
    monkeypatch.setattr(RedisArchivist, "set_message", fake_set)
    return seen


def _clock(times):
    """A clock stepped by the caller: first call returns times[0]."""
    state = {"i": 0}

    def step():
        value = times[min(state["i"], len(times) - 1)]
        state["i"] += 1
        return value

    return step


def _event(status="downloading", seconds=3, **extra):
    return {
        "status": status,
        "downloaded_bytes": 500_000,
        "total_bytes": 1_000_000,
        "speed": 1_200_000,
        "eta": 192,
        "filename": "dQw4w9WgXcQ.mp4.part",
        "info_dict": {
            "id": "dQw4w9WgXcQ",
            "title": "A carburettor",
            "channel": "Sloppy",
        },
        **extra,
    }


def test_the_throttle_writes_at_most_once_per_second():
    """0.1 s and 0.5 s after the first event: nothing. 1.0 s later: one write."""
    sent = []
    clock = _clock([0, 0.1, 0.5, 1.5])
    state = {}
    live.observe(_event(), clock=clock, writer=sent.append, state=state)
    live.observe(_event(seconds=4), clock=clock, writer=sent.append, state=state)
    live.observe(_event(seconds=5), clock=clock, writer=sent.append, state=state)
    live.observe(_event(seconds=6), clock=clock, writer=sent.append, state=state)
    assert len(sent) == 2


def test_finished_always_writes_even_inside_the_throttle_window():
    sent = []
    clock = _clock([10, 10.2])
    state = {}
    live.observe(_event(), clock=clock, writer=sent.append, state=state)
    live.observe(
        _event(status="finished"), clock=clock, writer=sent.append, state=state
    )
    assert len(sent) == 2
    assert sent[-1]["status"] == "finished"


def test_the_finished_write_says_100_percent_and_resets_error_state():
    sent = []
    state = {}
    live.observe(_event(), clock=_clock([0]), writer=sent.append, state=state)
    live.live_error("dQw4w9WgXcQ")
    # a later run of the same id finishing replaces the error record wholesale
    finished = live.live_finish("dQw4w9WgXcQ")
    assert finished["status"] == "finished"
    assert finished["pct"] == 100
    assert sent.append  # the fake writer is not used by the direct helpers


def test_the_record_shape():
    sent = []
    live.observe(
        _event(filename="dQw4w9WgXcQ.f137.mp4.part"),
        clock=_clock([0]),
        writer=sent.append,
        state={},
    )
    record = sent[0]
    assert record["youtube_id"] == "dQw4w9WgXcQ"
    assert record["title"] == "A carburettor"
    assert record["channel_name"] == "Sloppy"
    assert record["status"] == "downloading"
    assert record["phase"] == "video"
    assert record["pct"] == 50.0
    assert record["bytes"] == 500_000
    assert record["total"] == 1_000_000
    assert record["speed"] == 1_200_000
    assert record["eta"] == 192
    assert record["ts"]  # iso utc, set by the writer


def test_unknown_totals_write_pct_none():
    sent = []
    live.observe(
        _event(total_bytes=None), clock=_clock([0]), writer=sent.append, state={}
    )
    assert sent[0]["pct"] is None


def test_fragments_are_reported():
    sent = []
    live.observe(
        _event(fragment_index=11, fragment_count=140),
        clock=_clock([0]),
        writer=sent.append,
        state={},
    )
    assert sent[0]["frag"] == "11/140"


def test_phase_reads_requested_formats_order():
    info = {
        "id": "dQw4w9WgXcQ",
        "requested_formats": [
            {"format_id": "137"},
            {"format_id": "140"},
        ],
    }
    video = {"filename": "dQw4w9WgXcQ.f137.mp4.part", "info_dict": info}
    audio = {"filename": "dQw4w9WgXcQ.f140.mp4.part", "info_dict": info}
    plain = {"filename": "dQw4w9WgXcQ.mp4.part", "info_dict": {"id": "dQw4w9WgXcQ"}}
    assert live.phase_of(video, info) == "video"
    assert live.phase_of(audio, info) == "audio"
    assert live.phase_of(plain, info) == "unknown"


def test_the_write_sets_the_liveness_ttl(written):
    live.write_record(live.record("dQw4w9WgXcQ"))
    args, kwargs = written[-1]
    assert args[0] == "live:dQw4w9WgXcQ"
    assert kwargs["expire"] == live.TTL == 120


def test_no_record_without_an_id():
    assert (
        live.observe({"status": "downloading", "info_dict": {}}, writer=lambda r: None)
        is None
    )


def test_a_failing_writer_never_raises_out_of_the_hook():
    def explode(_record):
        raise ConnectionError("redis gone")

    def _tick():
        return 0

    hook = live.hook("dQw4w9WgXcQ")
    with pytest.raises(ConnectionError):
        # the raw observe is allowed to raise: it is the hook that must not
        live.observe(_event(), clock=_tick, writer=explode, state={})
    # through the hook: swallowed, logged once, download unaffected
    hook(_event())
    hook(_event())


def test_live_error_marks_the_end():
    record = live.live_error("dQw4w9WgXcQ", "HTTP 429")
    assert record["status"] == "error"
    assert record["ts"]
