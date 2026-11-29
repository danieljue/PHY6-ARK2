"""The channel index page, with the search module stubbed like test_video.py does.

The catalog/ES layer is monkeypatched rather than faked at the Elasticsearch layer:
these tests are about what the page says and which module it asked, and a test that
stands up a fake cluster to check a sentence is a test nobody will keep honest. The
one thing the stub must keep honest is the three sorts: the page's promise is that
`?sort=subs` changes the order the rows print in, so the stub sorts by the same keys
the real module sorts by.
"""

import pytest
from django.urls import reverse
from ui.src import catalog, channels

pytestmark = pytest.mark.django_db


CHANNELS = [
    {
        "channel_id": "UC001",
        "name": "Alpha Engineering",
        "subs": 90_000,
        "videos": 4,
        "last_refresh": 1715376165,
    },
    {
        "channel_id": "UC002",
        "name": "Sloppy Mechanics",
        "subs": 240_000,
        "videos": 2,
        "last_refresh": 1715376000,
    },
    {
        "channel_id": "UC003",
        "name": "Beta Motors",
        "subs": 1_500,
        "videos": 2,
        "last_refresh": None,
    },
    {
        "channel_id": "UC004",
        "name": "Dead Channel",
        "subs": None,
        "videos": 1,
        "last_refresh": 1710000000,
    },
]

TOTAL = 120  # 3 pages at PAGE_SIZE, so the pager has something to say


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


@pytest.fixture
def plain(django_user_model):
    return django_user_model.objects.create_user(name="guest", password="x")


@pytest.fixture
def index(monkeypatch):
    """A channel index that answers, and remembers what it was asked."""
    calls = []

    def fake_search(params):
        calls.append(dict(params))
        sort = params["sort"]
        rows = sorted(
            CHANNELS,
            key=lambda row: (
                (-(row["subs"] or 0) if sort == "subs" else 0),
                (-row["videos"] if sort == "videos" else 0),
                row["name"],
            ),
        )
        shaped = [dict(r) for r in rows]
        shaped = [
            dict(r, subs_text=catalog.thousands(r["subs"]), active=True) for r in shaped
        ]
        page = params["page"]
        return {
            "rows": shaped,
            "total": TOTAL,
            "page": page,
            "pages": 3,
            "last_page": 3,
            "next_possible": page < 3,
        }

    monkeypatch.setattr(channels, "search", fake_search)
    return calls


def get(url, client, staff):
    client.force_login(staff)
    return client.get(url).content.decode()


def test_the_rows_are_there_and_linked(client, staff, index):
    body = get(reverse("ui:channels"), client, staff)

    assert "Alpha Engineering" in body
    assert "Sloppy Mechanics" in body
    assert 'href="/v2/channel/UC001/"' in body
    assert 'href="/v2/channel/UC002/"' in body
    assert "120 channels" in body
    # A subscriber count the index never recorded is a word, not a zero.
    assert "unknown" in body
    assert "2024-05-10" in body  # epochdate: last_refresh is an epoch int


def test_the_default_sort_is_name(client, staff, index):
    body = get(reverse("ui:channels"), client, staff)

    assert index[-1]["sort"] == "name"
    assert "sorted by name (A-Z)" in body
    assert body.index("Alpha Engineering") < body.index("Beta Motors")
    assert body.index("Beta Motors") < body.index("Sloppy Mechanics")


def test_sort_by_subs_follows_the_querystring(client, staff, index):
    body = get(reverse("ui:channels") + "?sort=subs", client, staff)

    assert index[-1]["sort"] == "subs"
    assert "sorted by most subscribers" in body
    # The subscriber column, biggest first: 240k before 1.5k before unknown.
    assert body.index("240,000") < body.index("90,000")
    assert body.index("90,000") < body.index("1,500")


def test_sort_by_video_count_follows_the_querystring(client, staff, index):
    body = get(reverse("ui:channels") + "?sort=videos", client, staff)

    assert index[-1]["sort"] == "videos"
    assert "sorted by most videos in the archive" in body
    # 4 videos before the two with 2, before the one with 1.
    assert body.index("Alpha Engineering") < body.index("Sloppy Mechanics")
    assert body.index("Sloppy Mechanics") < body.index("Dead Channel")


def test_the_pager_links_carry_the_sort_and_the_page(client, staff, index):
    body = get(reverse("ui:channels") + "?sort=subs&page=2", client, staff)

    assert "page 2 of 3" in body
    # Previous is page 1, and page 1 stays out of the URL like every default.
    assert 'href="?sort=subs"' in body
    assert 'href="?sort=subs&amp;page=3"' in body  # next


def test_the_default_pager_links_do_not_carry_the_default_sort(client, staff, index):
    body = get(reverse("ui:channels") + "?page=2", client, staff)

    assert 'href="?"' in body  # previous: page 1 in name order is the bare address
    assert 'href="?page=3"' in body  # next


def test_a_page_number_that_is_not_a_number_is_refused_out_loud(client, staff, index):
    client.force_login(staff)

    response = client.get(reverse("ui:channels") + "?page=lunch")

    assert response.status_code == 400
    assert "lunch" in response.content.decode()


def test_a_page_past_the_window_is_refused(client, staff, index):
    client.force_login(staff)

    response = client.get(reverse("ui:channels") + "?page=99999")

    assert response.status_code == 400
    assert "99999" in response.content.decode()


def test_an_unknown_sort_is_refused_and_named(client, staff, index):
    client.force_login(staff)

    response = client.get(reverse("ui:channels") + "?sort=price")

    assert response.status_code == 400
    assert "price" in response.content.decode()


def test_an_empty_archive_says_so_instead_of_showing_a_table(
    client, staff, monkeypatch
):
    monkeypatch.setattr(
        channels,
        "search",
        lambda params: {
            "rows": [],
            "total": 0,
            "page": 1,
            "pages": 1,
            "last_page": 1,
            "next_possible": False,
        },
    )
    client.force_login(staff)

    response = client.get(reverse("ui:channels"))

    assert response.status_code == 200
    body = response.content.decode()
    assert "no channel documents" in body
    assert "<table" not in body  # an empty table would read as "nothing here"


def test_an_index_that_did_not_answer_is_a_503(client, staff, monkeypatch):
    def refused(params):
        raise catalog.Unavailable("the channel index did not answer (status 500)")

    monkeypatch.setattr(channels, "search", refused)
    client.force_login(staff)

    response = client.get(reverse("ui:channels"))

    assert response.status_code == 503
    body = response.content.decode()
    assert "did not answer" in body
    assert "<table" not in body


def test_the_page_answers_200_for_a_staff_user(client, staff, index):
    client.force_login(staff)

    response = client.get(reverse("ui:channels"))

    assert response.status_code == 200


def test_a_signed_out_reader_is_sent_to_sign_in(client, plain, index):
    response = client.get(reverse("ui:channels"))

    assert response.status_code == 302
    assert response["Location"].startswith("/v2/auth/")


# --- the pure layer: the body the module sends, the address it builds -----------------


def test_the_name_sort_orders_by_the_keyword_subfield():
    clauses = channels.SORT_CLAUSES["name"]

    assert clauses[0] == {"channel_name.keyword": {"order": "asc"}}
    assert clauses[1] == {"channel_id": {"order": "asc"}}  # the tiebreaker


def test_the_subs_sort_is_biggest_first_with_a_missing_last():
    clause = channels.SORT_CLAUSES["subs"][0]

    assert clause == {"channel_subs": {"order": "desc", "missing": "_last"}}


def test_the_video_count_sort_has_no_field_sort():
    # It is an aggregation over ta_video; there is no channel field to sort by.
    assert "videos" not in channels.SORT_CLAUSES
    assert channels.body({"sort": "videos", "page": 1}) is None


def test_the_page_body_is_paged_and_sized():
    body = channels.body({"sort": "name", "page": 3})

    assert body["from"] == (3 - 1) * channels.PAGE_SIZE
    assert body["size"] == channels.PAGE_SIZE
    assert body["query"] == {"match_all": {}}


def test_the_video_aggregation_is_deterministic():
    body = channels._video_agg(None, 100)
    clause = body["aggs"]["per_channel"]["terms"]

    assert clause["field"] == "channel.channel_id"
    assert clause["order"] == [{"_count": "desc"}, {"_key": "asc"}]
    assert clause["size"] == 100


def test_the_video_aggregation_can_be_filtered_to_a_page():
    body = channels._video_agg(["UC001", "UC002"], 2)

    assert body["query"] == {"terms": {"channel.channel_id": ["UC001", "UC002"]}}
    assert body["aggs"]["per_channel"]["terms"]["size"] == 2


def test_the_query_string_keeps_the_state_and_drops_the_defaults():
    assert channels.query_string({"sort": "name", "page": 1}) == ""
    assert channels.query_string({"sort": "subs", "page": 1}) == "sort=subs"
    assert channels.query_string({"sort": "subs", "page": 2}) == "sort=subs&page=2"
    assert channels.query_string({"sort": "name", "page": 2}) == "page=2"
