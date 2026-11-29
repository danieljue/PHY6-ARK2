"""The transcription queue as the operator sees it (stories C1/C3, the 23:00 check).

Two reads, one page, GET only. The first read is `ta_asr_queue` -- what was asked for, by
whom, and how long ago; the second is `ta_video` -- how much of the archive still has no
transcript at all. Those are different numbers and the page says which is which, because the
failure this screen exists to prevent is an operator reading one and believing the other.

The queue index is `common.src.asrqueue`'s, read here with that module's `INDEX` and field
names. This view only reads it: filing a request is the video page's POST, and draining it
is the GPU tool's job.

No speed figure is rendered anywhere. This process cannot see the machines that transcribe,
so any figure here would be arithmetic over a row count, which is a guess dressed as a
measurement. The rail says so and names what would answer it.
"""

from __future__ import annotations

import logging

from common.src import asrqueue
from common.src.es_connect import INDEX_MISSING_ERROR, ElasticWrap
from django.shortcuts import render
from django.utils import timezone
from ui.src import asrstatus
from ui.views import ShellView

logger = logging.getLogger(__name__)


def queue_response():
    """One search over `ta_asr_queue`. Split out so a test can replace the index read."""
    return ElasticWrap(f"{asrqueue.INDEX}/_search").post(asrstatus.queue_body())


def work_response():
    """Count the `ta_video` documents with no transcript. Split out for the same reason."""
    return ElasticWrap(f"{asrstatus.VIDEO_INDEX}/_search").post(asrstatus.work_body())


def _read(label: str, fetch):
    """Run one index read and, if it fails, say which one broke.

    A 404 carrying `index_not_found_exception` is an empty index, not a failure -- the same
    reading `common.src.asrqueue.pending` makes, so this page and the API agree that a queue
    nobody has written to yet is empty. Everything else is a refusal: an unreachable shard,
    a timeout or a 503 from a proxy must not be painted as zeros, because a queue that reads
    "0 waiting" while the cluster is down is the worst answer this page can give.
    """
    try:
        data, status = fetch()
    except Exception as error:  # a stalled cluster, a non-JSON body, a dead connection
        logger.warning(f"[ui] asr page: {label} read failed: {error}")
        return None, f"The {label} read failed: {error}"
    if status == 404 and INDEX_MISSING_ERROR in str(data):
        return {}, None
    if status != 200:
        logger.warning(f"[ui] asr page: {label} read failed with status {status}")
        return None, f"The {label} read failed (status {status})"
    return data, None


class AsrView(ShellView):
    """What is waiting to be transcribed, and what still has no words at all.

    Signed in, GET only, like every read page of the shell: `http_method_names` is what the
    URL policy audit reads at import time, so this page cannot grow a verb by accident.
    """

    http_method_names = ["get", "head", "options"]

    def get(self, request):
        now = timezone.now()

        queue_data, queue_failure = _read("queue (ta_asr_queue)", queue_response)
        work_data, work_failure = _read("work left (ta_video)", work_response)
        failures = [message for message in (queue_failure, work_failure) if message]
        if failures:
            response = render(
                request,
                "ui/asr/page.html",
                {"failure": " ".join(f"{message}." for message in failures)},
            )
            response.status_code = 503
            return response

        queue = asrstatus.shape_queue(queue_data, now=now)

        return render(
            request,
            "ui/asr/page.html",
            {
                "failure": None,
                "queue": queue,
                "work": asrstatus.shape_work(work_data),
                "counts": queue["counts"],
                "rows_by_status": queue["by_status"],
                "oldest_requested": queue["oldest_requested"],
                "oldest_claim": queue["oldest_claim"],
                "stale_claims": queue["stale_claims"],
            },
        )
