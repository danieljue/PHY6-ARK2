"""
functionality:
- interact with in redis stored task results
- handle threads and locks
"""

import logging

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
        """check if task_name is pending, pass task object"""
        tasks = self.get_tasks_by_name(task.name)
        if not tasks:
            return False

        return bool([i for i in tasks if i.get("status") == "PENDING"])

    def is_stopped(self, task_id):
        """check if task_id has received STOP command"""
        task = self.get_task(task_id)

        return task.get("command") == "STOP"

    def get_pending(self, task_name):
        """get all pending tasks of task_name"""
        tasks = self.get_tasks_by_name(task_name)
        if not tasks:
            return False

        return [i for i in tasks if i.get("status") == "PENDING"]

    def init(self, task):
        """pass task object from bind task to set initial pending message"""
        message = {
            "status": "PENDING",
            "result": None,
            "traceback": None,
            "date_done": False,
            "name": task.name,
            "task_id": task.request.id,
        }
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
                logger.info(f"[tasks] {task_id} is still running, not marking it failed")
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
