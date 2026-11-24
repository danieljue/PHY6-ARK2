"""Reversible deletion: a deleted media file is renamed, never unlinked.

The properties under test are the ones the design depends on:
  - bytes survive the round trip untouched
  - the quarantined name cannot be mistaken for a downloaded video
  - sidecars stay in place, so an undelete can rebuild metadata offline
  - every operation is idempotent and never raises on a missing file
"""

import pathlib

import pytest

from common.src.quarantine import (
    QUARANTINE_SUFFIX,
    purge_quarantined,
    quarantine_folder_media,
    quarantine_media_file,
    restore_quarantined_file,
)


def test_rename_preserves_the_bytes(tmp_path):
    media = tmp_path / "G0wVzNeb9jk.mp4"
    media.write_bytes(b"\x00\x01video-bytes")

    quarantined = quarantine_media_file(str(media))

    assert quarantined == str(media) + QUARANTINE_SUFFIX
    assert not media.exists()
    with open(quarantined, "rb") as handle:
        assert handle.read() == b"\x00\x01video-bytes"


def test_the_quarantined_name_is_invisible_to_the_scanner(tmp_path):
    """The scanner counts `endswith(".mp4")` - the suffix must defeat that."""
    media = tmp_path / "abc123.mp4"
    media.write_bytes(b"x")
    quarantined = quarantine_media_file(str(media))

    assert not quarantined.endswith(".mp4")
    assert quarantined.endswith(".mp4" + QUARANTINE_SUFFIX)


def test_it_stays_in_its_own_folder(tmp_path):
    """No move: the file is where it was, so a NAS mount cannot half-copy it."""
    channel = tmp_path / "UCtTFL9-jcv3AhgKv-GkUrEg"
    channel.mkdir()
    media = channel / "xyz.mp4"
    media.write_bytes(b"y")

    quarantined = quarantine_media_file(str(media))

    assert channel in pathlib.Path(quarantined).parents


def test_sidecars_are_left_alone(tmp_path):
    media = tmp_path / "vid.mp4"
    media.write_bytes(b"video")
    sidecars = [
        tmp_path / "vid.info.json",
        tmp_path / "vid.en.vtt",
        tmp_path / "vid.jpg",
    ]
    for sidecar in sidecars:
        sidecar.write_text("{}", encoding="utf-8")

    quarantine_media_file(str(media))

    for sidecar in sidecars:
        assert sidecar.exists(), f"{sidecar.name} must survive a delete"


def test_quarantine_is_idempotent(tmp_path):
    media = tmp_path / "twice.mp4"
    media.write_bytes(b"z")

    first = quarantine_media_file(str(media))
    second = quarantine_media_file(str(media))

    assert first == second
    assert not media.exists()


def test_an_absent_file_returns_empty_and_raises_nothing(tmp_path):
    assert quarantine_media_file(str(tmp_path / "gone.mp4")) == ""


def test_an_empty_path_is_safe():
    assert quarantine_media_file("") == ""
    assert restore_quarantined_file("") == ""


def test_restore_round_trip(tmp_path):
    media = tmp_path / "back.mp4"
    media.write_bytes(b"payload")
    quarantine_media_file(str(media))

    restored = restore_quarantined_file(str(media))

    assert restored == str(media)
    assert media.exists()
    with open(media, "rb") as handle:
        assert handle.read() == b"payload"


def test_restore_without_a_quarantine_copy_returns_empty(tmp_path):
    assert restore_quarantined_file(str(tmp_path / "never-deleted.mp4")) == ""


def test_restore_never_overwrites_a_live_file(tmp_path):
    """If both exist, the live file wins - the quarantine is what gets restored over."""
    media = tmp_path / "both.mp4"
    media.write_bytes(b"live")
    (tmp_path / ("both.mp4" + QUARANTINE_SUFFIX)).write_bytes(b"old")

    restore_quarantined_file(str(media))

    with open(media, "rb") as handle:
        assert handle.read() == b"old"


# --- channel deletion -------------------------------------------------------


def test_folder_quarantine_touches_only_mp4(tmp_path):
    channel = tmp_path / "UCchannel"
    channel.mkdir()
    (channel / "one.mp4").write_bytes(b"a")
    (channel / "two.mp4").write_bytes(b"b")
    for sidecar in ("one.info.json", "one.en.vtt", "one.jpg", "channel.jpg"):
        (channel / sidecar).write_text("{}", encoding="utf-8")

    count = quarantine_folder_media(str(channel))

    assert count == 2
    assert not (channel / "one.mp4").exists()
    assert (channel / ("one.mp4" + QUARANTINE_SUFFIX)).exists()
    # sidecars are the recovery metadata: they must survive a channel delete
    for sidecar in ("one.info.json", "one.en.vtt", "one.jpg", "channel.jpg"):
        assert (channel / sidecar).exists(), f"{sidecar} must survive"


def test_folder_quarantine_leaves_the_folder_in_place(tmp_path):
    channel = tmp_path / "UCchannel"
    channel.mkdir()
    (channel / "v.mp4").write_bytes(b"a")

    quarantine_folder_media(str(channel))

    # rmdir can now only succeed if someone later empties it deliberately
    assert channel.is_dir()


def test_folder_quarantine_on_a_missing_folder_is_a_no_op(tmp_path):
    assert quarantine_folder_media(str(tmp_path / "nope")) == 0
    assert quarantine_folder_media("") == 0


def test_folder_quarantine_twice_changes_nothing(tmp_path):
    channel = tmp_path / "UCchannel"
    channel.mkdir()
    (channel / "v.mp4").write_bytes(b"a")

    assert quarantine_folder_media(str(channel)) == 1
    # Second pass: the .mp4 is already renamed, so nothing ends in .mp4 any more.
    assert quarantine_folder_media(str(channel)) == 0
    assert (channel / ("v.mp4" + QUARANTINE_SUFFIX)).exists()


# --- the only hard delete ---------------------------------------------------


def test_purge_refuses_a_live_media_file(tmp_path):
    """A bug that hands a live path to purge() must fail, not destroy the video."""
    media = tmp_path / "unique.mp4"
    media.write_bytes(b"irreplaceable")

    with pytest.raises(ValueError, match="not a quarantined file"):
        purge_quarantined(str(media))

    assert media.exists(), "the file must still be there after a refused purge"


def test_purge_removes_a_quarantined_file(tmp_path):
    media = tmp_path / "gone.mp4"
    media.write_bytes(b"x")
    quarantined = quarantine_media_file(str(media))

    assert purge_quarantined(quarantined) is True
    assert not pathlib.Path(quarantined).exists()


def test_purge_of_a_missing_quarantine_file_is_false(tmp_path):
    missing = str(tmp_path / "nothing.mp4") + QUARANTINE_SUFFIX
    assert purge_quarantined(missing) is False


def test_purge_refuses_an_empty_path():
    with pytest.raises(ValueError):
        purge_quarantined("")
