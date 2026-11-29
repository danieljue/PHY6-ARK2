"""Celery tasks owned by the download app.

Celery autodiscovers ``<app>.tasks`` for every INSTALLED_APPS entry, so this
module is where a queue gesture that needs more than one task lives.

The browser extension's click is one gesture with three effects: parse and
queue the video, move it to the front of the queue, and start a run even with
the automatic switch off. A click is a person, and ``download_pending`` reads
``force=True`` exactly as that; without it a click on a stack with ``auto_download``
off enqueues the video and nothing ever starts it (the beat is gated by the same
switch). ``extrac_dl`` in the task app owns the parse-and-queue effect; this
module chains the other two behind it instead of teaching ``extrac_dl`` about
the priority tier, which would grow a dependency in the wrong direction.
"""

import logging

from celery import shared_task
from common.src.es_connect import ElasticWrap
from download.src.priority import QUEUE_INDEX, PriorityBump
from task.tasks import download_pending

logger = logging.getLogger(__name__)


def _pending_ids(youtube_ids: list) -> list:
    """the ids that currently sit in the queue as pending

    A click on a video that never entered the queue - already indexed, live,
    premium - must not fabricate work: bumping an id with no pending queue doc
    either errors harmlessly or, on a stale downloaded doc, resurrects it. So
    the bump only reorders rows the extract step actually kept.
    """
    response, status = ElasticWrap(f"{QUEUE_INDEX}/_mget").post({"ids": youtube_ids})
    docs = response.get("docs", []) if isinstance(response, dict) else []
    return [
        doc["_id"]
        for doc in docs
        if doc.get("found") and (doc.get("_source") or {}).get("status") == "pending"
    ]


@shared_task(name="download_bump_front")
def bump_to_front(youtube_ids) -> int:
    """move queued videos to the front, then start a run as the person asked

    The stamp is an epoch-millisecond bump, so it outranks every keyword rule
    and every earlier bump: the most recent click is the one at the top. The
    force-start comes after the bump, with refresh inside ``by_ids``, so the
    run's first pick sees the stamps.
    """
    ids = [i for i in youtube_ids if i]
    if not ids:
        return 0
    bumpable = _pending_ids(ids)
    if not bumpable:
        logger.info(f"[download][bump] none of {ids} is pending, nothing to bump")
        return 0
    updated = PriorityBump().by_ids(bumpable, download_now=True)
    logger.info(f"[download][bump] bumped {updated} to the front: {bumpable}")
    if updated:
        download_pending.delay(force=True)
    return updated
