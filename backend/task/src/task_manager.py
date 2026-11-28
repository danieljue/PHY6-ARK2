"""
functionality:
- interact with in redis stored task results
- handle threads and locks
"""

import logging
import math
from datetime import datetime, timezone

from common.src.ta_redis import RedisArchivist, TaskRedis
from task.celery import app as celery_app
from task.src.task_config import TASK_CONFIG

logger = logging.getLogger(__name__)


def active_task_ids(timeout: float = 2.0):
    """Task ids the cluster says it is working on, or None if nothing answered.

    The None matters. ``inspect`` returns an empty mapping both when the cluster is idle
    and when no worker is reachable, and a caller deciding whether a record is lying must
    not treat those the same way: idle means "that record is dead", unreachable means
    "no idea".
    """
    try:
        inspector = celery_app.control.inspect(timeout=timeout)
    except Exception:  # noqa: BLE001 - broker unreachable
        return None

    answered = False
    found = set()
    for bucket in ("active", "reserved", "scheduled"):
        try:
            data = getattr(inspector, bucket)()
        except Exception:  # noqa: BLE001
            continue
        if data:
            answered = True
            for entries in data.values():
                for entry in entries or []:
                    task_id = (entry or {}).get("id")
                    if task_id:
                        found.add(task_id)
    return found if answered else None


class TaskManager:
    """manage tasks"""

    def get_all_results(self):
        """return all task results"""
        handler = TaskRedis()
        all_keys = handler.get_all()
        if not all_keys:
            return False

        return [handler.get_single(i) for i in all_keys]

    def get_tasks_by_name(self, task_name):
        """get all tasks by name"""
        all_results = self.get_all_results()
        if not all_results:
            return False

        return [i for i in all_results if i.get("name") == task_name]

    def get_task(self, task_id):
        """get single task"""
        return TaskRedis().get_single(task_id)

    def get_progress(self, task_id):
        """Live progress for a running task, or None.

        A task writes its result record only when it finishes, so a run that is busy
        reads back as PENDING with nothing else -- which is how a 15-hour backup looks
        identical to a task that never started. BaseTask.send_progress writes a message
        every few seconds under ``message:<group>:<id-prefix>``; this reads it back.
        """
        task = self.get_task(task_id) or {}
        config = TASK_CONFIG.get(task.get("name") or "") or {}
        group = config.get("group")
        if not group:
            return None
        key = f"message:{group}:{str(task_id).split('-')[0]}"
        try:
            message = RedisArchivist().get_message_dict(key)
        except Exception:  # noqa: BLE001 - progress is a nicety, never a failure
            return None
        return message or None

    def is_pending(self, task):
        """Is a run of this task genuinely in flight?

        A PENDING record used to be taken at its word, and that wedged the download queue
        for hours: a run died while moving a file into the archive, left its record behind,
        and every twenty-minute start after that read PENDING, decided a download was
        already running, and exited in six seconds. Stale records are cleared first, so the
        answer is about a live run rather than about paperwork.
        """
        name = getattr(task, "name", task)
        self.clear_stale(name)

        tasks = self.get_tasks_by_name(name)
        if not tasks:
            return False

        return bool([i for i in tasks if i.get("status") == "PENDING"])

    # Floor for "a PENDING record with no heartbeat is abandoned". Not the number itself: a
    # legal pause is longer than any fixed value, so the threshold is derived (stale_seconds).
    STALE_SECONDS = 3600  # kept for callers that only need the floor

    def _configured_sleep_interval(self):
        """`downloads.sleep_interval` as a float, or 0.0 if the config cannot be read.

        Separate from stale_seconds so a test can state the interval instead of standing up
        elasticsearch: the whole point of the threshold is that it depends on this value.
        """
        from appsettings.src.config import AppConfig

        try:
            return float(AppConfig().config["downloads"].get("sleep_interval") or 0)
        except Exception:  # config unavailable: the floor is the conservative answer
            return 0.0

    def stale_seconds(self):
        """How long silence can still be legal, doubled.

        A download run goes quiet twice before it is dead: it sleeps before a human pause
        (base * PENALTY_POWER ** MAX_PENALTY, plus sqrt(base) of spread) and then announces
        the pause once and says nothing for up to PAUSE_MAX. A fixed 3600 covered that only at
        the default sleep_interval -- at 22s the legal silence is 3607s, so a healthy run was
        declared abandoned and the next dispatch started a second downloader over the same
        ta_download rows and the same download directory.
        """
        from download.src.evasion import MAX_PENALTY, PAUSE_MAX, PENALTY_POWER

        base = self._configured_sleep_interval()
        legal_silence = (
            PAUSE_MAX + base * (PENALTY_POWER**MAX_PENALTY) + math.sqrt(max(base, 0.0))
        )
        return max(self.STALE_SECONDS, int(2 * legal_silence))

    def _heartbeat_age(self, task_id, task_name):
        """Seconds since this task last reported progress, or None if it never did.

        Records written before heartbeats carried timestamps have no date. None is not the
        same as zero: it means this record cannot testify about itself, so the caller has to
        fall back to asking the cluster.
        """
        group = (TASK_CONFIG.get(task_name) or {}).get("group")
        if not group:
            return None
        key = f"message:{group}:{str(task_id).split('-')[0]}"
        try:
            message = RedisArchivist().get_message_dict(key)
        except Exception:  # noqa: BLE001 - a broken read must not clear anything
            return None
        if not message:
            return None
        stamp = message.get("date")
        if not stamp:
            return None
        try:
            seen = datetime.fromisoformat(str(stamp))
        except (TypeError, ValueError):
            return None
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - seen).total_seconds())

    def clear_stale(self, task_name):
        """Mark abandoned PENDING records FAILED. Returns the ids it cleared.

        Two ways to know a record is abandoned: it has a heartbeat and the heartbeat is old,
        or it has never had one and the cluster does not list it as active. Neither is
        guesswork, and a record that cannot be shown dead is left alone -- an honest
        "still pending" costs a delay, a fabricated failure costs a run.
        """
        tasks = self.get_tasks_by_name(task_name)
        pending = [i for i in (tasks or []) if i.get("status") == "PENDING"]
        if not pending:
            return []

        active = None
        cleared = []
        # Derived, not the class constant: the legal silence depends on the configured
        # sleep_interval, and a threshold below it manufactures a second downloader.
        stale_after = self.stale_seconds()
        for record in pending:
            task_id = record.get("task_id") or ""
            age = self._heartbeat_age(task_id, task_name)

            if age is not None:
                if age < stale_after:
                    continue
                reason = (
                    f"marked failed: no progress for {int(age // 60)} minutes, "
                    "so the run that wrote this record is gone"
                )
            else:
                if active is None:
                    active = active_task_ids()
                if active is None:
                    # Nothing answered. No idea is not the same as dead.
                    continue
                if task_id in active:
                    continue
                reason = (
                    "marked failed: no progress was ever reported and the cluster is not "
                    "working on it"
                )

            record["status"] = "FAILED"
            record["traceback"] = reason
            TaskRedis().set_key(task_id, record, expire=True)
            cleared.append(task_id)

        if cleared:
            logger.warning(
                f"[tasks] cleared {len(cleared)} abandoned pending record(s) for "
                f"{task_name}: {', '.join(i[:8] for i in cleared)}"
            )

        return cleared

    def is_stopped(self, task_id):
        """check if task_id has received STOP command

        A record can be missing -- expired, cleared, or never written -- and this is called
        inside the download loop on every video. Reading .get() off None killed the run
        instead of answering the question, so the absence of a record now means "not
        stopped" rather than an AttributeError.
        """
        task = self.get_task(task_id) or {}

        return task.get("command") == "STOP"

    def get_pending(self, task_name):
        """get all pending tasks of task_name"""
        tasks = self.get_tasks_by_name(task_name)
        if not tasks:
            return False

        return [i for i in tasks if i.get("status") == "PENDING"]

    def init(self, task):
        """pass task object from bind task to set initial pending message

        The record is rewritten from whatever is already there plus this run's state,
        not replaced wholesale. A STOP (or KILL) can be written between the dispatch
        and this first write -- Celery creates the record before the task body runs --
        and a fixed dict erased it, so the run kept going with its stop request gone.
        """
        existing = self.get_task(task.request.id) or {}
        message = dict(existing)
        message.update(
            {
                "status": "PENDING",
                "result": None,
                "traceback": None,
                "date_done": False,
                "name": task.name,
                "task_id": task.request.id,
                # Stamped from the first moment, not the first progress message: a run
                # that dies during its start-up jitter otherwise leaves a record with
                # nothing to say about when it was written.
                "date": datetime.now(timezone.utc).isoformat(),
            }
        )
        TaskRedis().set_key(task.request.id, message)

    def fail_pending(self):
        """
        Mark leftover pending tasks as failed, run at startup to recover from a hard
        reset -- but ONLY the ones the cluster is not actually working on.

        This used to mark every PENDING record FAILED, which is a lie whenever the web
        tier restarts while the worker is busy: a 15-hour backup export kept running and
        writing files while the API reported it failed. A record we cannot prove dead
        stays PENDING, because an honest "still pending" beats an invented failure.
        """
        all_results = self.get_all_results()
        if not all_results:
            return

        active = active_task_ids()
        if active is None:
            logger.warning(
                "[tasks] no worker answered -- leaving pending task records untouched"
            )
            return

        for result in all_results:
            if result.get("status") != "PENDING":
                continue
            task_id = result.get("task_id") or ""
            if task_id in active:
                logger.info(
                    f"[tasks] {task_id} is still running, not marking it failed"
                )
                continue
            result["status"] = "FAILED"
            TaskRedis().set_key(result["task_id"], result, expire=True)


class TaskCommand:
    """run commands on task"""

    def start(self, task_name, kwargs: dict | None = None):
        """start task by task_name, only pass task that don't take args"""
        task = celery_app.tasks.get(task_name).delay(**(kwargs or {}))
        message = {
            "task_id": task.id,
            "status": task.status,
            "task_name": task.name,
        }

        return message

    def stop(self, task_id):
        """
        send stop signal to task_id,
        needs to be implemented in task to take effect
        """
        logger.info(f"[task][{task_id}]: received STOP signal.")
        TaskRedis().set_command(task_id, "STOP")

    def kill(self, task_id):
        """send kill signal to task_id"""
        logger.info(f"[task][{task_id}]: received KILL signal.")
        celery_app.control.revoke(task_id, terminate=True)


def clear_orphaned_run_messages():
    """Delete progress messages whose run is not alive.

    A container roll (deploy, OOM, an operator restart) kills a download mid-flight and no
    callback gets to write a terminal message, so the last progress write -- "Downloading,
    34 seconds left" -- stays in redis until its own TTL runs out. The UI reads that key and
    shows a run that is not happening: the operator sees a stalled download and has no way to
    tell it from a slow one.
    """
    from common.src.ta_redis import RedisArchivist

    active = active_task_ids()
    if active is None:
        # Nothing answered: no idea who is running, so deleting could blank a live run.
        logger.warning("orphan sweep skipped: the cluster did not answer inspect")
        return []

    prefixes = {task_id.split("-")[0] for task_id in active}
    redis_con = RedisArchivist()
    cleared = []
    for key in redis_con.list_keys("message:download:run:"):
        if key.rsplit(":", 1)[-1] in prefixes:
            continue
        if redis_con.del_message(key):
            cleared.append(key)

    return cleared
