"""Where a cue sits inside a chunk: the citation the archive makes must be the second
the caption file says.

The chunking is deliberately left alone - five cues per document, so a phrase that spans
two cues still matches - which means the per-cue truth has to be carried *additively*: two
integer arrays on the existing document. Everything here is about the edges of that: the
stored text has to stay byte-identical to what the indexer produces, the number of
documents has to stay the same, and a cue in the last position of a chunk has to resolve
to its own start rather than to the chunk's.
"""

import pytest
from common.src import cuemap

#: Six cues: one full chunk of five and one leftover, so the chunk boundary itself is
#: exercised. Building cues directly keeps the test about the chunker, not the parser.
CUES = [
    {"start_ms": 1000, "end_ms": 1800, "text": "c0"},
    {"start_ms": 2000, "end_ms": 2800, "text": "c1"},
    {"start_ms": 3000, "end_ms": 3800, "text": "c2"},
    {"start_ms": 4000, "end_ms": 4800, "text": "c3"},
    {"start_ms": 5000, "end_ms": 5800, "text": "c4"},
    {"start_ms": 6100, "end_ms": 6900, "text": "c5"},
]


def _chunks(cues=CUES):
    return cuemap.build_chunks([dict(cue) for cue in cues])


class TestTheMapIsAdditive:
    def test_the_document_count_is_the_same_as_before_the_map(self):
        """one document per five cues - the phrase-across-cues search depends on it"""
        assert len(_chunks()) == 2
        assert [_chunk["subtitle_index"] for _chunk in _chunks()] == [1, 2]

    def test_the_text_is_still_the_fork_s_own_chunking(self):
        """first cue plain, then ' ' + text + newline: the offsets describe this text,
        so a change here silently moves every citation"""
        first, second = _chunks()

        assert first["subtitle_line"] == "c0 c1\n c2\n c3\n c4\n"
        assert second["subtitle_line"] == "c5"

    def test_the_chunk_still_reports_the_cues_times(self):
        first, second = _chunks()

        assert (first["subtitle_start"], first["subtitle_end"]) == (
            "00:00:01.000",
            "00:00:05.800",
        )
        assert (second["subtitle_start"], second["subtitle_end"]) == (
            "00:00:06.100",
            "00:00:06.900",
        )

    def test_every_cue_can_be_cut_back_out_of_the_stored_text(self):
        """the offsets carry no text of their own; if they cannot reproduce the cues
        they point at nothing"""
        first = _chunks()[0]

        for index, cue in enumerate(CUES[:5]):
            cut = cuemap.cue_text_at(
                first["subtitle_line"], first["cue_offsets"], index
            )
            assert cut == cue["text"]

    def test_the_arrays_line_up_with_the_cues_they_describe(self):
        first = _chunks()[0]

        assert first["cue_starts"] == [cue["start_ms"] for cue in CUES[:5]]
        assert len(first["cue_offsets"]) == 5


class TestTheEndOfAChunk:
    def test_a_phrase_in_the_last_cue_resolves_to_that_cue(self):
        """the chunk's start is up to 20 seconds early; the cue's start is the
        citation, and the last cue is the one with no next offset to lean on"""
        chunk = _chunks()[0]

        hit = cuemap.cue_for_match(chunk, "c4")

        assert hit["cue_index"] == 4
        assert hit["cue_start_ms"] == 5000
        assert hit["cue_start"] == "00:00:05.000"
        assert hit["offset_seconds"] == 4.0

    @pytest.mark.parametrize("index", range(5))
    def test_every_cue_resolves_to_the_second_its_source_start_says(self, index):
        chunk = _chunks()[0]
        cue = CUES[index]

        hit = cuemap.cue_for_match(chunk, cue["text"])

        assert hit["cue_start_ms"] == cue["start_ms"]
        assert hit["cue_start"] == cuemap.to_hms(cue["start_ms"])
        assert cuemap.to_ms(hit["cue_start"]) == cue["start_ms"]

    def test_the_last_cue_of_the_last_chunk_is_not_off_the_end(self):
        chunk = _chunks()[1]

        hit = cuemap.cue_for_match(chunk, "c5")

        assert hit["cue_index"] == 0
        assert hit["cue_start"] == "00:00:06.100"

    def test_a_phrase_spanning_the_chunk_boundary_is_not_claimed_by_one_chunk(self):
        """a chunk only knows its own five cues; a phrase the analyser would join across
        two chunks must resolve to a cue inside this one, or to nothing"""
        chunk = _chunks()[0]

        assert cuemap.cue_for_match(chunk, "c4 c5") is None

    def test_an_absent_phrase_is_not_guessed(self):
        assert cuemap.cue_for_match(_chunks()[0], "not said here") is None

    def test_a_document_without_a_map_is_left_alone(self):
        """every caption document written before this feature has no offsets, and
        inventing them would put the citation on the chunk start"""
        assert cuemap.cue_for_match({"subtitle_line": "c0 c1"}, "c1") is None
