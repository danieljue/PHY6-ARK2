"""Backup archives that cannot restore must be refused BEFORE the index is reset.

run_restore_backup used to call ElasticIndexWrap().reset() first, so a truncated or
empty zip left seven empty indexes and a "restore completed" message.

These packs predate the manifest, so they are checked through the deliberate override
(require_manifest=False); test_backup_manifest.py covers the manifested format.
"""

import zipfile

import pytest
from appsettings.src.backup import validate_backup_zip

GOOD_LINE = (
    '{"index": {"_index": "ta_video_v2", "_id": "abc"}}\n{"youtube_id": "abc"}\n'
)


def make_zip(path, members):
    with zipfile.ZipFile(path, "w") as zip_f:
        for name, content in members.items():
            zip_f.writestr(name, content)
    return str(path)


def test_counts_documents(tmp_path):
    path = make_zip(tmp_path / "a.zip", {"ta_video_v2.json": GOOD_LINE})
    assert validate_backup_zip(path, require_manifest=False) == 1


def test_counts_every_member(tmp_path):
    two = GOOD_LINE + '{"index": {"_index": "ta_video_v2", "_id": "def"}}\n{"x": 1}\n'
    path = make_zip(
        tmp_path / "b.zip",
        {"ta_video_v2.json": two, "ta_channel.json": GOOD_LINE},
    )
    assert validate_backup_zip(path, require_manifest=False) == 3


def test_an_archive_with_no_json_is_refused(tmp_path):
    path = make_zip(tmp_path / "c.zip", {"readme.txt": "nothing here"})
    with pytest.raises(ValueError, match="no documents"):
        validate_backup_zip(path, require_manifest=False)


def test_an_empty_zip_is_refused(tmp_path):
    path = make_zip(tmp_path / "d.zip", {})
    with pytest.raises(ValueError, match="no documents"):
        validate_backup_zip(path, require_manifest=False)


def test_a_non_zip_is_refused(tmp_path):
    path = tmp_path / "e.zip"
    path.write_bytes(b"this is not a zip file at all")
    with pytest.raises(ValueError, match="not a zip file"):
        validate_backup_zip(str(path), require_manifest=False)


def test_a_truncated_zip_is_refused(tmp_path):
    path = tmp_path / "f.zip"
    data = zipfile.ZipFile(path, "w")
    data.writestr("ta_video_v2.json", GOOD_LINE)
    data.close()
    raw = path.read_bytes()
    path.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(ValueError):
        validate_backup_zip(str(path), require_manifest=False)


def test_a_bad_ndjson_line_is_refused(tmp_path):
    path = make_zip(tmp_path / "g.zip", {"ta_video_v2.json": "this is not json\n"})
    with pytest.raises(ValueError, match="not valid ndjson"):
        validate_backup_zip(path, require_manifest=False)


def test_a_line_without_an_index_action_is_refused(tmp_path):
    path = make_zip(tmp_path / "h.zip", {"ta_video_v2.json": '{"foo": 1}\n'})
    with pytest.raises(ValueError, match="index\\s+action was expected"):
        validate_backup_zip(path, require_manifest=False)


def test_an_archive_cut_between_action_and_document_is_refused(tmp_path):
    """This is what a truncated backup looks like: pairs, with the last one cut short."""
    path = make_zip(
        tmp_path / "i.zip",
        {"ta_video_v2.json": '{"index": {"_index": "ta_video_v2", "_id": "abc"}}\n'},
    )
    with pytest.raises(ValueError, match="truncated"):
        validate_backup_zip(path, require_manifest=False)


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        validate_backup_zip(str(tmp_path / "nope.zip"), require_manifest=False)
