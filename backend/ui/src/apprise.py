"""The apprise-facing half of the scheduling screen: reads, writes, and the transport.

Every notification URL this archive has lives in the same document the API writes,
`ta_config/_doc/notify`, one key per task name, each holding a list of URLs
(`task/src/notify.py` is the module behind `GET /api/task/notification/`). This module
reads and rewrites that document with `ElasticWrap` -- the same write path, the same
document, so the API and the shell can never disagree about what is configured.

Quiet hours are the one setting the apprise library does not support itself and the
task runner's own send path (`task.tasks.BaseTask`, outside this package) does not
consult. They are therefore saved into the main config document under the top-level
key `apprise_schedule` -- a key nothing else defines, so `AppConfig.update_config`'s
merge keeps it -- and this module carries `quiet_active`, the one function a send path
calls to know whether it is inside them. The schedule page says in a sentence what is
wired where; a setting that pretends to be wired when it is not is the failure this
package was told never to make.

The transport is `transport()`, one function returning an `apprise.Apprise`, so a test
can replace it and no test ever sends a real message.
"""

from __future__ import annotations

import logging
import re

import apprise
from datetime import datetime

from appsettings.src.config import AppConfig
from common.src.es_connect import ElasticWrap

logger = logging.getLogger(__name__)

#: The document the API's notification endpoints read and write.
NOTIFY_PATH = "ta_config/_doc/notify"

#: Where the quiet-hours sentence lives in the main config document. A top-level key
#: no other component defines, so `update_config`'s dict merge preserves it and the
#: settings API's serializer (which reads known keys) neither reads nor removes it.
QUIET_KEY = "apprise_schedule"

#: `HH:MM-HH:MM`. A single span; overnight spans (22:00-06:00) are supported, two
#: separate spans are not, and the refusal says so.
QUIET_SHAPE = r"^\d{1,2}:\d{2}-\d{1,2}:\d{2}$"


def notify_doc() -> dict:
    """One read of the notify document's source, or {} when there is none yet."""
    data, code = ElasticWrap(NOTIFY_PATH).get(print_error=False)
    if code != 200:
        return {}
    return data.get("_source") or {}


def load_urls() -> dict[str, list[str]]:
    """Task name -> URL list, exactly as the API's serializer would shape it."""
    return {
        key: value for key, value in notify_doc().items() if isinstance(value, list)
    }


def parse_urls(raw: str) -> tuple[list[str], str | None]:
    """A textarea into a URL list: one URL per line, blanks dropped.

    Returns ([urls], None) or (None, refusal). Empty text means an empty list -- that
    is the operator asking for none, which is a real instruction, not a mistake.
    """
    urls = [line.strip() for line in (raw or "").splitlines() if line.strip()]
    return urls, None


def save_urls(task_name: str, urls: list[str]) -> bool:
    """Replace one task's URL list, read-modify-write, the API's document.

    Returns whether the write was accepted. An empty list removes the key, which is
    what the API's delete endpoint would have left behind.
    """
    source = notify_doc()
    if urls:
        source[task_name] = urls
    else:
        source.pop(task_name, None)
    _, code = ElasticWrap(NOTIFY_PATH).post(source)
    if code != 200:
        logger.warning(f"[ui] apprise: saving urls for {task_name} failed ({code})")
        return False
    return True


def events() -> list[dict]:
    """The events that can fire, in the order `task_config` declares them.

    Imported inside the function: `task` builds the Celery app when its package is
    imported, and this module is loaded when the URLconf is.
    """
    from task.src.task_config import TASK_CONFIG

    return [
        {"name": name, "title": (TASK_CONFIG.get(name) or {}).get("title") or name}
        for name in TASK_CONFIG
    ]


def transport() -> "apprise.Apprise":
    """The one seam a test replaces instead of the network. Never a real send in tests."""
    return apprise.Apprise()


def test_send(url: str) -> tuple[bool, str]:
    """Send one test message and answer with a sentence, whatever happened.

    A URL apprise refuses to parse, a transport that reports failure and a transport
    that raises are three different sentences -- never silence, because a button that
    quietly does nothing is the one failure this page was built to make impossible.
    """
    if not (url or "").strip():
        return False, "No URL was given, so nothing was sent."
    try:
        apobj = transport()
        if not apobj.add(url.strip()):
            return False, f"apprise refused the URL {url.strip()!r} as malformed."
        sent = apobj.notify(
            title="[PHY6 ARK2] test notification",
            body="This is a test notification from the scheduling settings page.",
        )
    except Exception as error:  # a dead plugin, a bad import, a transport that throws
        logger.warning(f"[ui] apprise: test send raised: {error}")
        return False, f"The test send raised an error: {error}"
    if sent:
        return True, "Test notification sent."
    return False, (
        "apprise reported the notification as not sent; check its log lines "
        "in the container log for the transport's own reason."
    )


def parse_quiet_hours(raw) -> tuple[str | None, str | None]:
    """A quiet-hours field into the value the config document carries.

    Accepts `HH:MM-HH:MM` in 24-hour clock, or empty for none. Returns
    (value, None) or (None, refusal) that names what the browser sent.
    """
    text = (raw or "").strip()
    if not text:
        return "", None
    if not re.match(QUIET_SHAPE, text):
        return None, (
            f"{text!r} is not a quiet-hours span; use start-end in 24-hour clock, "
            "like 22:00-06:00, or leave it empty for none."
        )
    start, end = text.split("-")
    if not _clock_minutes(start) or not _clock_minutes(end):
        return None, f"{text!r} is not a quiet-hours span: one side is not a time."
    if start == end:
        return None, f"{text!r} names the same time twice, which is not a span."
    return text, None


def _clock_minutes(text: str) -> int | None:
    """Minutes since midnight for a valid HH:MM, or None."""
    hours, _, minutes = text.partition(":")
    if not (hours.isdigit() and minutes.isdigit()):
        return None
    hour, minute = int(hours), int(minutes)
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


def quiet_active(spec, now: datetime | None = None) -> bool:
    """Is the given quiet-hours span covering `now`?

    None, empty or unreadable is never quiet -- an unreadable span suppresses nothing,
    and the schedule page shows what it reads. An overnight span (22:00-06:00) is
    active from midnight to its end and from its start to midnight.
    """
    now = now or datetime.now()
    if not spec or "-" not in str(spec):
        return False
    parts = str(spec).split("-")
    if len(parts) != 2:
        return False
    start, end = _clock_minutes(parts[0]), _clock_minutes(parts[1])
    if start is None or end is None:
        return False
    minute_of_day = now.hour * 60 + now.minute
    if start <= end:
        return start <= minute_of_day < end
    return minute_of_day >= start or minute_of_day < end


def quiet_stored() -> str | None:
    """The saved quiet-hours span, or None when the config could not be read."""
    try:
        value = AppConfig().config.get(QUIET_KEY) or {}
    except Exception as error:
        logger.warning(f"[ui] apprise: config read failed: {error}")
        return None
    return value.get("quiet_hours")


def save_quiet_hours(value: str | None) -> bool:
    """Write the quiet-hours span into the main config document."""
    AppConfig().update_config({QUIET_KEY: {"quiet_hours": value or ""}})
    return True
