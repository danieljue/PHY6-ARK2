"""`GET /v2/status/`: the operator's console, staff only and read only.

Four sections, each with its own read and its own failure line:

    Elasticsearch   `_cluster/health`, then one `_count` per index
    Download queue  one search over `ta_download`, shaped by common.src.queuestats
    Scheduled tasks one `TaskManager().get_tasks_by_name(...)` per task name
    Read-only mode  the seatbelt's flag, in words

A failed read is a 503 that names the read, and the number it would have shown says
`unknown` -- never `0`. That is the rule the transcription page already follows, for the
same reason: an operator who reads "0 videos" while the cluster is down will spend the night
looking for the wrong fault.

The reads live in this module as small functions so a test can replace them, exactly as
`views_asr` does with the two index reads it needs. Nothing here reaches the archive any
other way: no write, no task start, no redis key of its own.

`http_method_names` says GET/HEAD/OPTIONS and nothing else, which is what
`ui.src.policy` audits at URLconf import: this page must not grow a verb by accident.
"""

from __future__ import annotations

import logging

from common.src import queuestats
from common.src.es_connect import INDEX_MISSING_ERROR, ElasticWrap
from django.http import HttpResponseForbidden
from django.shortcuts import render
from ui.src import seatbelt, status
from ui.views import ShellView

logger = logging.getLogger(__name__)

TEMPLATE = "ui/status/page.html"


def health_response():
    """One read: the cluster's own health."""
    return ElasticWrap("_cluster/health").get(timeout=5)


def count_response(index):
    """One read: how many documents one index holds."""
    return ElasticWrap(f"{index}/_count").get(timeout=5)


def queue_response():
    """One read: the queue's status aggregation, asked for by the module that shapes it.

    `common.src.queuestats` builds both the body and the summary for
    `GET /api/queue/stats/`. Reusing them is the whole rule: a second definition of "queue
    depth" is how two pages start disagreeing about the same index.
    """
    return ElasticWrap(f"{queuestats.QUEUE_INDEX}/_search").get(
        data=queuestats.stats_body(), timeout=30
    )


def task_records(name):
    """One read per task name: the records that name left in redis.

    `TaskManager` is imported inside the function rather than at module import, because
    importing `task` builds the Celery app and this module is loaded when the URLconf is.
    """
    from task.src.task_manager import TaskManager

    return TaskManager().get_tasks_by_name(name)


def task_names():
    """The task names that actually exist, in the order the app declares them."""
    return status.task_names()


def beat_rows(names):
    """One read: the beat's own rows, as intervals this page may compare an age against."""
    return status.beat_rows(names)


def _read(label: str, fetch, *args):
    """Run one read and, if it fails, say which one broke. Returns (data, failure)."""
    try:
        data, code = fetch(*args)
    except Exception as error:  # a stalled cluster, a non-JSON body, a dead connection
        logger.warning(f"[ui] status page: {label} read failed: {error}")
        return None, f"The {label} read failed: {error}"
    if code != 200:
        logger.warning(f"[ui] status page: {label} read failed with status {code}")
        return None, f"The {label} read failed (status {code})"
    return data, None


def _count(index: str):
    """(count or None, failure or None) for one index.

    A 404 carrying `index_not_found_exception` is an empty index, not a failed read: the
    archive has never written a document of that kind, so zero is the honest answer. Any
    other non-200 is a refusal named after this index.
    """
    try:
        data, code = count_response(index)
    except Exception as error:
        logger.warning(f"[ui] status page: {index} count read failed: {error}")
        return None, f"The {index} count read failed: {error}"
    if code == 404 and INDEX_MISSING_ERROR in str(data):
        return 0, None
    if code != 200:
        logger.warning(
            f"[ui] status page: {index} count read failed with status {code}"
        )
        return None, f"The {index} count read failed (status {code})"
    return status.count_of(data), None


class StatusView(ShellView):
    """The console. Staff only, GET only, every read named if it fails."""

    http_method_names = ["get", "head", "options"]

    def dispatch(self, request, *args, **kwargs):
        # The same two lines the gate draws: `ShellView` sends an anonymous visitor to the
        # login page, and a signed-in non-administrator is refused here, before any read.
        if request.user.is_authenticated and not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can see the archive's status"
            )
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        failures: list[str] = []

        health_data, health_failure = _read("Elasticsearch health", health_response)
        if health_failure:
            failures.append(health_failure)

        counts = []
        for index, label, note in status.COUNTED:
            count, failure = _count(index)
            if failure:
                failures.append(failure)
            # `unknown` is printed by the view, not by the template: a number formatted
            # here is a number the tests can read without guessing at markup.
            counts.append(
                {
                    "index": index,
                    "label": label,
                    "note": note,
                    "text": status.UNKNOWN if count is None else str(count),
                }
            )

        queue_data, queue_failure = _read("queue depth (ta_download)", queue_response)
        if queue_failure:
            failures.append(queue_failure)

        rows: list[dict] = []
        task_failure = None
        names = task_names()
        try:
            rows = status.task_rows(names, task_records, beat_rows(names))
        except Exception as error:  # redis down, or a record that cannot be read
            logger.warning(f"[ui] status page: scheduled task read failed: {error}")
            task_failure = f"The scheduled-task read failed: {error}"
            failures.append(task_failure)

        read_only = seatbelt.read_only()
        context = {
            "failures": failures,
            "health": (
                status.cluster_health(health_data) if health_data is not None else None
            ),
            "health_failure": health_failure,
            "counts": counts,
            "queue": (
                status.queue_depth(queue_data) if queue_data is not None else None
            ),
            "queue_failure": queue_failure,
            "tasks": rows,
            "task_failure": task_failure,
            "read_only": read_only,
            "read_only_text": "on" if read_only else "off",
        }

        response = render(request, TEMPLATE, context)
        if failures:
            # The page still renders: what it could read is shown, what it could not is
            # named, and the status code says one of the reads refused.
            response.status_code = 503
        return response
