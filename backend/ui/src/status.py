"""What the archive is doing, read from the things that know it.

Four questions, four reads, and no arithmetic the reads do not support:

* **Elasticsearch** -- the cluster's own health word, and how many documents each of the
  three indices holds. An answer without a number is `unknown`, never `0`: "0 videos" is a
  claim about the archive, and a response that does not carry a total has not made it.
* **The queue** -- depth by status, from `common.src.queuestats`, which already builds the
  aggregation for `GET /api/queue/stats/`. A second definition of "queue depth" is how two
  pages start disagreeing.
* **The scheduled tasks** -- the last record each task name left, its status word, what it
  said, and how long ago. This is upstream #857 and #967: a beat that stopped scheduling
  looks exactly like a beat with nothing to do unless somebody prints the age.
* **Read-only mode** -- whether `TA_UI_READ_ONLY` is on, in words.

The one claim this module refuses to make is a stalled beat it cannot prove. A task's
interval comes from the beat's own crontab row, when that row exists and its cron shape can
be read as a period; otherwise the page prints the age and says the interval is not known
here. There is no fallback constant to compare against, because a notice built on a guessed
interval is a false alarm with a number attached.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from common.src import queuestats
from ui.src.asrstatus import parse_stamp

logger = logging.getLogger(__name__)

VIDEO_INDEX = "ta_video"
SUBTITLE_INDEX = "ta_subtitle"
DOWNLOAD_INDEX = "ta_download"

#: (index, label, what one document is). The three counts the operator asks for first.
COUNTED = (
    (VIDEO_INDEX, "Videos in the archive", "one document per archived video"),
    (SUBTITLE_INDEX, "Subtitle documents", "one document per caption track"),
    (DOWNLOAD_INDEX, "Rows in the download queue", "pending, ignored and done alike"),
)

#: What each health word means. The word itself is printed either way -- a colour alone is
#: the one thing a screen reader and a colour-blind operator both lose.
HEALTH_WORDS = {
    "green": "every shard is assigned",
    "yellow": "every primary shard is assigned, but at least one replica is not",
    "red": "at least one primary shard is unassigned, so part of the archive cannot be read",
}

HEALTH_UNKNOWN = (
    "the cluster answered without a health status this page knows, so it is unknown"
)

UNKNOWN = "unknown"

#: A task result is a sentence, not a document. Long lists are cut with an ellipsis rather
#: than a claim that the rest was empty.
MAX_RESULT = 400


def count_of(data) -> int | None:
    """The document count in a `_count` answer, or None when the answer has no number.

    Elasticsearch answers `{"count": n, "_shards": ...}`; older clusters put the same fact
    under `hits.total.value`. Anything else -- an error body, a proxy's HTML, a bare `{}` --
    is None, and the page prints `unknown` rather than reading an absent number as zero.
    """
    if not isinstance(data, dict):
        return None

    count = data.get("count")
    if isinstance(count, int) and not isinstance(count, bool):
        return count

    hits = data.get("hits")
    total = hits.get("total") if isinstance(hits, dict) else None
    value = total.get("value") if isinstance(total, dict) else total
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def cluster_health(data) -> dict:
    """The cluster's health word, and what that word means."""
    status = str((data or {}).get("status") or "").strip().lower()
    return {
        "status": status or UNKNOWN,
        "word": HEALTH_WORDS.get(status) or HEALTH_UNKNOWN,
        "known": status in HEALTH_WORDS,
    }


def queue_depth(data) -> dict | None:
    """Depth by status, or None when the answer did not carry the aggregation.

    Shaped by `common.src.queuestats`, the module behind `GET /api/queue/stats/`, so the
    numbers here and the numbers there are the same numbers. `None` is not an empty queue:
    an answer without `by_status` says nothing about how many rows are waiting.
    """
    aggregations = (data or {}).get("aggregations") or {}
    if "by_status" not in aggregations:
        return None
    shaped = queuestats.shape_stats(data)
    return {
        "total": shaped["total"],
        "pending": shaped["pending"],
        "by_status": shaped["by_status"],
    }


# --- ages and intervals, in words ----------------------------------------------------


def _unit(value: int, singular: str, plural: str) -> str:
    return f"{value} {singular if value == 1 else plural}"


def age_words(seconds) -> str:
    """An age in words: `45 seconds ago`, `3 minutes ago`, `2 days ago`, or `unknown`.

    None stays `unknown`: a record with no readable stamp cannot testify about its own age,
    and `0 seconds ago` would read like a measurement rather than a gap in the evidence.
    """
    if seconds is None:
        return UNKNOWN
    seconds = max(0.0, float(seconds))
    if seconds < 1:
        return "less than a second ago"
    if seconds < 60:
        return f"{_unit(int(seconds), 'second', 'seconds')} ago"
    if seconds < 3600:
        return f"{_unit(int(seconds // 60), 'minute', 'minutes')} ago"
    if seconds < 86400:
        return f"{_unit(int(seconds // 3600), 'hour', 'hours')} ago"
    return f"{_unit(int(seconds // 86400), 'day', 'days')} ago"


def period_words(seconds) -> str:
    """An interval in words: `20 minutes`, `1 hour`, `1 day`, `7 days`."""
    if seconds is None:
        return UNKNOWN
    seconds = int(seconds)
    if seconds and seconds % 86400 == 0:
        return _unit(seconds // 86400, "day", "days")
    if seconds and seconds % 3600 == 0:
        return _unit(seconds // 3600, "hour", "hours")
    if seconds and seconds % 60 == 0:
        return _unit(seconds // 60, "minute", "minutes")
    return _unit(seconds, "second", "seconds")


def cron_period(cron) -> int | None:
    """Seconds between two firings of a three-field crontab, or None when not certain.

    Only the shapes this archive actually schedules are read: every N minutes, every hour
    at a fixed minute, once a day, once a week (and an every-minute beat, which is 60). A
    list, a range, a step in the hour field or a day-of-week name returns None, and the page
    then says the interval is not known rather than comparing an age against a period it
    invented.
    """
    parts = str(cron or "").split()
    if len(parts) != 3:
        return None
    minute, hour, day_of_week = parts

    if day_of_week != "*":
        # A single day, with both time fields fixed, is a weekly beat. A day *list* fires
        # unevenly through the week and has no single period, so it is not read here.
        if minute.isdigit() and hour.isdigit() and day_of_week.isdigit():
            return 7 * 86400
        return None
    if hour == "*":
        if minute == "*":
            return 60
        if minute.isdigit():
            return 3600
        if minute.startswith("*/") and minute[2:].isdigit():
            step = int(minute[2:])
            return step * 60 if step > 0 else None
        return None
    if minute.isdigit() and hour.isdigit():
        return 86400
    return None


def beat_rows(names) -> dict[str, dict]:
    """The beat's own rows for these tasks: crontab, interval, and whether it is switched on.

    One query for all the names. A task with no row is not scheduled at all, and a crontab
    this page cannot turn into a period is None -- never a made-up interval, because the
    stalled notice compares an age against it. A database that cannot be read leaves every
    task's interval unknown instead of failing the page: the console's job is to say what it
    could read, and this is one read among several.
    """
    try:
        from task.models import CustomPeriodicTask

        rows = CustomPeriodicTask.objects.filter(name__in=list(names)).select_related(
            "crontab"
        )
        found = {}
        for task in rows:
            cron = task.schedule_parsed if task.crontab_id else ""
            found[task.name] = {
                "cron": cron,
                "seconds": cron_period(cron),
                "enabled": bool(task.enabled),
            }
        return {name: found.get(name, {}) for name in names}
    except Exception as error:  # a missing table, a dead database, an unreadable cron
        logger.warning(
            f"[ui] status page: the beat's schedule could not be read: {error}"
        )
        return {name: {} for name in names}


def task_names() -> list[str]:
    """The tasks that actually exist, in the order `task_config.py` declares them.

    Imported here rather than at module import: `task` builds the Celery app when it is
    imported, and this module is loaded when the URLconf is.
    """
    from task.src.task_config import TASK_CONFIG

    return list(TASK_CONFIG)


# --- the last result each task left --------------------------------------------------


def _record_stamp(record: dict | None):
    """When this record last had something to say, or None.

    `date_done` is when the result was written and `date` is when the run was recorded.
    `date_done` is False on a run that has not finished, so a falsy value is skipped rather
    than read as 1970 -- which would have made every running task look decades stale.
    """
    for key in ("date_done", "date"):
        raw = (record or {}).get(key)
        if not raw or isinstance(raw, bool):
            continue
        stamp = parse_stamp(raw)
        if stamp is not None:
            return stamp
    return None


def last_record(records) -> dict | None:
    """The newest record a task name left, or None when it left none.

    The newest by its own stamp, not by position: `TaskRedis.get_all` promises no order, and
    "the last one in whatever redis returned" is not a fact about the task.
    """
    records = [record for record in (records or []) if isinstance(record, dict)]
    if not records:
        return None

    newest = None
    newest_stamp = None
    for index, record in enumerate(records):
        stamp = _record_stamp(record)
        if stamp is None:
            continue
        if newest_stamp is None or stamp >= newest_stamp:
            newest, newest_stamp = record, stamp
    return newest if newest is not None else records[0]


def result_text(result) -> str:
    """What the record said, as one line. An empty result is named, not blank."""
    if isinstance(result, (list, tuple)):
        text = " · ".join(str(item) for item in result if item not in (None, ""))
    elif isinstance(result, dict):
        text = ", ".join(f"{key}: {value}" for key, value in result.items())
    elif result is None:
        text = ""
    else:
        text = str(result)

    text = text.strip()
    if not text:
        return "the record carries no result"
    if len(text) > MAX_RESULT:
        return text[:MAX_RESULT] + "…"
    return text


def _interval_note(scheduled: dict, interval) -> str:
    """Why this row's interval is unknown, when it is. Empty when it is known."""
    if not scheduled:
        return (
            "this task has no row in the beat, so it is not scheduled here and its "
            "interval is not known"
        )
    if interval is None:
        cron = scheduled.get("cron") or "(no crontab)"
        return (
            f"the crontab {cron!r} is not a shape this page can read as an interval, "
            "so the interval is not known here"
        )
    if scheduled.get("enabled") is False:
        return (
            "this task is switched off in the beat, so its age says nothing about the "
            "scheduler"
        )
    return ""


def _stalled_notice(title: str, age: str, interval) -> str:
    return (
        f"The beat looks stalled: {title} last reported {age} and the beat runs it every "
        f"{period_words(interval)}, so more than twice that has passed."
    )


def task_rows(names, records_for, beat, now=None) -> list[dict]:
    """One row per task name: status word, result, age, interval, and whether it is stalled.

    `records_for` is `TaskManager().get_tasks_by_name`, passed in so this shape can be
    tested without redis and the view can hand over the real manager. `beat` is
    `beat_rows(...)`. A stall is claimed only when the interval is known, the task is on,
    and the age is more than twice that interval -- arithmetic, or silence.
    """
    from task.src.task_config import TASK_CONFIG

    now = now or datetime.now(timezone.utc)
    rows = []
    for name in names:
        record = last_record(records_for(name))
        scheduled = beat.get(name) or {}
        interval = scheduled.get("seconds")

        stamp = _record_stamp(record)
        age_seconds = (now - stamp).total_seconds() if stamp is not None else None
        if age_seconds is not None:
            age_seconds = max(0.0, age_seconds)
        age = age_words(age_seconds)

        stalled = bool(
            scheduled.get("enabled") is not False
            and interval
            and age_seconds is not None
            and age_seconds > 2 * interval
        )

        if record is None:
            status_word = "no record"
            result = "no record at all: this task has not reported since the ledger was cleared"
        else:
            status_word = record.get("status") or UNKNOWN
            result = result_text(record.get("result"))

        title = (TASK_CONFIG.get(name) or {}).get("title") or name
        rows.append(
            {
                "name": name,
                "title": title,
                "status": status_word,
                "result": result,
                "age": age,
                "age_seconds": age_seconds,
                "interval": interval,
                "interval_text": (
                    f"the beat runs this every {period_words(interval)}"
                    if interval
                    else ""
                ),
                "note": _interval_note(scheduled, interval),
                "stalled": stalled,
                "stalled_notice": (
                    _stalled_notice(title, age, interval) if stalled else ""
                ),
            }
        )
    return rows
