"""The unfinished screen (story A6): "which half-finished things are worth going back to?"

Two layers, tested apart on purpose. `parse_params`/`body`/`rows`/`count_text`/`empty_kind`
are pure, so the query and the sentences can be read without a cluster; the view is tested
with `ui.src.watchstate.search` monkeypatched, because what a page *says* about a count is
the thing that has been wrong before, and a fake cluster would only re-assert
Elasticsearch's own behaviour.

The facts pinned here, one per test: the query excludes only documents marked watched (a
hard `term false` would drop the documents whose flag was never written); a floor is said
as "at least"; the three empties (never used, everything marked, past the end) do not read
alike; a broken index is a 503, not an empty table; and the rail never promises a position
the archive does not store.
"""

import json

import pytest
from django.urls import reverse
from ui.src import catalog, watchstate

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis answered
    at import time; without it every response is a 500 and the test measures the harness.
    """
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def text(response) -> str:
    """The rendered page with the single-quote entities undone, so a message that names
    `'0'` can be checked as the string a reader sees."""
    return response.content.decode().replace("&#x27;", "'")


def hit(video_id="aaa", title="Degreeing a cam without a wheel", player=None):
    return {
        "_id": video_id,
        "_source": {
            "youtube_id": video_id,
            "title": title,
            "vid_type": "videos",
            "published": "2026-11-18T00:00:00",
            "date_downloaded": 1715376165,
            "subtitles": [{"name": "English", "media_url": "UC123/aaa.en.vtt"}],
            "player": (
                {"duration": 1369, "duration_str": "22m 49s", "watched": False}
                if player is None
                else player
            ),
            "channel": {"channel_id": "UC123", "channel_name": "Sloppy Mechanics"},
            "stats": {"view_count": 249414},
        },
    }


def page_of(
    rows=None,
    total=2,
    relation="eq",
    page=1,
    pages: int | None = 1,
    next_possible=False,
    no_transcript=1,
    vid_type="any",
):
    return {
        "rows": rows if rows is not None else watchstate.rows([hit()]),
        "total": total,
        "relation": relation,
        "page": page,
        "size": watchstate.PAGE_SIZE,
        "pages": pages,
        "next_possible": next_possible,
        "no_transcript": no_transcript,
        "type": vid_type,
    }


@pytest.fixture
def pile(monkeypatch):
    """A search that records what the view asked and answers with a fixed page."""
    calls = {
        "params": [],
        "answer": page_of(),
        "usage": {"total": 10, "with_flag": 10, "marked_watched": 8},
    }

    def fake_search(params):
        calls["params"].append(params)
        answer = calls["answer"]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def fake_usage():
        answer = calls["usage"]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(watchstate, "search", fake_search)
    monkeypatch.setattr(watchstate, "flag_usage", fake_usage)
    return calls


# --- the query (pure) ----------------------------------------------------------------


def test_the_query_excludes_only_documents_marked_watched():
    """`must_not watched=true`, never `term watched=false`: 52 documents on the real index
    carry no flag at all, and a hard false would quietly drop them from the pile."""
    built = watchstate.body({"page": 1, "type": "any"})

    assert built["query"]["bool"]["must_not"] == [{"term": {"player.watched": True}}]
    dumped = json.dumps(built)
    assert '"player.watched": true' in dumped
    assert '"player.watched": false' not in dumped


def test_a_document_with_no_watched_field_is_still_shaped_into_a_row():
    shaped = watchstate.rows([hit(player={"duration": 100, "duration_str": "1m 40s"})])

    assert len(shaped) == 1
    assert shaped[0]["youtube_id"] == "aaa"
    assert shaped[0]["watched"] is None  # never written, which is not the same as false
    assert shaped[0]["has_transcript"] is True


def test_page_two_starts_at_the_fifty_first_row():
    built = watchstate.body({"page": 2, "type": "any"})

    assert built["from"] == 50
    assert built["size"] == 50
    assert built["sort"][0] == {
        "date_downloaded": {"order": "desc", "missing": "_last"}
    }
    assert "player.watched" in built["_source"]


def test_a_type_filter_narrows_the_query_and_leaves_the_pile_rule_alone():
    built = watchstate.body({"page": 1, "type": "shorts"})

    assert {"term": {"vid_type": "shorts"}} in built["query"]["bool"]["must"]
    assert built["query"]["bool"]["must_not"] == [{"term": {"player.watched": True}}]


@pytest.mark.parametrize("raw", ["0", "-1", "abc", "1.5", "201", "1_0"])
def test_a_page_that_is_not_a_page_is_refused_by_name(raw):
    with pytest.raises(ValueError) as refusal:
        watchstate.parse_params({"page": raw})

    assert "page" in str(refusal.value)
    assert raw in str(refusal.value)


def test_an_unknown_type_is_refused_by_name():
    with pytest.raises(ValueError) as refusal:
        watchstate.parse_params({"type": "podcasts"})

    assert "unknown video type" in str(refusal.value)
    assert "podcasts" in str(refusal.value)


def test_no_page_and_no_type_is_page_one_of_everything():
    assert watchstate.parse_params({}) == {
        "page": 1,
        "type": "any",
        "sort": "added",
        "dir": "desc",
    }


def test_a_floor_is_said_as_a_floor_and_unknown_stays_unknown():
    assert watchstate.count_text(10000, "gte") == "at least 10,000 not marked watched"
    assert watchstate.count_text(238327, "eq") == "238,327 not marked watched"
    assert (
        watchstate.count_text(None) == "an unknown number of videos not marked watched"
    )


# --- what an empty list means (pure) -------------------------------------------------


def test_an_archive_that_never_set_the_flag_is_not_a_finished_archive():
    usage = {"total": 238425, "with_flag": 0, "marked_watched": 0}

    assert watchstate.empty_kind(page_of(rows=[], total=0), usage) == "never_set"


def test_an_archive_with_everything_marked_is_a_finished_archive():
    usage = {"total": 10, "with_flag": 10, "marked_watched": 10}

    assert watchstate.empty_kind(page_of(rows=[], total=0), usage) == "all_watched"


def test_a_page_past_the_end_is_not_an_empty_pile():
    assert (
        watchstate.empty_kind(page_of(rows=[], total=120, page=9, pages=3), None)
        == "past_end"
    )


def test_a_failed_flag_question_leaves_the_empty_state_unknown():
    assert watchstate.empty_kind(page_of(rows=[], total=0), None) == "flag_unknown"


# --- the screen ----------------------------------------------------------------------


def test_the_pile_renders_rows_and_badges_the_ones_without_words(client, staff, pile):
    with_words = hit(video_id="with", title="A video with words")
    without_words = hit(video_id="without", title="A video without words")
    without_words["_source"]["subtitles"] = []
    pile["answer"] = page_of(rows=watchstate.rows([with_words, without_words]), total=2)
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue")))

    assert "<table" in body
    assert "A video with words" in body
    assert "A video without words" in body
    assert "no transcript" in body
    assert "UC123" in body  # the channel link carries the id


def test_the_count_uses_at_least_when_the_index_gave_a_floor(client, staff, pile):
    pile["answer"] = page_of(
        total=10000, relation="gte", pages=None, next_possible=True
    )
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue")))

    assert "at least 10,000 not marked watched" in body
    assert "page 1 of" not in body  # a floor is not a page count


def test_the_screen_is_not_marked_watched_and_says_so(client, staff, pile):
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue")))

    assert "not marked watched" in body
    assert "not a playhead" in body
    assert "where in a video you stopped" in body


def test_a_finished_archive_says_nothing_is_left_unfinished(client, staff, pile):
    pile["answer"] = page_of(rows=[], total=0, pages=1)
    pile["usage"] = {"total": 10, "with_flag": 10, "marked_watched": 10}
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue")))

    assert "Nothing is left unfinished" in body
    assert "every one of its" in body
    assert "<table" not in body


def test_an_archive_that_never_set_the_flag_does_not_claim_completion(
    client, staff, pile
):
    pile["answer"] = page_of(rows=[], total=0, pages=1)
    pile["usage"] = {"total": 238425, "with_flag": 0, "marked_watched": 0}
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue")))

    assert "Nothing is left unfinished" not in body
    assert "the archive may simply not have set it" in body
    assert "cannot tell unfinished from finished" in body


def test_a_page_past_the_end_says_so_instead_of_nothing_is_left(client, staff, pile):
    pile["answer"] = page_of(rows=[], total=120, page=9, pages=3)
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue") + "?page=9"))

    assert "past the end" in body
    assert "There are 3 pages" in body
    assert "Nothing is left unfinished" not in body
    assert "<table" not in body


def test_no_shorts_unmarked_keeps_the_other_types_in_view(client, staff, pile):
    pile["answer"] = page_of(rows=[], total=0, pages=1, vid_type="shorts")
    pile["usage"] = {"total": 10, "with_flag": 10, "marked_watched": 4}
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue") + "?type=shorts"))

    assert "No shorts in the archive are unmarked" in body
    assert "See the whole pile" in body


def test_when_the_flag_question_fails_the_empty_state_stays_unknown(
    client, staff, pile
):
    pile["answer"] = page_of(rows=[], total=0, pages=1)
    pile["usage"] = catalog.Unavailable("the video index did not answer (status 503)")
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue")))

    assert "did not say whether it has ever recorded" in body
    assert "unknown, not evidence that the pile is empty" in body
    assert "Nothing is left unfinished" not in body


def test_a_broken_index_is_a_503_that_names_it(client, staff, pile):
    pile["answer"] = catalog.Unavailable("the video index did not answer (status 503)")
    client.force_login(staff)

    response = client.get(reverse("ui:continue"))

    assert response.status_code == 503
    body = text(response)
    assert "did not answer" in body and "503" in body
    assert "<table" not in body
    assert "Nothing is left unfinished" not in body


def test_a_bad_page_is_a_400_that_names_it(client, staff, pile):
    client.force_login(staff)

    response = client.get(reverse("ui:continue") + "?page=0")

    assert response.status_code == 400
    assert "page must be" in text(response)
    assert pile["params"] == []  # the index was never asked


def test_an_anonymous_reader_is_sent_to_login_with_this_page(client):
    response = client.get(reverse("ui:continue"))

    assert response.status_code == 302
    assert response["Location"] == "/v2/auth/?next=/v2/continue/"


def test_the_type_filter_reaches_the_query(client, staff, pile):
    client.force_login(staff)

    client.get(reverse("ui:continue") + "?type=shorts")

    assert pile["params"][-1] == {
        "page": 1,
        "type": "shorts",
        "sort": "added",
        "dir": "desc",
    }


def test_paging_links_carry_the_type_and_the_next_page(client, staff, pile):
    pile["answer"] = page_of(total=120, pages=3, next_possible=True, vid_type="videos")
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue") + "?type=videos"))

    assert 'href="?type=videos&amp;page=2"' in body


def test_the_page_has_no_script_and_no_resume_promise(client, staff, pile):
    client.force_login(staff)

    body = text(client.get(reverse("ui:continue")))

    assert "<script" not in body
    assert "resume at" not in body.lower()
    assert "<table" in body
