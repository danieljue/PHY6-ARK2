"""The template filters, including the two units an epoch can arrive in.

`epochdate` takes seconds from a document and milliseconds from an Elasticsearch `max`, and
being wrong about which was a 500 on a live page that had passed its own tests.
"""

import pytest
from ui.templatetags.ui import duration, epochdate, shortcount, spoken


@pytest.mark.parametrize(
    "value,expected",
    [
        (1715376165, "2024-05-10"),  # epoch seconds, as a document field stores it
        (
            1715376165000,
            "2024-05-10",
        ),  # epoch milliseconds, as a date aggregation answers
        ("1715376165", "2024-05-10"),  # strings from a JSON body
        (0, ""),
        (-5, ""),
        (None, ""),
        ("", ""),
        ("not a date", ""),
        (10**30, ""),  # beyond datetime's range: blank, never an exception on a page
    ],
)
def test_epochdate_accepts_either_unit_and_refuses_nonsense(value, expected):
    assert epochdate(value) == expected


def test_duration_reads_as_length_not_as_a_clock():
    assert duration(3321) == "55m 21s"
    assert duration(45) == "45s"
    assert duration(0) == "—"
    assert duration(None) == "—"


def test_shortcount_is_a_magnitude():
    assert shortcount(238279) == "238.3k"
    assert shortcount(999) == "999"
    assert shortcount(2_400_000) == "2.4M"


def test_spoken_is_a_position_in_words():
    assert spoken(1234.5) == "20m 34s"
