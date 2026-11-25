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
        mark all pending as failed,
        run at startup to recover from hard reset
        """
        all_results = self.get_all_results()
        if not all_results:
            return

        for result in all_results:
            if result.get("status") == "PENDING":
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
