"""Deep search: timestamps, query building, fragment collapsing, comment selection.

All of this is pure -- no cluster, no Django. That matters because these are the parts
that decide whether a citation points at the right second.
"""

import unittest

from common.src import cuemap, deepsearch


class Timestamps(unittest.TestCase):
    def test_caption_format_parses_to_seconds(self) -> None:
        """The index stores '00:00:00.199' as TEXT -- this is the conversion."""
        self.assertEqual(deepsearch.parse_timestamp("00:00:00.199"), 0.199)
        self.assertEqual(deepsearch.parse_timestamp("00:01:23.400"), 83.4)
        self.assertEqual(deepsearch.parse_timestamp("01:02:03"), 3723)

    def test_short_forms_parse(self) -> None:
        self.assertEqual(deepsearch.parse_timestamp("01:23.5"), 83.5)
        self.assertEqual(deepsearch.parse_timestamp("0:00:01"), 1.0)

    def test_garbage_is_zero_not_an_exception(self) -> None:
        for bad in (None, "", "not a time", "--:--"):
            self.assertEqual(deepsearch.parse_timestamp(bad), 0.0, bad)

    def test_numbers_pass_through(self) -> None:
        self.assertEqual(deepsearch.parse_timestamp(12), 12.0)
        self.assertEqual(deepsearch.parse_timestamp(1.5), 1.5)

    def test_hms_is_human_not_zero_padded_hours(self) -> None:
        self.assertEqual(deepsearch.format_hms(0), "0:00:00")
        self.assertEqual(deepsearch.format_hms(83.4), "0:01:23")
        self.assertEqual(deepsearch.format_hms(3723), "1:02:03")


class Links(unittest.TestCase):
    def test_deep_link_carries_the_second(self) -> None:
        self.assertEqual(deepsearch.player_link("abc123", 83.4), "/video/abc123/?t=83")

    def test_link_without_a_time_is_the_video(self) -> None:
        self.assertEqual(deepsearch.player_link("abc123"), "/video/abc123/")

    def test_no_id_no_link(self) -> None:
        self.assertEqual(deepsearch.player_link("", 10), "")


class SaidQueries(unittest.TestCase):
    def _must(self, body):
        return body["query"]["bool"]["must"][0]

    def test_the_ladder_changes_the_clause(self) -> None:
        phrase = self._must(deepsearch.said_query("valve lash", "phrase"))
        self.assertIn("match_phrase", phrase)

        words = self._must(deepsearch.said_query("valve lash", "all-words"))
        self.assertEqual(words["match"]["subtitle_line"]["operator"], "and")

        anyw = self._must(deepsearch.said_query("valve lash", "any-words"))
        self.assertIn("minimum_should_match", anyw["match"]["subtitle_line"])

    def test_filters_only_appear_when_asked(self) -> None:
        plain = deepsearch.said_query("x", "phrase")
        self.assertEqual(plain["query"]["bool"]["filter"], [])

        filtered = deepsearch.said_query(
            "x", "phrase", lang="en", video_id="abc", channel_id="UC1"
        )
        terms = [list(f["term"].keys())[0] for f in filtered["query"]["bool"]["filter"]]
        self.assertEqual(
            sorted(terms), ["subtitle_channel_id", "subtitle_lang", "youtube_id"]
        )

    def test_size_and_offset_are_honoured(self) -> None:
        body = deepsearch.said_query("x", "phrase", size=7, offset=14)
        self.assertEqual((body["size"], body["from"]), (7, 14))

    def test_score_sorts_first_because_start_is_text(self) -> None:
        body = deepsearch.said_query("x", "phrase")
        self.assertEqual(body["sort"][0], {"_score": "desc"})
        self.assertEqual(body["sort"][1], {"subtitle_index": "asc"})


class Shaping(unittest.TestCase):
    def test_a_fragment_becomes_a_citable_hit(self) -> None:
        hit = deepsearch.shape_said_hit(
            {
                "youtube_id": "u_77X-MlCnk",
                "title": "Backups",
                "subtitle_channel": "SpaceRex",
                "subtitle_line": "  you need three copies  ",
                "subtitle_start": "00:00:21.300",
                "subtitle_end": "00:00:25.000",
            },
            2.5,
        )
        self.assertEqual(hit["start_seconds"], 21.3)
        self.assertEqual(hit["link"], "/video/u_77X-MlCnk/?t=21")
        self.assertEqual(hit["text"], "you need three copies")
        self.assertEqual(hit["score"], 2.5)

    def test_collapse_keeps_one_hit_per_window_per_video(self) -> None:
        hits = [
            {"youtube_id": "a", "start_seconds": 10.0},
            {"youtube_id": "a", "start_seconds": 25.0},  # same window -> dropped
            {"youtube_id": "a", "start_seconds": 200.0},  # far enough -> kept
            {"youtube_id": "b", "start_seconds": 12.0},  # different video -> kept
        ]
        kept = deepsearch.collapse_fragments(hits, window=60.0)
        self.assertEqual(
            [(h["youtube_id"], h["start_seconds"]) for h in kept],
            [("a", 10.0), ("a", 200.0), ("b", 12.0)],
        )


class CommentSelection(unittest.TestCase):
    THREAD = [
        {
            "comment_author": "Andy",
            "comment_text": "the carburetor jet was clogged",
            "comment_likecount": 5,
            "comment_author_is_uploader": False,
        },
        {
            "comment_author": "the_creator",
            "comment_text": "reply: carburetor and ignition both matter",
            "comment_likecount": 40,
            "comment_author_is_uploader": True,
        },
        {
            "comment_author": "Bob",
            "comment_text": "unrelated question about the lathe",
            "comment_likecount": 1,
            "comment_author_is_uploader": False,
        },
    ]

    def test_all_terms_must_appear(self) -> None:
        hits = deepsearch.select_comments(self.THREAD, text="carburetor jet")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["author"], "Andy")

    def test_ranked_by_likes(self) -> None:
        hits = deepsearch.select_comments(self.THREAD, text="carburetor")
        self.assertEqual([h["author"] for h in hits], ["the_creator", "Andy"])

    def test_author_filter_is_a_substring(self) -> None:
        hits = deepsearch.select_comments(self.THREAD, author="andr")
        self.assertEqual(len(hits), 0)  # 'Andy' contains 'and', not 'andr'
        self.assertEqual(len(deepsearch.select_comments(self.THREAD, author="and")), 1)

    def test_uploader_only(self) -> None:
        hits = deepsearch.select_comments(self.THREAD, uploader_only=True)
        self.assertEqual([h["author"] for h in hits], ["the_creator"])

    def test_min_likes_and_limit(self) -> None:
        self.assertEqual(len(deepsearch.select_comments(self.THREAD, min_likes=10)), 1)
        self.assertEqual(len(deepsearch.select_comments(self.THREAD, limit=2)), 2)

    def test_the_real_reason_for_python_selection(self) -> None:
        """comment_comments is an OBJECT, not nested: ES could match the author in one
        comment and the text in another. Selecting here cannot."""
        hit = deepsearch.select_comments(self.THREAD, text="lathe", author="Andy")
        self.assertEqual(hit, [], "Andy's comment has no 'lathe' in it")

    def test_comment_query_filters(self) -> None:
        body = deepsearch.comments_query("x", author="Andy", uploader_only=True)
        must = body["query"]["bool"]["must"]
        self.assertEqual(len(must), 2)
        filters = body["query"]["bool"]["filter"]
        self.assertEqual(
            list(filters[0]["term"].keys())[0],
            "comment_comments.comment_author_is_uploader",
        )


class Transcripts(unittest.TestCase):
    FRAGMENTS = [
        {
            "subtitle_index": "2",
            "subtitle_start": "00:00:30.000",
            "subtitle_line": "second",
        },
        {
            "subtitle_index": "1",
            "subtitle_start": "00:00:10.000",
            "subtitle_line": "first",
        },
        {
            "subtitle_index": "3",
            "subtitle_start": "00:02:00.000",
            "subtitle_line": "third",
        },
    ]

    def test_order_comes_from_subtitle_index_not_start(self) -> None:
        out = deepsearch.assemble_transcript(self.FRAGMENTS)
        self.assertEqual(out["text"].splitlines(), ["first", "second", "third"])

    def test_segments_carry_the_second(self) -> None:
        out = deepsearch.assemble_transcript(self.FRAGMENTS)
        self.assertEqual(
            [seg["seconds"] for seg in out["segments"]], [10.0, 30.0, 120.0]
        )
        self.assertEqual(out["segments"][2]["at"], "0:02:00")

    def test_window_on_seconds(self) -> None:
        out = deepsearch.assemble_transcript(self.FRAGMENTS, start=20, end=60)
        self.assertEqual(out["text"].splitlines(), ["second"])

    def test_max_chars_truncates_and_says_so(self) -> None:
        out = deepsearch.assemble_transcript(self.FRAGMENTS, max_chars=6)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["text"], "first")

    def test_empty_input_is_empty_not_an_error(self) -> None:
        out = deepsearch.assemble_transcript([])
        self.assertEqual(
            (out["text"], out["segments"], out["truncated"]), ("", [], False)
        )

    def test_query_sorts_by_index(self) -> None:
        body = deepsearch.transcript_query("abc")
        self.assertEqual(body["sort"], [{"subtitle_index": "asc"}])
        self.assertEqual(
            body["query"]["bool"]["filter"], [{"term": {"youtube_id": "abc"}}]
        )


class CuePrecision(unittest.TestCase):
    """A citation should land on the sentence, and say so only when it did."""

    #: Built by the real chunker from three cues, so the offsets cannot drift from the
    #: text they describe -- a hand-written fixture with invented offsets let a slice
    #: land mid-word and nothing caught it.
    _CUES = [
        {"start_ms": 5759, "end_ms": 9040, "text": "hi guys thanks for tuning in"},
        {"start_ms": 9040, "end_ms": 12080, "text": "i'm ian at the rock"},
        {"start_ms": 12080, "end_ms": 14799, "text": "island auction company"},
    ]
    _CHUNK = cuemap.build_chunks(_CUES)[0]
    SOURCE = {
        "youtube_id": "abc",
        "title": "T",
        "subtitle_start": _CHUNK["subtitle_start"],
        "subtitle_end": _CHUNK["subtitle_end"],
        "subtitle_line": _CHUNK["subtitle_line"],
        "cue_starts": _CHUNK["cue_starts"],
        "cue_offsets": _CHUNK["cue_offsets"],
    }

    def test_chunk_start_without_a_query(self) -> None:
        hit = deepsearch.shape_said_hit(self.SOURCE, 1.0)
        self.assertEqual(hit["precision"], "chunk")
        self.assertAlmostEqual(hit["start_seconds"], 5.76, places=2)

    def test_cue_start_when_the_phrase_is_locatable(self) -> None:
        hit = deepsearch.shape_said_hit(self.SOURCE, 1.0, query="at the rock")
        self.assertEqual(hit["precision"], "cue")
        self.assertAlmostEqual(hit["start_seconds"], 9.04, places=2)

    def test_unlocatable_phrase_falls_back_to_the_chunk(self) -> None:
        hit = deepsearch.shape_said_hit(
            self.SOURCE, 1.0, query="not in this transcript"
        )
        self.assertEqual(hit["precision"], "chunk")

    def test_documents_without_a_map_still_work(self) -> None:
        plain = {k: v for k, v in self.SOURCE.items() if not k.startswith("cue_")}
        hit = deepsearch.shape_said_hit(plain, 1.0, query="at the rock")
        self.assertEqual(hit["precision"], "chunk")

    def test_excerpt_is_the_cue_not_the_chunk(self) -> None:
        """The point of the cue map for an agent: quote the sentence, not 900 chars."""
        hit = deepsearch.shape_said_hit(self.SOURCE, 1.0, query="at the rock")
        self.assertEqual(hit["excerpt"], "i'm ian at the rock")

    def test_excerpt_is_absent_without_a_cue_map(self) -> None:
        plain = {k: v for k, v in self.SOURCE.items() if not k.startswith("cue_")}
        hit = deepsearch.shape_said_hit(plain, 1.0, query="at the rock")
        self.assertIsNone(hit["excerpt"])

    def test_the_link_follows_the_refined_start(self) -> None:
        hit = deepsearch.shape_said_hit(self.SOURCE, 1.0, query="at the rock")
        self.assertIn("t=9", hit["link"])


if __name__ == "__main__":
    unittest.main()
