"""
Functionality:
- Handle json zip file based backup
- create backup
- restore backup
"""

import logging

import json
import os
import re
import zipfile
from datetime import datetime

from common.src.env_settings import EnvironmentSettings
from common.src.es_connect import ElasticWrap, IndexPaginate
from common.src.helper import get_mapping, ignore_filelist
from task.models import CustomPeriodicTask

logger = logging.getLogger(__name__)


def validate_backup_zip(file_path: str, label: str = "") -> int:
    """Count the documents in a backup zip; raise if it cannot restore.

    Pure on purpose (no cluster, no instance): run_restore_backup deletes every index
    before the archive is opened, so this check stands between a truncated file and a
    blank archive. Unit-tested in test_backup_validate.py.
    """
    label = label or os.path.basename(file_path)
    if not os.path.isfile(file_path):
        raise ValueError(f"backup {label} does not exist at {file_path}")

    documents = 0
    try:
        with zipfile.ZipFile(file_path, "r") as zip_f:
            corrupt = zip_f.testzip()
            if corrupt is not None:
                raise ValueError(f"backup {label} is corrupt (bad member: {corrupt})")
            for name in zip_f.namelist():
                if not name.endswith(".json"):
                    continue
                with zip_f.open(name) as member:
                    # _bulk ndjson is PAIRS: an action line ({"index": {...}}) followed
                    # by its document line. Only every other line carries "index", so
                    # validation has to track the alternation - not look for the key on
                    # every line.
                    expect_action = True
                    for line in member:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            entry = json.loads(line)
                        except ValueError as err:
                            raise ValueError(
                                f"backup {label}: {name} is not valid ndjson ({err})"
                            ) from err
                        if expect_action:
                            if "index" not in entry:
                                raise ValueError(
                                    f"backup {label}: {name} has a line where an index "
                                    "action was expected"
                                )
                            expect_action = False
                        else:
                            expect_action = True
                            documents += 1
                    if not expect_action:
                        raise ValueError(
                            f"backup {label}: {name} ends with an action line and no "
                            "document - the archive is truncated"
                        )
    except zipfile.BadZipFile as err:
        raise ValueError(f"backup {label} is not a zip file ({err})") from err

    if documents == 0:
        raise ValueError(
            f"backup {label} contains no documents - refusing to reset the index"
        )
    return documents


class ElasticBackup:
    """dump index to nd-json files for later bulk import"""

    INDEX_SIZE_CONF = {
        "comment": 100,
        "subtitle": 10000,
    }
    CACHE_DIR = EnvironmentSettings.CACHE_DIR
    BACKUP_DIR = os.path.join(CACHE_DIR, "backup")

    def __init__(self, reason=False, task=False) -> None:
        self.timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        self.index_config = get_mapping()
        self.reason = reason
        self.task = task

    def backup_all_indexes(self):
        """backup all indexes, add reason to init"""
        logger.info("backup all indexes")
        if not self.reason:
            raise ValueError("missing backup reason in ElasticBackup")

        if self.task:
            self.task.send_progress(["Scanning your index."])
        for index in self.index_config:
            index_name = index["index_name"]
            logger.info(f"backup: export in progress for {index_name}")
            if not self.index_exists(index_name):
                logger.warning(f"skip backup for not yet existing index {index_name}")
                continue

            self.backup_index(index_name)

        if self.task:
            self.task.send_progress(["Compress files to zip archive."])
        self.zip_it()
        if self.reason == "auto":
            self.rotate_backup()

    def backup_index(self, index_name):
        """export all documents of a single index"""
        paginate_kwargs = {
            "data": {"query": {"match_all": {}}},
            "keep_source": True,
            "callback": BackupCallback,
            "task": self.task,
            "total": self._get_total(index_name),
            "timeout": 30,
        }

        if size_overwrite := self.INDEX_SIZE_CONF.get(index_name):
            paginate_kwargs.update({"size": size_overwrite})

        paginate = IndexPaginate(f"ta_{index_name}", **paginate_kwargs)
        _ = paginate.get_results()

    @staticmethod
    def _get_total(index_name):
        """get total documents in index"""
        path = f"ta_{index_name}/_count"
        response, _ = ElasticWrap(path).get()

        return response.get("count")

    def zip_it(self):
        """pack it up into single zip file"""
        file_name = f"ta_backup-{self.timestamp}-{self.reason}.zip"

        to_backup = []
        for file in os.listdir(self.BACKUP_DIR):
            if file.endswith(".json"):
                to_backup.append(os.path.join(self.BACKUP_DIR, file))

        backup_file = os.path.join(self.BACKUP_DIR, file_name)
        if os.path.exists(backup_file):
            # Never truncate an existing backup. A full run here exports 10.4M caption
            # documents and takes hours; the zip is the only copy of that work.
            raise FileExistsError(f"refusing to overwrite existing backup {file_name}")

        comp = zipfile.ZIP_DEFLATED
        with zipfile.ZipFile(backup_file, "w", compression=comp) as zip_f:
            for backup_file in to_backup:
                zip_f.write(backup_file, os.path.basename(backup_file))

        # cleanup
        for backup_file in to_backup:
            os.remove(backup_file)

    def post_bulk_restore(self, file_name):
        """send bulk to es, and fail loudly when per-item writes are rejected"""
        with open(file_name, "r", encoding="utf-8") as f:
            data = f.read()

        if not data.strip():
            return

        response, status = ElasticWrap("_bulk").post(data=data, ndjson=True)
        if status != 200:
            raise ValueError(f"bulk restore failed with http {status}")
        # ES answers 200 and still rejects documents: {"errors": true, "items": [...]}.
        # The old code bound the response to `_, _` and threw it away, so a restore that
        # wrote nothing reported "backup restore completed".
        if isinstance(response, dict) and response.get("errors"):
            items = response.get("items") or []
            failed = [
                item["index"]["error"]
                for item in items
                if isinstance(item.get("index"), dict) and item["index"].get("error")
            ]
            raise ValueError(
                f"bulk restore rejected {len(failed)} of {len(items)} documents: "
                f"{failed[0] if failed else 'unknown'}"
            )

    def get_all_backup_files(self):
        """build all available backup files for view"""
        all_backup_files = ignore_filelist(os.listdir(self.BACKUP_DIR))
        all_available_backups = [
            i
            for i in all_backup_files
            if i.startswith("ta_") and i.endswith(".zip")
        ]
        all_available_backups.sort(reverse=True)

        backup_dicts = []
        for filename in all_available_backups:
            data = self.build_backup_file_data(filename)
            backup_dicts.append(data)

        return backup_dicts

    def build_backup_file_data(self, filename):
        """build metadata of single backup file"""
        file_path = os.path.join(self.BACKUP_DIR, filename)
        if not os.path.exists(file_path):
            return False

        file_split = filename.split("-")
        if len(file_split) == 2:
            timestamp = file_split[1].removesuffix(".zip")
            reason = False
        elif len(file_split) == 3:
            timestamp = file_split[1]
            # removesuffix, not strip: strip(".zip") is a character set, so a reason
            # like "zap" came back as "a" and a rotation policy keyed on "auto" could
            # never match a name it had mangled.
            reason = file_split[2].removesuffix(".zip")
        else:
            raise ValueError

        data = {
            "filename": filename,
            "file_path": file_path,
            "file_size": os.path.getsize(file_path),
            "timestamp": timestamp,
            "reason": reason,
        }

        return data

    def validate(self, filename) -> int:
        """Count restorable documents in a backup zip; raise if it cannot restore.

        Call this BEFORE ElasticIndexWrap().reset() - reset deletes every index, so a
        truncated or empty archive must be refused while the live data still exists.
        The logic lives in validate_backup_zip() so it is testable without a cluster.
        """
        return validate_backup_zip(os.path.join(self.BACKUP_DIR, filename), filename)

    def restore(self, filename):
        """
        restore from backup zip file
        call reset from ElasticIndexWrap first to start blank
        Validate with .validate() before calling this: it erases everything.
        """
        zip_content = self._unpack_zip_backup(filename)
        zip_content.sort()
        self._restore_json_files(zip_content)

    def _unpack_zip_backup(self, filename):
        """extract backup zip and return filelist"""
        file_path = os.path.join(self.BACKUP_DIR, filename)

        with zipfile.ZipFile(file_path, "r") as z:
            zip_content = z.namelist()
            z.extractall(self.BACKUP_DIR)

        return zip_content

    def _restore_json_files(self, zip_content):
        """go through the unpacked files and restore"""
        for idx, json_f in enumerate(zip_content):
            self._notify_restore(idx, json_f, len(zip_content))
            file_name = os.path.join(self.BACKUP_DIR, json_f)

            if not json_f.startswith("es_") or not json_f.endswith(".json"):
                os.remove(file_name)
                continue

            logger.info("restoring: " + json_f)
            self.post_bulk_restore(file_name)
            os.remove(file_name)

    def _notify_restore(self, idx, json_f, total_files):
        """notify restore progress"""
        message = [f"Restore index from json backup file {json_f}."]
        progress = (idx + 1) / total_files
        self.task.send_progress(message_lines=message, progress=progress)

    @staticmethod
    def index_exists(index_name):
        """check if index already exists to skip"""
        _, status_code = ElasticWrap(f"ta_{index_name}").get()
        exists = status_code == 200

        return exists

    def rotate_backup(self):
        """delete old backups if needed"""
        try:
            task = CustomPeriodicTask.objects.get(name="run_backup")
        except CustomPeriodicTask.DoesNotExist:
            return

        rotate = task.task_config.get("rotate")
        if not rotate:
            return

        all_backup_files = self.get_all_backup_files()
        auto = [i for i in all_backup_files if i["reason"] == "auto"]

        if len(auto) <= rotate:
            logger.info("no backup files to rotate")
            return

        all_to_delete = auto[rotate:]
        for to_delete in all_to_delete:
            self.delete_file(to_delete["filename"])

    def delete_file(self, filename):
        """delete backup file"""
        file_path = os.path.join(self.BACKUP_DIR, filename)
        if not os.path.exists(file_path):
            logger.warning(f"backup file not found: {filename}")
            return False

        logger.info(f"remove old backup file: {file_path}")
        os.remove(file_path)

        return file_path


class BackupCallback:
    """handle backup ndjson writer as callback for IndexPaginate"""

    def __init__(self, source, index_name, counter=0):
        self.source = source
        self.index_name = index_name
        self.counter = counter
        self.timestamp = datetime.now().strftime("%Y%m%d")
        self.cache_dir = EnvironmentSettings.CACHE_DIR

    def run(self):
        """run the junk task"""
        file_content = self._build_bulk()
        self._write_es_json(file_content)

    def _build_bulk(self):
        """build bulk query data from all_results"""
        bulk_list = []

        for document in self.source:
            document_id = document["_id"]
            es_index = re.sub(r"_v\d+$", "", document["_index"])  # remove _v
            action = {"index": {"_index": es_index, "_id": document_id}}
            source = document["_source"]
            bulk_list.append(json.dumps(action))
            bulk_list.append(json.dumps(source))

        # add last newline
        bulk_list.append("\n")
        file_content = "\n".join(bulk_list)

        return file_content

    def _write_es_json(self, file_content):
        """write nd-json file for es _bulk API to disk"""
        index = self.index_name.removeprefix("ta_")
        file_name = f"es_{index}-{self.timestamp}-{self.counter}.json"
        file_path = os.path.join(self.cache_dir, "backup", file_name)
        with open(file_path, "a+", encoding="utf-8") as f:
            f.write(file_content)
