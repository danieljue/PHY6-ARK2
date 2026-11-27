"""A rule id is a URL path segment, and Elasticsearch resolves dot segments.

Every id that reaches ``ElasticWrap`` is concatenated into a path, so an id carrying
``/`` and ``..`` addresses something other than the document it names -- on the delete
route that is a whole index, which is the difference between "remove a rule" and "remove
the archive".
"""

import pytest

from download.src.priority import _rule_id

BAD_IDS = [
    "x/../../ta_video",
    "..",
    "../rule",
    "rule?refresh=true",
    "rule%2f..%2f..",
    "rule id",
    "rule\n",
    "",
]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_an_id_that_can_steer_a_path_is_refused(bad):
    with pytest.raises(ValueError, match="rule id"):
        _rule_id(bad)


@pytest.mark.parametrize("good", ["a", "0123456789abcdef0123456789abcdef", "TA_rule-1"])
def test_a_generated_id_is_accepted(good):
    assert _rule_id(good) == good


def test_a_non_string_id_is_refused():
    with pytest.raises(ValueError):
        _rule_id(None)
