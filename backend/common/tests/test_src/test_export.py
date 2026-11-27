"""Tests for transcript export: chunks must come back out as cues.

The archive stores five cues per document with a cue map beside them. An export that
ignored the map would hand back 40-second blocks labelled as subtitles, which is not
what the file it came from contained.
"""

from common.src.deepsearch import export_cues


def _fragment():
    """One stored chunk: three cues, with the map that locates them inside the text."""
    line = "first thing said\nsecond thing said\nthird thing said"
    offsets = [0, 17, 35]
    return {
        "subtitle_index": 0,
        "subtitle_line": line,
        "subtitle_start": "00:00:01.000",
        "subtitle_end": "00:00:09.000",
        "cue_starts": [1000, 4000, 7000],
        "cue_offsets": offsets,
    }


class TestExportCues:
    """the three formats people actually ask for"""

    def test_vtt_has_a_header_and_one_block_per_cue(self):
        """a .vtt without the header is not a .vtt"""
        output = export_cues([_fragment()], fmt="vtt")
        assert output.startswith("WEBVTT")
        assert output.count("-->") == 3
        assert "00:00:01.000 --> 00:00:04.000" in output

    def test_srt_is_numbered_and_uses_commas(self):
        """SRT parsers require a comma before the milliseconds, not a dot"""
        output = export_cues([_fragment()], fmt="srt")
        assert output.startswith("1\n")
        assert "00:00:01,000 --> 00:00:04,000" in output
        assert "2\n" in output

    def test_txt_keeps_a_stamp_on_every_line(self):
        """plain text still has to be citable"""
        output = export_cues([_fragment()], fmt="txt")
        assert "[00:00:01.000] first thing said" in output
        assert "[00:00:07.000] third thing said" in output

    def test_last_cue_gets_an_end_time(self):
        """with no next cue, the end is derived rather than left empty"""
        output = export_cues([_fragment()], fmt="vtt")
        assert "00:00:07.000 --> 00:00:10.000" in output

    def test_fragment_without_a_cue_map_is_still_exported(self):
        """losing the text because the map is missing would be worse than a coarse block"""
        fragment = {
            "subtitle_index": 0,
            "subtitle_line": "only line",
            "subtitle_start": "00:00:02.000",
            "subtitle_end": "00:00:06.000",
        }
        output = export_cues([fragment], fmt="vtt")
        assert "00:00:02.000 --> 00:00:06.000" in output
        assert "only line" in output

    def test_fragments_are_ordered_by_index(self):
        """caption index is the only reliable order; start is stored as text"""
        later = dict(
            _fragment(),
            subtitle_index=5,
            subtitle_line="later",
            cue_starts=[],
            cue_offsets=[],
        )
        earlier = dict(
            _fragment(),
            subtitle_index=1,
            subtitle_line="earlier",
            cue_starts=[],
            cue_offsets=[],
        )
        output = export_cues([later, earlier], fmt="txt")
        assert output.index("earlier") < output.index("later")

    def test_empty_input_is_empty_output_not_a_crash(self):
        """a video with no stored captions exports nothing at all"""
        assert export_cues([], fmt="vtt") == "WEBVTT\n\n"
        assert export_cues(None, fmt="txt") == ""
