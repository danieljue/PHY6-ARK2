"""The curation preview: the selector is pure, the page states what it counted.

Two layers, like the rest of the shell. `ui.src.curation.parse_selector`/`body`/`shape`
are pure, so the selector and the query can be asserted without a cluster; the view is
tested with `curation.fetch`'s ElasticWrap replaced by a stub that answers from canned
bodies and counts the calls, because the number of reads is a promise of this screen.

The urlconf: `ui/urls.py` does not carry the `curate/` include yet (the integrator adds
it), so this file mounts its own -- the real shell patterns plus the one new route, all
inside the `ui` namespace, which keeps every `{% url 'ui:...' %}` in the base template
resolvable. Once `ui/urls.py` includes `ui.urls_curate`, this mounting is redundant and
harmless.
"""

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui.src import catalog, curation
from ui.urls_curate import urlpatterns as curate_patterns
from ui.views_curate import CurateView


def _stub_video(request, video_id):
    """The sample table links to the player; this stub gives `{% url 'ui:video' %}` a home."""
    return HttpResponse("stub")


urlpatterns = [
    path(
        "",
        include(
            (
                list(ui_urls.urlpatterns)
                + [path("curate/", include(curate_patterns))]
                + [path("video/<str:video_id>/", _stub_video)],
                "ui",
            ),
            namespace="ui",
        ),
    )
]


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture(autouse=True)
def _own_urlconf(monkeypatch):
    """The urlconf above, mounted for every test in this file (see the module docstring).

    `monkeypatch`, not a bare assignment: an unrestored ROOT_URLCONF leaks this module's
    stub into every test that runs afterwards, which shows up as unrelated 404s dozens of
    files away -- one leak, thirty-six failures, none of them in this file.
    """
    monkeypatch.setattr(settings, "ROOT_URLCONF", __name__)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


def text(response) -> str:
    return response.content.decode().replace("&#x27;", "'")


# --- the selector (pure) ---------------------------------------------------------------


def test_an_empty_selector_means_everything():
    params = curation.parse_selector({})

    assert params["is_empty"] is True
    assert params["selector_text"] == []
    assert curation.body(params)["query"] == {"match_all": {}}


def test_a_nonsense_selector_is_also_everything():
    """Unknown keys are ignored, and they do not make the selector non-empty."""
    params = curation.parse_selector({"junk": "1", "sort": "whatever", "page": "3"})

    assert params["is_empty"] is True
    assert params["notes"] == []


def test_a_non_numeric_day_count_is_ignored_with_a_sentence():
    params = curation.parse_selector({"days": "abc"})

    assert params["days"] is None
    assert len(params["notes"]) == 1
    assert "abc" in params["notes"][0]
    assert "ignored" in params["notes"][0]
    # Ignored, not fatal: the selector is still everything.
    assert params["is_empty"] is True


def test_watched_true_is_parsed():
    params = curation.parse_selector({"watched": "true"})

    assert params["watched"] is True
    assert curation.body(params)["query"]["bool"]["must"] == [
        {"term": {"player.watched": True}}
    ]


def test_watched_false_is_the_other_half():
    params = curation.parse_selector({"watched": "false"})

    assert params["watched"] is False
    must = curation.body(params)["query"]["bool"]["must"]
    assert {"term": {"player.watched": False}} in must


def test_a_garbage_watched_value_is_a_note_not_a_clause():
    params = curation.parse_selector({"watched": "maybe"})

    assert params["watched"] is None
    assert "maybe" in params["notes"][0]


def test_a_channel_id_is_matched_exactly_and_a_name_as_a_fragment():
    by_id = curation.parse_selector({"channel": "UC_x5XG1OV2P6uZZ5FSM9Ttw"})
    assert by_id["channel_is_id"] is True
    assert {"term": {"channel.channel_id": by_id["channel"]}} in curation.body(by_id)[
        "query"
    ]["bool"]["must"]

    by_name = curation.parse_selector({"channel": "garage"})
    assert by_name["channel_is_id"] is False
    must = curation.body(by_name)["query"]["bool"]["must"]
    assert {"match": {"channel.channel_name": {"query": "garage"}}} in must


def test_the_age_filter_is_a_range_on_the_download_date():
    params = curation.parse_selector({"days": "30"})

    clause = curation.body(params, now=1_000_000)["query"]["bool"]["must"][0]["range"]
    assert clause["date_downloaded"]["lt"] == 1_000_000 - 30 * 86_400


def test_the_age_filter_sends_a_whole_number_of_seconds_and_says_so():
    """A float here is a live 503: 1.7644e9 is parsed as epoch_millis and rejected.

    The stubbed index in every other test in this file accepts any JSON, which is exactly
    why this one asserts the shape of the value rather than only its arithmetic.
    """
    params = curation.parse_selector({"days": "365"})

    clause = curation.body(params, now=1_764_417_701.198)["query"]["bool"]["must"][0][
        "range"
    ]["date_downloaded"]
    assert isinstance(clause["lt"], int)
    assert clause["lt"] == int(1_764_417_701.198 - 365 * 86_400)
    assert clause["format"] == "epoch_second"


def test_missing_transcript_is_a_must_not_on_the_subtitles_field():
    clause = curation.body(curation.parse_selector({"transcript": "missing"}))["query"][
        "bool"
    ]
    assert {"exists": {"field": "subtitles.name"}} in clause["must_not"]
    assert "must" not in clause


def test_min_duration_is_a_range_clause_because_the_field_is_mapped():
    params = curation.parse_selector({"min_duration": "600"})

    clause = curation.body(params)["query"]["bool"]["must"][0]["range"]
    assert clause["player.duration"]["gte"] == 600


def test_the_sample_is_fifty_rows_in_the_body_not_in_the_view():
    body = curation.body(curation.parse_selector({"days": "7"}))

    assert body["size"] == curation.SAMPLE_SIZE == 50
    assert body["track_total_hits"] is True  # the true total travels with the sample


# --- the shaping (pure) ----------------------------------------------------------------


def bucket(key, name, videos, size_bytes):
    return {
        "key": key,
        "doc_count": videos,
        "media_size_sum": {"value": size_bytes},
        "sized": {"value": videos},
        "name": {"hits": {"hits": [{"_source": {"channel": {"channel_name": name}}}]}},
    }


def answer(total=120, hits=(), buckets=(), size_bytes=240_000_000):
    """3 channels / 120 docs shaped as the one search answers them: 228.9 MB in total."""
    return {
        "hits": {"total": {"value": total, "relation": "eq"}, "hits": list(hits)},
        "aggregations": {
            "channels": {"buckets": list(buckets)},
            "total_size": {"value": size_bytes},
            "sized": {"value": total},
        },
    }


def doc(n):
    return {
        "_id": f"vid{n:03d}",
        "_source": {
            "youtube_id": f"vid{n:03d}",
            "title": f"Rebuild {n}",
            "vid_type": "videos",
            "subtitles": [],
            "player": {"duration": 600 + n, "duration_str": "10m 40s"},
            "date_downloaded": 1715376165 - n * 3600,
            "channel": {"channel_id": "UCalpha", "channel_name": "Alpha Garage"},
        },
    }


def test_the_total_and_the_bytes_come_from_one_response():
    shaped = curation.shape(
        answer(
            buckets=[
                bucket("UCalpha", "Alpha Garage", 60, 120_000_000),
                bucket("UCbeta", "Beta Works", 40, 80_000_000),
                bucket("UCgamma", "Gamma Motors", 20, 40_000_000),
            ]
        )
    )

    assert shaped["total_text"] == "120"
    assert shaped["bytes_text"] == "228.9 MB"
    assert [row["channel_id"] for row in shaped["channels"]] == [
        "UCalpha",
        "UCbeta",
        "UCgamma",
    ]
    assert shaped["channels"][0]["videos_text"] == "60"


def test_bytes_without_a_measured_sum_are_size_unknown():
    shaped = curation.shape({"hits": {"total": {"value": 5}, "hits": []}})

    assert shaped["bytes_text"] == "size unknown"


def test_a_partial_size_sum_is_a_floor():
    stub = answer(total=10, size_bytes=12)
    stub["aggregations"]["sized"] = {"value": 6}  # only half the matches carry a size

    assert curation.shape(stub)["bytes_text"] == "at least 12 B"


# --- the page --------------------------------------------------------------------------


@pytest.fixture
def stub_index(monkeypatch):
    """`curation.ElasticWrap` replaced where it is called and counted where it is asked."""
    holder = {"answered": None, "status": 200, "calls": []}

    class Wrap:
        def __init__(self, url):
            self.url = url

        def post(self, data=False, **kwargs):
            holder["calls"].append((self.url, data))
            if isinstance(holder["answered"], Exception):
                raise holder["answered"]
            return holder["answered"], holder["status"]

    monkeypatch.setattr(curation, "ElasticWrap", Wrap)
    return holder


def canned():
    """3 channels / 120 docs, with the 50-row sample out of the 120."""
    return answer(
        buckets=[
            bucket("UCalpha", "Alpha Garage", 60, 120_000_000),
            bucket("UCbeta", "Beta Works", 40, 80_000_000),
            bucket("UCgamma", "Gamma Motors", 20, 40_000_000),
        ],
        hits=[doc(n) for n in range(50)],
    )


@pytest.mark.django_db
def test_the_page_states_the_counts_the_bytes_and_the_breakdown(
    client, staff, stub_index
):
    stub_index["answered"] = canned()
    client.force_login(staff)

    response = client.get(reverse("ui:curate"))
    assert response.status_code == 200, response.status_code
    body = text(response)

    assert "120 matching videos" in body
    assert "228.9 MB" in body
    assert "Alpha Garage" in body and "Beta Works" in body and "Gamma Motors" in body
    assert "60" in body and "40" in body and "20" in body  # the per-channel counts
    assert body.count('class="col-title">') == 50  # the sample, capped at 50
    assert "the first 50" in body  # ... and the cap is stated beside the true total


@pytest.mark.django_db
def test_the_preview_writes_nothing_and_its_only_form_is_the_gated_apply(
    client, staff, stub_index
):
    """The read-only claim, restated for a page that now carries an apply affordance.

    This used to assert that the page contained no form and no button at all, which was a
    proxy for "cannot write". The proxy became false the moment the apply form arrived, while
    the property it stood for is still required -- so the test now states the property: the
    preview page itself writes nothing, and any form on it posts to the gated apply route
    carrying a minted confirmation. A form aimed anywhere else, or a link that moved media,
    would break it.
    """
    stub_index["answered"] = canned()
    client.force_login(staff)

    whole = text(client.get(reverse("ui:curate") + "?days=30&watched=false"))
    # The page's own markup only: the shell's nav adds a sign-out form to every page, and
    # including it here would make "the only form is the gated apply" untrue for a reason
    # that has nothing to do with this screen.
    start, end = whole.find("<main"), whole.find("</main>")
    body = whole[start:end] if start != -1 and end != -1 else whole

    assert "Nothing has been changed" in body
    assert "<script" not in body

    assert body.count("<form") <= 1
    if "<form" in body:
        form = body[body.index("<form") : body.index("</form>")]
        assert 'method="post"' in form.lower()
        assert reverse("ui:curate_apply") in form
        assert 'name="confirm"' in form
        # No link to the apply route: a GET that moves files is what this replaced.
        assert f'<a href="{reverse("ui:curate_apply")}' not in body


@pytest.mark.django_db
def test_a_get_to_the_apply_route_is_refused(client, staff, stub_index):
    """The verb is part of the guard: only a submitted form moves media."""
    stub_index["answered"] = canned()
    client.force_login(staff)

    response = client.get(reverse("ui:curate_apply") + "?days=30")

    assert response.status_code == 405


@pytest.mark.django_db
def test_an_empty_selector_says_so_and_shows_the_totals(client, staff, stub_index):
    stub_index["answered"] = canned()
    client.force_login(staff)

    body = text(client.get(reverse("ui:curate") + "?junk=1"))

    assert "everything the archive holds" in body
    assert "120 matching videos" in body  # the totals, not a refusal


@pytest.mark.django_db
def test_a_bad_day_count_renders_with_its_sentence_not_a_500(client, staff, stub_index):
    stub_index["answered"] = canned()
    client.force_login(staff)

    response = client.get(reverse("ui:curate") + "?days=abc")

    assert response.status_code == 200
    assert "abc" in text(response)
    assert "ignored" in text(response)


@pytest.mark.django_db
def test_the_view_issues_exactly_the_one_read_it_claims(client, staff, stub_index):
    stub_index["answered"] = canned()
    client.force_login(staff)

    response = client.get(reverse("ui:curate") + "?channel=garage&days=30")

    assert response.status_code == 200
    assert len(stub_index["calls"]) == CurateView.READS == 1
    url, body = stub_index["calls"][0]
    assert url.endswith("ta_video/_search")
    assert body["size"] == 50
    assert "aggs" in body  # sample and breakdown travel together, one read


@pytest.mark.django_db
def test_an_unreachable_index_is_a_503_not_an_empty_table(
    client, staff, stub_index, monkeypatch
):
    stub_index["answered"] = catalog.Unavailable("the index did not answer")
    client.force_login(staff)

    response = client.get(reverse("ui:curate"))

    assert response.status_code == 503
    assert "did not answer" in text(response)
    assert "<table" not in text(response)


@pytest.mark.django_db
def test_anonymous_visitors_are_sent_to_the_login(client):
    response = client.get(reverse("ui:curate"))

    assert response.status_code == 302


@pytest.mark.django_db
def test_a_sample_row_links_to_the_player(client, staff, stub_index):
    stub_index["answered"] = canned()
    client.force_login(staff)

    body = text(client.get(reverse("ui:curate")))

    assert "/video/vid000/" in body  # the stubbed player route
    assert "no transcript" in body
