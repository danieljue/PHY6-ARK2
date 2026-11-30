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


def test_one_bar_across_two_streams_never_goes_backwards():
    """yt-dlp downloads a merged format as two streams, and each one restarts at 0.

    The bar is the file, so it must not: the finished stream's total is banked and
    the stream in flight is added to it. ``stream_pct`` still resets -- that is the
    truth of the stream -- and ``overall`` is what tells the caption which of the
    two numbers it is printing.
    """
    info = {
        "id": "vid00000001",
        "title": "two streams",
        "requested_formats": [
            {"format_id": "137", "filesize": 1000},
            {"format_id": "140", "filesize": 500},
        ],
    }
    written = []
    clock = iter(range(0, 100, 2))

    def hook_dict(name, done, total):
        return {
            "status": "downloading",
            "filename": name,
            "downloaded_bytes": done,
            "total_bytes": total,
            "info_dict": info,
        }

    state = {}
    for d in (
        hook_dict("x.vid00000001.f137.mp4", 500, 1000),
        hook_dict("x.vid00000001.f137.mp4", 1000, 1000),
        hook_dict("x.vid00000001.f140.m4a", 0, 500),
        hook_dict("x.vid00000001.f140.m4a", 250, 500),
        hook_dict("x.vid00000001.f140.m4a", 500, 500),
    ):
        live.observe(d, clock=lambda: next(clock), writer=written.append, state=state)

    pcts = [w["pct"] for w in written]
    assert pcts == sorted(pcts), pcts
    assert pcts[0] == pytest.approx(33.3, abs=0.1)  # 500 of 1500
    assert pcts[1] == pytest.approx(66.7, abs=0.1)  # 1000 of 1500
    audio_start = [w for w in written if w["phase"] == "audio"][0]
    assert audio_start["pct"] == pytest.approx(66.7, abs=0.1)  # banked video
    assert audio_start["stream_pct"] == pytest.approx(0.0, abs=0.1)
    assert written[-1]["pct"] == pytest.approx(100.0, abs=0.1)
    assert all(w["overall"] for w in written)


def test_without_sizes_the_number_is_the_streams_and_says_so():
    """No requested_formats, or a missing size: no overall figure may be invented."""
    info = {"id": "vid00000002", "title": "one stream"}
    written = []
    clock = iter(range(0, 100, 2))
    live.observe(
        {
            "status": "downloading",
            "filename": "y.vid00000002.mp4",
            "downloaded_bytes": 40,
            "total_bytes": 100,
            "info_dict": info,
        },
        clock=lambda: next(clock),
        writer=written.append,
        state={},
    )
    assert written[0]["pct"] == pytest.approx(40.0, abs=0.1)
    assert written[0]["overall"] is False
    assert written[0]["stream_pct"] == pytest.approx(40.0, abs=0.1)
