"""The cue map must reproduce the index's own text, or it points at the wrong words.

The VTT below is cut from a real file in the archive (Forgotten Weapons, FUkM1cmSurU),
and the expected line is the ``subtitle_line`` actually stored for its first chunk. If
these ever disagree, offsets computed from a VTT must not be written to the index.
"""

import unittest

import pytest
from common.src import cuemap
from common.src.cuemap import build_chunks, cue_for_match, parse_vtt, to_hms, to_ms

#: Verbatim from /youtube/UCrfKGpvbEQXcbe68dzXgJuA/FUkM1cmSurU.en.vtt
SAMPLE_VTT = """WEBVTT
Kind: captions
Language: en

1
00:00:05.759 --> 00:00:09.040
hi guys thanks for tuning in to another
video on forgottenweapons.com

2
00:00:09.040 --> 00:00:12.080
i'm ian i'm here today at the rock
island auction company i'm taking a look

3
00:00:12.080 --> 00:00:14.799
at some of the guns that they are
selling in their upcoming september of

4
00:00:14.799 --> 00:00:20.000
2016 premier auction
and now normally i stay away from stuff
"""

#: The first document's stored text, copied out of ta_subtitle for that video.
INDEXED_LINE = (
    "hi guys thanks for tuning in to another\n"
    "video on forgottenweapons.com i'm ian i'm here today at the rock\n"
    "island auction company i'm taking a look\n"
    " at some of the guns that they are\n"
    "selling in their upcoming september of\n"
    " 2016 premier auction\n"
    "and now normally i stay away from stuff\n"
)


class TestTimestamps:
    def test_ms_round_trip(self) -> None:
        assert to_ms("00:04:30.500") == 270500
        assert to_hms(270500) == "00:04:30.500"
        assert to_ms("01:02:03.004") == 3_723_004
        assert to_hms(0) == "00:00:00.000"

    def test_comma_decimal_separator_is_accepted(self) -> None:
        assert to_ms("00:00:05,759") == to_ms("00:00:05.759")

    def test_short_millisecond_fields_are_padded(self) -> None:
        assert to_ms("00:00:01.5") == 1500

    def test_junk_is_refused_not_guessed(self) -> None:
        with pytest.raises(ValueError):
            to_ms("later")


class TestParsing:
    def test_header_identifiers_settings_and_tags(self) -> None:
        vtt = (
            "WEBVTT\nKind: captions\n\nNOTE a note\n\n"
            "12\n00:00:01.000 --> 00:00:02.000 align:start position:0%\n"
            "<c>hello</c> <00:00:01.500><c>there</c>\n"
        )
        cues = parse_vtt(vtt)
        assert len(cues) == 1
        assert cues[0]["text"] == "hello there"
        assert cues[0]["start_ms"] == 1000

    def test_byte_order_mark(self) -> None:
        assert (
            parse_vtt("\ufeffWEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhi\n")[0]["text"]
            == "hi"
        )

    def test_real_sample_yields_four_cues(self) -> None:
        cues = parse_vtt(SAMPLE_VTT)
        assert len(cues) == 4
        assert cues[0]["start_ms"] == 5759 and cues[0]["end_ms"] == 9040


class TestReproduction:
    def test_rebuilt_line_equals_the_indexed_line(self) -> None:
        """The whole contract: our offsets describe the text that is already stored."""
        chunks = build_chunks(parse_vtt(SAMPLE_VTT))
        assert len(chunks) == 1
        assert chunks[0]["subtitle_line"] == INDEXED_LINE

    def test_chunk_times_are_first_cue_to_last_cue(self) -> None:
        chunk = build_chunks(parse_vtt(SAMPLE_VTT))[0]
        assert chunk["subtitle_start"] == "00:00:05.759"
        assert chunk["subtitle_end"] == "00:00:20.000"

    def test_five_cues_per_chunk_and_the_remainder(self) -> None:
        cues = [
            {"start_ms": i * 1000, "end_ms": i * 1000 + 500, "text": f"c{i}"}
            for i in range(12)
        ]
        chunks = build_chunks(cues)
        assert [c["subtitle_index"] for c in chunks] == [1, 2, 3]
        assert len(chunks[0]["cue_starts"]) == 5
        assert len(chunks[2]["cue_starts"]) == 2

    def test_offsets_point_at_each_cue(self) -> None:
        chunk = build_chunks(parse_vtt(SAMPLE_VTT))[0]
        line = chunk["subtitle_line"]
        assert line[chunk["cue_offsets"][0]] == "h"
        assert line[chunk["cue_offsets"][1] :].startswith("i'm ian")
        assert line[chunk["cue_offsets"][3] :].startswith("2016 premier")


class TestMatching:
    CHUNK = build_chunks(parse_vtt(SAMPLE_VTT))[0]

    def test_finds_the_cue_a_phrase_belongs_to(self) -> None:
        hit = cue_for_match(self.CHUNK, "2016 premier auction")
        assert hit is not None
        assert hit["cue_index"] == 3
        assert hit["cue_start"] == "00:00:14.799"

    def test_case_insensitive(self) -> None:
        assert cue_for_match(self.CHUNK, "ISLAND AUCTION COMPANY")["cue_index"] == 1

    def test_the_first_cue_is_not_an_offset(self) -> None:
        hit = cue_for_match(self.CHUNK, "hi guys")
        assert hit["cue_index"] == 0 and hit["offset_seconds"] == 0.0

    def test_absent_phrase_and_absent_map_both_return_none(self) -> None:
        assert cue_for_match(self.CHUNK, "not in this transcript") is None
        assert cue_for_match({"subtitle_line": "x"}, "x") is None

    def test_a_phrase_spanning_two_cues_still_resolves(self) -> None:
        """Phrase search across cue boundaries is why the chunks stay chunks."""
        hit = cue_for_match(self.CHUNK, "september of 2016 premier")
        assert hit["cue_index"] == 2
        assert hit["cue_start"] == "00:00:12.080"


class TestLocating(unittest.TestCase):
    """Offsets must describe the stored text, including its whitespace quirks."""

    #: The real stored line keeps a trailing space before the newline, which a .vtt
    #: round-trip does not promise to preserve.
    STORED = (
        "hi guys thanks for tuning in to another \n"
        "video on forgottenweapons.com.\n"
        " I'm Ian McCollum, and I am here today at the Rock Island\n"
        " Auction Company, and we are looking at"
    )

    def test_locates_cues_in_the_stored_text(self) -> None:
        offsets = cuemap.locate_offsets(
            self.STORED,
            [
                "hi guys thanks for tuning in to another\nvideo on forgottenweapons.com.",
                "I'm Ian McCollum, and I am here today at the Rock Island",
                "Auction Company, and we are looking at",
            ],
        )
        self.assertIsNotNone(offsets)
        for offset in offsets:
            self.assertLess(offset, len(self.STORED))
        self.assertTrue(self.STORED[offsets[1] :].startswith("I'm Ian"))

    def test_a_cue_that_is_not_in_the_text_returns_none(self) -> None:
        self.assertIsNone(
            cuemap.locate_offsets(self.STORED, ["hi guys", "utterly absent words"])
        )

    def test_offsets_are_ordered_not_reused(self) -> None:
        """Repeated cue text must resolve forward, not to the first occurrence."""
        line = "aa bb aa bb"
        offsets = cuemap.locate_offsets(line, ["aa", "aa"])
        self.assertEqual(offsets, [0, 6])

    def test_empty_inputs_are_refused(self) -> None:
        self.assertIsNone(cuemap.locate_offsets("", ["x"]))
        self.assertIsNone(cuemap.locate_offsets("text", []))
