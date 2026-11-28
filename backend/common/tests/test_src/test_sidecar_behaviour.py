"""The .info.json sidecar: written beside the media, never outside it, always the same.

Two code paths write this file - the per-download hook and the bulk exporter - so the one
property that matters is that they agree byte for byte. A sidecar whose content depends on
which path produced it makes every diff meaningless, and the sidecar is the restore
source of truth for the document, so "close enough" is not a standard it can be held to.

The media root is a pytest tmp directory: nothing here touches the archive.
"""

import json

import pytest
from common.src import sidecar

DOC = {
    "youtube_id": "a" * 11,
    "channel_id": "c" * 11,
    "title": "torque on the barrel nut",
    "media_url": "c" * 11 + "/" + "a" * 11 + ".mp4",
    "player": {"duration": 640},
    "subtitles": [],
}


class TestThePath:
    def test_the_sidecar_sits_beside_the_media(self, tmp_path):
        path = sidecar.video_sidecar_path(DOC, str(tmp_path))

        assert path == str(tmp_path / ("c" * 11) / (("a" * 11) + ".info.json"))

    def test_a_non_mp4_media_url_is_suffixed_not_replaced(self, tmp_path):
        doc = dict(DOC, media_url="c" * 11 + "/" + "a" * 11 + ".mkv")

        path = sidecar.video_sidecar_path(doc, str(tmp_path))

        assert path is not None and path.endswith(("a" * 11) + ".mkv.info.json")

    def test_a_document_without_media_has_no_sidecar(self, tmp_path):
        doc = {k: v for k, v in DOC.items() if k != "media_url"}

        assert sidecar.video_sidecar_path(doc, str(tmp_path)) is None
        assert sidecar.write_video_sidecar(doc, str(tmp_path)) is False

    def test_a_leading_slash_stays_inside_the_media_root(self, tmp_path):
        """media_url is metadata, and metadata is not a path"""
        doc = dict(DOC, media_url="/" + DOC["media_url"])

        path = sidecar.video_sidecar_path(doc, str(tmp_path))

        assert path is not None and path.startswith(str(tmp_path) + "/")

    @pytest.mark.parametrize(
        "media_url",
        [
            "../../etc/passwd.mp4",
            "/../outside.mp4",
            ("c" * 11) + "/../../outside.mp4",
        ],
    )
    def test_a_url_that_climbs_out_of_the_root_is_refused(self, tmp_path, media_url):
        with pytest.raises(ValueError):
            sidecar.video_sidecar_path(dict(DOC, media_url=media_url), str(tmp_path))

    def test_a_refused_path_writes_nothing(self, tmp_path):
        doc = dict(DOC, media_url="../outside.mp4")

        with pytest.raises(ValueError):
            sidecar.write_video_sidecar(doc, str(tmp_path))
        assert list(tmp_path.iterdir()) == []


class TestTheBytes:
    def test_the_same_document_always_serialises_to_the_same_bytes(self):
        """the claim is that a later bulk export reproduces this file exactly"""
        assert sidecar.serialize(DOC, "ta_video") == sidecar.serialize(DOC, "ta_video")

    def test_key_order_in_the_document_does_not_matter(self):
        """Elasticsearch does not promise _source key order, and the exporter sees it"""
        shuffled = dict(reversed(list(DOC.items())))

        assert sidecar.serialize(shuffled, "ta_video") == sidecar.serialize(
            DOC, "ta_video"
        )

    def test_an_elasticsearch_round_trip_does_not_change_the_bytes(self):
        """the two writers hold a document that has been through JSON once more"""
        round_tripped = json.loads(json.dumps(DOC, sort_keys=False))

        assert sidecar.serialize(round_tripped, "ta_video") == sidecar.serialize(
            DOC, "ta_video"
        )

    def test_the_document_survives_whole(self):
        """the sidecar is the restore source: dropping a field loses it"""
        payload = json.loads(sidecar.serialize(DOC, "ta_video"))

        for key, value in DOC.items():
            assert payload[key] == value
        assert payload["_phy6_sidecar"]["schema"] == sidecar.SCHEMA
        assert payload["_phy6_sidecar"]["source_index"] == "ta_video"

    def test_a_different_index_is_recorded(self):
        payload = json.loads(sidecar.serialize(DOC, "ta_playlist"))

        assert payload["_phy6_sidecar"]["source_index"] == "ta_playlist"

    def test_non_ascii_is_stored_as_text_not_escapes(self):
        """the file is read by people and by other tools; json escapes would make every
        accented title a diff"""
        blob = sidecar.serialize(dict(DOC, title="größe"), "ta_video")

        assert "größe" in blob.decode("utf-8")


class TestTheWrite:
    def test_the_file_lands_next_to_the_media_and_its_directories_are_created(
        self, tmp_path
    ):
        assert sidecar.write_video_sidecar(DOC, str(tmp_path)) is True

        written = tmp_path / ("c" * 11) / (("a" * 11) + ".info.json")
        assert written.read_bytes() == sidecar.serialize(DOC, "ta_video")

    def test_writing_the_same_content_again_changes_nothing(self, tmp_path):
        sidecar.write_video_sidecar(DOC, str(tmp_path))
        before = (tmp_path / ("c" * 11) / (("a" * 11) + ".info.json")).read_bytes()

        assert sidecar.write_video_sidecar(DOC, str(tmp_path)) is False
        assert (
            tmp_path / ("c" * 11) / (("a" * 11) + ".info.json")
        ).read_bytes() == before

    def test_a_changed_document_replaces_the_file(self, tmp_path):
        sidecar.write_video_sidecar(DOC, str(tmp_path))

        assert (
            sidecar.write_video_sidecar(dict(DOC, title="new"), str(tmp_path)) is True
        )
        assert (
            b'"new"'
            in (tmp_path / ("c" * 11) / (("a" * 11) + ".info.json")).read_bytes()
        )

    def test_no_temporary_file_is_left_behind(self, tmp_path):
        """the write goes through a .tmp and a rename; a crash must not leave both"""
        sidecar.write_video_sidecar(DOC, str(tmp_path))

        assert [path.name for path in (tmp_path / ("c" * 11)).iterdir()] == [
            ("a" * 11) + ".info.json"
        ]
