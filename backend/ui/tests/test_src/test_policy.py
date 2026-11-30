"""The shell's route policy, checked against the real URLconf.

The operator's condition for building this UI was extra protection against accidental
deletion. A promise in a document is not protection; this is: the app refuses to load a
URLconf that contains a verb the policy has not named, and these tests pin both halves --
the routes that exist today, and that the check actually fails when a destructive one
appears.
"""

import pytest
from django.http import HttpResponse
from django.urls import path
from django.views import View
from ui import urls as ui_urls
from ui.src import policy

SAFE = {"GET", "HEAD", "OPTIONS"}
POST_ONLY = {"POST", "OPTIONS"}
#: A view that renders a page and also accepts one write: the settings screen is readable
#: (GET) and writable (POST), so its method set is the union rather than either half.
SAFE_PLUS_POST = SAFE | {"POST"}

#: Every route the shell answers, and exactly what it answers to. This is a closed set on
#: purpose: a new route has to be added here, which means someone has to think about it.
EXPECTED_ROUTES = {
    "ui:home": SAFE,
    "ui:queue": SAFE,
    "ui:queue_auto": POST_ONLY,
    "ui:queue_download": POST_ONLY,
    # The bulk actions: one POST address for the selection and the page.
    "ui:queue_bulk": POST_ONLY,
    # The live progress read: one GET, JSON, no-store, staff only. It changes
    # nothing, so SAFE is the whole claim.
    "ui:queue_live": SAFE,
    "ui:video": SAFE,
    "ui:video_transcribe": POST_ONLY,
    "ui:channel": SAFE,
    "ui:find": SAFE,
    "ui:words": SAFE,
    "ui:library": SAFE,
    "ui:asr": SAFE,
    "ui:asr_settings": SAFE_PLUS_POST,
    "ui:continue": SAFE,
    "ui:status": SAFE,
    # The durable log, in the tail: one file read, no index read, nothing written.
    "ui:logs": SAFE,
    "ui:integrity": SAFE,
    # Two read-only screens: posture measures the container's own exposure, curate
    # enumerates what a selector would touch and changes nothing. SAFE is the whole claim.
    "ui:posture": SAFE,
    "ui:curate": SAFE,
    "ui:transcript_vtt": SAFE,
    "ui:transcript_srt": SAFE,
    "ui:transcript_txt": SAFE,
    # The archive's own poster cache, served read-only: one cached file per request,
    # no index read, nothing written. GET is the whole claim.
    "ui:thumb": SAFE,
    "ui:channel_thumb": SAFE,
    "ui:gate_ignore_preview": SAFE,
    "ui:gate_delete_preview": SAFE,
    "ui:gate_ignore": POST_ONLY,
    "ui:gate_delete": POST_ONLY,
    # The apply half of curation: a quarantine move behind a minted token. Listed gated,
    # not allowed, because it takes media out of the library even though it destroys nothing.
    "ui:curate_apply": POST_ONLY,
    # The screens that let this shell stand alone. GET pages first, then the writes each one
    # needs; every write below appears in the allow-list, not the gated list, because none of
    # them can remove a row, a file or a byte.
    "ui:login": SAFE_PLUS_POST,
    "ui:logout": POST_ONLY,
    "ui:channels": SAFE,
    "ui:playlists": SAFE,
    "ui:playlist": SAFE,
    "ui:settings_app": SAFE_PLUS_POST,
    "ui:settings_user": SAFE_PLUS_POST,
    "ui:settings_dashboard": SAFE,
    "ui:settings_schedule": SAFE_PLUS_POST,
    "ui:settings_actions": SAFE,
    "ui:settings_imports": POST_ONLY,
    "ui:settings_resync": POST_ONLY,
    "ui:settings_backup": POST_ONLY,
}


def test_the_shell_answers_only_what_the_policy_names():
    """`URL_METHODS` is a list of (route, sorted list of methods); compare as sets."""
    assert {
        route: set(methods) for route, methods in ui_urls.URL_METHODS
    } == EXPECTED_ROUTES


def test_every_non_safe_route_is_named_in_one_of_the_two_lists():
    """The audit's own invariant, stated independently of it: nothing answers a verb that
    neither the additive allow-list nor the gated list names."""
    for route, methods in ui_urls.URL_METHODS:
        extra = set(methods) - SAFE
        if extra:
            assert (
                route in policy.ALLOWED_NON_SAFE or route in policy.GATED_NON_SAFE
            ), route


def test_the_allow_list_names_exactly_the_additive_routes():
    """Every one of these is additive: a switch, a request for work, a request for one grab,
    and three caption settings. None can lose a row, a file or a byte, which is the line the
    policy draws -- a route that destroys goes through `destructive.require_confirmation`
    instead of appearing here.

    `ui:queue_download` earns its place with one qualifier the others do not need: it starts
    network and disk work, so its view consults the read-only seatbelt first. Additive, not
    consequence-free.
    """
    assert policy.ALLOWED_NON_SAFE == {
        "ui:queue_auto": frozenset({"POST"}),
        "ui:video_transcribe": frozenset({"POST"}),
        "ui:queue_download": frozenset({"POST"}),
        # The bulk actions: additive writes to the download queue (a status back to
        # pending, a priority stamp), one forced dispatch at most, seatbelt checked first.
        "ui:queue_bulk": frozenset({"POST"}),
        "ui:asr_settings": frozenset({"POST"}),
        # Session writes.
        "ui:login": frozenset({"POST"}),
        "ui:logout": frozenset({"POST"}),
        # Settings and maintenance: config keys and additive work.
        "ui:settings_app": frozenset({"POST"}),
        "ui:settings_user": frozenset({"POST"}),
        "ui:settings_schedule": frozenset({"POST"}),
        "ui:settings_imports": frozenset({"POST"}),
        "ui:settings_resync": frozenset({"POST"}),
        "ui:settings_backup": frozenset({"POST"}),
    }


def test_the_destructive_routes_are_gated_and_not_merely_allowed():
    """The distinction the gate exists to preserve: `ignore` changes a queue row and
    `delete` removes a video, and both are two-step. If either ever appeared in
    ALLOWED_NON_SAFE instead, it would become a one-click POST -- which is the accident this
    whole mechanism is about."""
    assert policy.GATED_NON_SAFE == {
        "ui:gate_ignore": frozenset({"POST"}),
        "ui:gate_delete": frozenset({"POST"}),
        # Quarantine is a move, not a delete, but it still takes files out of the library
        # and so belongs on the gated side. It is POST for the same reason the two above
        # are: a GET that moves media can be fired by a prefetcher or a pasted URL.
        "ui:curate_apply": frozenset({"POST"}),
    }
    assert not set(policy.GATED_NON_SAFE) & set(policy.ALLOWED_NON_SAFE)


def test_a_gated_route_whose_view_never_imports_the_gate_is_refused(monkeypatch):
    """`GATED_NON_SAFE` is a claim about a view, so it has to be checked against the view.
    A module that does not even hold the gate cannot be calling it."""

    class LooksGated(View):
        http_method_names = ["post", "options"]

        def post(self, request):
            return HttpResponse("x")

    monkeypatch.setitem(policy.GATED_NON_SAFE, "ui:pretend", frozenset({"POST"}))

    with pytest.raises(policy.PolicyViolation) as refusal:
        policy.audit(
            [path("pretend/", LooksGated.as_view(), name="pretend")], namespaced="ui"
        )

    assert "GATED_NON_SAFE" in str(refusal.value)


def test_a_route_that_deletes_fails_the_load():
    class Deletes(View):
        http_method_names = ["get", "delete", "head", "options"]

        def get(self, request):
            return HttpResponse("x")

        def delete(self, request):
            return HttpResponse("x")

    with pytest.raises(policy.PolicyViolation) as refusal:
        policy.audit([path("wipe/", Deletes.as_view(), name="wipe")], namespaced="ui")

    assert "DELETE" in str(refusal.value)
    assert "require_confirmation" in str(refusal.value)


def test_an_unnamed_route_is_treated_as_answering_everything():
    """No `http_method_names` means Django dispatches every verb it knows. Reading the
    attribute naively would call that safe, so the default has to be the conservative one.
    """

    class Bare(View):
        def get(self, request):
            return HttpResponse("x")

    methods = policy.methods_of(Bare.as_view())

    assert "DELETE" in methods and "PUT" in methods


def test_every_shell_view_declares_its_methods():
    """The reason the shell's views are class-based: `http_method_names` is the only place
    Django records what a view answers, so it is the only thing an audit can check. A
    function view keeps its methods inside a decorator closure, where this check would be
    guessing -- and a policy check that guesses reports safety it never verified."""
    from ui import views

    for view in (views.HomeView, views.QueueView, views.QueueAutoView):
        assert view.http_method_names, view.__name__
        assert "delete" not in view.http_method_names, view.__name__
        assert "put" not in view.http_method_names, view.__name__
        assert "patch" not in view.http_method_names, view.__name__

    assert views.QueueAutoView.http_method_names == ["post", "options"]
    assert "get" not in views.QueueAutoView.http_method_names
