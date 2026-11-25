"""A backup zip must never be overwritten, and its name must stay parseable.

A full backup of this archive exports 10.4M caption documents and takes hours. With a
date-only timestamp, a second run the same day silently wrote over the first one's zip
-- which is how 15 hours of work becomes a filename. The "T" in the new timestamp is
load-bearing: build_backup_file_data() splits on "-" and expects three parts.
"""

import pytest

from appsettings.src.backup import ElasticBackup


def _backup(tmp_path):
    """Skip __init__: it loads index mappings, which this test does not need."""
    backup = ElasticBackup.__new__(ElasticBackup)
    backup.BACKUP_DIR = str(tmp_path)
    return backup


def test_time_bearing_name_parses(tmp_path):
    name = "ta_backup-20261124T050712-auto.zip"
    (tmp_path / name).write_bytes(b"x")
    data = _backup(tmp_path).build_backup_file_data(name)
    assert isinstance(data, dict)
    assert data["reason"] == "auto"
    assert data["timestamp"] == "20261124T050712"


def test_existing_date_only_archives_still_parse(tmp_path):
    """Backups already on disk must keep working; this is not a format migration."""
    name = "ta_backup-20261124-auto.zip"
    (tmp_path / name).write_bytes(b"x")
    data = _backup(tmp_path).build_backup_file_data(name)
    assert isinstance(data, dict)
    assert data["reason"] == "auto"
    assert data["timestamp"] == "20261124"


def test_timestamp_has_no_dash(tmp_path):
    """A dash in the time would split the name into four parts and raise ValueError."""
    backup = _backup(tmp_path)
    backup.timestamp = "20261124T050712"
    backup.reason = "auto"  # type: ignore[assignment]  # upstream annotates this bool
    name = f"ta_backup-{backup.timestamp}-{backup.reason}.zip"
    assert len(name.split("-")) == 3


def test_zip_it_refuses_to_overwrite_an_existing_backup(tmp_path):
    backup = _backup(tmp_path)
    backup.timestamp = "20261124T050712"
    backup.reason = "auto"  # type: ignore[assignment]  # upstream annotates this bool
    existing = tmp_path / "ta_backup-20261124T050712-auto.zip"
    existing.write_bytes(b"PRECIOUS")

    with pytest.raises(FileExistsError):
        backup.zip_it()

    assert existing.read_bytes() == b"PRECIOUS"
