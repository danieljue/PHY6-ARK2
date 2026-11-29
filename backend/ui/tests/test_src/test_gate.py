"""The first real removals: two steps, one target, and nothing done by accident.

The five refusals this file exists to pin, in the order they would actually happen to a
person:

1. the preview is not a POST and the confirmation is not a GET, so neither a reload nor a
   bookmark can perform anything;
2. a POST with no token is refused, and the effect is never reached;
3. a token minted for one video (or one action) cannot confirm another;
4. a token minted by the preview does work, exactly once, and redirects;
5. an administrator who is not an administrator -- or nobody at all -- is stopped before
   any of it.

Plus the policy half, which is the part that outlives the templates: the audit refuses a
POST route that does not go through the gate, and refuses a route *named* as gated whose
view module never imported the gate.

No test reaches Elasticsearch: the two reads are replaced by fixtures. No test can reach a
real removal: `isolated` replaces both effect functions before any test body runs, so a
test that forgot to stub something fails on an empty list rather than on a deleted video.
"""

import re
from types import SimpleNamespace

import pytest
from django.http import HttpResponse
from django.urls import path, reverse
from django.views import View
from ui.src import catalog, destructive, gate, policy

pytestmark = pytest.mark.django_db

VIDEO_ID = "dQw4w9WgXcQ"
OTHER_ID = "0n3Th3rVid3o"
CHANNEL_ID = "UC123"

QUEUE_ROW = {
    "video_id": VIDEO_ID,
    "title": "Rebuilding a Holley carburettor",
    "channel_name": "Sloppy Mechanics",
    "channel_id": CHANNEL_ID,
    "status": "pending",
    "vid_type": "videos",
}

ARCHIVED = {
    "video_id": VIDEO_ID,
    "title": "Rebuilding a Holley carburettor",
    "channel_name": "Sloppy Mechanics",
    "channel_id": CHANNEL_ID,
    "status": "archived",
    "relative_path": f"{CHANNEL_ID}/{VIDEO_ID}.mp4",
    "path": f"/youtube/{CHANNEL_ID}/{VIDEO_ID}.mp4",
    "quarantine_path": f"/youtube/{CHANNEL_ID}/{VIDEO_ID}.mp4.deleted",
    "path_error": "",
    "present": True,
}


@pytest.fixture(autouse=True)
def start_time(settings):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis answered
    at import time; without it every response is a 500 and the test measures the harness.
    """
    settings.TA_START = "0"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """Both reads stubbed, both effects recorded. No cluster, no removal."""
    calls = SimpleNamespace(ignore=[], delete=[])
    monkeypatch.setattr(
        gate, "queue_row", lambda video_id: {**QUEUE_ROW, "video_id": video_id}
    )
    monkeypatch.setattr(
        gate, "archived_video", lambda video_id: {**ARCHIVED, "video_id": video_id}
    )
    monkeypatch.setattr(
        gate, "ignore_effect", lambda video_id: calls.ignore.append(video_id)
    )
    monkeypatch.setattr(
        gate, "delete_effect", lambda video_id: calls.delete.append(video_id)
    )
    return calls


@pytest.fixture
def staff(django_user_model):
    """`create_user` on this model takes only name and password, so staff is set after."""
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def plain(django_user_model):
    return django_user_model.objects.create_user(name="guest", password="***")


def _audit_lines(caplog) -> list:
    """Every audit line the gate wrote during this test, in order."""
    return [
        record.getMessage()
        for record in caplog.records
        if "destructive-attempt" in record.getMessage()
    ]


def _token(page: str) -> str:
    """The confirmation the preview actually put on the page."""
    found = re.search(r'name="%s" value="([^"]+)"' % destructive.FIELD_NAME, page)
    assert found, "the preview did not carry a confirmation token"
    return found.group(1)


# --- the preview says what would happen, and to what --------------------------------


def test_the_ignore_preview_names_the_row_and_the_effect(client, staff, isolated):
    client.force_login(staff)

    response = client.get(reverse("ui:gate_ignore_preview", args=[VIDEO_ID]))
    body = response.content.decode()

    assert response.status_code == 200
    assert VIDEO_ID in body
    assert QUEUE_ROW["title"] in body
    assert QUEUE_ROW["channel_name"] in body
    assert gate.IGNORE_EFFECT in body
    assert "Nothing has been changed." in body
    assert isolated.ignore == []


def test_the_delete_preview_names_the_file_that_will_be_moved(client, staff, isolated):
    client.force_login(staff)

    response = client.get(reverse("ui:gate_delete_preview", args=[VIDEO_ID]))
    body = response.content.decode()

    assert response.status_code == 200
    assert VIDEO_ID in body
    assert ARCHIVED["title"] in body
    assert ARCHIVED["path"] in body  # /youtube/UC123/dQw4w9WgXcQ.mp4
    assert ARCHIVED["quarantine_path"] in body  # ...mp4.deleted
    assert gate.DELETE_EFFECT in body
    assert isolated.delete == []


def test_a_preview_does_not_answer_a_post(client, staff, isolated):
    """A preview is a GET. Anything else is 405, and nothing is minted or performed."""
    client.force_login(staff)

    for name in ("ui:gate_ignore_preview", "ui:gate_delete_preview"):
        response = client.post(reverse(name, args=[VIDEO_ID]))
        assert response.status_code == 405, name

    assert isolated.ignore == []
    assert isolated.delete == []


def test_a_missing_row_is_a_404_and_not_a_crash(client, staff, monkeypatch):
    def gone(video_id):
        raise catalog.NotFound(f"the download queue has no row for {video_id}")

    monkeypatch.setattr(gate, "queue_row", gone)
    client.force_login(staff)

    response = client.get(reverse("ui:gate_ignore_preview", args=[VIDEO_ID]))

    assert response.status_code == 404
    assert "no row for" in response.content.decode()


# --- the refusals ------------------------------------------------------------------


def test_a_post_without_a_preview_is_refused_and_the_effect_never_runs(
    client, staff, isolated
):
    client.force_login(staff)

    for name, effect in (("ui:gate_ignore", "ignore"), ("ui:gate_delete", "delete")):
        response = client.post(reverse(name, args=[VIDEO_ID]))
        body = response.content.decode()

        assert response.status_code == 400, name
        assert "must be previewed" in body
        assert getattr(isolated, effect) == [], name


def test_a_token_for_a_different_video_is_refused(client, staff, isolated):
    """The foreign-effect case: the token is real, recent, signed by this archive, and for
    the wrong row. One id changed and the digest no longer matches."""
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_DELETE, gate.payload(OTHER_ID))

    response = client.post(
        reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
    )

    assert response.status_code == 400
    assert "does not match this effect" in response.content.decode()
    assert isolated.delete == []


def test_a_token_for_a_different_action_is_refused(client, staff, isolated):
    """Same id, same seconds, different effect: an ignore confirmation is worthless
    against a delete."""
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_IGNORE, gate.payload(VIDEO_ID))

    response = client.post(
        reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
    )

    assert response.status_code == 400
    assert isolated.delete == []


def test_an_expired_confirmation_is_refused(client, staff, isolated):
    client.force_login(staff)
    token = destructive.issue_token(
        gate.ACTION_DELETE, gate.payload(VIDEO_ID), now=1_000
    )

    response = client.post(
        reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
    )

    assert response.status_code == 400
    assert "expired" in response.content.decode()
    assert isolated.delete == []


def test_a_refusal_is_written_down(client, staff, caplog):
    client.force_login(staff)

    with caplog.at_level("WARNING"):
        client.post(reverse("ui:gate_delete", args=[VIDEO_ID]))

    lines = _audit_lines(caplog)
    assert lines, "a refused removal must leave a line"
    assert '"outcome": "refused"' in lines[-1]
    assert '"action": "video.delete"' in lines[-1]


# --- the confirmation, end to end --------------------------------------------------


def test_the_token_the_preview_shows_performs_the_ignore_once(client, staff, isolated):
    """The preview and the POST must agree on the action *and* the payload, or the digest
    fails and a correct click is refused. This takes the value off the page rather than
    minting its own, so it tests the agreement rather than the signer."""
    client.force_login(staff)
    page = client.get(reverse("ui:gate_ignore_preview", args=[VIDEO_ID]))
    token = _token(page.content.decode())

    response = client.post(
        reverse("ui:gate_ignore", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
    )

    assert response.status_code == 302
    assert response.url == reverse("ui:queue")
    assert isolated.ignore == [VIDEO_ID]


def test_the_token_the_preview_shows_performs_the_delete_once(client, staff, isolated):
    client.force_login(staff)
    page = client.get(reverse("ui:gate_delete_preview", args=[VIDEO_ID]))
    token = _token(page.content.decode())

    response = client.post(
        reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
    )

    assert response.status_code == 302
    # Back to where the video was listed, not to a page that no longer has it.
    assert response.url == reverse("ui:channel", args=[CHANNEL_ID])
    assert isolated.delete == [VIDEO_ID]


def test_the_view_asks_the_gate_about_the_action_it_previewed(
    client, staff, isolated, monkeypatch
):
    """`require_confirmation` is called with the same action name and payload shape the
    token was issued for. Pinned by a spy rather than inferred from the 302."""
    seen = []
    real = destructive.require_confirmation

    def spy(request, action, payload, ttl=destructive.TOKEN_TTL):
        seen.append((action, payload))
        return real(request, action, payload, ttl=ttl)

    monkeypatch.setattr(destructive, "require_confirmation", spy)
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_IGNORE, gate.payload(VIDEO_ID))

    response = client.post(
        reverse("ui:gate_ignore", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
    )

    assert response.status_code == 302
    assert seen == [(gate.ACTION_IGNORE, {"video_id": VIDEO_ID})]


def test_the_effect_that_ran_is_audited_as_done(client, staff, isolated, caplog):
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_DELETE, gate.payload(VIDEO_ID))

    with caplog.at_level("INFO"):
        client.post(
            reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
        )

    lines = _audit_lines(caplog)
    outcomes = [line for line in lines if '"outcome": "done"' in line]
    assert outcomes, "a removal that happened must leave a line saying so"
    assert ARCHIVED["quarantine_path"] in outcomes[-1]


def test_a_ghost_document_is_not_described_as_a_kept_file(
    client, staff, isolated, monkeypatch, caplog
):
    """An index entry whose file is already gone deletes metadata only. The record must say
    that, not claim a quarantine that did not happen."""
    monkeypatch.setattr(
        gate, "archived_video", lambda v: {**ARCHIVED, "present": False}
    )
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_DELETE, gate.payload(VIDEO_ID))

    with caplog.at_level("INFO"):
        response = client.post(
            reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
        )

    assert response.status_code == 302
    assert isolated.delete == [VIDEO_ID]
    lines = _audit_lines(caplog)
    done = [line for line in lines if '"outcome": "done"' in line]
    assert done and "metadata only" in done[-1]


def test_a_failed_effect_is_audited_and_told_to_the_operator(
    client, staff, isolated, monkeypatch, caplog
):
    def boom(video_id):
        raise RuntimeError("the index refused the update")

    monkeypatch.setattr(gate, "delete_effect", boom)
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_DELETE, gate.payload(VIDEO_ID))

    with caplog.at_level("INFO"):
        response = client.post(
            reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
        )

    assert response.status_code == 302
    lines = _audit_lines(caplog)
    assert any('"outcome": "failed"' in line for line in lines)


def test_a_video_that_vanished_before_the_click_is_never_deleted(
    client, staff, isolated, monkeypatch, caplog
):
    """A real token against a target that is gone: the effect does not run, and the attempt
    is written down as a failure rather than as a removal."""

    def gone(video_id):
        raise catalog.NotFound(f"the archive does not have a video with id {video_id}")

    monkeypatch.setattr(gate, "archived_video", gone)
    client.force_login(staff)
    token = destructive.issue_token(gate.ACTION_DELETE, gate.payload(VIDEO_ID))

    with caplog.at_level("INFO"):
        response = client.post(
            reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
        )

    assert response.status_code == 302
    assert isolated.delete == []
    lines = _audit_lines(caplog)
    assert any('"outcome": "failed"' in line for line in lines)


# --- who is allowed ----------------------------------------------------------------


def test_a_non_administrator_cannot_see_a_preview(client, plain, isolated):
    client.force_login(plain)

    for name in ("ui:gate_ignore_preview", "ui:gate_delete_preview"):
        response = client.get(reverse(name, args=[VIDEO_ID]))
        assert response.status_code == 403, name


def test_a_non_administrator_cannot_confirm_even_with_a_real_token(
    client, plain, isolated
):
    """The token is not the only lock, and the answer does not depend on guessing one."""
    client.force_login(plain)
    token = destructive.issue_token(gate.ACTION_DELETE, gate.payload(VIDEO_ID))

    response = client.post(
        reverse("ui:gate_delete", args=[VIDEO_ID]), {destructive.FIELD_NAME: token}
    )

    assert response.status_code == 403
    assert isolated.delete == []


def test_an_anonymous_request_is_sent_to_the_login_page(client):
    response = client.get(reverse("ui:gate_delete_preview", args=[VIDEO_ID]))

    assert response.status_code == 302
    assert "/v2/auth/" in response.url


# --- no scripts, anywhere ----------------------------------------------------------


def test_no_page_of_the_gate_carries_a_script(client, staff, isolated):
    client.force_login(staff)

    pages = [
        client.get(reverse("ui:gate_ignore_preview", args=[VIDEO_ID])),
        client.get(reverse("ui:gate_delete_preview", args=[VIDEO_ID])),
        client.post(reverse("ui:gate_delete", args=[VIDEO_ID])),  # the refusal page
    ]

    assert pages[2].status_code == 400
    for response in pages:
        assert "<script" not in response.content.decode()


# --- the policy half ---------------------------------------------------------------


def test_a_post_route_that_does_not_use_the_gate_is_refused():
    """The audit is what makes the allow-list a check rather than a comment: a POST route
    nobody named fails the URLconf, whether or not its author remembered this file."""

    class Forgets(View):
        http_method_names = ["post", "options"]

        def post(self, request):
            return HttpResponse("x")

    with pytest.raises(policy.PolicyViolation) as refusal:
        policy.audit(
            [path("act/forget/<str:video_id>/", Forgets.as_view(), name="gate_forget")]
        )

    assert "require_confirmation" in str(refusal.value)


def test_a_route_named_as_gated_whose_view_forgot_the_gate_fails_the_load():
    """Named in GATED_NON_SAFE is not enough. The view's module has to reach the gate, and
    this fake claims a module that does not -- the class cannot be defined here, because
    this test module imports `destructive` itself and would pass for the wrong reason.
    """
    forged = type(
        "Forgotten",
        (View,),
        {
            "__module__": "ui.tests.test_src.test_gate_without_the_gate",
            "http_method_names": ["post", "options"],
            "post": lambda self, request: HttpResponse("x"),
        },
    )

    with pytest.raises(policy.PolicyViolation, match="GATED_NON_SAFE"):
        policy.audit(
            [path("act/delete/<str:video_id>/", forged.as_view(), name="gate_delete")]
        )


def test_the_real_urlconf_lists_the_four_gate_routes_with_the_right_verbs():
    from ui import urls as ui_urls

    found = dict(ui_urls.URL_METHODS)

    assert set(found["ui:gate_ignore"]) == {"POST", "OPTIONS"}
    assert set(found["ui:gate_delete"]) == {"POST", "OPTIONS"}
    assert set(found["ui:gate_ignore_preview"]) <= {"GET", "HEAD", "OPTIONS"}
    assert set(found["ui:gate_delete_preview"]) <= {"GET", "HEAD", "OPTIONS"}
    assert "GET" not in found["ui:gate_delete"]


def test_the_gate_module_is_the_module_the_views_import():
    """The audit's proof is an identity check, so the thing it compares has to be the thing
    the views call."""
    from ui import views_gate

    assert views_gate.destructive is destructive
    assert callable(gate.ignore_effect) and callable(gate.delete_effect)
