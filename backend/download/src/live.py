"""Per-download progress: the records behind the moving bar.

`yt_dlp` calls its ``progress_hooks`` for every fragment of every stream, which is
far too often to talk to Redis on. The contract here is therefore a throttled
heartbeat: one Redis message per video per second at most, plus a final write on
``finished``. The record is the whole truth of one download and nothing else --

    key   live:<youtube_id>       (same Redis, same namespace, as BaseTask uses)
    ttl   120 s                   (the heartbeat IS the liveness: a dead run's bar
                                   disappears instead of freezing at 37%)
    fields youtube_id, title, channel_name, status ('downloading'|'finished'|'error'),
           phase ('video'|'audio'|'unknown'), pct (0..100 or None), stream_pct,
           overall (bool), bytes, total, speed (bytes/s or None), eta (s or None),
           frag ("12/140" or None), ts (iso utc)

``phase`` exists because yt-dlp downloads a merged format as two streams and the
percentage RESETS between them. The bar must not: ``pct`` is one number across the
whole file whenever the sizes of every requested stream are known -- the finished
streams' totals plus the bytes of the one in flight, over the sum of them -- and
``stream_pct`` is that stream's own share. ``overall`` says which of the two
``pct`` is, so the caption can label a number that never goes backwards instead
of explaining one that does. The phase is read from the fragment's filename (``<id>.f137.mp4``)
against the order of ``requested_formats`` -- yt-dlp's own order, first entry is
the picture stream. When it cannot be read, the record says ``unknown`` rather
than guessing.

Nothing in this module may ever raise out of a yt-dlp hook: the caller wraps
`observe` and reports a failure once per video through `log_hook_failure`.
"""

import logging
import re
import time
from datetime import datetime, timezone

from common.src.ta_redis import RedisArchivist

logger = logging.getLogger(__name__)

#: Liveness window. The heartbeat is the only thing keeping the key alive, so a
#: run that dies mid-download stops being shown within two minutes, honestly.
TTL = 120
KEY_PREFIX = "live:"
_THROTTLE = 1.0
_FORMAT_STREAM = re.compile(r"\.f(\d+)\.")


def key(youtube_id: str) -> str:
    """The Redis key this module writes for one video."""
    return f"{KEY_PREFIX}{youtube_id}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _channel_name(info: dict) -> str | None:
    return info.get("channel") or info.get("uploader") or None


def write_record(record: dict) -> None:
    """Put one record in Redis with the liveness TTL. Raises: the caller decides."""
    RedisArchivist().set_message(key(record["youtube_id"]), record, expire=TTL)


def record(
    youtube_id: str,
    *,
    status: str = "downloading",
    title: str | None = None,
    channel_name: str | None = None,
    phase: str = "unknown",
    pct: float | None = None,
    stream_pct: float | None = None,
    overall: bool = False,
    bytes_done: float | None = None,
    total: float | None = None,
    speed: float | None = None,
    eta: float | None = None,
    frag: str | None = None,
) -> dict:
    """One shaped record. Pure: the writer decides when it reaches Redis."""
    return {
        "youtube_id": youtube_id,
        "title": title,
        "channel_name": channel_name,
        "status": status,
        "phase": phase,
        "pct": pct,
        "stream_pct": stream_pct,
        "overall": overall,
        "bytes": bytes_done,
        "total": total,
        "speed": speed,
        "eta": eta,
        "frag": frag,
        "ts": _now_iso(),
    }


def live_start(youtube_id: str, info: dict | None = None) -> dict:
    """A download is beginning for this id."""
    info = info or {}
    return record(
        youtube_id,
        title=info.get("title"),
        channel_name=_channel_name(info),
    )


def live_finish(youtube_id: str, info: dict | None = None) -> dict:
    """The file is complete: pct 100, status finished. The key then expires on its
    own -- 120 s of "it just finished" is the honest window, and a finished write
    replaces any error state the throttle previously wrote."""
    info = info or {}
    return record(
        youtube_id,
        status="finished",
        title=info.get("title"),
        channel_name=_channel_name(info),
        pct=100,
    )


def live_error(youtube_id: str, reason: str | None = None) -> dict:
    """The download failed. The reason belongs in the download row's own message
    store, not here -- this record only marks that the bar is over."""
    logger.info(f"[live] {youtube_id} download failed: {reason}")
    return record(youtube_id, status="error")


def phase_of(d: dict, info: dict) -> str:
    """Which of the requested streams this fragment belongs to."""
    found = _FORMAT_STREAM.search(d.get("filename") or "")
    if not found:
        return "unknown"
    wanted = info.get("requested_formats") or []
    ids = [str(f.get("format_id")) for f in wanted if f.get("format_id")]
    if not ids:
        # A single keyed stream in the default selector is the picture stream.
        return "video"
    if found.group(1) in ids:
        return "video" if ids.index(found.group(1)) == 0 else "audio"
    return "audio"


def _every_stream_size(info: dict) -> float | None:
    """The size of the whole file, when yt-dlp knows every requested stream's.

    `requested_formats` is what the selector asked for; a missing or approximate
    size on any one of them means the sum would be a guess, and a bar built on a
    guess is worse than one labelled by stream.
    """
    wanted = info.get("requested_formats") or []
    sizes = [f.get("filesize") or f.get("filesize_approx") for f in wanted]
    if wanted and all(sizes):
        return float(sum(sizes))
    return None


def _whole_file(seen: dict, d: dict, info: dict, downloaded, total):
    """The one bar's number: bank the finished streams, add the one in flight.

    Returns ``(pct, bytes_done, total_now)`` for the whole file, or ``None`` for the
    percentage when the size of any requested stream is unknown -- in which case the
    caller keeps the stream's own number and the caption names the stream.
    """
    stream = d.get("filename") or phase_of(d, info)
    if seen.get("stream") != stream:
        if seen.get("stream") is not None and seen.get("stream_total"):
            seen["done"] = seen.get("done", 0.0) + seen["stream_total"]
        seen["stream"] = stream
        seen["stream_total"] = total
    elif total:
        seen["stream_total"] = total
    whole = _every_stream_size(info)
    if not whole or downloaded is None:
        return None, downloaded, total
    done = seen.get("done", 0.0) + downloaded
    return max(0.0, min(100.0, round(100.0 * done / whole, 1))), done, whole


def observe(d: dict, *, clock=time.monotonic, writer=write_record, state=None):
    """One call from yt-dlp's progress hook.

    Pure apart from the writer, which is injectable so the tests can read what was
    sent without Redis. ``state`` is a per-downloader dict the caller holds: it is
    what makes the throttle per video rather than global, and the hook never blocks
    a download longer than a Redis SET.

    Writes at most once per second per video id, and always on ``finished``.
    """
    info = d.get("info_dict") or {}
    youtube_id = info.get("id")
    if not youtube_id:
        return None

    if state is None:
        state = {}
    seen = state.setdefault(youtube_id, {"last": None})

    if d.get("status") == "finished":
        seen["last"] = clock()
        written = live_finish(youtube_id, info)
        writer(written)
        return written

    downloaded = d.get("downloaded_bytes")
    total = d.get("total_bytes") or d.get("total_bytes_estimate")
    pct = None
    if downloaded is not None and total:
        pct = round(100.0 * downloaded / total, 1)

    overall_pct, bytes_done, total_now = _whole_file(seen, d, info, downloaded, total)

    frag = None
    if d.get("fragment_count"):
        frag = f"{d.get('fragment_index', 0)}/{d['fragment_count']}"

    now = clock()
    if seen["last"] is not None and now - seen["last"] < _THROTTLE:
        return None
    seen["last"] = now

    written = record(
        youtube_id,
        title=info.get("title"),
        channel_name=_channel_name(info),
        phase=phase_of(d, info),
        pct=overall_pct if overall_pct is not None else pct,
        stream_pct=pct,
        overall=overall_pct is not None,
        bytes_done=bytes_done,
        total=total_now,
        speed=d.get("speed"),
        eta=d.get("eta"),
        frag=frag,
    )
    writer(written)
    return written


_BROKEN: dict = {}


def log_hook_failure(youtube_id: str | None, exc: Exception) -> None:
    """Say a hook write failed -- once per video, never per fragment.

    A chatty log at fragment frequency is its own outage; the download itself is
    unaffected and the next successful write clears the state.
    """
    if _BROKEN.get(youtube_id):
        return
    _BROKEN[youtube_id] = True
    logger.warning(f"[live] progress hook failed for {youtube_id}: {exc}")


def hook(youtube_id_hint: str | None = None):
    """A yt-dlp-safe progress hook: throttling, never raising.

    yt-dlp calls hooks at fragment frequency; one failed Redis write here must
    never end a download, so every failure is caught and reported once per video.
    """
    state: dict = {}

    def _hook(d: dict) -> None:
        try:
            observe(d, state=state)
            info = d.get("info_dict") or {}
            _BROKEN.pop(info.get("id") or youtube_id_hint, None)
        except Exception as exc:  # noqa: BLE001 - a hook must not kill a download
            info = d.get("info_dict") or {}
            log_hook_failure(info.get("id") or youtube_id_hint, exc)

    return _hook
