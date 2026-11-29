"""The apply half of the curation screen: token, refusals, quarantine, budget.

Layered like `test_curate.py`: `ui.src.curation`'s apply functions are tested pure (the
token's payload, the count body, the quarantine move against a temp media root with
`ElasticWrap` replaced where it is called), and the apply route is tested through the
Django test client with the same stub shape. The disk questions are answered by real files
in a tmp dir, because "reversible by a rename" is a claim about renames, not about prose.

Nothing here deletes anything, and the tests hold that line: no call in any stub answers
a write to the index, every moved file is asserted to exist in the quarantine folder, and
the refusal tests assert the media root is untouched.
"""

import json
from pathlib import Path
import logging
import time

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.urls import include, path, reverse
from ui import urls as ui_urls
from ui.src import curation, destructive, seatbelt
from ui.src.catalog import Unavailable
from ui.urls_curate import urlpatterns as curate_patterns
from ui.views_curate import CurateApplyView

SELECTOR = {"days": "30"}


def selector_qs(**extra) -> str:
    parts = [f"{key}={value}" for key, value in SELECTOR.items()]
    parts += [f"{key}={value}" for key, value in extra.items() if value is not None]
    return "?" + "&".join(parts)


def _stub_video(request, video_id):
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
    """This module's urlconf, mounted for every test and restored after (see test_curate)."""
    monkeypatch.setattr(settings, "ROOT_URLCONF", __name__)


@pytest.fixture(autouse=True)
def _audit(caplog):
    caplog.set_level(logging.DEBUG, logger="ui.src.destructive")


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def media_root(monkeypatch, tmp_path):
    """The media root, pointed at a temp dir the tests can inspect afterwards."""
    monkeypatch.setattr(curation, "media_root", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def stub_index(monkeypatch):
    """`curation.ElasticWrap` replaced where it is called and counted where it is asked.

    A test installs a `handler(data) -> (data, status)`; the count re-check and the
    effect's listing both arrive here, and any call a handler does not recognise fails the
    test rather than inventing an answer.
    """
    holder = {"handler": None, "calls": []}

    class Wrap:
        def __init__(self, url):
            self.url = url

        def post(self, data=False, **kwargs):
            holder["calls"].append((self.url, data))
            if holder["handler"] is None:
                raise AssertionError(f"no handler for {self.url}: {data}")
            return holder["handler"](data)

    monkeypatch.setattr(curation, "ElasticWrap", Wrap)
    return holder


def count_and_pages(total: int, docs: list):
    """A handler that answers the count re-check, the listing reads and a preview."""

    def handler(data):
        if data.get("size") == 0:
            return {"hits": {"total": {"value": total}}}, 200
        return {"hits": {"total": {"value": total}, "hits": list(docs)}}, 200

    return handler


def doc(n: int, rel: str | None) -> dict:
    source = {"youtube_id": f"vid{n:03d}"}
    if rel is not None:
        source["media_url"] = rel
    return {"_source": source, "sort": [0, f"vid{n:03d}"]}


def make_files(root, *rels: str) -> list:
    paths = []
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"media")
        paths.append(str(path))
    return paths


def mint(params: dict, count: int, now: float | None = None) -> str:
    """A token exactly the preview would mint for this selector and count."""
    return destructive.issue_token(
        curation.ACTION, curation.effect_payload(params, count), now=now
    )


def records(caplog, outcome: str | None = None) -> list:
    """The audit lines (as JSON), optionally only those with the given outcome."""
    lines = [record for record in caplog.records if record.name == "ui.src.destructive"]
    if outcome is None:
        return lines
    return [
        record
        for record in lines
        if json.loads(record.getMessage()).get("outcome") == outcome
    ]


# --- the token the preview mints (pure) -------------------------------------------------


def test_the_token_is_bound_to_the_normalised_selector_and_the_count():
    params = curation.parse_selector(SELECTOR)

    payload = curation.effect_payload(params, 120)
    assert payload == {
        "selector": {
            "channel": "",
            "channel_is_id": False,
            "days": 30,
            "watched": None,
            "transcript": "any",
            "min_duration": None,
        },
        "count": 120,
    }
    # The same address always yields the same identity, and the count is inside it.
    assert curation.effect_payload(curation.parse_selector(SELECTOR), 120) == payload
    assert curation.effect_payload(params, 3) != curation.effect_payload(params, 400)


def test_the_count_body_asks_only_the_question_the_token_is_verified_against():
    body = curation.count_body(curation.parse_selector(SELECTOR), now=1_000_000)

    assert body["size"] == 0
    assert body["track_total_hits"] is True
    assert "aggs" not in body and "_source" not in body
    assert (
        body["query"]
        == curation.body(curation.parse_selector(SELECTOR), now=1_000_000)["query"]
    )


def test_the_listing_body_carries_only_what_a_move_needs():
    body = curation.page_body(curation.parse_selector(SELECTOR), 200, now=1_000_000)

    assert body["size"] == curation.QUARANTINE_PAGE == 200
    assert body["_source"] == ["youtube_id", "media_url"]
    assert "search_after" not in body
    paged = curation.page_body(
        curation.parse_selector(SELECTOR), 200, search_after=[5, "x"], now=1_000_000
    )
    assert paged["search_after"] == [5, "x"]


# --- the quarantine move (disk, with the index stubbed) ---------------------------------


def test_a_confirmed_effect_moves_files_keeps_their_names_and_writes_a_manifest(
    media_root, stub_index
):
    made = make_files(media_root, "UCa/vid001.mp4", "UCa/vid002.mp4")
    stub_index["handler"] = count_and_pages(
        2, [doc(1, "UCa/vid001.mp4"), doc(2, "UCa/vid002.mp4")]
    )
    params = curation.parse_selector(SELECTOR)

    outcome = curation.quarantine_effect(
        params, root=str(media_root), now=1_700_000_000
    )

    assert [entry["video_id"] for entry in outcome["moved"]] == ["vid001", "vid002"]
    for entry, original in zip(outcome["moved"], made):
        assert entry["from"] == original
        assert outcome["dir"] in entry["to"]  # the file survives, under a new parent
    assert not any(media_root.joinpath("UCa").glob("*.mp4"))
    kept = sorted(p.name for p in Path(outcome["dir"]).rglob("*.mp4"))
    assert kept == ["vid001.mp4", "vid002.mp4"]

    manifest = json.loads((Path(outcome["dir"]) / curation.MANIFEST_NAME).read_text())
    assert manifest["action"] == curation.ACTION
    assert manifest["moved"] == outcome["moved"]
    assert manifest["skipped"] == []
    # One dated folder, found by its name; restoring is a rename back per the manifest.
    assert Path(outcome["dir"]).parent.name == curation.QUARANTINE_DIRNAME
    assert Path(outcome["dir"]).name.startswith("curate-")


def test_an_index_write_is_never_asked_for(media_root, stub_index):
    """The effect is a rename: every URL it touches is a search, none is a write."""
    make_files(media_root, "UCa/vid001.mp4")
    stub_index["handler"] = count_and_pages(1, [doc(1, "UCa/vid001.mp4")])

    curation.quarantine_effect(
        curation.parse_selector(SELECTOR), root=str(media_root), now=1_700_000_000
    )

    assert stub_index["calls"]
    for url, _data in stub_index["calls"]:
        assert url.endswith("ta_video/_search")


def test_a_missing_media_file_is_skipped_with_a_reason_and_never_fatal(
    media_root, stub_index
):
    make_files(media_root, "UCa/vid002.mp4")  # vid001's file is simply not there
    stub_index["handler"] = count_and_pages(
        2, [doc(1, "UCa/vid001.mp4"), doc(2, "UCa/vid002.mp4")]
    )

    outcome = curation.quarantine_effect(
        curation.parse_selector(SELECTOR), root=str(media_root), now=1_700_000_000
    )

    assert [entry["video_id"] for entry in outcome["moved"]] == ["vid002"]
    assert len(outcome["skipped"]) == 1
    assert "no file" in outcome["skipped"][0]["reason"]
    manifest = json.loads((Path(outcome["dir"]) / curation.MANIFEST_NAME).read_text())
    assert manifest["skipped"] == outcome["skipped"]


def test_a_document_without_a_media_url_is_skipped(media_root, stub_index):
    stub_index["handler"] = count_and_pages(1, [doc(1, None)])

    outcome = curation.quarantine_effect(
        curation.parse_selector(SELECTOR), root=str(media_root), now=1_700_000_000
    )

    assert outcome["moved"] == []
    assert "no media_url" in outcome["skipped"][0]["reason"]


def test_a_second_apply_at_the_same_second_does_not_overwrite(media_root, stub_index):
    """A fresh folder per run: a rename must never land on an existing file."""
    make_files(media_root, "UCa/vid001.mp4", "UCa/vid002.mp4")
    stub_index["handler"] = count_and_pages(1, [doc(1, "UCa/vid001.mp4")])
    params = curation.parse_selector(SELECTOR)

    first = curation.quarantine_effect(params, root=str(media_root), now=1_700_000_000)
    (media_root / "UCa" / "vid002.mp4").write_bytes(b"media")
    stub_index["handler"] = count_and_pages(1, [doc(2, "UCa/vid002.mp4")])
    second = curation.quarantine_effect(params, root=str(media_root), now=1_700_000_000)

    assert first["dir"] != second["dir"]
    assert Path(second["dir"]).exists()
    assert (Path(second["dir"]) / "UCa" / "vid002.mp4").read_bytes() == b"media"


def test_paging_walks_every_match_with_search_after(media_root, stub_index):
    # The page size is a parameter, not a module constant to reach into: two documents per
    # page makes the second page real, and the production default (200) still governs.
    page_size = 2
    make_files(media_root, "UCa/vid001.mp4", "UCa/vid002.mp4", "UCb/vid003.mp4")
    pages = [
        [doc(1, "UCa/vid001.mp4"), doc(2, "UCa/vid002.mp4")],
        [doc(3, "UCb/vid003.mp4")],
    ]

    def handler(data):
        if data.get("size") == 0:
            return {"hits": {"total": {"value": 3}}}, 200
        if "search_after" in data:
            assert data["search_after"] == [0, "vid002"]
            return {"hits": {"hits": pages[1]}}, 200
        return {"hits": {"hits": pages[0]}}, 200

    stub_index["handler"] = handler

    outcome = curation.quarantine_effect(
        curation.parse_selector(SELECTOR),
        root=str(media_root),
        now=1_700_000_000,
        page_size=page_size,
    )

    assert len(outcome["moved"]) == 3
    # Two listing pages and nothing else: the count re-check belongs to the route, and the
    # effect must not spend reads of its own beyond the pages it needs.
    assert len(stub_index["calls"]) == 2


def test_a_listing_that_fails_part_way_still_leaves_a_manifest(media_root, stub_index):
    """What moved before the failure is reversible: the manifest is written regardless."""
    # Two documents per page so the failure lands on the second page, which is the case that
    # matters: what already moved must still be described by a manifest.
    page_size = 2
    make_files(media_root, "UCa/vid001.mp4", "UCa/vid002.mp4")
    pages = [[doc(1, "UCa/vid001.mp4"), doc(2, "UCa/vid002.mp4")], None]

    def handler(data):
        if data.get("size") == 0:
            return {"hits": {"total": {"value": 4}}}, 200
        if "search_after" in data:
            return "not json", 503  # the index died between pages
        return {"hits": {"hits": pages[0]}}, 200

    stub_index["handler"] = handler
    with pytest.raises(Unavailable):
        curation.quarantine_effect(
            curation.parse_selector(SELECTOR),
            root=str(media_root),
            now=1_700_000_000,
            page_size=page_size,
        )

    moved = sorted(media_root.joinpath("quarantine").rglob("*.mp4"))
    assert len(moved) == 2
    manifest = json.loads((moved[0].parent.parent / "manifest.json").read_text())
    assert len(manifest["moved"]) == 2


# --- the route: refusals, in order -------------------------------------------------------


def preview_url(**extra) -> str:
    return reverse("ui:curate") + selector_qs(**extra)


def apply_url(**extra) -> str:
    # The selector stays in the address; the token travels in the body, because the route is
    # POST-only -- a GET that moves media is exactly what the policy gate forbids.
    return reverse("ui:curate_apply") + selector_qs(**extra)


def post_apply(client, token: str | None = None, **extra):
    body = {} if token is None else {"confirm": token}
    return client.post(apply_url(**extra), body)


@pytest.mark.django_db
def test_the_preview_mints_a_token_for_exactly_its_own_effect(
    client, staff, stub_index
):
    stub_index["handler"] = count_and_pages(2, [])
    client.force_login(staff)

    body = client.get(preview_url()).content.decode()
    assert 'name="confirm"' in body
    token = body.split('name="confirm" value="')[1].split('"')[0]
    params = curation.parse_selector(SELECTOR)

    # The minted token proves exactly this selector and this count, and nothing wider.
    destructive.verify_token(token, curation.ACTION, curation.effect_payload(params, 2))
    with pytest.raises(destructive.DestructiveRefused):
        destructive.verify_token(
            token, curation.ACTION, curation.effect_payload(params, 400)
        )


@pytest.mark.django_db
def test_the_preview_offers_no_apply_when_the_count_is_unknown(
    client, staff, stub_index
):
    stub_index["handler"] = lambda data: ({"hits": {"total": {}}}, 200)
    client.force_login(staff)

    body = client.get(preview_url()).content.decode()

    assert 'name="confirm"' not in body
    assert "unknown" in body


@pytest.mark.django_db
def test_the_dry_run_is_the_default_and_spends_nothing(
    client, staff, stub_index, media_root, caplog
):
    stub_index["handler"] = count_and_pages(2, [])
    client.force_login(staff)

    response = post_apply(client, token=None)

    assert response.status_code == 302
    assert response["Location"] == preview_url()
    assert stub_index["calls"] == []  # no read was spent, let alone a write
    assert list(media_root.iterdir()) == []  # nothing was created either
    [line] = records(caplog, "dry-run")
    assert "no confirmation token" in line.message


@pytest.mark.django_db
def test_read_only_answers_503_names_the_refusal_and_writes_nothing(
    client, staff, stub_index, media_root, monkeypatch, caplog
):
    monkeypatch.setenv(seatbelt.FLAG, "1")
    stub_index["handler"] = count_and_pages(2, [])
    client.force_login(staff)

    response = post_apply(client, token=mint(curation.parse_selector(SELECTOR), 2))

    assert response.status_code == 503
    assert seatbelt.SENTENCE in response.content.decode()
    assert "TA_UI_READ_ONLY" in response.content.decode()
    assert stub_index["calls"] == []  # not even the count re-check was spent
    assert list(media_root.iterdir()) == []  # and nothing, anywhere, was written
    [line] = records(caplog, "refused")
    assert "read-only" in line.message


@pytest.mark.django_db
def test_a_token_for_3_videos_is_worthless_against_400(
    client, staff, stub_index, media_root, caplog
):
    stub_index["handler"] = count_and_pages(400, [])
    client.force_login(staff)

    response = post_apply(client, token=mint(curation.parse_selector(SELECTOR), 3))

    assert response.status_code == 400
    assert "does not match this effect" in response.content.decode()
    assert stub_index["calls"] == [] or stub_index["calls"][0][1]["size"] == 0
    assert list(media_root.iterdir()) == []  # refused, so nothing moved
    [line] = records(caplog, "refused")
    assert "does not match" in line.message


@pytest.mark.django_db
def test_an_expired_token_is_refused(client, staff, stub_index, media_root, caplog):
    stub_index["handler"] = count_and_pages(2, [])
    client.force_login(staff)
    stale = mint(
        curation.parse_selector(SELECTOR),
        2,
        now=time.time() - destructive.TOKEN_TTL - 60,
    )

    response = post_apply(client, token=stale)

    assert response.status_code == 400
    assert "expired" in response.content.decode()
    assert records(caplog, "refused")


@pytest.mark.django_db
def test_a_forged_token_is_refused(client, staff, stub_index, media_root):
    stub_index["handler"] = count_and_pages(2, [])
    client.force_login(staff)
    body, digest = mint(curation.parse_selector(SELECTOR), 2).rsplit(":", 1)

    response = post_apply(client, token=f"{body}:{'0' * len(digest)}")

    assert response.status_code == 400
    assert "not issued by this archive" in response.content.decode()


@pytest.mark.django_db
def test_a_count_the_index_cannot_answer_is_a_503(client, staff, stub_index):
    def handler(data):
        if data.get("size") == 0:
            return "down", 503
        raise AssertionError("the effect must not be reached")

    stub_index["handler"] = handler
    client.force_login(staff)

    response = post_apply(client, token=mint(curation.parse_selector(SELECTOR), 2))

    assert response.status_code == 503
    assert "did not answer" in response.content.decode()


@pytest.mark.django_db
def test_a_non_administrator_is_refused_before_anything_else(
    client, django_user_model, stub_index, media_root
):
    user = django_user_model.objects.create_user(name="reader", password="***")
    client.force_login(user)
    stub_index["handler"] = count_and_pages(2, [])

    response = post_apply(client, token=mint(curation.parse_selector(SELECTOR), 2))

    assert response.status_code == 403
    assert stub_index["calls"] == []
    assert list(media_root.iterdir()) == []


# --- the route: the confirmed apply -------------------------------------------------------


@pytest.mark.django_db
def test_a_confirmed_apply_moves_the_files_audits_and_re_previews(
    client, staff, stub_index, media_root, caplog
):
    made = make_files(media_root, "UCa/vid001.mp4", "UCa/vid002.mp4")
    stub_index["handler"] = count_and_pages(
        2, [doc(1, "UCa/vid001.mp4"), doc(2, "UCa/vid002.mp4")]
    )
    client.force_login(staff)

    response = post_apply(client, token=mint(curation.parse_selector(SELECTOR), 2))

    assert response.status_code == 302
    assert response["Location"] == preview_url(applied=1)
    assert not media_root.joinpath("UCa", "vid001.mp4").exists()
    quarantine = sorted(media_root.joinpath("quarantine").rglob("*.mp4"))
    assert len(quarantine) == 2
    [done] = records(caplog, "done")
    assert "token confirmed" in done.message
    assert "nothing deleted" in done.message

    # The re-preview after the move: counted after, and it says so.
    followed = client.get(response["Location"])
    assert "An apply has just run" in followed.content.decode()
    assert "Nothing has been changed" not in followed.content.decode()
    assert made  # the two original paths were created by make_files, as asserted above


@pytest.mark.django_db
def test_a_confirmed_apply_makes_at_most_one_read_before_writing(
    client, staff, stub_index, media_root, monkeypatch
):
    """The budget: the count re-check, then the effect -- nothing reads in between."""
    make_files(media_root, "UCa/vid001.mp4")
    stub_index["handler"] = count_and_pages(1, [doc(1, "UCa/vid001.mp4")])
    calls = []
    monkeypatch.setattr(
        curation,
        "quarantine_effect",
        lambda params, **kwargs: calls.append(kwargs)
        or {"dir": "d", "manifest": "m", "moved": [1], "skipped": []},
    )
    client.force_login(staff)

    response = post_apply(client, token=mint(curation.parse_selector(SELECTOR), 1))

    assert response.status_code == 302
    assert len(stub_index["calls"]) == CurateApplyView.PRE_WRITE_READS == 1
    url, body = stub_index["calls"][0]
    assert url.endswith("ta_video/_search")
    assert body["size"] == 0
    assert len(calls) == 1  # the effect ran exactly once, after the count


@pytest.mark.django_db
def test_a_failed_effect_is_audited_and_deleted_nothing(
    client, staff, stub_index, media_root, monkeypatch, caplog
):
    make_files(media_root, "UCa/vid001.mp4")
    stub_index["handler"] = count_and_pages(1, [doc(1, "UCa/vid001.mp4")])
    monkeypatch.setattr(
        curation,
        "quarantine_effect",
        lambda params, **kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )
    client.force_login(staff)

    response = post_apply(client, token=mint(curation.parse_selector(SELECTOR), 1))

    assert response.status_code == 302
    [failed] = records(caplog, "failed")
    assert "disk full" in failed.message
    assert media_root.joinpath("UCa", "vid001.mp4").exists()  # nothing was lost


@pytest.mark.django_db
def test_the_apply_route_is_auditable_as_safe_by_the_shell_policy():
    from ui.src import policy

    report = dict(policy.audit(curate_patterns, namespaced="ui"))

    # POST, because it moves media: a GET that renames files can be fired by a prefetcher
    # or a pasted URL. The policy gate is what makes that a rule rather than a convention.
    assert sorted(report["ui:curate_apply"]) == ["OPTIONS", "POST"]
    assert sorted(report["ui:curate"]) == ["GET", "HEAD", "OPTIONS"]
