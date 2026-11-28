"""Shapers must survive the documents that actually exist in the index.

Every one of these was a 500: a video row without a media file, a queue row without a
publish date, a stats aggregation that is null because nothing has been watched yet, a
redis progress message that predates the position field. The index is long-lived and
holds rows written by older versions, so "the field is always there" is not a contract
anything enforces.
"""

from unittest.mock import Mock

import pytest
from appsettings.src.backup import ElasticBackup
from appsettings.src.manual import sibling_path
from common.src.es_connect import IndexPaginate, decode_response
from common.src.helper import calc_is_watched, date_parser
from common.src.search_processor import SearchProcess
from stats.src.aggs import WatchProgress


class TestCharacterSetStrips:
    """`rstrip(ext)` and `strip(".zip")` take a character set, not a suffix."""

    @pytest.mark.parametrize(
        "media_path,expected",
        [
            ("/mnt/media/clip4.mp4", "/mnt/media/clip4.png"),
            ("/mnt/media/xp.mp4", "/mnt/media/xp.png"),
            ("/mnt/media/g1A.mp4", "/mnt/media/g1A.png"),
            ("/mnt/media/video.mkv", "/mnt/media/video.png"),
        ],
    )
    def test_the_cover_lands_next_to_the_media(self, media_path, expected):
        assert sibling_path(media_path, ".png") == expected

    def test_a_backup_reason_is_not_mangled(self, tmp_path):
        """strip('.zip') turned a reason of 'zap' into 'a'."""
        (tmp_path / "ta_backup-20260101T000000-zap.zip").write_bytes(b"")
        backup = ElasticBackup.__new__(ElasticBackup)
        backup.BACKUP_DIR = str(tmp_path)

        data = dict(backup.build_backup_file_data("ta_backup-20260101T000000-zap.zip"))

        assert data["timestamp"] == "20260101T000000"
        assert data["reason"] == "zap"


class TestDateShaping:
    @pytest.mark.parametrize(
        "value",
        ["not-a-date", "2026-13-45", 10**18, 2**63, object(), True],
    )
    def test_an_unreadable_date_is_none_not_an_exception(self, value):
        assert date_parser(value) is None

    def test_a_epoch_second_still_formats(self):
        assert date_parser(1767225600).startswith("2026-01-01")

    def test_an_iso_day_still_formats(self):
        assert date_parser("2026-01-01").startswith("2026-01-01")


class TestWatchedThreshold:
    @pytest.mark.parametrize("position", [None, "", "abc"])
    def test_an_unreadable_position_is_not_watched(self, position):
        assert calc_is_watched(600, position) is False

    def test_threshold_hold(self):
        assert calc_is_watched(600, 545) is True
        assert calc_is_watched(600, 100) is False
        assert calc_is_watched(0, 100) is False


class TestNonJsonElasticsearch:
    def test_html_from_a_gateway_does_not_raise(self):
        response = Mock()
        response.status_code = 502
        response.text = "<html>bad gateway</html>"
        response.json.side_effect = ValueError("Expecting value")

        body = decode_response(response)

        assert body["http_status"] == 502
        assert "bad gateway" in body["body"]

    def test_json_is_returned_unchanged(self):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"hits": {"hits": []}}
        assert decode_response(response) == {"hits": {"hits": []}}


class TestPaginationProgress:
    def test_an_empty_index_does_not_divide_by_zero(self):
        """total is 0 when the index is empty; progress used processed/total."""
        task = Mock()
        paginate = IndexPaginate("ta_video", {}, task=task, total=0)
        paginate._notify(5)
        assert task.send_progress.call_args.kwargs["progress"] == 0

    def test_the_index_label_keeps_its_first_letters(self):
        """lstrip('ta_') turned ta_asr_queue into 'sr_queue'."""
        task = Mock()
        IndexPaginate("ta_asr_queue", {}, task=task, total=10)._notify(1)
        message = task.send_progress.call_args.args[0][0]
        assert "Asr_Queue" in message


class TestSearchShaping:
    """One incomplete document must not take the page down."""

    @staticmethod
    def _processor():
        process = SearchProcess.__new__(SearchProcess)
        process.position_index = None
        return process

    def test_a_video_without_a_media_file(self):
        video = {"youtube_id": "a" * 11, "channel": {"channel_id": "UC"}}
        shaped = self._processor()._process_video(video)
        assert shaped["media_url"] == "/media/stream/"
        assert shaped["published"] is None
        assert shaped["subtitles"] == []

    def test_a_subtitle_without_a_media_url(self):
        video = {"youtube_id": "a" * 11, "subtitles": [{"lang": "en"}]}
        shaped = self._processor()._process_video(video)
        assert shaped["subtitles"][0]["media_url"] == "/media/subtitle/"

    def test_a_channel_without_a_refresh_field(self):
        shaped = self._processor()._process_channel({"channel_id": "UC"})
        assert shaped["channel_last_refresh"] is None

    def test_a_playlist_without_a_refresh_field(self):
        shaped = self._processor()._process_playlist({"playlist_id": "PL"})
        assert shaped["playlist_last_refresh"] is None
        assert shaped["playlist_thumbnail"].endswith("/PL.jpg")

    def test_a_queue_row_without_a_publish_date(self):
        shaped = self._processor()._process_download({"youtube_id": "a" * 11})
        assert shaped["published"] is None


class TestStatsAggregations:
    def test_a_null_duration_reads_as_zero(self):
        bucket = {
            "key_as_string": "false",
            "watch_docs": {"duration": {"value": None}, "true_count": {"value": None}},
        }
        parsed = WatchProgress._build_bucket(bucket, 0)
        assert parsed["unwatched"]["duration"] == 0
        assert parsed["unwatched"]["items"] == 0
        assert parsed["unwatched"]["progress"] == 0


class TestVersionParsing:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("0.6.0", (0, 6, 0)),
            ("v0.6.0", (0, 6, 0)),
            ("0.6.0-unstable", (0, 6, 0)),
            ("1.2.3-b1", (1, 2, 3)),
            ("garbage", ()),
            (None, ()),
        ],
    )
    def test_version_suffixes_are_not_a_character_set(self, raw, expected):
        from appsettings.src.config import ReleaseVersion

        assert ReleaseVersion._parse_version(raw) == expected


class TestAliasVersion:
    """ES answers GET <index>/_alias with the INDEX name as the key, not the alias."""

    @pytest.mark.parametrize(
        "name,namespace,expected",
        [
            ("ta_video_v2", "ta_video", 2),
            ("ta_video_v12", "ta_video", 12),
            ("ta_subtitle", "ta_subtitle", None),  # never reindexed
        ],
    )
    def test_the_two_shapes(self, name, namespace, expected):
        from appsettings.src.index_setup import parse_alias_version

        assert parse_alias_version(name, namespace) == expected

    def test_a_foreign_name_is_refused(self):
        from appsettings.src.index_setup import parse_alias_version

        with pytest.raises(ValueError):
            parse_alias_version("something_else", "ta_video")


class TestSearchHighlights:
    def test_a_highlight_without_a_subtitle_line(self):
        """the match can land on another field; subscripting it was a 500"""
        result = {"_source": {"youtube_id": "a" * 11}, "highlight": {"title": ["x"]}}
        shaped = SearchProcess.__new__(SearchProcess)._process_subtitle(result)
        # a highlight for another field must not invent a subtitle line, and must
        # not raise while looking for one
        assert "subtitle_line" not in shaped
        assert shaped["vid_thumb_url"].endswith(f"{'a' * 11}.jpg")

    def test_a_real_highlight_line_is_the_one_that_is_shown(self):
        """the guard above must not have thrown the match itself away"""
        result = {
            "_source": {"youtube_id": "c" * 11},
            "highlight": {"subtitle_line": ["the torque on the barrel nut"]},
        }
        shaped = SearchProcess.__new__(SearchProcess)._process_subtitle(result)
        assert shaped["subtitle_line"] == "the torque on the barrel nut"

    def test_no_highlight_at_all(self):
        result = {"_source": {"youtube_id": "b" * 11}}
        shaped = SearchProcess.__new__(SearchProcess)._process_subtitle(result)
        assert shaped["youtube_id"] == "b" * 11

    def test_a_null_total_duration_aggregation(self):
        from common.src.search_processor import process_aggs

        response = {"aggregations": {"total_duration": {"value": None}}}
        process_aggs(response)
        assert response["aggregations"]["total_duration"]["value_str"] == "NA"
