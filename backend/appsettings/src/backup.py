"""
Functionality:
- Handle json zip file based backup
- create backup
- restore backup
"""

import hashlib
import json
import logging
import os
import re
import shutil
import zipfile
from datetime import datetime

from common.src.env_settings import EnvironmentSettings
from common.src.es_connect import ElasticWrap, IndexPaginate
from common.src.helper import get_mapping, ignore_filelist
from task.models import CustomPeriodicTask

logger = logging.getLogger(__name__)

#: The completeness record every archive now carries. Without it a pack cannot show
#: that the exporter reached the end of every index, so it is not a valid pack.
MANIFEST_NAME = "manifest.json"
MANIFEST_FORMAT = "phy6-backup-manifest"
MANIFEST_VERSION = 1

#: One-line build marker, deliberately kept outside the manifest: a pack whose manifest
#: was lost or stripped can still say which build wrote it.
VERSION_NAME = "version.json"

#: Opt-in override for restoring a pack that predates the manifest. Never a default:
#: a restore replaces the live indices, so an unverified pack may become the only copy.
FORCE_ENV = "PHY6_RESTORE_UNVERIFIED"

#: ndjson parts are named es_<index>-<YYYYmmdd>-<counter>.json; the index name never
#: contains a dash, so the last two fields are unambiguous.
_PART_RE = re.compile(r"^es_(?P<index>[^-]+)-\d{8}-\d+\.json$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

CHUNK = 1024 * 1024


class BackupUnverifiable(ValueError):
    """The pack carries no manifest, so its completeness cannot be checked."""


def app_version() -> str:
    """Return the running build's version, or "" when it cannot be read."""
    try:
        from django.conf import settings

        return str(settings.TA_VERSION)
    except Exception:  # pylint: disable=broad-except
        return os.environ.get("TA_VERSION", "")


def index_of_part(name: str) -> str | None:
    """Return the index an ndjson part belongs to, from the part's file name."""
    match = _PART_RE.match(os.path.basename(name))
    return match.group("index") if match else None


def check_archive_member(name: str, where: str = "backup") -> None:
    """Refuse an archive member that would extract outside the backup directory.

    Pure on purpose: it guards the write side (before the sources are deleted) and the
    read side (after every index has been reset), and is unit-tested without a cluster.
    """
    normalised = name.replace("\\", "/")
    if name.startswith(("/", "\\")) or _DRIVE_RE.match(normalised):
        raise ValueError(f"{where}: refusing member {name!r}, it is an absolute path")
    for segment in normalised.split("/"):
        if segment == "..":
            raise ValueError(
                f"{where}: refusing member {name!r}, it would extract outside the "
                "backup directory"
            )


def _consume_ndjson_line(line, expect_action, documents, name, where):
    """Count one ndjson line, keeping the action/document alternation in step.

    _bulk ndjson is PAIRS: an action line ({"index": {...}}) followed by its document
    line. Only every other line carries "index", so the counter has to track the
    alternation - not look for the key on every line.
    """
    line = line.strip()
    if not line:
        return expect_action, documents
    try:
        entry = json.loads(line)
    except ValueError as err:
        raise ValueError(f"{where}: {name} is not valid ndjson ({err})") from err
    if expect_action:
        if "index" not in entry:
            raise ValueError(
                f"{where}: {name} has a line where an index action was expected"
            )
        return False, documents
    return True, documents + 1


def _scan_ndjson(stream, name, where, extra_digest=None):
    """Hash one ndjson member and count its documents, a chunk at a time.

    A part can be gigabytes, so it is never read into memory; the same pass produces
    the document count, the byte count and the sha256 the manifest records.
    """
    digest = hashlib.sha256()
    documents = 0
    size = 0
    expect_action = True
    pending = b""
    for chunk in iter(lambda: stream.read(CHUNK), b""):
        size += len(chunk)
        digest.update(chunk)
        if extra_digest is not None:
            extra_digest.update(chunk)
        pending += chunk
        lines = pending.split(b"\n")
        pending = lines.pop()
        for line in lines:
            expect_action, documents = _consume_ndjson_line(
                line, expect_action, documents, name, where
            )
    if pending.strip():
        expect_action, documents = _consume_ndjson_line(
            pending, expect_action, documents, name, where
        )
    if not expect_action:
        raise ValueError(
            f"{where}: {name} ends with an action line and no document - "
            "the archive is truncated"
        )
    return documents, digest.hexdigest(), size


def _read_version(zip_f, names) -> str:
    """Name the build that wrote a pack, when the pack says so."""
    if VERSION_NAME not in names:
        return ""
    try:
        raw = json.loads(zip_f.read(VERSION_NAME).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return ""
    version = raw.get("app_version") if isinstance(raw, dict) else raw
    return str(version) if version else ""


def _unverifiable_message(where: str, version: str) -> str:
    build = f"written by build {version}" if version else "build not recorded"
    return (
        f"{where}: no {MANIFEST_NAME} in the archive ({build}), so its completeness "
        "cannot be verified. A pack written before manifests existed cannot show that "
        "every page of every index was written before the zip was closed. Restore it "
        "only if you accept that it may be truncated: set "
        f"{FORCE_ENV}=1 to override."
    )


def describe_pack(file_path: str) -> tuple[bool, str]:
    """Return (has a manifest, build the pack names for itself)."""
    try:
        with zipfile.ZipFile(file_path, "r") as zip_f:
            names = zip_f.namelist()
            return MANIFEST_NAME in names, _read_version(zip_f, names)
    except (zipfile.BadZipFile, OSError):
        return False, ""


def _file_stamp(file_path: str) -> tuple[int, int] | None:
    """Identify the exact bytes a validation ran against, so a restore can reuse it."""
    try:
        stat = os.stat(file_path)
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def _load_manifest(zip_f, where: str) -> dict:
    try:
        raw = zip_f.read(MANIFEST_NAME).decode("utf-8")
        manifest = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as err:
        raise ValueError(
            f"{where}: {MANIFEST_NAME} is not readable json ({err})"
        ) from err
    return manifest


def _verify_manifest(zip_f, names, manifest, where: str) -> int:
    """Recompute every count and digest in the archive and compare with the manifest."""
    if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT:
        raise ValueError(f"{where}: {MANIFEST_NAME} is not a {MANIFEST_FORMAT} record")
    format_version = manifest.get("format_version")
    if format_version != MANIFEST_VERSION:
        raise ValueError(
            f"{where}: {MANIFEST_NAME} has format_version {format_version!r}, "
            f"this build reads {MANIFEST_VERSION}"
        )
    indexes = manifest.get("indexes")
    if not isinstance(indexes, list):
        raise ValueError(f"{where}: {MANIFEST_NAME} has no index list")

    entries: dict[str, dict] = {}
    declared: dict[str, tuple[str, dict]] = {}
    for entry in indexes:
        index_name = entry.get("index_name") if isinstance(entry, dict) else None
        if not index_name:
            raise ValueError(
                f"{where}: {MANIFEST_NAME} has an index entry without an index_name"
            )
        if index_name in entries:
            raise ValueError(f"{where}: {MANIFEST_NAME} lists index {index_name} twice")
        entries[index_name] = entry
        for part in entry.get("parts") or []:
            part_name = part.get("name") if isinstance(part, dict) else None
            if not part_name:
                raise ValueError(
                    f"{where}: {MANIFEST_NAME} entry for index {index_name} has a part "
                    "without a name"
                )
            declared[part_name] = (index_name, part)

    missing = sorted(set(declared) - set(names))
    if missing:
        index_name = declared[missing[0]][0]
        raise ValueError(
            f"{where}: index {index_name} manifest lists part {missing[0]} but the "
            "archive does not contain it"
        )

    totals = {
        name: {"documents": 0, "bytes": 0, "sha256": hashlib.sha256()}
        for name in entries
    }
    for part_name in sorted(declared):
        index_name, part = declared[part_name]
        expected_documents = part.get("documents")
        if not isinstance(expected_documents, int):
            raise ValueError(
                f"{where}: index {index_name} part {part_name} has no document count "
                "in the manifest"
            )
        with zip_f.open(part_name) as member:
            documents, digest, size = _scan_ndjson(
                member, part_name, where, totals[index_name]["sha256"]
            )
        if documents != expected_documents:
            raise ValueError(
                f"{where}: index {index_name} manifest says {expected_documents} "
                f"documents, archive part {part_name} holds {documents} - the pack is "
                "incomplete"
            )
        if size != part.get("bytes"):
            raise ValueError(
                f"{where}: index {index_name} part {part_name} is {size} bytes, the "
                f"manifest says {part.get('bytes')}"
            )
        if digest != part.get("sha256"):
            raise ValueError(
                f"{where}: index {index_name} part {part_name} sha256 is {digest}, the "
                f"manifest says {part.get('sha256')} - the bytes changed after the "
                "manifest was written"
            )
        totals[index_name]["documents"] += documents
        totals[index_name]["bytes"] += size

    for index_name, entry in entries.items():
        counted = totals[index_name]
        if counted["documents"] != entry.get("documents"):
            raise ValueError(
                f"{where}: index {index_name} manifest says {entry.get('documents')} "
                f"documents, its parts hold {counted['documents']}"
            )
        if entry.get("sha256") and counted["sha256"].hexdigest() != entry["sha256"]:
            raise ValueError(
                f"{where}: index {index_name} sha256 is "
                f"{counted['sha256'].hexdigest()}, the manifest says {entry['sha256']}"
            )

    unexpected = sorted(
        name
        for name in names
        if name.endswith(".json")
        and name not in declared
        and name not in (MANIFEST_NAME, VERSION_NAME)
    )
    if unexpected:
        index_name = index_of_part(unexpected[0]) or "unknown"
        raise ValueError(
            f"{where}: index {index_name} part {unexpected[0]} is in the archive but "
            "not in the manifest - this pack is not the one the manifest describes"
        )

    documents = sum(counted["documents"] for counted in totals.values())
    if documents != manifest.get("total_documents"):
        raise ValueError(
            f"{where}: manifest says {manifest.get('total_documents')} documents in "
            f"total, the archive holds {documents}"
        )
    byte_count = sum(counted["bytes"] for counted in totals.values())
    if byte_count != manifest.get("total_bytes"):
        raise ValueError(
            f"{where}: manifest says {manifest.get('total_bytes')} bytes in total, "
            f"the archive holds {byte_count}"
        )
    return documents


def validate_backup_zip(
    file_path: str, label: str = "", require_manifest: bool = True
) -> int:
    """Count the documents in a backup zip; raise if it cannot restore.

    Pure on purpose (no cluster, no instance): run_restore_backup deletes every index
    before the archive is opened, so this check stands between a truncated file and a
    blank archive. Unit-tested in test_backup_validate.py and test_backup_manifest.py.

    require_manifest=True (the default) refuses a pack that carries no manifest: a pack
    from an older build, a killed container or a short disk cannot be told apart from a
    good one by counting documents alone. Pass False only for a deliberate override.
    """
    label = label or os.path.basename(file_path)
    where = f"backup {label}"
    if not os.path.isfile(file_path):
        raise ValueError(f"{where} does not exist at {file_path}")

    try:
        with zipfile.ZipFile(file_path, "r") as zip_f:
            corrupt = zip_f.testzip()
            if corrupt is not None:
                raise ValueError(f"{where} is corrupt (bad member: {corrupt})")
            names = [name for name in zip_f.namelist() if not name.endswith("/")]
            for name in names:
                check_archive_member(name, where)

            if MANIFEST_NAME not in names:
                if require_manifest:
                    raise BackupUnverifiable(
                        _unverifiable_message(where, _read_version(zip_f, names))
                    )
                # Pre-manifest pack, accepted only on an explicit override: count what
                # is there, exactly as this function did before manifests existed.
                documents = 0
                for name in names:
                    if not name.endswith(".json") or name == VERSION_NAME:
                        continue
                    with zip_f.open(name) as member:
                        part_documents, _, _ = _scan_ndjson(member, name, where)
                    documents += part_documents
            else:
                documents = _verify_manifest(
                    zip_f, names, _load_manifest(zip_f, where), where
                )
    except zipfile.BadZipFile as err:
        raise ValueError(f"{where} is not a zip file ({err})") from err

    if documents == 0:
        raise ValueError(f"{where} contains no documents - refusing to reset the index")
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
        #: (size, mtime) of the exact bytes validate() passed, so restore() does not
        #: hash a multi-gigabyte pack twice in one run.
        self._validated: dict[str, tuple[tuple[int, int] | None, int]] = {}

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
        """pack it up into single zip file, with a manifest of what went in"""
        file_name = f"ta_backup-{self.timestamp}-{self.reason}.zip"

        to_backup = []
        for file in os.listdir(self.BACKUP_DIR):
            if file.endswith(".json"):
                to_backup.append(os.path.join(self.BACKUP_DIR, file))
        to_backup.sort()

        backup_file = os.path.join(self.BACKUP_DIR, file_name)
        if os.path.exists(backup_file):
            # Never truncate an existing backup. A full run here exports 10.4M caption
            # documents and takes hours; the zip is the only copy of that work.
            raise FileExistsError(f"refusing to overwrite existing backup {file_name}")

        where = f"backup {file_name}"
        manifest = self._build_manifest(to_backup, where)
        # Write beside the final name and verify before moving it into place: a killed
        # container must not leave a short file under a name that looks like a backup.
        staging = f"{backup_file}.tmp"
        comp = zipfile.ZIP_DEFLATED
        try:
            with zipfile.ZipFile(staging, "w", compression=comp) as zip_f:
                zip_f.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))
                zip_f.writestr(
                    VERSION_NAME,
                    json.dumps(
                        {
                            "app_version": manifest["app_version"],
                            "created": manifest["created"],
                        }
                    ),
                )
                for part in to_backup:
                    zip_f.write(part, os.path.basename(part))

            # The .json parts are the only copy of a multi-hour export, so they are
            # deleted only once the archive that holds them has been read back and
            # matched against its own manifest.
            documents = validate_backup_zip(staging, file_name)
        except BaseException:
            logger.error(
                f"{where}: archive failed verification; kept {staging} and left the "
                "ndjson parts in place"
            )
            raise

        os.replace(staging, backup_file)
        logger.info(f"{where}: {documents} documents across the manifest verified")

        # cleanup
        for part in to_backup:
            os.remove(part)

    def _build_manifest(self, part_paths, where):
        """Describe every ndjson part - count, bytes, sha256 - grouped by index."""
        indexes: dict = {}
        for path in part_paths:
            name = os.path.basename(path)
            index_name = index_of_part(name)
            if not index_name:
                raise ValueError(f"{where}: cannot tell which index {name} belongs to")
            entry = indexes.setdefault(
                index_name,
                {
                    "index_name": index_name,
                    "documents": 0,
                    "bytes": 0,
                    "sha256": "",
                    "parts": [],
                    "_digest": hashlib.sha256(),
                },
            )
            with open(path, "rb") as part:
                documents, digest, size = _scan_ndjson(
                    part, name, where, entry["_digest"]
                )
            entry["parts"].append(
                {"name": name, "documents": documents, "bytes": size, "sha256": digest}
            )
            entry["documents"] += documents
            entry["bytes"] += size

        ordered = [indexes[name] for name in sorted(indexes)]
        for entry in ordered:
            entry["sha256"] = entry.pop("_digest").hexdigest()

        return {
            "format": MANIFEST_FORMAT,
            "format_version": MANIFEST_VERSION,
            "app_version": app_version(),
            "created": datetime.now().isoformat(timespec="seconds"),
            "reason": self.reason,
            "total_documents": sum(entry["documents"] for entry in ordered),
            "total_bytes": sum(entry["bytes"] for entry in ordered),
            "indexes": ordered,
        }

    def post_bulk_restore(self, file_name):
        """send bulk to es, and fail loudly when per-item writes are rejected"""
        # newline="": the part was hashed and sized as bytes; reading it in translating mode
        # would hand elasticsearch a different document stream than the manifest verified.
        with open(file_name, "r", encoding="utf-8", newline="") as f:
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
            i for i in all_backup_files if i.startswith("ta_") and i.endswith(".zip")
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

    def validate(self, filename, allow_unverified=False) -> int:
        """Count restorable documents in a backup zip; raise if it cannot restore.

        Call this BEFORE ElasticIndexWrap().reset() - reset deletes every index, so a
        truncated or empty archive must be refused while the live data still exists.
        The logic lives in validate_backup_zip() so it is testable without a cluster.
        """
        file_path = os.path.join(self.BACKUP_DIR, filename)
        documents = validate_backup_zip(
            file_path, filename, require_manifest=not allow_unverified
        )
        self._validated[filename] = (_file_stamp(file_path), documents)
        return documents

    def restore(self, filename, force=False):
        """
        restore from backup zip file
        call reset from ElasticIndexWrap first to start blank
        Validation runs here too: it erases everything.
        Args:
            force: accept a pack that carries no manifest. A manifest that disagrees
                with the archive is refused even then - force waives "unverifiable",
                never "wrong".
        """
        file_path = os.path.join(self.BACKUP_DIR, filename)
        forced = bool(force) or os.environ.get(FORCE_ENV) == "1"
        stamp = _file_stamp(file_path)
        cached = self._validated.get(filename)
        if forced or cached is None or cached[0] != stamp:
            if forced:
                has_manifest, version = describe_pack(file_path)
                if has_manifest:
                    logger.warning(
                        f"restore {filename}: override requested, but the pack has a "
                        "manifest - verifying it anyway"
                    )
                else:
                    logger.warning(
                        _unverifiable_message(f"backup {filename}", version)
                        + " Restoring WITHOUT verification because the override is set."
                    )
            documents = validate_backup_zip(
                file_path, filename, require_manifest=not forced
            )
            self._validated[filename] = (_file_stamp(file_path), documents)
            logger.info(f"restore {filename}: {documents} documents validated")

        zip_content = self._unpack_zip_backup(filename)
        zip_content.sort()
        self._restore_json_files(zip_content)

    def _unpack_zip_backup(self, filename):
        """extract backup zip and return filelist, refusing members that escape it

        extractall() trusts the names inside the archive, so a member called ../../x
        would be written outside the backup directory - and this runs right after every
        index has been reset. Every member is checked before the first byte is written.
        """
        file_path = os.path.join(self.BACKUP_DIR, filename)
        where = f"backup {filename}"

        members = []
        with zipfile.ZipFile(file_path, "r") as z:
            for name in z.namelist():
                if name.endswith("/"):
                    continue
                check_archive_member(name, where)
                members.append(name)

            for name in members:
                target = os.path.join(self.BACKUP_DIR, name)
                os.makedirs(os.path.dirname(target) or self.BACKUP_DIR, exist_ok=True)
                with z.open(name) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)

        return members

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
        # newline="\n": nd-json is a byte format, and the manifest records the byte count and
        # sha256 of what lands here. Letting the platform pick the line ending means the same
        # export has different hashes on different hosts.
        with open(file_path, "a+", encoding="utf-8", newline="\n") as f:
            f.write(file_content)
