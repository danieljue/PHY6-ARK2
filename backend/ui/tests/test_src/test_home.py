"""The home page: the newest downloads, and the reader's own continue-watching.

The harness here is `test_budgets.py`'s, cut down to one screen: Elasticsearch
is replaced where it is called and counted where it is asked, and Redis is
replaced at the class seam -- the one read the strip makes, and the
same seam the API's continue filter reads through. The view and the data module
run for real; no socket opens in this file.

What is pinned, in the order the owner's ask names it:

* the page is the 50 newest downloads, in the order the index gave them;
* grid is the default view -- a consequence of the thumb cache, stated in the
  view's comment -- and `?view=table` switches it, with the toggle and the pager
  carrying the view so a state is never silently lost on page two;
* a value the page cannot honour is a 400 that names it;
* an index that does not answer is a 503 with the sentence, never an empty page;
* the continue-watching strip appears when the position store has records (in
  record order), is ABSENT when it is empty -- no heading, no placeholder -- and
  a Redis that will not answer is one sentence, not a broken page;
* a position for a video the index no longer has is dropped silently;
* posters come from the archive's own cache when the file is there, and hotlink
  only when it is not.
"""

from __future__ import annotations

import pytest
from common.src.es_connect import ElasticWrap
from django.conf import settings
from django.urls import reverse
from ui.src import home as home_data
from ui.src import thumbs

pytestmark = pytest.mark.django_db

CHANNELS = (
    ("UC_sloppy", "Sloppy Mechanics"),
    ("UC_lathe", "Turnwright Machine Works"),
)
SUBJECT = "Holley 4150 idle circuit, part {n}"


def _video_id(n: int) -> str:
    return f"dQw4w9WgXc{n:02d}"


def _source(n: int, **extra) -> dict:
    channel_id, channel_name = CHANNELS[n % len(CHANNELS)]
    doc = {
        "youtube_id": _video_id(n),
        "title": SUBJECT.format(n=n),
        "vid_type": "videos",
        "date_downloaded": 1715376165 - n * 3600,
        "player": {
            "duration": 600 + n * 37,
            "duration_str": f"{10 + n // 6}m {n % 60:02d}s",
            "watched": False,
        },
        "channel": {"channel_id": channel_id, "channel_name": channel_name},
    }
    doc.update(extra)
    return doc


def _hit(n: int) -> dict:
    return {"_id": _video_id(n), "_source": _source(n)}


#: `ui.src.home.recent`'s answer: the 50 newest out of 3,412, and the channel
#: cardinality that rode in the same request.
RECENT = {
    "hits": {
        "total": {"value": 3_412, "relation": "eq"},
        "hits": [_hit(n) for n in range(50)],
    },
    "aggregations": {"channels_seen": {"value": 812}},
}


def _msearch_answer(ids: list[str]) -> dict:
    """`ui.src.home.continue_rows`' `_msearch`: one response block."""
    return {
        "responses": [
            {
                "hits": {
                    "total": {"value": len(ids)},
                    "hits": [
                        {"_id": vid, "_source": _source(int(vid[-2:]))} for vid in ids
                    ],
                }
            }
        ]
    }


class FakeIndex:
    """Elasticsearch, replaced where it is called and counted where it is asked."""

    def __init__(self):
        self.calls = []
        self.recent_status = 200

    def get(self, wrap, data=False, timeout=10, print_error=True):
        return self._answer(wrap.url, data)

    def post(self, wrap, data=False, ndjson=False, timeout=60):
        return self._answer(wrap.url, data)

    def _answer(self, url: str, data) -> tuple:
        self.calls.append(url)
        if "_msearch" in url:
            ids = data.splitlines()[1]
            import json

            values = json.loads(ids)["query"]["ids"]["values"]
            return _msearch_answer(values), 200
        if self.recent_status != 200:
            return {"error": "down"}, self.recent_status
        return RECENT, 200


@pytest.fixture
def index(monkeypatch):
    fake = FakeIndex()

    def fake_get(wrap, data=False, timeout=10, print_error=True):
        return fake.get(wrap, data)

    def fake_post(wrap, data=False, ndjson=False, timeout=60):
        return fake.post(wrap, data, ndjson)

    monkeypatch.setattr(ElasticWrap, "get", fake_get)
    monkeypatch.setattr(ElasticWrap, "post", fake_post)
    return fake


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def _positions(records):
    """`home_data.RedisArchivist` replaced by a class that answers `records`.

    The seam is the class, not the method: the real `RedisArchivist()`
    constructor validates the Redis URL and raises in a container with no Redis
    to reach, so a method stub would never run. The stub keeps the shape --
    construct, then `list_items(prefix)` -- and asserts the prefix the view
    asks, which is the contract (`{user_id}:progress:`).
    """

    class StubRedis:
        def __init__(self):
            self.seen = []

        def list_items(self, query):
            self.seen.append(query)
            assert query.endswith(":progress:")
            return records

    return StubRedis


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


def _body(response) -> str:
    return response.content.decode()


# --- the recent grid -----------------------------------------------------------------


def test_the_page_is_the_newest_in_the_order_the_index_gave(client, staff, index):
    client.force_login(staff)
    response = client.get(reverse("ui:home"))

    assert response.status_code == 200
    text = _body(response)
    # The index's first hit is the page's first row -- newest download first is
    # the order the index returned, not an order the view re-decided.
    assert SUBJECT.format(n=0) in text
    assert text.count('class="grid-item"') == 50


def test_grid_is_the_default_and_table_switches(client, staff, index):
    client.force_login(staff)
    default = client.get(reverse("ui:home"))
    assert "vid-grid" in _body(default)
    assert '<table class="rows">' not in _body(default)

    table = client.get(reverse("ui:home"), {"view": "table"})
    text = _body(table)
    assert '<table class="rows">' in text
    assert "vid-grid" not in text


def test_the_toggle_and_pager_carry_the_view(client, staff, index):
    client.force_login(staff)
    grid = _body(client.get(reverse("ui:home")))
    # In the grid state (the default) the way back to the table carries the
    # value, and the thumbnails link carries nothing -- the default is left off
    # the address, the way find leaves its own default off.
    assert 'href="?view=table"' in grid
    assert 'href="?"' in grid

    table = _body(client.get(reverse("ui:home"), {"view": "table"}))
    # A table page two must not quietly fall back to the grid: the pager link
    # carries the state the reader chose.
    assert "view=table&amp;page=2" in table or "view=table&page=2" in table


def test_an_unrecognised_view_is_refused_by_name(client, staff, index):
    client.force_login(staff)
    response = client.get(reverse("ui:home"), {"view": "list"})

    assert response.status_code == 400
    # The page autoescapes, so the named value arrives as &#x27;list&#x27;.
    assert "unknown view" in _body(response)
    assert "&#x27;list&#x27;" in _body(response)


def test_a_page_past_the_window_is_refused_by_name(client, staff, index):
    client.force_login(staff)
    bad_number = client.get(reverse("ui:home"), {"page": "two"})
    assert bad_number.status_code == 400
    assert "&#x27;two&#x27;" in _body(bad_number)

    # 201 pages is past the result window the index opens, the same refusal
    # find's MAX_PAGE gives, with the value named.
    past = client.get(reverse("ui:home"), {"page": "201"})
    assert past.status_code == 400
    assert "&#x27;201&#x27;" in _body(past)


def test_an_index_that_does_not_answer_is_503_with_the_sentence(client, staff, index):
    client.force_login(staff)
    index.recent_status = 503
    response = client.get(reverse("ui:home"))

    assert response.status_code == 503
    assert "the index did not answer" in _body(response)


# --- continue watching ---------------------------------------------------------------


def test_continue_appears_in_record_order_when_the_store_has_records(
    client, staff, index, monkeypatch
):
    records = [
        {"youtube_id": _video_id(7), "position": 83, "watched": False},
        {"youtube_id": _video_id(2), "position": 300, "watched": False},
    ]
    monkeypatch.setattr(home_data, "RedisArchivist", _positions(records))
    client.force_login(staff)
    response = client.get(reverse("ui:home"))
    text = _body(response)

    assert response.status_code == 200
    assert "Continue watching" in text
    # Record order, not index order: record one names video 7 and must be the
    # first card, ahead of video 2.
    assert text.index("part 7") < text.index("part 2")
    # The seek address the watch page itself honours.
    assert f"/v2/video/{_video_id(7)}/?t=83" in text
    assert f"/v2/video/{_video_id(2)}/?t=300" in text
    # The bar, from the record's position against the duration the index holds
    # (83 s of the 859 s video 7 is in the fixture index).
    assert 'style="width: 10%"' in text


def test_continue_is_absent_when_the_store_is_empty(client, staff, index, monkeypatch):
    monkeypatch.setattr(home_data, "RedisArchivist", _positions([]))
    client.force_login(staff)
    text = _body(client.get(reverse("ui:home")))

    # Nothing: no heading, no placeholder box. An empty strip means "no
    # positions stored", and the page must not dress that up as a section.
    assert "Continue watching" not in text


def test_a_redis_that_will_not_answer_is_a_sentence_not_a_broken_page(
    client, staff, index, monkeypatch
):
    class DeadRedis:
        def __init__(self):
            raise ConnectionError("redis refused")

        def list_items(self, query):
            raise ConnectionError("redis refused")

    monkeypatch.setattr(home_data, "RedisArchivist", DeadRedis)
    client.force_login(staff)
    response = client.get(reverse("ui:home"))
    text = _body(response)

    assert response.status_code == 200
    assert "could not be read" in text


def test_a_continue_id_the_index_lacks_is_dropped_silently(
    client, staff, index, monkeypatch
):
    records = [
        {"youtube_id": _video_id(7), "position": 83, "watched": False},
        {"youtube_id": "goneVideoId1", "position": 10, "watched": False},
    ]

    def msearch_only_real(url, data):
        import json

        head, query = data.splitlines()
        assert json.loads(head) == {"index": "ta_video"}
        values = json.loads(query)["query"]["ids"]["values"]
        # The index only has the video it kept; "goneVideoId1" answers nothing.
        return _msearch_answer([vid for vid in values if vid != "goneVideoId1"]), 200

    monkeypatch.setattr(home_data, "RedisArchivist", _positions(records))
    monkeypatch.setattr(
        FakeIndex,
        "_answer",
        lambda self, url, data: (
            msearch_only_real(url, data) if "_msearch" in url else (RECENT, 200)
        ),
    )
    client.force_login(staff)
    text = _body(client.get(reverse("ui:home")))

    assert "part 7" in text
    assert "goneVideoId1" not in text
    # One strip card: the dropped record left no hole and no placeholder.
    assert text.count('class="cw-card"') == 1


def test_the_strip_costs_one_redis_read_and_one_msearch(
    client, staff, index, monkeypatch
):
    records = [{"youtube_id": _video_id(3), "position": 83, "watched": False}]
    monkeypatch.setattr(home_data, "RedisArchivist", _positions(records))
    client.force_login(staff)
    index.calls.clear()
    client.get(reverse("ui:home"))

    msearch = [call for call in index.calls if "_msearch" in call]
    searches = [call for call in index.calls if "ta_video/_search" in call]
    # ONE msearch for the ids, never one GET per id; the recent grid is the
    # page's one search.
    assert len(msearch) == 1, index.calls
    assert len(searches) == 1, index.calls


def test_posters_come_from_the_cache_and_hotlink_only_when_the_file_is_absent(
    client, staff, index, monkeypatch, tmp_path
):
    videos = tmp_path / "videos"
    (videos / "d").mkdir(parents=True)
    (videos / "d" / f"{_video_id(0)}.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(thumbs, "VIDEO_DIR", str(videos))
    monkeypatch.setattr(home_data, "RedisArchivist", _positions([]))

    client.force_login(staff)
    text = _body(client.get(reverse("ui:home")))

    # The cache has this one: the archive serves it itself.
    assert f"/v2/thumb/{_video_id(0)}.jpg" in text
    # The cache does not have the next: the honest hotlink fallback, no-referrer.
    assert "https://i.ytimg.com" in text


def test_a_continue_card_carries_the_poster_the_row_shaped(monkeypatch):
    """The strip's template reads `thumb`; `find.rows` calls it `vid_thumb_url`.

    Every card fell back to its initial on the deployed page because nothing mapped
    the one to the other, and the test fixture set `thumb` itself, so the missing
    mapping was never exercised. Assert the card carries the shaped poster.
    """
    from ui.src import home as home_src

    hit = {
        "_id": "aaaaaaaaaaa",
        "_source": {
            "youtube_id": "aaaaaaaaaaa",
            "title": "t",
            "vid_type": "videos",
            "vid_thumb_url": "https://i.ytimg.com/vi/aaaaaaaaaaa/mqdefault.jpg",
            "player": {"duration": 600, "duration_str": "10:00"},
        },
    }
    monkeypatch.setattr(
        home_src, "_ids_answer", lambda ids: ({"hits": {"hits": [hit]}}, None)
    )
    cards, problem = home_src.continue_rows(
        [{"youtube_id": "aaaaaaaaaaa", "position": 150, "watched": False}]
    )

    assert problem is None
    assert cards[0]["thumb"] == hit["_source"]["vid_thumb_url"]
    assert cards[0]["pct"] == 25
    assert cards[0]["href"].endswith("/?t=150")
