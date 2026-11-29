"""`GET /v2/integrity/`, and the ways it could lie.

Pinned here:

* every section renders, and a count that moved from the baseline is shown with both
  numbers and the word `unexplained` when nothing explains it;
* the baseline being absent or malformed is a named notice, not a 500 and not zero;
* a live field the template does not know is reported, a protected field is NOT, and a
  template field absent live is reported separately;
* each of the reads can fail, and the page answers 503 naming the read while the rest
  still render;
* the gate: non-staff 403, anonymous redirect, POST 405, zero `<script>`, no `{#`.

No test reaches Elasticsearch, redis or a file: the five reads are replaced in
`ui.src.integrity` (the reads are small module functions for exactly that), and the
baseline file is a temporary file this module writes.
"""

import json
import logging
from types import ModuleType

import pytest
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui.src import integrity

pytestmark = pytest.mark.django_db

logging.disable(logging.WARNING)


def _mounted_urls():
    """The shell's URLconf with `/integrity/` mounted the way the integrator will."""
    patterns = [path("integrity/", include("ui.urls_integrity"))] + list(
        ui_urls.urlpatterns
    )
    module = ModuleType("ui_integrity_test_urls")
    module.urlpatterns = [path("v2/", include((patterns, "ui"), namespace="ui"))]
    return module


MOUNTED = _mounted_urls()


@pytest.fixture(autouse=True)
def shell(settings, monkeypatch):
    settings.TA_START = "0"
    settings.ROOT_URLCONF = MOUNTED


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def plain(django_user_model):
    return django_user_model.objects.create_user(name="guest", password="***")


BASELINE = {
    "_comment": "test baseline",
    "taken": "2026-11-29",
    "counts": {
        "ta_video": 238456,
        "ta_download": 249155,
        "ta_subtitle": 10999561,
        "ta_comment": 111438,
        "phy6_embed": 486974,
    },
}

TEMPLATE_VIDEO = {"youtube_id": {"type": "keyword"}, "title": {"type": "text"}}

LIVE_MAPPINGS = {
    "ta_video_v2": {
        "ta_video_v2": {
            "mappings": {
                "properties": {
                    "youtube_id": {"type": "keyword"},
                    "title": {"type": "text"},
                    "cue_starts": {"type": "long"},
                }
            }
        }
    },
    "ta_download_v2": {
        "ta_download_v2": {
            "mappings": {
                "properties": {
                    "youtube_id": {"type": "keyword"},
                    "phy6_parked": {"type": "boolean"},
                }
            }
        }
    },
}

LIVE_ALIASES = {
    "ta_video_v2": {"aliases": {"ta_video": {"is_write_index": True}}},
    "ta_download_v2": {"aliases": {"ta_download": {"is_write_index": True}}},
    "ta_subtitle": {"aliases": {}},
}


class Stub:
    """The reads, replaceable per test; the functions read these attributes when called."""

    def __init__(self, monkeypatch):
        self.health = ({"status": "yellow"}, 200)
        self.counts = {
            "ta_video": ({"count": 238456}, 200),
            "ta_download": ({"count": 249155}, 200),
            "ta_subtitle": ({"count": 10999561}, 200),
            "ta_comment": ({"count": 111438}, 200),
            "phy6_embed": ({"count": 486974}, 200),
        }
        self.added = {"ta_video": 0}
        self.mappings = dict(LIVE_MAPPINGS)
        self.aliases = dict(LIVE_ALIASES)
        self.alias_code = 200
        self.boom = {}
        self.baseline_file = None  # None: the committed file; else a Path to use

        monkeypatch.setattr(integrity, "health_response", lambda: self.health)
        monkeypatch.setattr(integrity, "count_response", self.count_response)
        monkeypatch.setattr(
            integrity, "count_since_response", self.count_since_response
        )
        monkeypatch.setattr(integrity, "mapping_response", self.mapping_response)
        monkeypatch.setattr(
            integrity, "aliases_response", lambda: (self.aliases, self.alias_code)
        )

    def count_response(self, index):
        if ("count", index) in self.boom:
            raise self.boom[("count", index)]
        return self.counts[index]

    def count_since_response(self, index, date_field, epoch):
        assert epoch is not None
        if ("since", index) in self.boom:
            raise self.boom[("since", index)]
        return ({"count": self.added.get(index, 0)}, 200)

    def mapping_response(self, index):
        if ("mapping", index) in self.boom:
            raise self.boom[("mapping", index)]
        return (self.mappings.get(index, {}), 200)

    def baseline(self, tmp_path, counts=None, raw=None):
        """Write the baseline this run compares against; a str raw makes it malformed."""
        target = tmp_path / "baseline.json"
        if raw is not None:
            target.write_text(raw, encoding="utf-8")
        else:
            payload = {**BASELINE, "counts": counts or BASELINE["counts"]}
            target.write_text(json.dumps(payload), encoding="utf-8")
        self.baseline_file = target
        return target


@pytest.fixture
def stub(monkeypatch, tmp_path):
    """The reads stubbed, and every test run pointed at a fresh baseline file."""
    running = Stub(monkeypatch)
    running.baseline(tmp_path)
    monkeypatch.setattr(integrity, "BASELINE_FILE", running.baseline_file)
    return running


def get(client, url=None):
    return client.get(url or reverse("ui:integrity"))


# --- the gate ------------------------------------------------------------------------


def test_anonymous_is_redirected(client):
    response = get(client)
    assert response.status_code == 302


def test_non_staff_is_refused(client, plain):
    client.force_login(plain)
    response = get(client)
    assert response.status_code == 403


def test_post_is_not_allowed(client, staff):
    client.force_login(staff)
    response = client.post(reverse("ui:integrity"))
    assert response.status_code == 405


def test_no_script_tag(client, staff):
    client.force_login(staff)
    assert b"<script" not in get(client).content.lower()


def test_no_bare_comment_markup(client, staff):
    """`{% comment %}` only: no `{#` short comment may appear in the rendered page."""
    client.force_login(staff)
    assert b"{#" not in get(client).content


# --- section 1: counts against the baseline ------------------------------------------


def test_every_section_renders(client, staff, stub):
    client.force_login(staff)
    response = get(client)
    assert response.status_code == 200
    body = response.content.decode()
    assert "Counts against the baseline" in body
    assert "Mapping drift" in body
    assert "Shards and aliases" in body
    assert "The fence" in body


def test_count_matching_baseline_says_so(client, staff, stub):
    client.force_login(staff)
    body = get(client).content.decode()
    assert "matches the baseline of 238456" in body


def test_count_moved_and_explained(client, staff, stub):
    stub.counts["ta_video"] = ({"count": 238456 + 7}, 200)
    stub.added["ta_video"] = 7
    client.force_login(staff)
    body = get(client).content.decode()
    counts = body.split("Mapping drift")[0]
    assert "238463" in counts
    assert "explained: 7 documents" in counts
    assert "unexplained:" not in counts


def test_count_moved_and_unexplained(client, staff, stub):
    stub.counts["ta_video"] = ({"count": 238500}, 200)
    stub.added["ta_video"] = 7
    client.force_login(staff)
    body = get(client).content.decode()
    assert "unexplained" in body
    assert "238500" in body
    assert "238456" in body


def test_no_percentage_in_the_counts(client, staff, stub):
    stub.counts["ta_video"] = ({"count": 230000}, 200)
    stub.added["ta_video"] = 0
    client.force_login(staff)
    body = get(client).content.decode()
    assert "%" not in body


def test_added_read_failure_names_it(client, staff, stub):
    stub.boom[("since", "ta_video")] = RuntimeError("cluster stalled")
    client.force_login(staff)
    response = get(client)
    assert response.status_code == 503
    assert "The added-since read for ta_video failed" in response.content.decode()


def test_baseline_absent_is_a_notice_not_a_500(client, staff, stub, monkeypatch):
    monkeypatch.setattr(
        integrity, "BASELINE_FILE", stub.baseline_file.parent / "nope.json"
    )
    client.force_login(staff)
    response = get(client)
    assert response.status_code == 503
    assert "the baseline file is absent" in response.content.decode()


def test_baseline_malformed_is_a_notice_not_a_500(
    client, staff, stub, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        integrity, "BASELINE_FILE", stub.baseline(tmp_path, raw="{not json at all")
    )
    client.force_login(staff)
    response = get(client)
    assert response.status_code == 503
    body = response.content.decode()
    assert "could not be read" in body


# --- section 2: mapping drift ---------------------------------------------------------


def test_live_field_missing_from_template_is_reported(client, staff, stub):
    client.force_login(staff)
    body = get(client).content.decode()
    assert "phy6_parked" in body
    assert "a reindex driven by the template would drop" in body


def test_protected_field_is_not_reported_as_drift(client, staff, stub):
    client.force_login(staff)
    body = get(client).content.decode()
    # cue_starts is live-only on ta_video and protected: fenced, never drift.
    table = body.split("Mapping drift")[1].split("Shards and aliases")[0]
    assert "fenced, not drift" in table
    assert "cue_starts" not in table.split("fenced, not drift")[0]


def test_template_field_absent_live_is_reported_separately(client, staff, stub):
    stub.mappings["ta_download_v2"] = {
        "ta_download_v2": {
            "mappings": {
                "properties": {"phy6_parked": {"type": "boolean"}},
            }
        }
    }
    client.force_login(staff)
    body = get(client).content.decode()
    assert "youtube_id" in body  # template-but-not-live, in its own column


def test_mapping_read_failure_names_it(client, staff, stub):
    stub.boom[("mapping", "ta_video_v2")] = RuntimeError("cluster stalled")
    client.force_login(staff)
    response = get(client)
    assert response.status_code == 503
    body = response.content.decode()
    assert "The ta_video_v2 mapping read failed" in body
    assert "Counts against the baseline" in body  # the rest still renders


def test_non_ta_index_is_not_measured_for_drift(client, staff, stub):
    client.force_login(staff)
    body = get(client).content.decode()
    assert (
        "phy6_embed"
        not in body.split("Mapping drift")[1].split("Shards and aliases")[0]
    )


# --- section 3: shards and aliases -----------------------------------------------------


def test_health_word_and_meaning(client, staff, stub):
    client.force_login(staff)
    body = get(client).content.decode()
    assert "yellow" in body
    assert "at least one replica is not" in body


def test_write_alias_pointing_here(client, staff, stub):
    client.force_login(staff)
    body = get(client).content.decode()
    assert "the write alias ta_video points here" in body


def test_plain_named_index_needs_no_alias(client, staff, stub):
    client.force_login(staff)
    assert "written by its own name ta_subtitle" in get(client).content.decode()


def test_missing_write_alias_is_said_in_words(client, staff, stub):
    stub.aliases["ta_video_v2"] = {"aliases": {}}
    client.force_login(staff)
    body = get(client).content.decode()
    assert "NO write alias points here" in body
    assert "the app writes to ta_video" in body


def test_health_read_failure_names_it_and_503s(client, staff, stub):
    stub.health = ({"error": "down"}, 502)
    client.force_login(staff)
    response = get(client)
    assert response.status_code == 503
    assert (
        "The Elasticsearch health read failed (status 502)" in response.content.decode()
    )


def test_alias_read_failure_names_it(client, staff, stub):
    stub.aliases = {"error": "down"}
    stub.alias_code = 503
    client.force_login(staff)
    response = get(client)
    assert response.status_code == 503
    assert "The alias read failed (status 503)" in response.content.decode()
    assert "Counts against the baseline" in response.content.decode()


# --- section 4: the fence ---------------------------------------------------------------


def test_fence_names_protected_fields_and_why(client, staff, stub):
    client.force_login(staff)
    body = get(client).content.decode()
    assert "cue_starts" in body
    assert "cue-map" in body


def test_failed_count_prints_unknown_never_zero(client, staff, stub):
    stub.boom[("count", "ta_video")] = RuntimeError("cluster stalled")
    client.force_login(staff)
    response = get(client)
    assert response.status_code == 503
    body = response.content.decode()
    assert "The ta_video count read failed" in body
    assert "live unknown" in body
