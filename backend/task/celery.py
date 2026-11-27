"""initiate celery"""

import os

from celery import Celery
from common.src.env_settings import EnvironmentSettings


def con_parser():
    """allow for unix socket parsing"""
    redis_con = EnvironmentSettings.REDIS_CON
    if redis_con.startswith("unix://"):
        redis_con = EnvironmentSettings.REDIS_CON.replace(
            "unix://", "redis+socket://", 1
        )

    return redis_con


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
app = Celery(
    "tasks", broker=con_parser(), backend=con_parser(), result_extended=True
)
app.config_from_object(
    "django.conf:settings", namespace=EnvironmentSettings.REDIS_NAME_SPACE
)
app.autodiscover_tasks()
app.conf.timezone = EnvironmentSettings.TZ

# ---------------------------------------------------------------------------
# PHY6: broker/worker tuning.
#
# Set here rather than in Django settings because config_from_object() above
# uses REDIS_NAME_SPACE ("ta:") as its namespace - a plain CELERY_* setting
# would never be read, so it would look configured while doing nothing.
# ---------------------------------------------------------------------------
app.conf.update(
    # A download can legitimately run for hours. The broker's default
    # visibility timeout is 3600s, so a task still running after an hour is
    # treated as lost and redelivered - the same video, downloaded twice.
    broker_transport_options={"visibility_timeout": 50400},  # 14h
    result_backend_transport_options={"visibility_timeout": 50400},
    # Ack only after the task returns, so a killed worker (deploy, OOM, the
    # max-tasks-per-child recycle) re-runs the task instead of dropping it.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # Four prefetched multi-hour downloads park on one child while the other
    # three sit idle; one at a time keeps the pool even.
    worker_prefetch_multiplier=1,
    # Backstop against a wedged yt-dlp. Must stay below visibility_timeout so a
    # task cannot be redelivered while it is still being killed.
    task_soft_time_limit=39600,  # 11h
    task_time_limit=43200,  # 12h
    # The UI reads task state from RedisArchivist messages, not AsyncResult, so
    # results would otherwise accumulate one per task forever.
    result_expires=3600,
    broker_connection_retry_on_startup=True,
)


# PHY6: the worker hijacks the root logger, so Django's LOGGING file handler never
# reaches it. Attach the same rotating file handler here, which is what makes worker
# output (downloads, metadata, tracebacks) visible at /logs/ and durable across a
# container recreate. Idempotent - see attach_file_handler().
from celery.signals import after_setup_logger, worker_ready  # noqa: E402  pylint: disable=wrong-import-position


@after_setup_logger.connect
def _phy6_attach_file_logger(logger=None, **_kwargs):  # pylint: disable=unused-argument
    """attach the rotating file handler to the worker logger"""
    from common.logs import attach_file_handler

    attach_file_handler(logger)

@worker_ready.connect
def _phy6_release_gate_from_a_dead_worker(sender=None, **_kwargs):  # pylint: disable=unused-argument
    """A container roll kills every process that could hold the YouTube gate.

    The lock lives in redis and outlives the process that took it, so the new worker
    starts behind a mutex nobody is holding and waits its full timeout before doing any
    work. Nothing can be holding it here: every holder ran in the container that just
    died.
    """
    try:
        from common.src.youtube_gate import YouTubeGate  # pylint: disable=import-outside-toplevel

        YouTubeGate().clear()
    except Exception:  # noqa: BLE001 - startup hygiene must never stop a worker
        pass

    # Same reasoning, applied to the progress messages: the roll killed whatever was running,
    # and nothing got to write a terminal message, so "Downloading, 34 seconds left" outlives
    # the process that wrote it and the UI shows a run that is not happening.
    try:
        from task.src.task_manager import (  # pylint: disable=import-outside-toplevel
            clear_orphaned_run_messages,
        )

        cleared = clear_orphaned_run_messages()
        if cleared:
            logger = getattr(sender, "logger", None) or __import__("logging").getLogger(
                __name__
            )
            logger.info(f"cleared {len(cleared)} orphaned progress message(s): {cleared}")
    except Exception:  # noqa: BLE001 - startup hygiene must never stop a worker
        pass
