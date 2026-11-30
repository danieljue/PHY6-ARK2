"""Read side of the per-download progress records: what the queue page shows.

The worker writes one heartbeat record per downloading video under ``live:<id>``
(`download.src.live`); this module reads all of them and shapes the answer the
template and the JSON route both render. Rules inherited from the rest of the shell:

* A Redis failure is ``ok: False`` -- an unanswered store must not paint as
  "nothing downloading", the same rule the queue rail already follows with
  ``counts.ok``.
* No second Redis connection: `RedisArchivist`, exactly as `BaseTask` uses it.
* The template does no arithmetic: every sentence a row needs is built here.
"""

from __future__ import annotations

from datetime import datetime, timezone

from common.src.ta_redis import RedisArchivist
from django.urls import NoReverseMatch, reverse
from download.src.live import KEY_PREFIX

_KB = 1024.0
_MB = _KB * 1024
_GB = _MB * 1024


def _human_size(value: float) -> str:
    if value >= _GB:
        return f"{value / _GB:.1f} GB"
    if value >= _MB:
        return f"{value / _MB:.1f} MB"
    return f"{value / _KB:.0f} KB"


def speed_human(speed) -> str | None:
    return _human_size(speed) + "/s" if speed else None


def eta_human(eta) -> str | None:
    """Seconds as a sentence piece: ``3m 12s``."""
    if not eta or eta <= 0:
        return None
    eta = int(eta)
    if eta >= 3600:
        hours, rest = divmod(eta, 3600)
        return f"{hours}h {rest // 60:02d}m"
    if eta >= 60:
        return f"{eta // 60}m {eta % 60:02d}s"
    return f"{eta}s"


def _age(record: dict, now: datetime) -> int | None:
    raw = record.get("ts")
    if not raw:
        return None
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return max(0, int((now - stamp).total_seconds()))


def _line(row: dict) -> str:
    """The one-line caption: ``downloading · 62% · audio · 1.2 MB/s · eta 3m``.

    Two shapes, because there are two honest numbers. When ``overall`` is set the
    bar and the number are one figure for the whole file, and the stream's name is
    context after it; when the stream sizes are unknown the percentage can only be
    the stream's own, so the stream's name goes before it -- which is what tells a
    reader why that number restarted.
    """
    parts = [row["status"]]
    if row["status"] == "downloading" and row["phase"] != "unknown":
        if row["overall"]:
            parts.append(f"{row['pct']}%")
            parts.append(row["phase"])
        else:
            # A record written before stream_pct existed, or by a writer that could
            # not compute it: the percentage it does carry is the stream's own.
            share = row["stream_pct"] if row["stream_pct"] is not None else row["pct"]
            parts.append(f"{row['phase']} {share}%")
    elif row["pct"] is not None:
        parts.append(f"{row['pct']}%")
    if row["speed_human"]:
        parts.append(row["speed_human"])
    if row["eta_human"]:
        parts.append(f"eta {row['eta_human']}")
    if row["frag"]:
        parts.append(f"fragment {row['frag']}")
    return " · ".join(parts)


def _row(record: dict, now: datetime) -> dict:
    pct = record.get("pct")
    stream_pct = record.get("stream_pct")
    try:
        href = reverse("ui:video", args=[record.get("youtube_id") or ""])
    except NoReverseMatch:
        href = ""
    row = {
        "id": record.get("youtube_id") or "",
        "title": record.get("title") or record.get("youtube_id") or "",
        "channel": record.get("channel_name"),
        "status": record.get("status") or "downloading",
        "phase": record.get("phase") or "unknown",
        "pct": round(pct) if isinstance(pct, (int, float)) else None,
        "stream_pct": (
            round(stream_pct) if isinstance(stream_pct, (int, float)) else None
        ),
        "overall": bool(record.get("overall")),
        "speed_human": speed_human(record.get("speed")),
        "eta_human": eta_human(record.get("eta")),
        "frag": record.get("frag"),
        "age": _age(record, now),
        "href": href,
    }
    row["line"] = _line(row)
    return row


def _paused_line(archivist: RedisArchivist) -> str | None:
    """The download task's own last message line, if it left one.

    A paused or throttling run has no heartbeat to show -- its bar is legitimately
    absent -- but the run's last progress message ("Pausing - stepping away for
    4 min") is the sentence that explains why. The message store is the same one
    `BaseTask.send_progress` writes and the status page reads.
    """
    items = archivist.list_items("message:download")
    stampeds = [item for item in items if item.get("date") and item.get("messages")]
    if not stampeds:
        return None
    newest = max(stampeds, key=lambda item: item["date"])
    first = newest["messages"][0]
    return str(first) if first else None


def _failed_snapshot(now: datetime) -> dict:
    """An unanswered Redis must not read as 'nothing is transferring'."""
    return {
        "ok": False,
        "rows": [],
        "by_id": {},
        "paused": None,
        "now": now.isoformat(),
        "now_time": now.strftime("%H:%M:%S"),
    }


def active(records=None, now=None) -> dict:
    """Every live record, newest first, shaped for the template.

    ``records`` is a test seam: a callable returning the raw record dicts, so the
    shape is testable without Redis. ``now`` is injectable for the same reason.
    """
    now = now or datetime.now(timezone.utc)
    archivist = None
    try:
        if records is not None:
            raw = list(records())
        else:
            archivist = RedisArchivist()
            keys = archivist.list_keys(KEY_PREFIX)
            raw = [archivist.get_message_dict(one) for one in keys]
    except Exception:  # noqa: BLE001 - visible, never a 500
        return _failed_snapshot(now)

    # A paused run's own message is a nicety: a failed read of it blanks the
    # line, never the rows -- and never turns into a 500 or into ok=False.
    try:
        if archivist is None:
            archivist = RedisArchivist()
        paused = _paused_line(archivist)
    except Exception:  # noqa: BLE001
        paused = None

    rows = sorted((_row(one, now) for one in raw), key=lambda row: row.get("age") or 0)
    return {
        "ok": True,
        "rows": rows,
        "by_id": {row["id"]: row for row in rows if row["id"]},
        "paused": paused,
        "now": now.isoformat(),
        "now_time": now.strftime("%H:%M:%S"),
    }
