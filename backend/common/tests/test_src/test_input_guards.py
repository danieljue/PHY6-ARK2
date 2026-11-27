"""A request that cannot work is refused, not answered with a 500.

Every case here was reachable from the outside: the search box, a page number in a
query string, a settings form, and one that only fires during a reindex.
"""

import json

import pytest
from appsettings.serializers import AppConfigDownloadsSerializer
from appsettings.src.index_setup import PROTECTED_FIELDS
from common.src.deepsearch import comments_query
from common.src.helper import get_mapping
from common.src.searching import SearchParser
from video.serializers import VideoListQuerySerializer


class TestSearchParserSurvivesHostileInput:
    def test_an_empty_query_does_not_raise_index_error(self):
        """The parser read query_words[0] before checking there were any words."""
        path, query, query_type = SearchParser("").run()

        assert query_type == "simple"
        assert path  # still a usable path, not a crash

    def test_a_value_containing_a_colon_is_data_not_a_syntax_error(self):
        """split(":") on "term:a:b" raised ValueError before the keyword was even
        looked up. maxsplit=1 makes the rest of the word data."""
        path, query, query_type = SearchParser("term:a:b").run()

        assert isinstance(query_type, str)
        assert query_type


class TestPageNumberMustBeOneOrMore:
    def test_a_negative_page_is_refused_by_the_serializer(self):
        serializer = VideoListQuerySerializer(data={"page": -1})

        assert not serializer.is_valid()
        assert "page" in serializer.errors

    def test_page_zero_is_refused(self):
        """0 is not "the first page" here: the list code treats it as unset, so
        accepting it silently renders page one under a URL that says otherwise."""
        serializer = VideoListQuerySerializer(data={"page": 0})

        assert not serializer.is_valid()


class TestAutoDeleteCannotPointAtTheFuture:
    def test_a_negative_age_is_refused(self):
        """`now - days` with a negative age is a future cutoff: every watched video is
        older than it, and the sweep deletes the catalogue."""
        serializer = AppConfigDownloadsSerializer(data={"autodelete_days": -1})

        assert not serializer.is_valid()
        assert "autodelete_days" in serializer.errors

    def test_zero_is_allowed_and_means_off(self):
        field = AppConfigDownloadsSerializer().fields["autodelete_days"]

        assert field.run_validation(0) == 0
        with pytest.raises(Exception):
            field.run_validation(-1)


class TestCommentSearchByAuthorOnly:
    def test_the_author_name_is_not_also_searched_for_in_the_body(self):
        """Passing `text or author` meant an author-only search looked for the author's
        name inside the comment text, so it always answered zero hits."""
        body = comments_query("", author="someone")

        rendered = json.dumps(body)
        assert "comment_text" not in rendered
        assert "comment_author" in rendered

    def test_text_and_author_together_still_filter_on_both(self):
        rendered = json.dumps(comments_query("torque", author="someone"))

        assert "comment_text" in rendered
        assert "comment_author" in rendered


class TestCueMapSurvivesAReindex:
    """The template is the mapping a fresh index gets. The fork fills these fields on a
    live index, so a reindex triggered by anything else must not treat them as retired.
    """

    EXPECTED = {
        "subtitle": {"cue_starts", "cue_offsets", "cue_mapped_at", "cue_probe"},
        "video": {"captions_cue_mapped", "captions_reindexed"},
    }

    @pytest.mark.parametrize("index_name,fields", sorted(EXPECTED.items()))
    def test_the_template_declares_the_fields_the_fork_writes(self, index_name, fields):
        config = {entry["index_name"]: entry for entry in get_mapping()}
        declared = set(config[index_name]["expected_map"])

        assert (
            fields <= declared
        ), f"{index_name} template is missing {fields - declared}"

    @staticmethod
    def _stub_index(namespace: str):
        from appsettings.src.index_setup import ElasticIndex

        class _StubIndex(ElasticIndex):
            def __init__(self):
                pass

            @property
            def index_namespace(self):
                return namespace

        return _StubIndex()

    def test_a_mapping_diff_that_would_remove_a_cue_field_keeps_it(self):
        from deepdiff import DeepDiff

        # live mapping has the field, expected mapping does not -- the shape that
        # produced a removal instruction for 10.4M caption documents
        diff = DeepDiff({"cue_starts": {"type": "long"}}, {}, view="tree")
        index = self._stub_index("subtitle")

        removed = index._get_fields_to_delete(diff=diff)

        assert removed == set()

    def test_a_genuinely_retired_field_is_still_removed(self):
        from deepdiff import DeepDiff

        diff = DeepDiff({"some_retired_field": {"type": "keyword"}}, {}, view="tree")
        index = self._stub_index("subtitle")

        removed = index._get_fields_to_delete(diff=diff)

        assert removed == {"some_retired_field"}

    def test_a_path_string_diff_is_also_handled(self):
        """A diff built without view="tree" yields strings; that must not raise."""
        from deepdiff import DeepDiff

        diff = DeepDiff(
            {"cue_starts": {"type": "long"}, "analysis": {"normalizer": {}}}, {}
        )
        index = self._stub_index("subtitle")

        removed = index._get_fields_to_delete(diff=diff)

        assert (
            removed == set()
        ), f"analysis is not a field; cue_starts is protected: {removed}"

    def test_the_protected_set_covers_every_field_the_commands_write(self):
        """A new cue-related field must be added here as well as to the template."""
        assert {
            "cue_starts",
            "cue_offsets",
            "cue_mapped_at",
            "captions_cue_mapped",
            "captions_reindexed",
        } <= PROTECTED_FIELDS
