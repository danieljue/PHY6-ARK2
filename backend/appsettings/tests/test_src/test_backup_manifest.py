"""A pack must carry a manifest, and only a manifest that matches may be restored.

The metadata backup is written by paginating every index. The paginator used to treat a
failed page as the end of the index, so a short pack could be written by an older build,
by a container killed mid-export, or by a disk that ran out - and it still opened, still
contained the expected member names, and still counted as valid. Restore then reset every
index and wrote that short pack, which is how a partial set becomes the only copy.

The manifest makes "complete" checkable without a cluster: per index, the document count,
the byte size and the sha256 of its ndjson part, plus the totals and the build that wrote
it. Validation recomputes all of it from the archive contents.
"""

import hashlib
import json
import logging
import zipfile

import pytest
from appsettings.src.backup import (
    MANIFEST_NAME,
    VERSION_NAME,
    BackupUnverifiable,
    ElasticBackup,
    describe_pack,
    validate_backup_zip,
)

VIDEO = (
    '{"index": {"_index": "ta_video", "_id": "abc"}}\n{"youtube_id": "abc"}\n'
    '{"index": {"_index": "ta_video", "_id": "def"}}\n{"youtube_id": "def"}\n'
)
CHANNEL = '{"index": {"_index": "ta_channel", "_id": "c1"}}\n{"channel_id": "c1"}\n'
PARTS = {"es_video-20261127-0.json": VIDEO, "es_channel-20261127-0.json": CHANNEL}

BACKUP_NAME = "ta_backup-20261127T000000-auto.zip"


def build_manifest(tmp_path, parts, reason="auto"):
    """Describe parts exactly as the writer does, from files on disk."""
    scratch = tmp_path / "parts"
    scratch.mkdir(exist_ok=True)
    paths = []
    for name, content in parts.items():
        path = scratch / name
        # newline="" or Windows writes CRLF and the part is two bytes per line too long,
        # so the manifest's byte count and sha256 describe a file that is not on disk.
        path.write_text(content, encoding="utf-8", newline="")
        paths.append(str(path))

    writer = ElasticBackup.__new__(ElasticBackup)
    writer.reason = reason  # type: ignore[assignment]
    return writer._build_manifest(sorted(paths), "backup the test archive")


def pack(tmp_path, parts, manifest=None, extra=None, name=BACKUP_NAME):
    """Write an archive; manifest=None leaves the manifest out entirely."""
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zip_f:
        if manifest is not None:
            zip_f.writestr(MANIFEST_NAME, json.dumps(manifest))
            # the writer pairs every manifest with a build marker
            zip_f.writestr(
                VERSION_NAME, json.dumps({"app_version": manifest["app_version"]})
            )
        for part_name, content in parts.items():
            zip_f.writestr(part_name, content)
        for extra_name, content in (extra or {}).items():
            zip_f.writestr(extra_name, content)
    return str(path)


def backup_in(tmp_path):
    """An instance pointed at a tmp dir; no cluster is touched on these paths."""
    backup = ElasticBackup.__new__(ElasticBackup)
    backup.BACKUP_DIR = str(tmp_path)
    backup.reason = "auto"  # type: ignore[assignment]
    backup._validated = {}
    return backup


def test_a_good_manifest_validates(tmp_path):
    path = pack(tmp_path, PARTS, build_manifest(tmp_path, PARTS))
    assert validate_backup_zip(path) == 3


def test_the_manifest_records_every_part(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    assert manifest["total_documents"] == 3
    described = {entry["index_name"]: entry for entry in manifest["indexes"]}
    assert set(described) == {"channel", "video"}
    video = described["video"]
    assert video["documents"] == 2
    assert video["bytes"] == len(VIDEO.encode("utf-8"))
    assert video["sha256"] == hashlib.sha256(VIDEO.encode("utf-8")).hexdigest()
    assert video["parts"][0]["name"] == "es_video-20261127-0.json"


def test_a_manifest_with_a_wrong_count_is_refused(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    video = next(e for e in manifest["indexes"] if e["index_name"] == "video")
    video["parts"][0]["documents"] = 7
    path = pack(tmp_path, PARTS, manifest)

    with pytest.raises(ValueError, match=r"index video manifest says 7 documents.*2"):
        validate_backup_zip(path)


def test_a_manifest_with_a_wrong_hash_is_refused(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    video = next(e for e in manifest["indexes"] if e["index_name"] == "video")
    video["parts"][0]["sha256"] = "0" * 64
    path = pack(tmp_path, PARTS, manifest)

    with pytest.raises(ValueError, match=r"index video part .* sha256"):
        validate_backup_zip(path)


def test_a_manifest_with_a_wrong_byte_count_is_refused(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    channel = next(e for e in manifest["indexes"] if e["index_name"] == "channel")
    channel["parts"][0]["bytes"] += 1
    path = pack(tmp_path, PARTS, manifest)

    with pytest.raises(ValueError, match="bytes, the manifest says"):
        validate_backup_zip(path)


def test_a_manifest_that_disagrees_with_its_own_index_total_is_refused(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    video = next(e for e in manifest["indexes"] if e["index_name"] == "video")
    video["documents"] = 5
    path = pack(tmp_path, PARTS, manifest)

    with pytest.raises(
        ValueError, match=r"index video manifest says 5 documents, its parts"
    ):
        validate_backup_zip(path)


def test_a_manifest_with_a_wrong_total_is_refused(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    manifest["total_documents"] = 4
    path = pack(tmp_path, PARTS, manifest)

    with pytest.raises(ValueError, match="documents in total"):
        validate_backup_zip(path)


def test_a_part_missing_from_the_archive_is_refused(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    short = {"es_video-20261127-0.json": VIDEO}
    path = pack(tmp_path, short, manifest)

    with pytest.raises(ValueError, match="but the archive does not contain it"):
        validate_backup_zip(path)


def test_a_part_missing_from_the_manifest_is_refused(tmp_path):
    """A part the manifest never saw means the pack is not the one it describes."""
    manifest = build_manifest(tmp_path, {"es_video-20261127-0.json": VIDEO})
    path = pack(tmp_path, PARTS, manifest)

    with pytest.raises(ValueError, match="not in the manifest"):
        validate_backup_zip(path)


def test_a_pack_without_a_manifest_is_unverifiable(tmp_path):
    path = pack(tmp_path, PARTS)
    with pytest.raises(BackupUnverifiable, match="cannot be verified"):
        validate_backup_zip(path)


def test_an_unverifiable_pack_names_the_build_that_wrote_it(tmp_path):
    path = pack(
        tmp_path,
        PARTS,
        extra={VERSION_NAME: json.dumps({"app_version": "v0.0.1"})},
    )
    with pytest.raises(BackupUnverifiable, match=r"written by build v0\.0\.1"):
        validate_backup_zip(path)


def test_an_unverifiable_pack_says_when_the_build_is_unknown(tmp_path):
    path = pack(tmp_path, PARTS)
    with pytest.raises(BackupUnverifiable, match="build not recorded"):
        validate_backup_zip(path)


def test_a_pre_manifest_pack_can_be_counted_on_an_explicit_override(tmp_path):
    """The override is how an existing pack is still readable; it is not the default."""
    path = pack(tmp_path, PARTS)
    assert validate_backup_zip(path, require_manifest=False) == 3


def test_a_member_that_climbs_out_of_the_archive_is_refused(tmp_path):
    path = pack(
        tmp_path, PARTS, build_manifest(tmp_path, PARTS), {"../../escape.json": VIDEO}
    )
    with pytest.raises(ValueError, match="outside the backup directory"):
        validate_backup_zip(path)
    assert not (tmp_path.parent / "escape.json").exists()


def test_an_absolute_member_is_refused(tmp_path):
    path = pack(
        tmp_path, PARTS, build_manifest(tmp_path, PARTS), {"/etc/passwd.json": VIDEO}
    )
    with pytest.raises(ValueError, match="absolute path"):
        validate_backup_zip(path)


def test_extraction_refuses_a_traversing_member_before_writing_anything(tmp_path):
    """extractall() would have written this file outside the backup directory."""
    pack(tmp_path, PARTS, build_manifest(tmp_path, PARTS), {"../../escape.json": VIDEO})
    backup = backup_in(tmp_path)

    with pytest.raises(ValueError, match="outside the backup directory"):
        backup._unpack_zip_backup(BACKUP_NAME)
    assert not (tmp_path.parent / "escape.json").exists()
    # nothing but the archive and the scratch parts landed in the directory
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([BACKUP_NAME, "parts"])


def test_restore_refuses_a_pack_that_fails_validation(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    manifest["total_documents"] = 99
    pack(tmp_path, PARTS, manifest)
    backup = backup_in(tmp_path)

    with pytest.raises(ValueError, match="documents in total"):
        backup.restore(BACKUP_NAME)
    # refusal happens before extraction: no ndjson part was unpacked
    assert not (tmp_path / "es_video-20261127-0.json").exists()


def test_restore_refuses_an_unverifiable_pack_without_the_override(tmp_path):
    pack(tmp_path, PARTS)
    backup = backup_in(tmp_path)

    with pytest.raises(BackupUnverifiable):
        backup.restore(BACKUP_NAME)


def test_an_override_never_excuses_a_manifest_mismatch(tmp_path):
    """force waives "cannot be verified", never "verified and wrong"."""
    manifest = build_manifest(tmp_path, PARTS)
    manifest["total_documents"] = 99
    pack(tmp_path, PARTS, manifest)
    backup = backup_in(tmp_path)

    with pytest.raises(ValueError, match="documents in total"):
        backup.restore(BACKUP_NAME, force=True)


def test_an_override_on_an_unverifiable_pack_warns_loudly(tmp_path, caplog):
    pack(tmp_path, PARTS)
    backup = backup_in(tmp_path)
    backup._unpack_zip_backup = lambda filename: []  # type: ignore[method-assign]
    backup._restore_json_files = lambda zip_content: None  # type: ignore[method-assign]

    with caplog.at_level(logging.WARNING, logger="appsettings.src.backup"):
        backup.restore(BACKUP_NAME, force=True)

    assert "WITHOUT verification" in caplog.text
    assert "build not recorded" in caplog.text


def test_describe_pack_reports_manifest_and_build(tmp_path):
    manifest = build_manifest(tmp_path, PARTS)
    path = pack(tmp_path, PARTS, manifest)
    has_manifest, version = describe_pack(path)
    assert has_manifest is True
    assert version  # the running build, not empty

    legacy = pack(tmp_path, PARTS, name="legacy.zip")
    assert describe_pack(legacy) == (False, "")


def test_zip_it_writes_a_manifest_and_verifies_before_deleting_the_parts(tmp_path):
    parts_dir = tmp_path / "backup"
    parts_dir.mkdir()
    for name, content in PARTS.items():
        (parts_dir / name).write_text(content, encoding="utf-8")

    backup = ElasticBackup.__new__(ElasticBackup)
    backup.BACKUP_DIR = str(parts_dir)
    backup.reason = "auto"  # type: ignore[assignment]
    backup.timestamp = "20261127T000000"
    backup.zip_it()

    archive = parts_dir / BACKUP_NAME
    assert archive.is_file()
    with zipfile.ZipFile(archive) as zip_f:
        names = zip_f.namelist()
        manifest = json.loads(zip_f.read(MANIFEST_NAME))
    assert MANIFEST_NAME in names
    assert VERSION_NAME in names
    assert manifest["total_documents"] == 3
    # the ndjson lives where restore expects it: flat, unchanged names
    assert "es_video-20261127-0.json" in names
    assert sorted(p.name for p in parts_dir.iterdir()) == [BACKUP_NAME]
    assert validate_backup_zip(str(archive)) == 3


def test_zip_it_keeps_the_parts_when_a_part_is_truncated(tmp_path):
    """A cut ndjson part is caught before the export is zipped over its only copy."""
    parts_dir = tmp_path / "backup"
    parts_dir.mkdir()
    cut = (
        '{"index": {"_index": "ta_video", "_id": "abc"}}\n'
        '{"youtube_id": "abc"}\n'
        '{"index": {"_index": "ta_video", "_id": "def"}}\n'
    )
    (parts_dir / "es_video-20261127-0.json").write_text(cut, encoding="utf-8")

    backup = ElasticBackup.__new__(ElasticBackup)
    backup.BACKUP_DIR = str(parts_dir)
    backup.reason = "auto"  # type: ignore[assignment]
    backup.timestamp = "20261127T000000"

    with pytest.raises(ValueError, match="truncated"):
        backup.zip_it()

    assert (parts_dir / "es_video-20261127-0.json").is_file()
    assert not (parts_dir / BACKUP_NAME).exists()
