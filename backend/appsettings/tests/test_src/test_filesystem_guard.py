"""The guard between one "Rescan filesystem" click and a wiped index.

A missing bind mount reads as an EMPTY media directory, which turns
`indexed - downloaded` into the entire library. These cases pin the refusal.
"""

import pytest

from appsettings.src.filesystem import check_delete_set


def test_a_healthy_scan_passes():
    assert check_delete_set(237_910, 237_910) == 0
    assert check_delete_set(237_909, 237_910) == 0


def test_an_empty_media_dir_is_refused_even_with_the_limit_raised():
    """The empty-directory case is unconditional: it is never a legitimate deletion."""
    with pytest.raises(ValueError, match="looks empty"):
        check_delete_set(0, 237_910)
    with pytest.raises(ValueError, match="looks empty"):
        check_delete_set(0, 237_910, max_pct=100)


def test_a_mass_delete_is_refused():
    with pytest.raises(ValueError, match="safety limit"):
        check_delete_set(1_000, 237_910)


def test_an_empty_index_has_nothing_to_protect():
    assert check_delete_set(0, 0) == 0


def test_the_threshold_is_inclusive():
    assert check_delete_set(800, 1_000) == 20
    with pytest.raises(ValueError, match="safety limit"):
        check_delete_set(799, 1_000)


def test_the_limit_can_be_raised_deliberately():
    """A genuine mass removal stays possible, but only by asking for it."""
    assert check_delete_set(1, 100, max_pct=100) == 99


def test_the_message_names_the_way_out():
    with pytest.raises(ValueError) as err:
        check_delete_set(1_000, 237_910)
    assert "PHY6_SCAN_MAX_DELETE_PCT" in str(err.value)
    assert "Nothing was deleted" in str(err.value)
