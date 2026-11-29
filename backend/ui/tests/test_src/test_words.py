"""The words screen: the ladder, the link, and what the page says in words.

Nothing here touches Elasticsearch. `deepsearch.said_query` and this module's one index
read are both monkeypatched, so the tests are about the screen's own claims: which rung was
tried, which rung answered, whether a loose answer reads as a loose answer, whether the link
stays inside this shell, and whether a failure is said out loud instead of painted as an
empty list.

The shell's URLconf is mounted as-is and this screen beside it under the same `ui`
namespace -- `ui/urls.py` is owned by the integrator, so the test mounts the route the way
that file will and reverses `ui:words` exactly as the template does.
"""

import re
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
import ui.urls as shell_urls
from django.urls import include, path, reverse
from ui.src import catalog, words

#: `ui/urls.py` owns the mount, and the test builds the same one: the shell's own patterns
#: plus this screen's, inside the single `ui` namespace the integrator will use. Reversing
#: `ui:words` here therefore exercises the address the template really asks for.
_MOUNT = SimpleNamespace(
    urlpatterns=[
        *shell_urls.urlpatterns,
        path("words/", include("ui.urls_words")),
    ],
    app_name="ui",
)

urlpatterns = [path("v2/", include(_MOUNT, namespace="ui"))]

pytestmark = [pytest.mark.django_db, pytest.mark.urls(__name__)]


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis answered
    at import time; without it every response is a 500 and the test measures the harness.
    """
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture(autouse=True)
def coverage_read(monkeypatch):
    """The coverage read, fixed: 238,425 videos, 206,810 with a caption track."""
    calls = {"asked": []}

    def fake(channel_id=None, channel_name=None):
        calls["asked"].append({"channel_id": channel_id})
        return {
            "videos": 238425,
            "captioned": 206810,
            "silent": 31615,
            "percent": 86.7,
            "by_source": {},
            "asr": 0,
            "note": "",
        }

    monkeypatch.setattr(words.caption_coverage, "fetch_coverage", fake)
    return calls


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def fragment(
    video_id="aaa",
    line="set the valve lash",
    start="00:01:23.400",
    title="Degreeing a cam",
    channel="Sloppy Mechanics",
    channel_id="UC123",
    **overrides,
):
    """One `ta_subtitle` hit as Elasticsearch returns it."""
    source = {
        "youtube_id": video_id,
        "title": title,
        "subtitle_channel": channel,
        "subtitle_channel_id": channel_id,
        "subtitle_line": line,
        "subtitle_start": start,
        "subtitle_end": start,
        "subtitle_lang": "en",
        "subtitle_source": "asr",
        "subtitle_index": 3,
    }
    source.update(overrides)
    return {"_score": 4.2, "_source": source}


@pytest.fixture
def index(monkeypatch):
    """The module's two cluster-facing pieces: the query builder and the one read.

    The read slices its answer by the body's own `offset` and `size`, so a page two that
    the index has nothing for comes back empty -- exactly as Elasticsearch would answer.
    """
    calls = {"asked": [], "answers": {}, "totals": {}, "relations": {}}

    def fake_query(text, relaxation="phrase", **kwargs):
        calls["asked"].append({"text": text, "rung": relaxation, **kwargs})
        return {"rung": relaxation, "text": text, **kwargs}

    def fake_read(body):
        rung = body["rung"]
        answer = calls["answers"].get(rung, [])
        if isinstance(answer, int):  # an HTTP status to fail with
            raise words.Unavailable(
                f"the caption index did not answer (status {answer})"
            )
        offset = int(body.get("offset") or 0)
        size = int(body.get("size") or 20)
        total = calls["totals"].get(rung, len(answer))
        relation = calls["relations"].get(rung, "eq")
        return {
            "hits": {
                "total": {"value": total, "relation": relation},
                "hits": answer[offset : offset + size],
            }
        }

    monkeypatch.setattr(words.deepsearch, "said_query", fake_query)
    monkeypatch.setattr(words, "read_index", fake_read)
    return calls


def url(**params) -> str:
    query = urlencode(params)
    return reverse("ui:words") + (f"?{query}" if query else "")


def text(response) -> str:
    """The rendered page with the single-quote entities undone, so `'0'` matches."""
    return response.content.decode().replace("&#x27;", "'")


def rungs(index):
    return [ask["rung"] for ask in index["asked"]]


def page(client, staff, **params) -> str:
    client.force_login(staff)
    return text(client.get(url(**params)))


# --- the ladder -----------------------------------------------------------------------


def test_the_ladder_starts_with_the_phrase_and_stops_there(client, staff, index):
    index["answers"] = {"phrase": [fragment()], "all-words": [fragment(video_id="bbb")]}

    page(client, staff, q="valve lash")

    assert rungs(index) == ["phrase"]


def test_the_ladder_falls_to_all_the_words_when_no_line_says_the_phrase(
    client, staff, index
):
    index["answers"] = {"all-words": [fragment()]}

    page(client, staff, q="valve lash")

    assert rungs(index) == ["phrase", "all-words"]


def test_the_ladder_reaches_any_of_the_words_last(client, staff, index):
    index["answers"] = {"any-words": [fragment()]}

    page(client, staff, q="valve lash")

    assert rungs(index) == ["phrase", "all-words", "any-words"]


def test_a_pinned_rung_is_the_only_one_asked(client, staff, index):
    index["answers"] = {}

    body = page(client, staff, q="valve lash", relax="all-words")

    assert rungs(index) == ["all-words"]
    assert "The captions were asked for all of the words only" in body
    assert "Let it relax through all three" in body


def test_the_rung_named_on_the_page_is_the_rung_that_answered(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}

    assert "matched by phrase match" in page(client, staff, q="valve lash")


def test_a_relaxed_answer_is_named_and_called_looser(client, staff, index):
    index["answers"] = {"any-words": [fragment()]}

    body = page(client, staff, q="valve lash")

    assert "matched by any of the words" in body
    assert "looser than the phrase" in body


def test_a_loose_answer_never_appears_without_the_warning(client, staff, index):
    index["answers"] = {"all-words": [fragment()]}

    body = page(client, staff, q="valve lash")

    assert "matched by all of the words" in body
    assert "looser than the phrase" in body


def test_a_phrase_answer_does_not_warn_about_being_loose(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}

    body = page(client, staff, q="valve lash")

    assert "looser than the phrase" not in body


# --- the counts -----------------------------------------------------------------------


def test_the_page_counts_moments_and_the_fragments_behind_them(client, staff, index):
    index["answers"] = {
        "phrase": [
            fragment("aaa", start="00:01:23.400"),
            fragment("bbb", start="00:05:00.000"),
            fragment("aaa", start="00:10:11.000"),
        ]
    }
    index["totals"] = {"phrase": 1204}

    body = page(client, staff, q="valve lash")

    assert "3 moments" in body
    assert "1,204" in body


def test_a_floor_total_says_at_least(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}
    index["totals"] = {"phrase": 205000}
    index["relations"] = {"phrase": "gte"}

    body = page(client, staff, q="valve lash")

    assert "at least 205,000" in body


def test_a_total_the_index_did_not_return_reads_unknown_not_zero(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}
    index["totals"] = {"phrase": None}

    body = page(client, staff, q="valve lash")

    assert "unknown" in body
    assert "counted 0 " not in body


def test_the_page_counts_the_distinct_videos_the_moments_come_from(
    client, staff, index
):
    index["answers"] = {
        "phrase": [
            fragment("aaa", start="00:01:23.400"),
            fragment("bbb", start="00:05:00.000"),
            fragment("aaa", start="00:10:11.000"),
        ]
    }

    body = page(client, staff, q="valve lash")

    assert "from 2 videos" in body


# --- the link -------------------------------------------------------------------------


def test_every_moment_links_into_this_shells_player(client, staff, index):
    index["answers"] = {"phrase": [fragment("abc123", start="00:01:23.400")]}

    body = page(client, staff, q="valve lash")

    assert 'href="/v2/video/abc123/?t=83"' in body
    # The shaper's own link is the React app's `/video/<id>/`; rendering it here would send
    # the reader out of the shell through a door shaped like a row.
    assert not re.search(r'href="/video/', body)


def test_the_player_address_is_built_from_the_id_and_the_second():
    assert words.player_href("abc123", 83.9) == "/v2/video/abc123/?t=83"
    assert words.player_href("abc123", None) == "/v2/video/abc123/?t=0"
    assert words.player_href("", 10) == ""


# --- the address reaches the index ----------------------------------------------------


def test_the_page_asks_the_index_for_its_own_window(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}

    page(client, staff, q="valve lash", page=3)

    asked = index["asked"][0]
    assert asked["size"] == words.ASK == 80
    assert asked["offset"] == 40
    assert asked["lang"] is None and asked["video_id"] is None


def test_the_scope_and_language_travel_into_the_query(
    client, staff, index, monkeypatch
):
    monkeypatch.setattr(
        catalog,
        "video",
        lambda video_id: {"youtube_id": video_id, "title": "Degreeing a cam"},
    )
    index["answers"] = {"phrase": [fragment()]}

    page(client, staff, q="valve lash", channel="UC123", video="abc123", lang="en")

    asked = index["asked"][0]
    assert asked["channel_id"] == "UC123"
    assert asked["video_id"] == "abc123"
    assert asked["lang"] == "en"


def test_the_pager_stays_on_the_rung_that_answered(client, staff, index):
    """A second page found by a looser match than the first would be two answers wearing
    one page, so the paging links pin the rung the address was answered at."""
    index["answers"] = {"all-words": [fragment()]}
    index["totals"] = {"all-words": 1204}

    body = page(client, staff, q="valve lash")

    assert "relax=all-words" in body
    assert "page=2" in body


def test_the_pager_carries_the_phrase_and_the_scope(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}
    index["totals"] = {"phrase": 1204}

    body = page(client, staff, q="valve lash", channel="UC123")

    assert "q=valve+lash" in body
    assert "channel=UC123" in body
    assert "page=2" in body


# --- refusals by name -----------------------------------------------------------------


def test_a_relax_this_page_does_not_have_is_a_400_naming_it(client, staff, index):
    client.force_login(staff)

    response = client.get(url(q="valve lash", relax="sloppy"))
    body = text(response)

    assert response.status_code == 400
    assert "sloppy" in body
    assert "unknown relax" in body
    assert index["asked"] == []


def test_a_page_that_is_not_a_number_is_a_400_naming_it(client, staff, index):
    client.force_login(staff)

    response = client.get(url(q="valve lash", page="lunch"))

    assert response.status_code == 400
    assert "lunch" in text(response)


def test_page_zero_is_a_400_naming_it(client, staff, index):
    client.force_login(staff)

    response = client.get(url(q="valve lash", page=0))

    assert response.status_code == 400
    assert "page must be 1 or more" in text(response)


def test_a_page_past_the_index_window_is_a_400_naming_the_window(client, staff, index):
    client.force_login(staff)

    response = client.get(url(q="valve lash", page=words.MAX_PAGE + 1))
    body = text(response)

    assert response.status_code == 400
    assert "10,000" in body  # the window, named
    assert str(words.MAX_PAGE) in body  # and the deepest page it allows
    assert index["asked"] == []


def test_the_deepest_page_is_still_allowed(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}
    client.force_login(staff)

    response = client.get(url(q="valve lash", page=words.MAX_PAGE))

    assert response.status_code == 200
    assert index["asked"][0]["offset"] == (words.MAX_PAGE - 1) * words.PAGE_SIZE


# --- the landing state ----------------------------------------------------------------


def test_the_landing_page_explains_itself_without_a_query(client, staff, index):
    """Arriving from the nav with no q is the page explaining itself, not a refusal.

    The head carries the one sentence that separates it from Find, with a phrase a
    person in this archive would actually type, and the coverage read already fetched
    says what the search reaches -- with nothing asked of the caption index.
    """
    client.force_login(staff)

    response = client.get(reverse("ui:words"))
    body = text(response)

    assert response.status_code == 200
    assert "Find looks at videos" in body
    assert "knock sensor" in body
    assert "Phrase search reaches 206,810 of 238,425 videos" in body
    assert index["asked"] == []  # the landing searches nothing


def test_the_landing_names_where_it_said_it(client, staff, index):
    """The head says which index is behind the answers, in one line."""
    client.force_login(staff)

    body = text(client.get(reverse("ui:words")))

    assert "Searching the captions across the whole archive" in body


def test_the_landing_examples_are_links_that_actually_run(client, staff, index):
    """Each offered phrase is a link into this page with a q, so following it is the
    search itself -- not a stub that does nothing."""
    client.force_login(staff)
    body = text(client.get(reverse("ui:words")))

    for example in words.EXAMPLES:
        # `words.address` encodes, so "knock sensor" arrives as `q=knock+sensor`.
        assert f'href="?{words.address({"q": example})}"' in body

    index["answers"] = {"phrase": [fragment()]}
    followed = client.get(url(q="knock sensor"))

    assert followed.status_code == 200
    assert rungs(index) == ["phrase"]  # the link landed on a real search


def test_the_landing_covers_a_failed_coverage_read_too(
    client, staff, index, monkeypatch
):
    """The landing's honesty does not depend on the coverage read answering: it says
    unknown, it never prints a zero."""

    def broken(**kwargs):
        raise RuntimeError("coverage query failed with status 503")

    monkeypatch.setattr(words.caption_coverage, "fetch_coverage", broken)
    client.force_login(staff)

    response = client.get(reverse("ui:words"))
    body = text(response)

    assert response.status_code == 200
    assert "coverage count is unknown" in body
    assert "0 of 0" not in body


def test_a_scope_that_is_not_an_identifier_is_named(client, staff, index):
    client.force_login(staff)

    response = client.get(url(q="valve lash", channel="not an id"))

    assert response.status_code == 400
    assert "not a channel id" in text(response)


# --- scoping --------------------------------------------------------------------------


def test_an_unknown_video_scope_is_a_404_naming_it(client, staff, index, monkeypatch):
    def missing(video_id):
        raise catalog.NotFound(f"the archive does not have a video with id {video_id}")

    monkeypatch.setattr(catalog, "video", missing)
    client.force_login(staff)

    response = client.get(url(q="valve lash", video="nope"))

    assert response.status_code == 404
    assert "nope" in text(response)
    assert index["asked"] == []  # nothing was searched


def test_a_video_scope_says_which_video_is_in_view(client, staff, index, monkeypatch):
    monkeypatch.setattr(
        catalog,
        "video",
        lambda video_id: {"youtube_id": video_id, "title": "Degreeing a cam"},
    )
    index["answers"] = {"phrase": [fragment("abc123")]}

    body = page(client, staff, q="valve lash", video="abc123")

    assert "one video — Degreeing a cam" in body
    assert "one channel" not in body


def test_a_channel_scope_says_which_channel_is_in_view(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}

    body = page(client, staff, q="valve lash", channel="UC123")

    assert "one channel — UC123" in body
    assert "Search the whole archive instead" in body


def test_the_unscoped_page_says_it_is_the_whole_archive(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}

    body = page(client, staff, q="valve lash")

    assert "the whole archive" in body
    assert "Search the whole archive instead" not in body


# --- the empty state and the failure --------------------------------------------------


def test_the_empty_state_names_what_was_tried(client, staff, index):
    index["answers"] = {}

    body = page(client, staff, q="valve lash")

    assert "Nothing in this archive says" in body
    assert "three ways" in body
    assert "on this page, from" not in body  # no count is claimed for zero moments


def test_the_empty_state_names_the_scope_it_actually_searched(client, staff, index):
    index["answers"] = {}

    body = page(client, staff, q="valve lash", channel="UC123")

    assert "Nothing in this channel says" in body
    assert "Nothing in this archive says" not in body


def test_an_unreachable_index_is_a_503_naming_the_read(client, staff, index):
    index["answers"] = {"phrase": 503}
    client.force_login(staff)

    response = client.get(url(q="valve lash"))
    body = text(response)

    assert response.status_code == 503
    assert "the caption index did not answer" in body
    assert "Nothing in this archive says" not in body


def test_the_index_read_itself_refuses_a_non_200_and_names_the_read(monkeypatch):
    class Refusing:
        def __init__(self, path):
            self.path = path

        def get(self, data=False, timeout=30):
            return {"error": "no"}, 503

    monkeypatch.setattr(words, "ElasticWrap", Refusing)

    with pytest.raises(words.Unavailable) as refusal:
        words.read_index({})

    assert "caption index did not answer" in str(refusal.value)
    assert "503" in str(refusal.value)


def test_the_page_past_the_last_moment_is_not_an_empty_archive(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}
    index["totals"] = {"phrase": 1}

    body = page(client, staff, q="valve lash", page=2)

    assert "Nothing on page 2" in body
    assert "Nothing in this archive says" not in body


# --- coverage -------------------------------------------------------------------------


def test_the_coverage_line_counts_what_phrase_search_can_reach(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}

    body = page(client, staff, q="valve lash")

    assert "Phrase search reaches 206,810 of 238,425 videos" in body
    assert "31,615 have no caption track" in body


def test_a_failed_coverage_read_says_unknown_not_zero(
    client, staff, index, monkeypatch
):
    def broken(**kwargs):
        raise RuntimeError("coverage query failed with status 503")

    monkeypatch.setattr(words.caption_coverage, "fetch_coverage", broken)
    index["answers"] = {"phrase": [fragment()]}
    client.force_login(staff)

    response = client.get(url(q="valve lash"))
    body = text(response)

    assert response.status_code == 200  # the search itself answered
    assert "coverage count is unknown" in body
    assert "0 of 0" not in body


def test_a_language_narrowing_does_not_borrow_the_coverage_count(client, staff, index):
    """Coverage counts caption tracks, not languages; the sentence says which set it is."""
    index["answers"] = {"phrase": [fragment()]}

    body = page(client, staff, q="valve lash", lang="en")

    assert "not only the one asked for" in body


def test_the_coverage_read_follows_a_channel_scope(client, staff, index, coverage_read):
    index["answers"] = {"phrase": [fragment()]}

    page(client, staff, q="valve lash", channel="UC123")

    assert coverage_read["asked"][-1] == {"channel_id": "UC123"}


# --- the house rules ------------------------------------------------------------------


def test_anonymous_visitors_are_sent_to_the_login_with_the_way_back(client):
    response = client.get(url(q="valve lash"))

    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/?next=")
    assert "/v2/words/" in response.url


def test_the_page_never_ships_a_script(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}

    assert "<script" not in page(client, staff, q="valve lash")


def test_no_template_comment_leaks_onto_the_page(client, staff, index):
    index["answers"] = {"phrase": [fragment()]}

    body = page(client, staff, q="valve lash")

    assert "{%" not in body
    assert "{#" not in body


# --- the route module ----------------------------------------------------------------


def test_the_route_module_defines_one_route_named_words():
    from ui import urls_words

    assert isinstance(urls_words.urlpatterns, list)
    assert len(urls_words.urlpatterns) == 1
    assert urls_words.urlpatterns[0].name == "words"
    # No `app_name`: the route belongs to the shell's `ui` namespace, not a new one.
    assert not hasattr(urls_words, "app_name")


# --- the shaper's row -----------------------------------------------------------------


def test_the_row_prefers_the_cue_and_flags_the_chunk():
    cue = {
        "youtube_id": "abc123",
        "title": None,
        "channel": "Sloppy Mechanics",
        "channel_id": "UC123",
        "start_seconds": 83.4,
        "start": "0:01:23",
        "text": "five cues of speech",
        "excerpt": "the one line",
        "precision": "cue",
        "link": "/video/abc123/?t=83",
    }

    exact = words.row(cue)
    assert exact["said"] == "the one line"
    assert exact["exact"] is True
    assert exact["title"] == "(no title)"
    assert exact["href"] == "/v2/video/abc123/?t=83"

    chunk = dict(cue, excerpt=None, precision="chunk")
    assert words.row(chunk)["said"] == "five cues of speech"
    assert words.row(chunk)["exact"] is False
