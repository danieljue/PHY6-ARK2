"""The search screen (story B2): "are there other videos on this subject?"

Two layers are tested separately, on purpose. `parse_params`/`body` are pure, so the query
can be read and asserted without a cluster; the view is tested with `ui.src.find.search`
monkeypatched, because what a page *says* about a count is the thing that has been wrong
before, and a fake cluster would only re-assert Elasticsearch's own behaviour.

The facts this file pins, one per test:
`gte` is a floor and the page must say "at least"; zero hits and an unreachable index must
not look alike; a size in the address is not a page size; every word typed has to match;
and a bad parameter is a 400 that names it.
"""

import pytest
from django.urls import reverse
from ui.src import catalog, find


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis answered at
    import time; without it every response is a 500 and the test measures the harness.
    """
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="x")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def text(response) -> str:
    """The rendered page with the single-quote entities undone, so a message that names
    `'0'` can be checked as the string a reader sees."""
    return response.content.decode().replace("&#x27;", "'")


def hit(video_id="aaa", title="Degreeing a cam", subtitles=None, **overrides):
    doc = {
        "youtube_id": video_id,
        "title": title,
        "vid_type": "videos",
        "subtitles": subtitles if subtitles is not None else [{"name": "en"}],
        "player": {"duration": 100, "duration_str": "1m 40s"},
        "date_downloaded": 1715376165,
        "channel": {"channel_id": "UC123", "channel_name": "Sloppy Mechanics"},
        "stats": {"view_count": 249414},
    }
    doc.update(overrides)
    return {"_id": video_id, "_source": doc}


def page_of(rows=None, total=2, relation="eq", page=1, pages=1, next_possible=False):
    return {
        "rows": rows if rows is not None else find.rows([hit()]),
        "total": total,
        "relation": relation,
        "page": page,
        "size": find.PAGE_SIZE,
        "pages": pages,
        "last_page": find.MAX_PAGE if pages is None else min(pages, find.MAX_PAGE),
        "next_possible": next_possible,
    }


@pytest.fixture
def searched(monkeypatch):
    """A search that records what the view asked and answers with a fixed page."""
    calls = {"params": [], "answer": page_of()}

    def fake_search(params):
        calls["params"].append(params)
        answer = calls["answer"]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(find, "search", fake_search)
    return calls


def url(**params) -> str:
    string = "&".join(f"{key}={value}" for key, value in params.items())
    return reverse("ui:find") + (f"?{string}" if string else "")


# --- the address is the request, and a bad value is refused by name -------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query,named",
    [
        ("sort=whatever", "whatever"),
        ("has=maybe", "maybe"),
        ("type=podcast", "podcast"),
        ("page=lunch", "lunch"),
        ("page=0", "'0'"),
        ("page=201", "201"),
        ("q=" + ("x" * 201), "201"),
    ],
)
def test_every_bad_parameter_is_a_400_that_names_it(client, staff, query, named):
    client.force_login(staff)

    response = client.get(reverse("ui:find") + "?" + query)

    assert response.status_code == 400
    assert named in text(response)


def test_a_parameter_outside_its_list_is_refused_not_replaced(monkeypatch):
    """The default is not a hiding place: `sort=nonsense` must not render `relevance`."""
    with pytest.raises(ValueError) as refusal:
        find.parse_params({"sort": "nonsense"})

    assert "nonsense" in str(refusal.value)
    assert "relevance" in str(refusal.value)  # says what is available


def test_a_page_size_in_the_address_is_ignored(client, staff, searched, monkeypatch):
    """50 is fixed in code: comparing two addresses must mean comparing two same-sized pages."""
    client.force_login(staff)

    response = client.get(reverse("ui:find") + "?q=cam&size=500")

    assert response.status_code == 200
    asked = searched["params"][-1]
    assert "size" not in asked
    assert find.body(asked)["size"] == find.PAGE_SIZE == 50


# --- the query (pure) ----------------------------------------------------------------


def test_has_none_is_a_must_not_on_the_transcript_field():
    params = find.parse_params({"has": "none"})

    query = find.body(params)["query"]["bool"]

    assert {"exists": {"field": "subtitles.name"}} in query["must_not"]
    assert "must" not in query  # nothing to be present: this search is only the absence


def test_has_transcript_is_the_positive_counterpart():
    params = find.parse_params({"has": "transcript"})

    query = find.body(params)["query"]["bool"]

    assert {"exists": {"field": "subtitles.name"}} in query["must"]
    assert "must_not" not in query


def test_multi_word_search_requires_every_word_on_the_four_fields():
    params = find.parse_params({"q": "cam   timing"})

    clause = find.body(params)["query"]["bool"]["must"][0]["multi_match"]

    assert clause["operator"] == "and"
    assert clause["type"] == "best_fields"
    assert clause["query"] == "cam timing"
    assert clause["fields"] == [
        "title^3",
        "description",
        "tags",
        "channel.channel_name^2",
    ]


def test_a_vid_type_filter_is_a_term_and_the_empty_values_are_left_out():
    shorts = find.body(find.parse_params({"type": "shorts"}))["query"]["bool"]["must"]

    assert {"term": {"vid_type": "shorts"}} in shorts
    assert find.body(find.parse_params({}))["query"] == {"match_all": {}}


def test_paging_and_counting_are_explicit_in_the_body():
    body = find.body(find.parse_params({"q": "cam", "page": "3"}))

    assert body["from"] == 100 and body["size"] == 50
    # True, not a number: the index counts every hit past its window, so the page prints a
    # count rather than an approximation.
    assert body["track_total_hits"] is True
    assert body["sort"][0] == {"_score": {"order": "desc"}}


def test_newest_means_newest_downloaded_because_that_is_the_date_the_row_shows():
    sort = find.body(find.parse_params({"sort": "newest", "q": "cam"}))["sort"]

    assert sort[0] == {"date_downloaded": {"order": "desc", "missing": "_last"}}


def test_a_search_with_an_ampersand_survives_being_put_back_in_a_link():
    params = find.parse_params({"q": "cam & timing"})

    assert find.query_string(params) == "q=cam+%26+timing"


def test_the_index_not_answering_raises_instead_of_returning_no_rows(monkeypatch):
    class _Failed:
        def __init__(self, path):
            self.path = path

        def post(self, data=False, **kwargs):
            return {"error": "boom"}, 503

    monkeypatch.setattr(find, "ElasticWrap", _Failed)

    with pytest.raises(catalog.Unavailable) as refusal:
        find.search(find.parse_params({"q": "cam"}))

    assert "503" in str(refusal.value)


def test_the_count_carries_its_relation(monkeypatch):
    class _Answered:
        def __init__(self, path):
            self.path = path

        def post(self, data=False, **kwargs):
            return {
                "hits": {
                    "total": {"value": 10000, "relation": "gte"},
                    "hits": [hit()],
                }
            }, 200

    monkeypatch.setattr(find, "ElasticWrap", _Answered)

    answer = find.search(find.parse_params({"q": "cam"}))

    assert answer["total"] == 10000
    assert answer["relation"] == "gte"
    assert answer["pages"] is None  # a floor cannot produce a page count
    assert answer["rows"][0]["youtube_id"] == "aaa"
    assert answer["rows"][0]["has_transcript"] is True


def test_no_next_link_past_the_indexs_result_window(monkeypatch):
    """Page 201 is `from=10000`, which Elasticsearch refuses. The page must know its own
    last page, so the deepest pager never offers a link whose only answer is a 400."""

    class _Answered:
        def __init__(self, path):
            self.path = path

        def post(self, data=False, **kwargs):
            return {
                "hits": {
                    "total": {"value": 20000, "relation": "eq"},
                    "hits": [hit()],
                }
            }, 200

    monkeypatch.setattr(find, "ElasticWrap", _Answered)

    answer = find.search(find.parse_params({"q": "cam", "page": "200"}))

    assert answer["pages"] == 400  # the count is real: 20,000 rows at 50 a page
    assert answer["last_page"] == find.MAX_PAGE == 200
    assert answer["next_possible"] is False


# --- what the page says --------------------------------------------------------------


@pytest.mark.django_db
def test_a_gte_total_is_rendered_as_at_least(client, staff, searched):
    client.force_login(staff)
    searched["answer"] = page_of(
        total=10000, relation="gte", page=2, pages=None, next_possible=True
    )

    body = text(client.get(url(q="cam", page=2)))

    assert "at least 10000" in body
    assert "page 2 of" not in body  # a floor is not a total


@pytest.mark.django_db
def test_an_exact_total_is_rendered_as_a_number(client, staff, searched):
    client.force_login(staff)
    searched["answer"] = page_of(total=120, page=2, pages=3, next_possible=True)

    body = text(client.get(url(q="cam", page=2)))

    assert "120 videos" in body
    assert "page 2 of 3" in body
    assert "at least" not in body


@pytest.mark.django_db
def test_zero_hits_says_so_and_offers_the_next_step(client, staff, searched):
    client.force_login(staff)
    searched["answer"] = page_of(rows=[], total=0, pages=1)

    body = text(client.get(url(q="cam", has="transcript")))

    assert "Nothing in the archive matched" in body
    assert "cam" in body  # the terms are echoed back
    assert "without the transcript or type filter" in body  # the next useful action
    assert "<table" not in body


@pytest.mark.django_db
def test_an_index_that_does_not_answer_is_a_503_not_an_empty_table(
    client, staff, searched
):
    client.force_login(staff)
    searched["answer"] = catalog.Unavailable(
        "the index did not answer for this search (status 503)"
    )

    response = client.get(url(q="cam"))

    assert response.status_code == 503
    body = text(response)
    assert "did not answer" in body
    assert "<table" not in body  # an empty table reads as "nothing matched"
    assert "Nothing in the archive matched" not in body


@pytest.mark.django_db
def test_an_empty_box_explains_what_can_be_searched_and_does_not_query(
    client, staff, monkeypatch
):
    def must_not_run(params):
        raise AssertionError("an empty search must not reach the index")

    monkeypatch.setattr(find, "search", must_not_run)
    client.force_login(staff)

    response = client.get(reverse("ui:find"))
    body = text(response)

    assert response.status_code == 200
    assert "Type a word or two" in body
    assert "descriptions" in body and "channel names" in body
    assert "What this searches" in body  # the rail is there too
    assert "<table" not in body  # not a blank result table


@pytest.mark.django_db
def test_a_row_links_to_the_video_and_the_channel_and_shows_its_dates(
    client, staff, searched
):
    client.force_login(staff)
    searched["answer"] = page_of(
        rows=find.rows(
            [
                hit(),
                hit(
                    video_id="bbb",
                    title="A short with no words",
                    subtitles=[],
                    player={"duration": None},
                ),
            ]
        ),
        total=2,
    )

    body = text(client.get(url(q="cam")))

    assert "Degreeing a cam" in body
    assert reverse("ui:video", kwargs={"video_id": "aaa"}) in body
    assert reverse("ui:channel", kwargs={"channel_id": "UC123"}) in body
    assert "1m 40s" in body  # the duration filter, not raw seconds
    assert "2024-05-10" in body  # epochdate: date_downloaded is an epoch int
    assert "no transcript" in body  # the badge on the row that has none
    assert '<span class="badge ignore">no transcript</span>' in body


@pytest.mark.django_db
def test_paging_links_carry_the_search_to_the_next_page(client, staff, searched):
    client.force_login(staff)
    searched["answer"] = page_of(total=120, page=2, pages=3, next_possible=True)

    body = text(client.get(url(q="cam", sort="views", has="transcript", page=2)))

    assert "q=cam" in body
    assert "sort=views" in body
    assert "has=transcript" in body
    assert "page=3" in body  # next
    # Page 1 is the default, so the previous link leaves it out rather than saying it:
    # find/?q=cam&sort=views&has=transcript is page 1.
    assert "page=1" not in body
    assert 'class="off"' not in body  # both ends are live at page 2 of 3


@pytest.mark.django_db
def test_the_page_says_where_the_index_stops_instead_of_a_dead_next_link(
    client, staff, searched
):
    client.force_login(staff)
    searched["answer"] = page_of(total=20000, page=200, pages=400, next_possible=False)

    body = text(client.get(url(q="cam", page=200)))

    assert 'class="off">next' in body  # no link that would only produce a 400
    assert "will not open a page past" in body
    assert "page 200 of 400" in body  # the count is still stated in full


@pytest.mark.django_db
def test_the_view_asks_for_the_filters_in_the_address(client, staff, searched):
    client.force_login(staff)

    client.get(url(q="cam timing", sort="views", has="none", type="shorts"))

    asked = searched["params"][-1]
    assert asked["q"] == "cam timing"
    assert asked["sort"] == "views"
    assert asked["has"] == "none"
    assert asked["type"] == "shorts"


@pytest.mark.django_db
def test_no_template_comment_or_script_leaks_onto_the_page(client, staff, searched):
    client.force_login(staff)

    body = text(client.get(url(q="cam")))

    assert "{%" not in body
    assert "{#" not in body
    assert "<script" not in body


@pytest.mark.django_db
def test_anonymous_visitors_are_sent_to_the_login(client):
    response = client.get(reverse("ui:find"))

    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/?next=")


# --- exact phrase (upstream #658) -----------------------------------------------------


def test_exact_turns_the_words_into_one_phrase_clause():
    """`exact=1` is a phrase, not a bag: one clause, `type: phrase`, title and description.

    It is narrower than the default in both dimensions -- adjacent words and two fields
    instead of four -- because a tag list and a channel name are not sentences.
    """
    params = find.parse_params({"q": "cam   timing", "exact": "1"})

    clause = find.body(params)["query"]["bool"]["must"][0]["multi_match"]

    assert clause["type"] == "phrase"
    assert clause["query"] == "cam timing"
    assert clause["fields"] == ["title^3", "description"]
    assert "operator" not in clause  # a phrase already requires every word, in order


@pytest.mark.parametrize("extra", [{}, {"exact": ""}, {"exact": "0"}])
def test_exact_is_off_unless_the_address_says_one(extra):
    params = find.parse_params({"q": "cam", **extra})

    assert params["exact"] is False
    clause = find.body(params)["query"]["bool"]["must"][0]["multi_match"]
    assert clause["type"] == "best_fields"
    assert clause["fields"] == find.TERM_FIELDS


@pytest.mark.django_db
def test_the_page_names_the_mode_it_searched_in(client, staff, searched):
    client.force_login(staff)

    exact = text(client.get(url(q="cam timing", exact=1)))
    loose = text(client.get(url(q="cam timing")))

    assert "as an exact phrase" in exact
    assert 'value="1" selected' in exact  # the control shows the mode it is in
    assert "as an exact phrase" not in loose
    assert "all words" in loose


@pytest.mark.django_db
def test_the_pager_keeps_the_exact_mode_and_the_sort(client, staff, searched):
    """A page two that drops `exact` is a wider search wearing the same words."""
    client.force_login(staff)
    searched["answer"] = page_of(total=120, page=2, pages=3, next_possible=True)

    body = text(client.get(url(q="cam timing", exact=1, sort="duration", page=2)))

    assert "exact=1" in body
    assert "sort=duration" in body
    assert "page=3" in body


def test_the_pager_address_leaves_the_off_state_out():
    on = find.parse_params({"q": "cam timing", "exact": "1"})
    off = find.parse_params({"q": "cam timing"})

    assert "exact=1" in find.query_string(on, page=2)
    assert "exact" not in find.query_string(off)


# --- sorting --------------------------------------------------------------------------


def test_duration_order_is_longest_first_on_the_player_field():
    clause = find.body(find.parse_params({"q": "cam", "sort": "duration"}))["sort"][0]

    assert list(clause) == ["player.duration"]  # seconds, a long
    assert clause["player.duration"]["order"] == "desc"
    # Unmapped on the day the field is missing from the mapping; without this the whole
    # request is a 400 that reads as "nothing matched".
    assert clause["player.duration"]["unmapped_type"] == "long"


def test_size_order_is_biggest_first_on_media_size():
    clause = find.body(find.parse_params({"q": "cam", "sort": "size"}))["sort"][0]

    assert list(clause) == ["media_size"]  # bytes, a long
    assert clause["media_size"]["order"] == "desc"
    assert clause["media_size"]["unmapped_type"] == "long"


def test_views_declares_its_type_too_because_a_document_may_not_carry_it():
    clause = find.body(find.parse_params({"q": "cam", "sort": "views"}))["sort"][0]

    assert clause["stats.view_count"]["unmapped_type"] == "long"


def test_every_sort_ends_on_the_same_stable_tiebreak():
    """Paging is only repeatable if two hits that tie can never swap places."""
    for sort in find.SORTS:
        clauses = find.body(find.parse_params({"q": "cam", "sort": sort}))["sort"]
        assert clauses, sort
        assert clauses[-1] == {"youtube_id": {"order": "asc"}}, sort


@pytest.mark.django_db
def test_the_page_says_which_order_it_is_in(client, staff, searched):
    client.force_login(staff)

    biggest = text(client.get(url(q="cam", sort="size")))
    default = text(client.get(url(q="cam")))

    assert "sorted by biggest file first" in biggest
    assert "sorted by best match" in default


@pytest.mark.django_db
def test_a_sort_this_page_does_not_have_is_a_400_naming_it_and_the_alternatives(
    client, staff, searched
):
    client.force_login(staff)

    response = client.get(url(q="cam", sort="length"))
    body = text(response)

    assert response.status_code == 400
    assert "length" in body
    assert "duration" in body  # says what it could have used


# --- robustness: a row never disappears for a missing field (#1224) --------------------


def test_a_document_missing_every_optional_field_is_still_a_row():
    shaped = find.rows([{"_id": "zzz", "_source": {}}])

    assert len(shaped) == 1
    row = shaped[0]
    assert row["youtube_id"] == "zzz"
    assert row["title"] == "(no title)"
    assert row["duration"] is None
    assert row["size_text"] == "unknown"
    assert row["channel_text"] == "channel unknown"
    assert row["has_transcript"] is False


def test_a_channel_with_an_id_but_no_name_is_named_by_the_id():
    row = find.rows([hit(channel={"channel_id": "UC999"})])[0]

    assert row["channel_text"] == "channel UC999"
    assert row["channel_id"] == "UC999"  # the id is still a link


@pytest.mark.django_db
def test_a_row_with_no_title_name_length_or_size_still_renders(client, staff, searched):
    client.force_login(staff)
    searched["answer"] = page_of(
        rows=find.rows([{"_id": "zzz", "_source": {}}]), total=1
    )

    body = text(client.get(url(q="cam")))

    assert "<table" in body
    assert '<td class="col-title">' in body  # the row is there, not only the header
    assert "(no title)" in body
    assert "channel unknown" in body
    assert "length unknown" in body
    assert ">unknown<" in body  # the size column, not a blank cell and not 0 B


# --- the byte formatter ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value,shown",
    [
        (0, "0 B"),
        (999, "999 B"),
        (1024, "1.0 KB"),
        (1_048_575, "1.0 MB"),  # 1023.999 KB would name a number that belongs to MB
        (1_610_612_736, "1.5 GB"),
        (None, "unknown"),
    ],
)
def test_the_byte_formatter_says_what_it_measures(value, shown):
    assert find.human_size(value) == shown


def test_a_row_shows_its_size_in_words():
    row = find.rows([hit(media_size=1_610_612_736)])[0]

    assert row["size_text"] == "1.5 GB"
    # The raw number is kept: the sort key and any later formatting read it, not the words.
    assert row["media_size"] == 1_610_612_736


# --- the channel fallback (docs/UI-FIXES.md section 2) ---------------------------------


def channel_doc(name="TEAM PHY6", channel_id="UCNSPASmqL0ySQlhZ4Q1ys5Q"):
    return {
        "channel_id": channel_id,
        "channel_name": name,
        "channel_thumb_url": "https://yt3.example/avatar.png",
        "channel_views": 0,
        "channel_subs": 0,
        "channel_description": "",
        "channel_active": True,
    }


@pytest.fixture
def es_calls(monkeypatch):
    """Every cluster call recorded as (path, body), answered from a list in order.

    Same convention as the stubs above: a fake cluster would re-assert Elasticsearch's
    own behaviour, but the fallback is ours to test -- how many calls it costs and what
    it asks for are the facts.
    """
    calls = {"posts": [], "answers": []}

    class _Recorded:
        def __init__(self, path):
            self.path = path

        def post(self, data=False, **kwargs):
            calls["posts"].append((self.path, data))
            if not calls["answers"]:
                return {
                    "hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}
                }, 200
            answer = calls["answers"].pop(0)
            if isinstance(answer, tuple):
                return answer  # (data, status)
            return answer, 200

    monkeypatch.setattr(find, "ElasticWrap", _Recorded)
    return calls


def test_the_fallback_query_strips_spaces_and_case_from_the_typed_text():
    body = find.channel_fallback_body("  TEAM   PHY6  ")

    term = body["query"]["term"]["channel_name_stripped"]
    assert term == "teamphy6"
    script = body["runtime_mappings"]["channel_name_stripped"]["script"]["source"]
    # The runtime field strips the stored name the same way, against the `.keyword`
    # multifield: the text field itself cannot be read per-document (no fielddata).
    assert "channel_name.keyword" in script
    assert "channel_name_stripped" in body["query"]["term"]
    assert body["_source"] == find.CHANNEL_MATCH_FIELDS


def test_a_search_that_found_rows_never_pays_for_the_fallback(monkeypatch):
    """One cluster call, the video index: the script pass is only for the empty case."""

    class _Answered:
        def __init__(self, path):
            self.path = path

        def post(self, data=False, **kwargs):
            return {
                "hits": {"total": {"value": 2, "relation": "eq"}, "hits": [hit()]}
            }, 200

    asked = []

    def must_not_run(q):
        asked.append(q)
        raise AssertionError("a search with rows must not consult the channel index")

    monkeypatch.setattr(find, "ElasticWrap", _Answered)
    monkeypatch.setattr(find, "channel_match", must_not_run)

    answer = find.search(find.parse_params({"q": "cam"}))

    assert answer["total"] == 2
    assert answer["channel_match"] is None  # consulted never, matched never
    assert not asked


def test_zero_hits_resolves_teamphy6_through_the_fallback(es_calls):
    """The channel is indexed as `TEAM PHY6` (tokens: team, phy6); the typed text is one
    token. The term search answers zero, then the fallback asks the channel index once,
    space-stripped, and the page learns a channel matched."""
    es_calls["answers"] = [
        {"hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}},
        {
            "hits": {
                "total": {"value": 1, "relation": "eq"},
                "hits": [{"_id": "UCNSPASmqL0ySQlhZ4Q1ys5Q", "_source": channel_doc()}],
            }
        },
    ]

    answer = find.search(find.parse_params({"q": "teamphy6"}))

    paths = [path for path, _ in es_calls["posts"]]
    assert paths == ["ta_video/_search", "ta_channel/_search"]
    fallback = es_calls["posts"][1][1]
    assert fallback["query"]["term"]["channel_name_stripped"] == "teamphy6"

    # The videos are NOT substituted for: zero rows stays zero rows, and the channel is
    # carried alongside so the page can say a channel matched.
    assert answer["rows"] == []
    assert answer["total"] == 0
    assert answer["channel_match"]["channel_id"] == "UCNSPASmqL0ySQlhZ4Q1ys5Q"
    assert answer["channel_match"]["channel_name"] == "TEAM PHY6"
    assert answer["channel_match"]["thumb_url"] == "https://yt3.example/avatar.png"


def test_a_query_matching_neither_says_no_channel_matched(es_calls):
    """No rows and no channel: the result must not claim a match that did not happen."""
    es_calls["answers"] = []  # both indexes answer zero

    answer = find.search(find.parse_params({"q": "zznothing"}))

    assert answer["rows"] == []
    assert answer["total"] == 0
    assert answer["channel_match"] is None
    assert [path for path, _ in es_calls["posts"]] == [
        "ta_video/_search",
        "ta_channel/_search",
    ]


def test_a_search_with_no_terms_does_not_run_the_fallback(es_calls):
    """A transcript filter alone has no text to resolve against a channel name."""
    es_calls["answers"] = [
        {"hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}}
    ]

    answer = find.search(find.parse_params({"has": "transcript"}))

    assert [path for path, _ in es_calls["posts"]] == ["ta_video/_search"]
    assert answer["channel_match"] is None


def test_a_failing_fallback_is_a_missing_fact_not_a_failed_search(es_calls):
    """The term search already answered; an unreachable channel index must not turn
    "nothing matched" into a 503."""
    es_calls["answers"] = [
        {"hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}},
        ({"error": "boom"}, 503),
    ]

    answer = find.search(find.parse_params({"q": "teamphy6"}))

    assert answer["total"] == 0
    assert answer["channel_match"] is None


# --- a name that only matches with its spaces removed ---------------------------------


def test_a_zero_hit_search_that_matched_a_channel_shows_the_channel(
    client, staff, searched
):
    """The index stores `TEAM PHY 6`; the reader types `teamphy6`, one token, so no video
    matches. The fallback reports the channel beside the honestly-zero rows, and the page
    has to draw it -- the logic shipped successfully once with nothing rendering it.
    """
    searched["answer"] = page_of(rows=[], total=0, pages=0)
    searched["answer"]["channel_match"] = {
        "channel_id": "UCNSPASmqL0ySQlhZ4Q1ys5Q",
        "channel_name": "TEAM PHY 6",
        "thumb_url": "https://yt3.ggpht.com/x.jpg",
        "views": 1234567,
        "subs": 45600,
        "description": "",
        "active": True,
    }
    client.force_login(staff)

    body = text(client.get(url(q="teamphy6")))

    assert "Nothing in the archive matched" in body  # the rows really are zero
    assert "TEAM PHY 6" in body
    assert (
        reverse("ui:channel", kwargs={"channel_id": "UCNSPASmqL0ySQlhZ4Q1ys5Q"}) in body
    )


def test_a_zero_hit_search_without_a_channel_match_names_no_channel(
    client, staff, searched
):
    searched["answer"] = page_of(rows=[], total=0, pages=0)
    client.force_login(staff)

    body = text(client.get(url(q="zzzznothing")))

    assert "Nothing in the archive matched" in body
    assert "channel-card" not in body
