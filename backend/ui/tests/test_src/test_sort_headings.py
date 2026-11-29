"""Sortable column headings (docs/UI-FIXES.md #3), widget and pages.

The widget (`templatetags/ui.py: sort_th` over `ui.src.sorting`) is one piece of code for
every table, so it is tested at both layers: the `<th>` it renders for a column that is
sorted (arrow, toggled link, `aria-sort`), and the `<th>` it renders for a column that is
not (a link, no arrow, no `aria-sort`). A plain label for a column with no server-side
order is its own fact -- a link that does nothing is worse than a label -- and the page
tests pin that some columns stay labels on purpose.

The refusals are the second half: every page that grew a `sort`/`dir` parameter refuses an
unknown value BY NAME with a 400, the same convention `find.parse_params` set.
"""

import pytest
from django.urls import reverse
from ui.src import sorting

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


# --- the widget (pure) ----------------------------------------------------------------


def test_a_sorted_column_shows_its_arrow_and_aria_sort():
    column = sorting.toggled("added", "Added", cls="col-added")

    th = sorting.th_html("added", column, {"key": "added", "dir": "desc"}, "q=cam")

    # ARIA 1.2's vocabulary, not the address's: "desc" is not a value it accepts, and a
    # browser silently drops it -- so an invalid attribute would pass a visual check and
    # vanish for the screen reader it is written for.
    assert 'aria-sort="descending"' in th
    assert 'aria-sort="desc"' not in th
    assert "▼" in th
    assert 'href="?q=cam&amp;dir=asc&amp;sort=added"' in th  # toggled direction


def test_an_unsorted_column_is_a_link_without_an_arrow_or_aria_sort():
    column = sorting.toggled("added", "Added", cls="col-added")

    th = sorting.th_html("added", column, None, "q=cam")

    assert "aria-sort" not in th
    assert "▲" not in th and "▼" not in th
    assert 'href="?q=cam&amp;dir=desc&amp;sort=added"' in th  # its default direction


def test_aria_sort_appears_only_on_the_sorted_column():
    """The rendered pair for one table, one column sorted: exactly one `aria-sort`."""
    heads = [
        sorting.th_html(
            key,
            sorting.VIDEO_COLUMNS[key],
            {"key": "added", "dir": "desc"},
            "",
        )
        for key in sorting.VIDEO_COLUMNS
    ]

    assert sum('aria-sort="' in th for th in heads) == 1
    assert sum("▼" in th for th in heads) == 1


def test_a_column_with_one_direction_only_keeps_the_arrow_and_drops_the_link():
    """find sorts `duration` longest first and nothing else: a link that toggles would
    carry a value the page refuses, so the sorted state is a label with the arrow."""
    column = sorting.FIND_COLUMNS["duration"]
    sorted_desc = sorting.th_html(
        "duration", column, {"key": "duration", "dir": "desc"}, ""
    )

    assert 'aria-sort="descending"' in sorted_desc
    assert "▼" in sorted_desc
    assert "<a " not in sorted_desc

    # Still a link while it is not the one in use: that direction does exist.
    unsorted = sorting.th_html("duration", column, None, "")
    assert 'href="?sort=duration"' in unsorted


def test_the_legacy_vocabulary_maps_onto_columns():
    """find's sort values already name a direction; `legacy_current` is the bridge."""
    assert sorting.legacy_current("newest", sorting.FIND_COLUMNS) == {
        "key": "added",
        "dir": "desc",
    }
    assert sorting.legacy_current("oldest", sorting.FIND_COLUMNS) == {
        "key": "added",
        "dir": "asc",
    }
    # A sort with no column (relevance, views on the find table) marks nothing.
    assert sorting.legacy_current("relevance", sorting.FIND_COLUMNS) is None


def test_an_unknown_view_is_refused_by_name():
    with pytest.raises(ValueError) as refusal:
        sorting.parse_view({"view": "mosaic"})

    assert "mosaic" in str(refusal.value)
    assert sorting.parse_view({}) == "table"
    assert sorting.parse_view({"view": "grid"}) == "grid"


# --- what the pages render ------------------------------------------------------------


def test_the_find_page_marks_its_sorted_column(client, staff, monkeypatch):
    from ui.src import find

    monkeypatch.setattr(
        find,
        "search",
        lambda params: {
            "rows": [],
            "total": 1,
            "relation": "eq",
            "page": 1,
            "size": find.PAGE_SIZE,
            "pages": 1,
            "last_page": find.MAX_PAGE,
            "next_possible": False,
            "channel_match": None,
        },
    )
    client.force_login(staff)

    body = client.get(reverse("ui:find") + "?q=cam&sort=newest").content.decode()

    assert 'aria-sort="descending"' in body
    assert "▼" in body
    assert body.count("aria-sort") == 1  # only the sorted column says it
    # The toggle carries the other direction in the URL, find's own vocabulary.
    assert "sort=oldest" in body
    # A default search (relevance) marks no column at all.
    plain = client.get(reverse("ui:find") + "?q=cam").content.decode()
    assert "aria-sort" not in plain


def test_an_unknown_sort_is_refused_by_name_on_every_page_that_has_one(client, staff):
    client.force_login(staff)

    checks = [
        (reverse("ui:find") + "?q=cam&sort=whatever", "whatever"),
        (reverse("ui:library") + "?sort=whatever", "whatever"),
        (reverse("ui:channels") + "?sort=whatever", "whatever"),
        (reverse("ui:continue") + "?sort=whatever", "whatever"),
    ]
    for address, named in checks:
        response = client.get(address)
        assert response.status_code == 400, address
        assert named in response.content.decode().replace("&#x27;", "'"), address


def test_an_unknown_direction_is_refused_by_name(client, staff):
    client.force_login(staff)

    checks = [
        reverse("ui:library") + "?sort=size&dir=sideways",
        reverse("ui:channels") + "?sort=name&dir=sideways",
        reverse("ui:continue") + "?sort=added&dir=sideways",
        reverse("ui:channel", kwargs={"channel_id": "UC123"}) + "?dir=sideways",
    ]
    for address in checks:
        response = client.get(address)
        assert response.status_code == 400, address
        assert "sideways" in response.content.decode().replace("&#x27;", "'"), address


def test_columns_without_a_server_side_order_stay_labels(client, staff, monkeypatch):
    """Title, Channel and Words on find have no order the module offers; the headings
    must say so by being text, not links that answer with a 400."""
    from ui.src import find

    monkeypatch.setattr(
        find,
        "search",
        lambda params: {
            "rows": [],
            "total": 1,
            "relation": "eq",
            "page": 1,
            "size": find.PAGE_SIZE,
            "pages": 1,
            "last_page": find.MAX_PAGE,
            "next_possible": False,
            "channel_match": None,
        },
    )
    client.force_login(staff)

    thead = client.get(reverse("ui:find") + "?q=cam").content.decode()
    start = thead.find("<thead>")
    end = thead.find("</thead>")
    head = thead[start:end]

    assert ">Title</th>" in head  # a label, not a link
    assert ">Channel</th>" in head
    assert ">Words</th>" in head
    assert "sort=duration" in head  # Length is a link, find's own vocabulary


def test_a_column_marks_itself_when_its_sort_value_is_not_its_dict_key():
    """`videos` is the column id; `size` is the value the address carries.

    The widget compared those two directly, so the library's Videos heading sorted the list
    and then showed no arrow and no `aria-sort` -- the order changed and the page said it
    had not. Caught by opening the deployed Channels screen, not by the gate: every unit test
    happened to use a column whose id and sort value were the same string.
    """
    th = sorting.th_html(
        "videos", sorting.LIBRARY_COLUMNS["videos"], {"key": "size", "dir": "desc"}, ""
    )

    assert 'aria-sort="descending"' in th
    assert "▼" in th
