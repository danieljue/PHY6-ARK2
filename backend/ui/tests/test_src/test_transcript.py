"""Reading a caption file: the parse, the search, and the timestamps a URL carries.

Pure functions, so these are the cheap tests that make the expensive ones trustworthy: if a
cue's start second is wrong, every citation Tom pastes points at the wrong moment while
looking correct.
"""

import pytest
from ui.src import transcript

VTT = """WEBVTT
Kind: captions
Language: en

NOTE this is a note block and must not become a cue

1
00:00:00.500 --> 00:00:03.000 align:start position:0%
hello and welcome to the build

2
00:00:03.000 --> 00:00:05.500
hello and welcome to the build

00:00:05.500 --> 00:00:09.250
today we are degreeing the cam <00:00:06.000><c>four</c> degrees off

00:01:04.000 --> 00:01:08.000
<v Tom>the firing order is wrong if the cam is degreed
four degrees off
"""


def test_cues_come_out_in_order_with_real_seconds():
    cues = transcript.parse(VTT)

    assert [cue.start for cue in cues] == [0.5, 5.5, 64.0]
    assert cues[0].text == "hello and welcome to the build"
    assert cues[-1].start == 64.0


def test_a_repeated_line_becomes_one_cue_spanning_both():
    """Auto-captions re-emit the same line while the speaker is still talking."""
    cues = transcript.parse(VTT)
    first = cues[0]

    assert first.start == 0.5
    assert first.end == 5.5  # extended, not duplicated
    assert sum(1 for cue in cues if cue.text.startswith("hello and welcome")) == 1


def test_caption_markup_and_inline_timestamps_are_not_words():
    cues = transcript.parse(VTT)
    degreed = next(cue for cue in cues if "degreeing" in cue.text)

    assert degreed.text == "today we are degreeing the cam four degrees off"
    assert "<" not in degreed.text and ">" not in degreed.text


def test_a_voice_tag_is_dropped_and_multiline_cues_join():
    cues = transcript.parse(VTT)

    assert (
        cues[-1].text
        == "the firing order is wrong if the cam is degreed four degrees off"
    )


def test_note_and_header_blocks_are_skipped():
    cues = transcript.parse(VTT)

    assert not any("note block" in cue.text for cue in cues)
    assert not any(cue.text.startswith("WEBVTT") for cue in cues)
    assert len(cues) == 3


def test_crlf_and_a_bom_parse_the_same_as_lf():
    body = "\ufeff" + VTT.replace("\n", "\r\n")

    assert transcript.parse(body) == transcript.parse(VTT)


def test_a_broken_timestamp_drops_the_cue_instead_of_becoming_zero():
    broken = (
        "WEBVTT\n\n00:00:0X.000 --> 00:00:03.000\nwords\n\n"
        "00:00:05.000 --> 00:00:06.000\nmore\n"
    )

    cues = transcript.parse(broken)

    assert [cue.text for cue in cues] == ["more"]


def test_a_cue_with_no_words_is_not_a_cue():
    silent = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n\n00:00:03.000 --> 00:00:04.000\nsaid\n"

    assert [cue.text for cue in transcript.parse(silent)] == ["said"]


def test_an_empty_document_is_an_empty_list_not_an_error():
    assert transcript.parse("") == []
    assert transcript.parse("WEBVTT\n") == []


def test_search_requires_every_word():
    cues = transcript.parse(VTT)

    assert [c.text for c in transcript.search(cues, "firing order")] == [cues[-1].text]
    assert transcript.search(cues, "firing carburettor") == []
    assert transcript.search(cues, "  ") == cues  # no terms asks for nothing


def test_search_is_case_insensitive():
    cues = transcript.parse(VTT)

    assert transcript.search(cues, "CAM degreed") == [cues[-1]]


def test_highlight_marks_each_term_once_per_occurrence():
    marked = transcript.highlight("the cam is degreed four degrees off", "CAM four")

    assert marked.count("<mark>") == 2
    assert "<mark>cam</mark>" in marked and "<mark>four</mark>" in marked


def test_highlight_escapes_the_text_it_did_not_put_there():
    marked = transcript.highlight("a <b>bold</b> claim", "bold")

    assert "&lt;b&gt;" in marked
    assert "<b>" not in marked.replace("<mark>", "").replace("</mark>", "")


def test_highlight_of_no_query_is_escaped_plain_text():
    assert transcript.highlight("a & b", "") == "a &amp; b"


@pytest.mark.parametrize(
    "seconds,expected",
    [(0, "0:00"), (61, "1:01"), (3723, "1:02:03"), (7.9, "0:07")],
)
def test_a_timestamp_a_person_reads(seconds, expected):
    assert transcript.timestamp(seconds) == expected


def test_summary_counts_words_and_spoken_time():
    summary = transcript.summarise(transcript.parse(VTT))

    assert summary["cues"] == 3
    assert summary["spoken"] == int(68.0 - 0.5)
    assert summary["words"] == sum(len(c.text.split()) for c in transcript.parse(VTT))


def test_summary_of_nothing_is_zero_not_a_crash():
    assert transcript.summarise([]) == {
        "cues": 0,
        "spoken": 0,
        "first": None,
        "last": None,
        "words": 0,
    }
