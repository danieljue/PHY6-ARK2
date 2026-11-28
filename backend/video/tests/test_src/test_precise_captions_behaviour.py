"""The cue map is written *onto* caption documents, never into them.

``precise_captions`` exists because re-cutting the chunks would break phrase search across
cue boundaries. So the write has to be additive - two arrays and a timestamp, nothing
else - and it has to be skipped rather than guessed when the stored text does not contain
the cues the file claims. Both are asserted here against the bulk body the command would
send: no Elasticsearch, the wrapper is replaced at the module boundary.
"""

import json

import pytest
from common.src import cuemap
from video.management.commands import precise_captions

VIDEO_ID = "a" * 11
MEDIA_URL = "c" * 11 + "/" + VIDEO_ID + ".mp4"

#: What the indexer stored for this video. Written out by hand rather than rebuilt with
#: cuemap.build_chunks: the command's job is to agree with the index, so the expectation
#: must not come from the code under test.
INDEXED = {
    1: {"subtitle_index": 1, "subtitle_line": "c0 c1\n c2\n c3\n c4\n"},
    2: {"subtitle_index": 2, "subtitle_line": "c5"},
}
DOC_IDS = {1: "doc-1", 2: "doc-2"}


def _vtt(count=6):
    """a caption file whose cues say c0..c(n-1), one second apart from 00:00:01"""
    blocks = ["WEBVTT", ""]
    for index in range(count):
        start = 1000 + index * 1000
        blocks += [
            str(index + 1),
            f"{cuemap.to_hms(start)} --> {cuemap.to_hms(start + 800)}",
            f"c{index}",
            "",
        ]
    return "\n".join(blocks)


class _Call:
    def __init__(self, es, path):
        self.es = es
        self.path = path

    def get(self, data=False, timeout=10, print_error=True):
        self.es.calls.append(("get", self.path, data))
        return (self.es.docs.get(self.path) or {}, 200)

    def post(self, data=None, ndjson=False, timeout=60):
        self.es.calls.append(("post", self.path, data))
        if self.path.endswith("_search"):
            return ({"hits": {"hits": self.es.hits}}, 200)
        if "_bulk" in self.path:
            actions = len(str(data or "").strip().splitlines()) // 2
            return ({"items": [{"update": {"status": 200}}] * actions}, 200)
        return ({"result": "updated"}, 200)


class _FakeES:
    def __init__(self, hits=None):
        self.calls = []
        self.hits = hits or []
        self.docs = {}

    def wrap(self, path):
        return _Call(self, path)

    def posts(self, suffix):
        return [
            data
            for verb, path, data in self.calls
            if verb == "post" and path.endswith(suffix)
        ]


def _hits(indexed=INDEXED):
    return [
        {"_id": DOC_IDS[key], "_source": dict(source)}
        for key, source in sorted(indexed.items())
    ]


@pytest.fixture
def command(tmp_path, monkeypatch):
    """a command pinned to a tmp media root, with the index faked"""

    def build(indexed=INDEXED):
        fake = _FakeES(hits=_hits(indexed))
        monkeypatch.setattr(precise_captions, "ElasticWrap", fake.wrap)
        cmd = precise_captions.Command()
        cmd.media_dir = str(tmp_path)
        cmd.lang = "en"
        cmd.apply = True
        cmd.refresh = False
        cmd.remap = False
        return cmd, fake, tmp_path

    return build


def _video(tmp_path):
    """the ta_video document plus the .vtt the command will read off disk"""
    target = tmp_path / ("c" * 11) / (f"{VIDEO_ID}.en.vtt")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_vtt(), encoding="utf-8")
    return {
        "youtube_id": VIDEO_ID,
        "media_url": MEDIA_URL,
        "subtitles": [{"lang": "en", "name": "en"}],
    }


def _bulk_pairs(fake):
    body = fake.posts("/_bulk")[-1]
    lines = [json.loads(line) for line in body.strip().splitlines()]
    return list(zip(lines[0::2], lines[1::2]))


class TestTheWriteIsAdditive:
    def test_two_documents_are_updated_and_nothing_else(self, command):
        cmd, fake, tmp_path = command()

        result = cmd._one(_video(tmp_path))

        assert result == {"cues": 6, "matched": 2, "mismatched": 0, "updated": 2}
        pairs = _bulk_pairs(fake)
        assert [action for action, _body in pairs] == [
            {"update": {"_id": "doc-1"}},
            {"update": {"_id": "doc-2"}},
        ]
        for _action, body in pairs:
            assert set(body["doc"]) == {
                "cue_starts",
                "cue_offsets",
                "cue_mapped_at",
            }, "an additive map may not rewrite the text or the chunk index"

    def test_the_offsets_describe_the_stored_text(self, command):
        cmd, fake, tmp_path = command()

        cmd._one(_video(tmp_path))

        body = dict(_bulk_pairs(fake)[0][1])["doc"]
        line = INDEXED[1]["subtitle_line"]
        assert body["cue_starts"] == [1000, 2000, 3000, 4000, 5000]
        assert body["cue_offsets"] == [0, 3, 7, 11, 15]
        # the last offset must land on the last cue's own words, not on its newline
        assert line[body["cue_offsets"][-1] :] == "c4\n"

    def test_the_second_chunk_gets_its_own_cue(self, command):
        cmd, fake, tmp_path = command()

        cmd._one(_video(tmp_path))

        body = _bulk_pairs(fake)[1][1]["doc"]
        assert body["cue_starts"] == [6000]
        assert body["cue_offsets"] == [0]

    def test_a_dry_run_writes_nothing(self, command):
        cmd, fake, tmp_path = command()
        cmd.apply = False

        result = cmd._one(_video(tmp_path))

        assert result["matched"] == 2
        assert result["updated"] == 0
        assert fake.posts("/_bulk") == []


class TestItRefusesToGuess:
    def test_a_chunk_whose_text_is_not_in_the_file_is_counted_not_mapped(self, command):
        """the .vtt and the index disagree; writing offsets against the index text would
        put every citation on the wrong words"""
        indexed = {1: {"subtitle_index": 1, "subtitle_line": "something else entirely"}}
        cmd, fake, tmp_path = command(indexed)

        result = cmd._one(_video(tmp_path))

        assert result["matched"] == 0
        assert (
            result["mismatched"] == 2
        ), "one wrong chunk and one the index does not have"
        assert fake.posts("/_bulk") == []

    def test_the_video_is_marked_unlocatable(self, command):
        indexed = {1: {"subtitle_index": 1, "subtitle_line": "something else entirely"}}
        cmd, fake, tmp_path = command(indexed)

        cmd._one(_video(tmp_path))

        marker = fake.posts(f"/_update/{VIDEO_ID}")[-1]
        assert marker["doc"]["captions_cue_mapped"]["state"] == "unlocatable"
        assert marker["doc"]["captions_cue_mapped"]["chunks"] == 0

    def test_a_matched_video_is_marked_mapped(self, command):
        cmd, fake, tmp_path = command()

        cmd._one(_video(tmp_path))

        marker = fake.posts(f"/_update/{VIDEO_ID}")[-1]
        assert marker["doc"]["captions_cue_mapped"]["state"] == "mapped"
        assert marker["doc"]["captions_cue_mapped"]["chunks"] == 2

    def test_a_video_with_no_captions_on_disk_is_skipped(self, command):
        cmd, fake, _tmp_path = command()

        result = cmd._one({"youtube_id": VIDEO_ID, "media_url": MEDIA_URL})

        assert result["skipped"] == 1
        assert fake.posts("/_bulk") == []
        marker = fake.posts(f"/_update/{VIDEO_ID}")[-1]
        assert marker["doc"]["captions_cue_mapped"]["state"] == "no-vtt"

    def test_an_asr_transcript_is_left_alone(self, command):
        """one document per cue already: there is no chunk to locate a cue inside, and
        counting it as a mismatch would libel the best-shaped transcript here"""
        asr = {1: {"subtitle_index": 1, "subtitle_source": "asr"}}
        cmd, fake, tmp_path = command(asr)

        result = cmd._one(_video(tmp_path))

        assert result["skipped"] == 1
        assert fake.posts("/_bulk") == []
